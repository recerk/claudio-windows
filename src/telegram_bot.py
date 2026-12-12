"""M12 (kit Claudio v3.7): canal de mensajería por bot de Telegram, sin abrir puertos (sondeo largo).

Solo chats privados de la lista de IDs. Lo demás va a Intentos (Autorizar / Rechazar). `/id` responde a
cualquiera con su ID. Token, offset y conversación de cada chat viven en DATOS/privado/telegram.json (ACL solo del
usuario). La API de ajustes solo dice si hay token. El log enmascara el token.
URL base configurable con CLAUDIO_TELEGRAM_API (las pruebas usan un servidor falso)."""
import http.client
import json
import os
import queue
import re
import select
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

from acceso_lan import asegurar_privado, escribir_privado

TOPE = 4096
SONDEO = 25
MAX_429 = 90
INTENTOS_MAX = 50
PRUEBA_PAUSA = 60
AYUDA = ("Comandos:\n/nuevo — empieza una conversación nueva\n/id — tu ID de chat\n/ayuda — esta ayuda\n"
         "Cualquier otro texto se lo paso al asistente. Los permisos se aprueban en el equipo.")


class ErrorApi(Exception):
    def __init__(self, codigo, texto, retry_after=None):
        super().__init__(f"{codigo}: {texto}")
        self.codigo, self.retry_after = codigo, retry_after


def partir(texto: str, tope=TOPE) -> list:
    """Trozos de hasta `tope` caracteres, cortando por salto de línea cuando se puede."""
    trozos = []
    while len(texto) > tope:
        corte = texto.rfind("\n", 0, tope)
        if corte < tope // 2:
            corte = tope
        trozos.append(texto[:corte])
        texto = texto[corte:].lstrip("\n")
    if texto:
        trozos.append(texto)
    return trozos


class Esperas:
    """429: espera lo que dice retry_after y, si se repite, dobla (tope 90 s). Red: 2, 4, 8… hasta 60 s."""

    def __init__(self):
        self.ult_429 = 0
        self.red = 0

    def tras_429(self, retry_after) -> float:
        base = max(1, int(retry_after or 1))
        self.ult_429 = min(MAX_429, max(base, self.ult_429 * 2) if self.ult_429 else base)
        return self.ult_429

    def tras_red(self) -> float:
        self.red = min(60, self.red * 2 if self.red else 2)
        return self.red

    def ok(self):
        self.ult_429 = 0
        self.red = 0


