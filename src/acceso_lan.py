"""M11 (kit Claudio v3.7): acceso a la interfaz desde la red local con pantalla de entrada propia.

Excepción a la regla «un servidor local escucha solo en loopback»: solo escucha en 0.0.0.0 si el ajuste estaba
activado al arrancar. Loopback entra sin credenciales solo si la IP del cliente es de loopback Y el Host es
127.0.0.1/localhost con el puerto. Desde la red: Host en la lista calculada (para el DNS rebinding), Origin igual a
Host, IP no bloqueada (y en la lista si la hay) y sesión por cookie firmada con HMAC-SHA256.
Clave, hash y listas viven en DATOS/privado/acceso.json, carpeta con ACL solo del usuario."""
import base64
import hashlib
import hmac
import html
import ipaddress
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import psutil

WIN = sys.platform == "win32"
ITERACIONES = 200_000
MAX_EDAD = 30 * 24 * 3600
COOKIE = "claudio_sesion"
INTENTOS_MAX = 50
FALLOS_MAX, VENTANA = 5, 60
RUTAS_PUBLICAS = {"/acceso", "/api/acceso/entrar", "/logo.svg"}
CSP_ENTRADA = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self'; "
               "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def asegurar_privado(carpeta: Path):
    """Crea la carpeta de secretos con permisos solo del usuario (Windows: ACL sin herencia, control total para el
    usuario actual, heredable por lo que se cree dentro; resto: 700). Si no se puede, falla visible."""
    carpeta.mkdir(parents=True, exist_ok=True)
    if WIN:
        usuario = f"{os.environ['USERDOMAIN']}\\{os.environ['USERNAME']}"
        r = subprocess.run(["icacls", str(carpeta), "/inheritance:r", "/grant:r", f"{usuario}:(OI)(CI)F"],
                           capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if r.returncode != 0:
            raise RuntimeError(f"icacls no pudo restringir {carpeta}: {r.stdout.strip()} {r.stderr.strip()}")
    else:
        os.chmod(carpeta, 0o700)


def escribir_privado(ruta: Path, datos):
    """Escritura atómica: el temporal se crea en la misma carpeta (hereda su ACL) y se sustituye de golpe."""
    fd, tmp = tempfile.mkstemp(prefix=f".{ruta.name}.", suffix=".tmp", dir=ruta.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        if not WIN:
            os.chmod(tmp, 0o600)
        os.replace(tmp, ruta)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def ip_de(texto: str):
    try:
        a = ipaddress.ip_address(texto)
    except ValueError:
        return None
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a


def es_loopback(texto: str) -> bool:
    a = ip_de(texto or "")
    return bool(a and a.is_loopback)


def normalizar_red(texto: str) -> str:
    """IP o CIDR válido, normalizado; ValueError si no lo es."""
    texto = texto.strip()
    red = ipaddress.ip_network(texto, strict=False)
    return str(red.network_address) if red.num_addresses == 1 else str(red)


class Acceso:
    def __init__(self, datos: Path, puerto: int):
        self.privado = datos / "privado"
        self.f = self.privado / "acceso.json"
        self.f_intentos = datos / "acceso-intentos.json"
        self.puerto = puerto
        self.hosts_locales = {f"127.0.0.1:{puerto}", f"localhost:{puerto}"}
        self.cerrojo = threading.RLock()
        self.fallos = {}
        self._hosts = (0.0, set())
        asegurar_privado(self.privado)
        if self.f.exists():
            self.cfg = json.loads(self.f.read_text(encoding="utf-8"))
        else:
            self.cfg = {"activo": False, "usuario": "", "pw": None, "version": 1, "clave": secrets.token_hex(32),
                        "hosts_extra": [], "permitidas": [], "bloqueadas": [], "revocadas": {}}
            self._guardar()
        self.escucha_lan = bool(self.cfg["activo"])  # lo que de verdad escucha este proceso (cambiarlo = reiniciar)

    def _guardar(self):
        escribir_privado(self.f, self.cfg)

    # ---------- Host e IP ----------
    def hosts_permitidos(self) -> set:
        t, s = self._hosts
        if time.monotonic() - t < 30:
            return s
        nombres = {"127.0.0.1", "localhost"}
        for direcciones in psutil.net_if_addrs().values():
            for d in direcciones:
                if d.family == socket.AF_INET:
                    nombres.add(d.address)
        equipo = socket.gethostname().lower()
        nombres |= {equipo, f"{equipo}.local"}
        s = {f"{n}:{self.puerto}" for n in nombres}
        for h in self.cfg["hosts_extra"]:
            h = h.strip().lower()
            s.add(h if ":" in h else f"{h}:{self.puerto}")
        self._hosts = (time.monotonic(), s)
        return s

    def direcciones_red(self) -> list:
        res = []
        for direcciones in psutil.net_if_addrs().values():
            for d in direcciones:
                a = ip_de(d.address) if d.family == socket.AF_INET else None
                if a and not a.is_loopback and not a.is_link_local:
                    res.append(f"http://{a}:{self.puerto}/")
        return sorted(res)

    @staticmethod
    def _en(ip, lista) -> bool:
        a = ip_de(ip)
        return bool(a) and any(a in ipaddress.ip_network(e, strict=False) for e in lista)

    def ip_rechazada(self, ip) -> bool:
        if self._en(ip, self.cfg["bloqueadas"]):  # las bloqueadas ganan a todo
            return True
        return bool(self.cfg["permitidas"]) and not self._en(ip, self.cfg["permitidas"])

    # ---------- decisión por petición ----------
    def evaluar(self, ip, host, origen, cookie, exigir_origen=False):
        """403 | 'local' | 'sesion' | 'anonimo'. `origen` None = la petición no trae Origin."""
        host = (host or "").lower()
        destino = origen.split("//", 1)[-1].lower() if origen is not None else None
        if es_loopback(ip) and host in self.hosts_locales:
            if destino is not None and destino not in self.hosts_locales:
                return 403
            if exigir_origen and destino is None:
                return 403
            return "local"
        if not (self.escucha_lan and self.cfg["activo"]):
            return 403
        if host not in self.hosts_permitidos():
            return 403
        if (destino is not None and destino != host) or (exigir_origen and destino is None):
            return 403
        if self.ip_rechazada(ip):
            return 403
        return "sesion" if self.sesion_valida(cookie) else "anonimo"

    # ---------- contraseña y sesiones ----------
    @staticmethod
    def _hash(contrasena: str, sal: bytes, iteraciones: int) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", contrasena.encode("utf-8"), sal, iteraciones)

    def configurado(self) -> bool:
        return bool(self.cfg["pw"] and self.cfg["usuario"])

    def verificar(self, usuario: str, contrasena: str) -> bool:
        pw = self.cfg["pw"]
        if not pw:
            return False
        h = self._hash(contrasena, bytes.fromhex(pw["sal"]), pw["iter"])
        ok_pw = hmac.compare_digest(h, bytes.fromhex(pw["hash"]))
        ok_us = hmac.compare_digest(hashlib.sha256(usuario.encode()).digest(),
                                    hashlib.sha256(self.cfg["usuario"].encode()).digest())
        return ok_pw and ok_us

    def _firma(self, carga: bytes) -> bytes:
        return hmac.new(bytes.fromhex(self.cfg["clave"]), carga, hashlib.sha256).digest()

    def crear_sesion(self) -> str:
        carga = json.dumps({"id": secrets.token_urlsafe(12), "exp": int(time.time()) + MAX_EDAD,
                            "v": self.cfg["version"]}, separators=(",", ":")).encode()
        return f"{_b64(carga)}.{_b64(self._firma(carga))}"

    def _leer_sesion(self, valor):
        if not valor or "." not in valor:
            return None
        a, b = valor.split(".", 1)
        try:
            carga, firma = _unb64(a), _unb64(b)
        except (ValueError, TypeError):
            return None
        if not hmac.compare_digest(firma, self._firma(carga)):
            return None
        d = json.loads(carga)
        if d["exp"] < time.time() or d["v"] != self.cfg["version"] or d["id"] in self.cfg["revocadas"]:
            return None
        return d

    def sesion_valida(self, valor) -> bool:
        return self._leer_sesion(valor) is not None

    def cerrar_sesion(self, valor):
        d = self._leer_sesion(valor)
        if not d:
            return
        with self.cerrojo:
            ahora = time.time()
            self.cfg["revocadas"] = {k: v for k, v in self.cfg["revocadas"].items() if v > ahora}
            self.cfg["revocadas"][d["id"]] = d["exp"]
            self._guardar()

    def cerrar_todas(self):
        with self.cerrojo:
            self.cfg["clave"] = secrets.token_hex(32)
            self.cfg["revocadas"] = {}
            self._guardar()

    # ---------- entrada ----------
    def entrar(self, ip, usuario, contrasena):
        """(código, cookie o None, Retry-After o None)."""
        usuario, contrasena = str(usuario or ""), str(contrasena or "")
        ahora = time.monotonic()
        with self.cerrojo:
            recientes = [t for t in self.fallos.get(ip, []) if ahora - t < VENTANA]
            self.fallos[ip] = recientes
            if len(recientes) >= FALLOS_MAX:
                espera = int(VENTANA - (ahora - recientes[0])) + 1
                self.registrar(ip, usuario, f"429: demasiados intentos, espera {espera} s")
                return 429, None, espera
        if not self.configurado():
            self.registrar(ip, usuario, "rechazado: falta configurar el acceso")
            return 401, None, None
        if self.verificar(usuario, contrasena):
            with self.cerrojo:
                self.fallos.pop(ip, None)
            self.registrar(ip, usuario, "ok")
            return 200, self.crear_sesion(), None
        with self.cerrojo:
            self.fallos.setdefault(ip, []).append(ahora)
        self.registrar(ip, usuario, "401: usuario o contraseña incorrectos")
        return 401, None, None

    def registrar(self, ip, usuario, resultado):
        """Nunca guarda la contraseña probada: solo fecha, IP, usuario y resultado."""
        with self.cerrojo:
            lista = self.intentos()
            lista.insert(0, {"fecha": time.strftime("%Y-%m-%d %H:%M:%S"), "ip": ip, "usuario": usuario[:60],
                             "resultado": resultado})
            escribir_privado(self.f_intentos, lista[:INTENTOS_MAX])

    def intentos(self) -> list:
        return json.loads(self.f_intentos.read_text(encoding="utf-8")) if self.f_intentos.exists() else []

    # ---------- ajustes ----------
    def estado(self) -> dict:
        """Lo que ve Ajustes. Nunca el hash, la sal ni la clave."""
        return {"activo": self.cfg["activo"], "escucha_lan": self.escucha_lan, "usuario": self.cfg["usuario"],
                "configurado": self.configurado(), "hosts_extra": self.cfg["hosts_extra"],
                "permitidas": self.cfg["permitidas"], "bloqueadas": self.cfg["bloqueadas"],
                "hosts": sorted(self.hosts_permitidos()), "direcciones": self.direcciones_red(),
                "intentos": self.intentos(), "puerto": self.puerto,
                "reiniciar": bool(self.cfg["activo"]) != self.escucha_lan}

    def guardar_ajustes(self, d: dict):
        """ValueError con el motivo si algo no vale; no guarda nada a medias."""
        nuevo = dict(self.cfg)
        if "activo" in d:
            nuevo["activo"] = bool(d["activo"])
        if "usuario" in d:
            u = str(d["usuario"]).strip()
            if len(u) > 60:
                raise ValueError("El usuario no puede pasar de 60 caracteres")
            if u != self.cfg["usuario"]:
                nuevo["usuario"] = u
                nuevo["version"] = self.cfg["version"] + 1
        pw = str(d.get("contrasena") or "")
        if pw:  # vacío = conserva la anterior
            if len(pw) < 10:
                raise ValueError("La contraseña debe tener al menos 10 caracteres")
            sal = secrets.token_bytes(16)
            nuevo["pw"] = {"sal": sal.hex(), "iter": ITERACIONES, "hash": self._hash(pw, sal, ITERACIONES).hex()}
            nuevo["version"] = max(nuevo["version"], self.cfg["version"] + 1)  # invalida todas las sesiones
        for campo in ("permitidas", "bloqueadas"):
            if campo in d:
                nuevo[campo] = sorted({normalizar_red(x) for x in d[campo] if str(x).strip()})
        if "hosts_extra" in d:
            hs = []
            for h in d["hosts_extra"]:
                h = str(h).strip().lower()
                if not h:
                    continue
                if any(c in h for c in "/ @\\") or len(h) > 255:
                    raise ValueError(f"Host no válido: {h}")
                hs.append(h)
            nuevo["hosts_extra"] = sorted(set(hs))
        if nuevo["pw"] and not nuevo["usuario"]:
            raise ValueError("Falta el usuario")
        with self.cerrojo:
            self.cfg = nuevo
            self._guardar()
            self._hosts = (0.0, set())

    def accion_ip(self, accion: str, ip: str):
        ip = normalizar_red(ip)
        with self.cerrojo:
            b, p = set(self.cfg["bloqueadas"]), set(self.cfg["permitidas"])
            if accion == "bloquear":
                b.add(ip)
            elif accion == "desbloquear":
                b.discard(ip)
            elif accion == "permitir_solo":
                p = {ip}
            elif accion == "quitar_permiso":
                p.discard(ip)
            else:
                raise ValueError(f"Acción desconocida: {accion}")
            self.cfg["bloqueadas"], self.cfg["permitidas"] = sorted(b), sorted(p)
            self._guardar()


def pagina_entrada(nombre: str, configurado: bool) -> str:
    n = html.escape(nombre)
    if not configurado:
        cuerpo = ("<h1>Falta configurar el acceso</h1><p>Para entrar desde la red, pon un usuario y una contraseña en "
                  "<b>Ajustes → Acceso desde la red</b> en el propio equipo.</p>")
    else:
        cuerpo = """<h1>Entrar</h1>
<form id=f><label>Usuario<input name=u autocomplete=username required autofocus></label>
<label>Contraseña<input name=p type=password autocomplete=current-password required></label>
<button>Entrar</button><p id=e role=alert></p></form>
<script>
document.getElementById('f').onsubmit=async ev=>{ev.preventDefault();const e=document.getElementById('e');e.textContent='';
const fd=new FormData(ev.target);
const r=await fetch('/api/acceso/entrar',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({usuario:fd.get('u'),contrasena:fd.get('p')})});
if(r.ok){location.replace(location.pathname==='/acceso'?'/':location.href);return}
const d=await r.json().catch(()=>({}));e.textContent=d.detail||('Error '+r.status)};
</script>"""
    return f"""<!doctype html><html lang=es><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>{n}</title><style>
body{{font:16px system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;margin:0;background:#f4f4f2;color:#222}}
@media(prefers-color-scheme:dark){{body{{background:#1b1c1f;color:#eee}}input{{background:#2a2b2f;color:#eee}}}}
main{{width:min(340px,90vw)}}h1{{font-size:22px}}label{{display:block;margin:12px 0}}
input{{display:block;width:100%;box-sizing:border-box;padding:10px;margin-top:4px;border:1px solid #999;border-radius:8px;font:inherit}}
button{{padding:10px 18px;border:0;border-radius:8px;background:#c96442;color:#fff;font:inherit;cursor:pointer}}
#e{{color:#c0392b}}</style><main><img src=/logo.svg alt="" width=40><p>{n}</p>{cuerpo}</main></html>"""
