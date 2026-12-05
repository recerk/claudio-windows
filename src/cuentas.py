"""Varias cuentas de Claude (suscripción claude.ai) en el mismo usuario del sistema, con cambio rápido.

El CLI guarda la sesión en dos sitios: los tokens OAuth en ~/.claude/.credentials.json («claudeAiOauth») y los datos
de la cuenta en ~/.claude.json («oauthAccount»). Cada cuenta conocida se guarda como perfil en
~/.claude/cuentas/<email>.json (permisos 600) con esas dos piezas; cambiar de cuenta es guardar la activa (sus tokens
rotan al refrescarse, por eso se vuelve a guardar justo antes de salir de ella) y poner la elegida. El resto de la
configuración (CLAUDE.md, agentes, skills, memoria, MCP) es común a todas las cuentas.

Añadir una cuenta: `claude auth login` en una carpeta de configuración temporal (CLAUDE_CONFIG_DIR), para no tocar
la sesión activa; el usuario abre la URL, autoriza y pega el código que le da la página.
"""
import json
import os
import re
import sys
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

HOME = Path.home()
CRED_F = HOME / ".claude" / ".credentials.json"
CONFIG_F = HOME / ".claude.json"
DIR = HOME / ".claude" / "cuentas"
COPIA = DIR / "copias" / "antes-del-ultimo-cambio"
EMAIL_RE = re.compile(r"[^@\s/]+@[^@\s/]+\.[a-z]{2,}", re.I)
URL_RE = re.compile(r"https://[\w.]+/[\w/]*oauth/authorize\?[^\x1b\x07\s]*?(?=\x1b|\x07|https://|\s|$)")


def _leer(f):
    return json.loads(f.read_text(encoding="utf-8"))