class Telegram:
    def __init__(self, datos: Path, al_turno):
        """`al_turno(chat_id, conv_id, texto, modelo)` lanza el turno en el backend (lo llama el hilo de sondeo)."""
        self.privado = datos / "privado"
        asegurar_privado(self.privado)
        self.f = self.privado / "telegram.json"
        self.f_intentos = datos / "telegram-intentos.json"
        self.f_log = datos / "telegram.log"
        self.al_turno = al_turno
        self.cerrojo = threading.RLock()
        self.cfg = {"token": "", "activo": False, "ids": [], "modelo": "", "offset": 0, "chats": {}}
        if self.f.exists():
            self.cfg.update(json.loads(self.f.read_text(encoding="utf-8")))
        self.cola = queue.Queue()
        self.parar = threading.Event()
        self.hilos = []
        self.ultima_prueba = 0.0
        self.ult_error = ""

    # ---------- persistencia y log ----------
    def _guardar(self):
        with self.cerrojo:
            escribir_privado(self.f, self.cfg)

    def log(self, texto: str):
        tok = self.cfg.get("token")
        if tok:
            texto = texto.replace(tok, "***")
        texto = re.sub(r"bot\d+:[\w-]+", "bot***", texto)
        with self.cerrojo:
            if self.f_log.exists() and self.f_log.stat().st_size > 1_000_000:
                viejo = self.f_log.read_text(encoding="utf-8")
                self.f_log.write_text(viejo[len(viejo) // 2:], encoding="utf-8")
            with open(self.f_log, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {texto}\n")

    # ---------- HTTP ----------
    def _api(self, metodo: str, params: dict, timeout: float, sondeo=False):
        base = urllib.parse.urlsplit(os.environ.get("CLAUDIO_TELEGRAM_API", "https://api.telegram.org"))
        clase = http.client.HTTPSConnection if base.scheme == "https" else http.client.HTTPConnection
        conn = clase(base.netloc, timeout=timeout)
        cuerpo = json.dumps(params).encode()
        try:
            conn.request("POST", f"{base.path.rstrip('/')}/bot{self.cfg['token']}/{metodo}", body=cuerpo,
                         headers={"Content-Type": "application/json"})
            if sondeo:
                # En Windows ni shutdown() ni close() desde otro hilo despiertan un recv bloqueado (medido: el
                # hilo sigue hasta que el servidor responde). Se espera en tramos cortos mirando `parar`.
                fin = time.monotonic() + timeout
                while not select.select([conn.sock], [], [], 0.5)[0]:
                    if self.parar.is_set():
                        raise ConnectionAbortedError("bot detenido")
                    if time.monotonic() > fin:
                        raise TimeoutError(f"getUpdates sin respuesta en {timeout} s")
            r = conn.getresponse()
            datos = r.read()
        finally:
            conn.close()
        try:
            d = json.loads(datos)
        except ValueError:
            raise ErrorApi(r.status, f"respuesta no JSON ({len(datos)} bytes)")
        if not d.get("ok"):
            raise ErrorApi(d.get("error_code", r.status), d.get("description", ""),
                           (d.get("parameters") or {}).get("retry_after"))
        return d["result"]

    # ---------- arranque y parada ----------
    def vivos(self) -> int:
        return sum(h.is_alive() for h in self.hilos if h.name == "telegram-sondeo")

    def iniciar(self):
        with self.cerrojo:
            if self.vivos():
                raise RuntimeError("El bot ya está en marcha")
            if not (self.cfg["activo"] and self.cfg["token"]):
                return
            self.parar = threading.Event()
            self.hilos = [threading.Thread(target=self._sondear, args=(self.parar,), name="telegram-sondeo", daemon=True),
                          threading.Thread(target=self._enviar_bucle, args=(self.parar,), name="telegram-envio",
                                           daemon=True)]
            for h in self.hilos:
                h.start()
            self.log(f"bot iniciado (IDs autorizados: {len(self.cfg['ids'])})")

    def detener(self):
        self.parar.set()  # el sondeo lo ve en ≤ 0,5 s (ver _api)
        self.cola.put(None)
        for h in self.hilos:
            h.join(timeout=15)
        vivos = [h.name for h in self.hilos if h.is_alive()]
        if vivos:
            raise RuntimeError(f"No se pudo parar el bot: siguen vivos {vivos}")
        if self.hilos:
            self.log("bot detenido")
        self.hilos = []
        # vacía el centinela que haya quedado sin consumir
        pendientes = []
        while not self.cola.empty():
            x = self.cola.get_nowait()
            if x is not None:
                pendientes.append(x)
        for x in pendientes:
            self.cola.put(x)

    def recargar(self):
        self.detener()
        self.iniciar()

    # ---------- sondeo ----------
    def _sondear(self, parar: threading.Event):
        esperas = Esperas()
        while not parar.is_set():
            try:
                upd = self._api("getUpdates", {"offset": self.cfg["offset"], "timeout": SONDEO,
                                               "allowed_updates": ["message"]}, SONDEO + 10, sondeo=True)
                esperas.ok()
                self.ult_error = ""
            except ErrorApi as e:
                if parar.is_set():
                    return
                self.ult_error = str(e)
                if e.codigo == 429:
                    espera = esperas.tras_429(e.retry_after)
                else:
                    espera = 60 if e.codigo in (401, 404) else esperas.tras_red()
                self.log(f"getUpdates: error {e}; reintento en {espera} s")
                parar.wait(espera)
                continue
            except (OSError, http.client.HTTPException) as e:
                if parar.is_set():
                    return
                espera = esperas.tras_red()
                self.ult_error = f"red: {e}"
                self.log(f"getUpdates: red {type(e).__name__}: {e}; reintento en {espera} s")
                parar.wait(espera)
                continue
            for u in upd:
                with self.cerrojo:
                    self.cfg["offset"] = max(self.cfg["offset"], u["update_id"] + 1)
                    self._guardar()
                if u.get("message"):
                    self._procesar(u["message"])

    def _procesar(self, m):
        chat = m.get("chat") or {}
        cid = chat.get("id")
        if chat.get("type") != "private":
            self.log(f"ignorado: chat {chat.get('type')} {cid}")
            return
        texto = (m.get("text") or "").strip()
        comando = texto.split()[0].split("@")[0].lower() if texto.startswith("/") else ""
        if comando == "/id":
            self.encolar(cid, f"Tu ID de chat es {cid}")
            return
        if cid not in self.cfg["ids"]:
            self._intento(m, texto)
            return
        if comando in ("/ayuda", "/start", "/help"):
            self.encolar(cid, AYUDA)
            return
        if comando == "/nuevo":
            with self.cerrojo:
                self.cfg["chats"][str(cid)] = str(uuid.uuid4())
                self._guardar()
            self.encolar(cid, "Conversación nueva. Escribe lo que necesites.")
            return
        if not texto:
            self.encolar(cid, "Por aquí solo entiendo texto.")
            return
        with self.cerrojo:
            conv = self.cfg["chats"].get(str(cid))
            if not conv:
                conv = self.cfg["chats"][str(cid)] = str(uuid.uuid4())
                self._guardar()
        self.log(f"turno: chat {cid} → conversación {conv}")
        try:
            self.al_turno(cid, conv, texto, self.cfg["modelo"] or None)
        except Exception as e:  # el turno no arrancó: se le dice al usuario y queda en el log, el sondeo sigue
            self.log(f"turno fallido para {cid}: {type(e).__name__}: {e}")
            self.encolar(cid, f"No pude empezar el turno: {e}")

    # ---------- intentos ----------
    def intentos(self) -> list:
        return json.loads(self.f_intentos.read_text(encoding="utf-8")) if self.f_intentos.exists() else []

    def _intento(self, m, texto):
        de = m.get("from") or {}
        cid = m["chat"]["id"]
        with self.cerrojo:
            lista = [x for x in self.intentos() if x["id"] != cid]
            previo = next((x for x in self.intentos() if x["id"] == cid), {})
            lista.insert(0, {"id": cid, "nombre": " ".join(filter(None, [de.get("first_name"), de.get("last_name")])),
                             "usuario": de.get("username") or "", "fecha": time.strftime("%Y-%m-%d %H:%M:%S"),
                             "texto": " ".join(texto.split()[:12])[:120], "veces": previo.get("veces", 0) + 1})
            escribir_privado(self.f_intentos, lista[:INTENTOS_MAX])
        self.log(f"intento no autorizado: chat {cid}")

    def autorizar(self, cid: int):
        with self.cerrojo:
            if cid not in self.cfg["ids"]:
                self.cfg["ids"].append(cid)
            self._guardar()
            escribir_privado(self.f_intentos, [x for x in self.intentos() if x["id"] != cid])
        self.recargar()

    def rechazar(self, cid: int):
        with self.cerrojo:
            escribir_privado(self.f_intentos, [x for x in self.intentos() if x["id"] != cid])

    def desautorizar(self, cid: int):
        with self.cerrojo:
            self.cfg["ids"] = [x for x in self.cfg["ids"] if x != cid]
            self._guardar()
        self.recargar()

    # ---------- envío ----------
    def encolar(self, cid, texto):
        for trozo in partir(texto):
            self.cola.put((cid, trozo))

    def _enviar_bucle(self, parar: threading.Event):
        esperas = Esperas()
        while not parar.is_set():
            x = self.cola.get()
            if x is None:
                return
            cid, texto = x
            for intento in range(8):
                if parar.is_set():
                    self.cola.put(x)  # que lo mande el siguiente hilo tras recargar
                    return
                try:
                    self._api("sendMessage", {"chat_id": cid, "text": texto}, 30)
                    esperas.ok()
                    break
                except ErrorApi as e:
                    if e.codigo == 429:
                        espera = esperas.tras_429(e.retry_after)
                    elif e.codigo in (400, 401, 403, 404):
                        self.log(f"sendMessage a {cid}: {e}; descartado")
                        break
                    else:
                        espera = esperas.tras_red()
                    self.log(f"sendMessage a {cid}: {e}; reintento en {espera} s")
                    parar.wait(espera)
                except (OSError, http.client.HTTPException) as e:
                    espera = esperas.tras_red()
                    self.log(f"sendMessage a {cid}: red {type(e).__name__}: {e}; reintento en {espera} s")
                    parar.wait(espera)
            else:
                self.log(f"sendMessage a {cid}: 8 intentos fallidos; descartado")

    def prueba(self):
        restante = PRUEBA_PAUSA - (time.time() - self.ultima_prueba)
        if restante > 0:
            raise ValueError(f"Espera {int(restante) + 1} s para otra prueba")
        if not self.cfg["token"] or not self.cfg["ids"]:
            raise ValueError("Falta el token o algún ID de chat")
        self.ultima_prueba = time.time()
        self._api("sendMessage", {"chat_id": self.cfg["ids"][0], "text": "Prueba de ClaudioUI: el bot funciona."}, 30)
        self.log(f"prueba enviada a {self.cfg['ids'][0]}")

    # ---------- ajustes ----------
    def estado(self) -> dict:
        """Nunca devuelve el token: solo si hay uno."""
        return {"configurado": bool(self.cfg["token"]), "activo": self.cfg["activo"], "ids": self.cfg["ids"],
                "modelo": self.cfg["modelo"], "chats": self.cfg["chats"], "intentos": self.intentos(),
                "en_marcha": self.vivos() > 0, "hilos_sondeo": self.vivos(), "error": self.ult_error,
                "prueba_restante": max(0, int(PRUEBA_PAUSA - (time.time() - self.ultima_prueba)))}

    def guardar_ajustes(self, d: dict, modelos_validos: set):
        nuevo = dict(self.cfg)
        tok = str(d.get("token") or "").strip()
        if tok:
            if not re.fullmatch(r"\d+:[\w-]{20,}", tok):
                raise ValueError("El token no tiene la forma de un token de BotFather (números:letras)")
            nuevo["token"] = tok
        if d.get("borrar_token"):
            nuevo["token"] = ""
        if "activo" in d:
            nuevo["activo"] = bool(d["activo"])
        if "ids" in d:
            ids = []
            for x in d["ids"]:
                x = str(x).strip()
                if not x:
                    continue
                if not re.fullmatch(r"-?\d{1,20}", x):
                    raise ValueError(f"ID de chat no válido: {x}")
                ids.append(int(x))
            nuevo["ids"] = list(dict.fromkeys(ids))
        if "modelo" in d:
            m = str(d["modelo"] or "")
            if m and m not in modelos_validos:
                raise ValueError("Modelo desconocido")
            nuevo["modelo"] = m
        cambio = any(nuevo[k] != self.cfg[k] for k in ("token", "activo", "ids", "modelo"))
        if nuevo["token"] != self.cfg["token"]:
            nuevo["offset"] = 0
        with self.cerrojo:
            self.cfg = nuevo
            self._guardar()
        if cambio:
            self.recargar()
        return cambio