def _escribir_privado(f, datos):
    """Escritura atómica con permisos 600 (los archivos llevan tokens)."""
    tmp = f.with_name(f".{f.name}.{uuid.uuid4().hex[:6]}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as h:
        json.dump(datos, h, indent=2)
    os.replace(tmp, f)


def _perfil_f(email):
    if not EMAIL_RE.fullmatch(email):
        raise ValueError(f"Correo no válido: {email!r}")
    return DIR / f"{email.lower()}.json"


def activa():
    """Correo de la cuenta con la que arranca ahora el CLI (None si no hay sesión de claude.ai)."""
    oa = _leer(CONFIG_F).get("oauthAccount") if CONFIG_F.exists() else None
    return oa and oa.get("emailAddress")


def _con_sesion(oauth):
    """Un perfil sirve solo si trae los dos tokens; sin el de refresco el CLI no puede renovar la sesión."""
    return bool(oauth and oauth.get("accessToken") and oauth.get("refreshToken"))


def guardar_activa():
    """Copia los tokens actuales de la cuenta activa a su perfil (el CLI los rota al refrescarlos).

    Si el CLI ha dejado la sesión vacía (cierre de sesión, refresco fallido), NO se pisa el perfil guardado:
    así se perdió una cuenta el 05/12/2026 (tokens vacíos copiados encima de los buenos al cambiar de cuenta).
    """
    email = activa()
    if not email or not CRED_F.exists():
        return None
    oauth = _leer(CRED_F).get("claudeAiOauth")
    if not _con_sesion(oauth):
        print(f"cuentas: la sesión activa de {email} está vacía; no se sobrescribe su perfil guardado",
              file=sys.stderr, flush=True)
        return email
    DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    _escribir_privado(_perfil_f(email), {"claudeAiOauth": oauth, "oauthAccount": _leer(CONFIG_F)["oauthAccount"],
                                          "guardada": time.time()})
    return email


def listar():
    actual = guardar_activa()
    cuentas = []
    for f in sorted(DIR.glob("*.json")) if DIR.exists() else []:
        p = _leer(f)
        oa, tok = p["oauthAccount"], p["claudeAiOauth"]
        cuentas.append({"email": oa["emailAddress"], "nombre": oa.get("displayName") or oa.get("fullName") or "",
                        "plan": tok.get("subscriptionType") or "", "activa": oa["emailAddress"] == actual,
                        "sesion": _con_sesion(tok),
                        "caduca": (tok.get("refreshTokenExpiresAt") or 0) / 1000 or None})
    activa_ok = bool(actual) and CRED_F.exists() and _con_sesion(_leer(CRED_F).get("claudeAiOauth"))
    return {"activa": actual, "activa_con_sesion": activa_ok, "cuentas": cuentas}


def activar(email):
    destino = _perfil_f(email)
    if not destino.exists():
        raise FileNotFoundError(f"No hay ninguna cuenta guardada con el correo {email}")
    if email == activa():
        return listar()
    perfil = _leer(destino)
    if not _con_sesion(perfil.get("claudeAiOauth")):
        raise ValueError(f"La cuenta {email} no tiene la sesión guardada. Usa «Añadir cuenta…» con ese "
                         "correo para volver a iniciar sesión.")
    guardar_activa()
    COPIA.mkdir(mode=0o700, parents=True, exist_ok=True)
    for f in (CRED_F, CONFIG_F):
        if f.exists():
            shutil.copy2(f, COPIA / f.name)
    cred = _leer(CRED_F) if CRED_F.exists() else {}
    cred["claudeAiOauth"] = perfil["claudeAiOauth"]  # el resto (tokens de MCP, etc.) se conserva
    _escribir_privado(CRED_F, cred)
    config = _leer(CONFIG_F)  # se relee justo antes de escribir: el CLI también escribe en este archivo
    config["oauthAccount"] = perfil["oauthAccount"]
    _escribir_privado(CONFIG_F, config)
    if activa() != perfil["oauthAccount"]["emailAddress"]:
        raise RuntimeError("El cambio de cuenta no ha quedado escrito en ~/.claude.json")
    return listar()


def quitar(email):
    """Quita una cuenta guardada del selector. No se borra: se mueve a copias/quitadas (lleva tokens: permisos 600).
    La cuenta en uso no se puede quitar (se volvería a guardar sola en el siguiente listado)."""
    f = _perfil_f(email)
    if not f.exists():
        raise FileNotFoundError(f"No hay ninguna cuenta guardada con el correo {email}")
    if (activa() or "").lower() == email.lower():
        raise ValueError("Es la cuenta en uso: cambia antes a otra para poder quitarla")
    destino = DIR / "copias" / "quitadas"
    destino.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.replace(f, destino / f"{f.stem}-{time.strftime('%Y%m%d-%H%M%S')}.json")
    return listar()


# ---------- añadir una cuenta (login en una carpeta temporal) ----------
_logins = {}


WIN = sys.platform == "win32"
if not WIN:
    import pty
    import select


def _navegador_privado(carpeta):
    """Crea <carpeta>/abrir-privado.cmd que abre %1 en Edge InPrivate (o Chrome incógnito). None si no hay ninguno."""
    for var, rel, opcion in (("ProgramFiles(x86)", r"Microsoft\Edge\Application\msedge.exe", "--inprivate"),
                             ("ProgramFiles", r"Microsoft\Edge\Application\msedge.exe", "--inprivate"),
                             ("ProgramFiles", r"Google\Chrome\Application\chrome.exe", "--incognito"),
                             ("LOCALAPPDATA", r"Google\Chrome\Application\chrome.exe", "--incognito")):
        exe = Path(os.environ.get(var) or "") / rel
        if os.environ.get(var) and exe.exists():
            cmd = carpeta / "abrir-privado.cmd"
            cmd.write_text(f'@start "" "{exe}" {opcion} "%~1"\r\n', encoding="utf-8")
            return cmd
    return None


class Login:
    def __init__(self, email, claude_bin):
        self.id = uuid.uuid4().hex[:12]
        self.email = email
        self.dir = DIR / f".login-{self.id}"
        self.dir.mkdir(mode=0o700, parents=True)
        self.estado, self.url, self.error, self.salida, self.codigo = "iniciando", None, None, "", None
        args = [claude_bin, "auth", "login", "--claudeai"] + (["--email", email] if email else [])
        if WIN:
            # Sin pty en Windows: tuberías. El CLI abre el navegador y recibe la respuesta en un puerto local;
            # el código pegado solo es el plan B. (Comportamiento sin verificar en un Windows real.)
            # El navegador por defecto ya tiene una sesión de claude.ai y autorizaría con esa cuenta, no con la
            # pedida: BROWSER apunta a un .cmd que abre la URL en una ventana privada (InPrivate / incógnito).
            self.maestro = None
            entorno = {**os.environ, "CLAUDE_CONFIG_DIR": str(self.dir)}
            privado = _navegador_privado(self.dir)
            if privado:
                entorno["BROWSER"] = str(privado)
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         env=entorno, cwd=str(self.dir), creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            self.maestro, esclavo = pty.openpty()  # el CLI solo enseña la URL y pide el código si tiene terminal
            entorno = {**os.environ, "CLAUDE_CONFIG_DIR": str(self.dir), "BROWSER": "true"}  # la URL la abre la interfaz
            self.proc = subprocess.Popen(args, stdin=esclavo, stdout=esclavo, stderr=esclavo, env=entorno,
                                         cwd=str(self.dir), start_new_session=True, close_fds=True)
            os.close(esclavo)
        threading.Thread(target=self._leer, daemon=True).start()

    def _trozo(self, datos):
        self.salida += datos.decode(errors="replace")
        if self.url is None and (m := URL_RE.search(self.salida)):
            self.url, self.estado = m.group(0), "esperando_codigo"

    def _leer(self):
        fin = time.time() + 900
        if WIN:
            def lector():
                for trozo in iter(lambda: self.proc.stdout.read1(4096), b""):
                    self._trozo(trozo)
            hilo = threading.Thread(target=lector, daemon=True)
            hilo.start()
            while self.proc.poll() is None and time.time() < fin:
                time.sleep(0.5)
            hilo.join(timeout=2)
        else:
            while self.proc.poll() is None and time.time() < fin:
                if select.select([self.maestro], [], [], 0.5)[0]:
                    try:
                        self._trozo(os.read(self.maestro, 4096))
                    except OSError:
                        break
        if self.proc.poll() is None:
            self.proc.kill()
            self._fallo("Se agotaron los 15 minutos para iniciar sesión")
        else:
            self._terminar()
        if self.maestro is not None:
            os.close(self.maestro)

    def _fallo(self, msg):
        self.estado, self.error = "error", msg
        shutil.rmtree(self.dir, ignore_errors=True)

    def _terminar(self):
        limpio = re.sub(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b\[[0-9;?]*[a-zA-Z]", "", self.salida)
        limpio = URL_RE.sub("", limpio).replace("Paste code here if prompted >", "")
        if self.codigo:
            limpio = limpio.replace(self.codigo, "")  # el terminal repite el código pegado
        limpio = "\n".join(l.strip() for l in limpio.replace("\r", "\n").split("\n")
                           if l.strip() and not l.strip().startswith(("Opening browser", "If the browser")))
        cred_f, conf_f = self.dir / ".credentials.json", self.dir / ".claude.json"
        oauth = _leer(cred_f).get("claudeAiOauth") if cred_f.exists() else None
        cuenta = _leer(conf_f).get("oauthAccount") if conf_f.exists() else None
        if self.proc.returncode != 0 or not oauth or not cuenta or not cuenta.get("emailAddress"):
            return self._fallo(f"El inicio de sesión no terminó bien (código {self.proc.returncode}): "
                               f"{limpio.strip()[-400:] or 'sin salida'}")
        if self.email and cuenta["emailAddress"].lower() != self.email.lower():
            return self._fallo(f"Has iniciado sesión como {cuenta['emailAddress']}, no como {self.email}. "
                               "No se ha guardado nada: vuelve a intentarlo entrando con la cuenta pedida.")
        DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        _escribir_privado(_perfil_f(cuenta["emailAddress"]),
                          {"claudeAiOauth": oauth, "oauthAccount": cuenta, "guardada": time.time()})
        self.email, self.estado = cuenta["emailAddress"], "hecho"
        shutil.rmtree(self.dir, ignore_errors=True)

    def enviar_codigo(self, codigo):
        if self.estado == "hecho":  # el navegador ya devolvió la autorización al CLI: no hace falta código
            return
        if self.estado == "error":
            raise ValueError(self.error)
        if self.estado != "esperando_codigo":
            raise ValueError(f"El inicio de sesión no está esperando un código (estado: {self.estado})")
        self.codigo = codigo.strip()
        if WIN:
            self.proc.stdin.write(self.codigo.encode() + b"\r\n")
            self.proc.stdin.flush()
        else:
            os.write(self.maestro, self.codigo.encode() + b"\r")
        self.estado = "comprobando"

    def info(self):
        return {"id": self.id, "estado": self.estado, "url": self.url, "error": self.error, "email": self.email}


def iniciar_login(email, claude_bin):
    if email and not EMAIL_RE.fullmatch(email):
        raise ValueError(f"Correo no válido: {email!r}")
    for l in list(_logins.values()):  # un solo inicio de sesión a la vez
        if l.proc.poll() is None:
            l.proc.kill()
    _logins.clear()
    login = Login(email, claude_bin)
    _logins[login.id] = login
    return login


def login(id_):
    if id_ not in _logins:
        raise KeyError("Inicio de sesión desconocido o caducado")
    return _logins[id_]
