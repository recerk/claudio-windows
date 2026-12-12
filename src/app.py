import asyncio
import json
import mimetypes
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

import psutil
from fastapi import FastAPI, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from autoactualizar import comun as actualizar
import cuentas
import acceso_lan
import telegram_bot

WIN = sys.platform == "win32"
AJUSTES_DEF_RAIZ = str(Path.home() / ("Claudio" if WIN else "Proyectos"))
CF = subprocess.CREATE_NO_WINDOW if WIN else 0  # sin ventana de consola negra al lanzar claude, nvidia-smi...
KW_PROC = {"creationflags": CF} if WIN else {}
# Empaquetado con PyInstaller: el código y static/ viven en sys._MEIPASS; los datos del usuario, fuera de la instalación.
BASE = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent)
if os.environ.get("CLAUDIO_DATOS"):
    DATOS = Path(os.environ["CLAUDIO_DATOS"])
elif WIN:
    DATOS = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Claudio UI"
else:
    DATOS = BASE / "datos"
CONV_DIR = DATOS / "conversaciones"
ADJUNTOS = DATOS / "adjuntos"
AJUSTES_F = DATOS / "ajustes.json"
for _d in (CONV_DIR, ADJUNTOS, DATOS / "remoto", Path(AJUSTES_DEF_RAIZ)):  # una instalación nueva no las trae
    _d.mkdir(parents=True, exist_ok=True)
PUERTO = int(os.environ.get("CLAUDIO_PUERTO", "8765"))
HOSTS_OK = {f"127.0.0.1:{PUERTO}", f"localhost:{PUERTO}"}
# M11: acceso desde la red local. Lo que escucha el proceso se fija al arrancar (cambiarlo pide reiniciar).
ACCESO = acceso_lan.Acceso(DATOS, PUERTO)
ESCUCHA_LAN = ACCESO.escucha_lan

AJUSTES_DEF = {
    "raiz": AJUSTES_DEF_RAIZ,
    "modelo": "sonnet",
    "permisos": "auto",
    "tema": "sistema",
    "nombre": "Asistente",
    "actualizaciones_servidor": "",  # p. ej. http://192.168.1.10; vacío = no se comprueba
    "actualizaciones_carpeta": "/uiupdate",
    "tts_voz": "es-ES-ElviraNeural",  # voz de edge-tts para leer las respuestas (altavoz)
    "tts_velocidad": 0,  # % sobre la velocidad normal, de -50 a 100
    "paralelo": None,  # tope de conversaciones trabajando a la vez; None = automático según la memoria
}
MODELOS = [
    {"id": "fable", "nombre": "Claude Fable", "desc": "El modelo más reciente y capaz (Fable 5.2)"},
    {"id": "opus", "nombre": "Claude Opus", "desc": "El más capaz: razonamiento, arquitectura, tareas largas"},
    {"id": "sonnet", "nombre": "Claude Sonnet", "desc": "Equilibrio entre calidad y velocidad"},
    {"id": "haiku", "nombre": "Claude Haiku", "desc": "Rápido y barato para tareas sencillas"},
]
PERMISOS = ["auto", "acceptEdits", "dontAsk", "plan", "bypassPermissions"]
MODOS = {"crear_personalidad": BASE / "prompts" / "crear-personalidad.md",
         "crear_skill": BASE / "prompts" / "crear-skill.md",
         "actualizar_kit": BASE / "prompts" / "actualizar-kit.md",
         "ordenar_carpeta": BASE / "prompts" / "ordenar-carpeta.md",
         "instalar_kit": BASE / "prompts" / "instalar-kit.md"}
TITULOS_MODO = {"crear_personalidad": "Nueva personalidad", "crear_skill": "Nueva skill",
                "actualizar_kit": "Actualizar el kit", "ordenar_carpeta": "Ordenar proyectos",
                "instalar_kit": "Instalar Claudio"}
SKILLS_DIR = Path.home() / ".claude" / "skills"
TRANSCRIPCIONES = Path.home() / ".claude" / "projects"
USO_SKILLS_F = DATOS / "skills-uso.json"
FIJADAS_SKILLS_F = DATOS / "skills-fijadas.json"  # botones elegidos por el usuario, en orden
ETIQUETAS_SKILLS_F = DATOS / "skills-etiquetas.json"  # nombre -> frase corta en español para los botones
RE_SKILL = re.compile(r"^[\w.:-]{1,80}$")
OCULTOS = {"venv", ".venv", "node_modules", "__pycache__", ".git", "datos"}
OCULTOS_RECORRIDO = OCULTOS - {"datos"}  # para la tarjeta de archivos: ver mtimes_de()

PROMPT_UI = """Estás respondiendo dentro de {nombre}, una interfaz gráfica de escritorio.
- Renderiza Markdown completo (tablas, listas, código con resaltado).
- Para gráficas, escribe un bloque de código con lenguaje `grafica` que contenga SOLO JSON:
  {"tipo": "linea"|"barras"|"tarta", "titulo": "...", "etiquetas": [...],
   "series": [{"nombre": "...", "datos": [...]}],
   "destacados": [{"indice": 3, "serie": 0, "color": "rojo"|"verde", "nombre": "Anomalía"}]}
  La interfaz lo dibuja; no generes imágenes de gráficas salvo que te lo pidan.
- Los archivos que crees o edites en Escritorio, Documentos o Descargas se adjuntan solos como tarjeta
  descargable; los de la carpeta de proyectos no. Lo que el usuario pida para descargar o abrir, guárdalo en una
  de esas tres carpetas (por defecto, Descargas).
- No hay terminal interactiva: si necesitas una decisión, pregúntala en texto."""


def cargar_ajustes():
    a = dict(AJUSTES_DEF)
    if AJUSTES_F.exists():
        a.update(leer_json(AJUSTES_F))
    return a


def nombre_asistente() -> str:
    return cargar_ajustes()["nombre"]


def raiz() -> Path:
    return Path(cargar_ajustes()["raiz"]).expanduser().resolve()


def dentro(ruta: Path, base: Path) -> bool:
    try:
        ruta.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def carpetas_usuario() -> list:
    """Escritorio, Documentos y Descargas reales: en Windows por SHGetKnownFolderPath, porque pueden estar
    redirigidas a OneDrive. Solo las que existen."""
    if WIN:
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]

        def conocida(texto):
            u = uuid.UUID(texto)
            g = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))
            p = ctypes.c_wchar_p()
            r = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p))
            if r != 0:
                raise OSError(f"SHGetKnownFolderPath({texto}) devolvió {r:#x}")
            try:
                return Path(p.value)
            finally:
                ctypes.windll.ole32.CoTaskMemFree(p)

        rutas = [conocida("B4BFCC3A-DB2C-424C-B029-7FE99A87C641"),   # Escritorio
                 conocida("FDD39AD0-238F-46AF-ADB4-6C85480369C7"),   # Documentos
                 conocida("374DE290-123F-4565-9164-39C4925E467B")]   # Descargas
    else:
        rutas = [Path.home() / n for n in ("Escritorio", "Documentos", "Descargas")]
    return [p.resolve() for p in rutas if p.is_dir()]


def carpetas_tarjeta() -> tuple:
    """(carpetas vigiladas, carpeta excluida): los archivos de la carpeta de proyectos son trabajo interno."""
    return carpetas_usuario() + [ADJUNTOS], raiz()


def es_de_tarjeta(ruta: str, vigiladas, excluida) -> bool:
    p = Path(ruta)
    if dentro(p, ADJUNTOS):
        return True
    return not dentro(p, excluida) and any(dentro(p, b) for b in vigiladas)


def mtimes_de(base: Path, excluir: Path = None) -> dict:
    """{ruta: mtime} de los archivos bajo base, para detectar los que crea Bash (ffmpeg, dot, convert...): Write/Edit
    traen file_path, Bash no. Salta entornos, cachés y .git (`OCULTOS_RECORRIDO`) y el `datos/` de esta interfaz (lo
    escribe ella misma en cada turno); los `datos/` de los proyectos sí se vigilan."""
    if not base.exists():
        return {}
    res = {}
    for carpeta, subcarpetas, archivos in os.walk(base):
        subcarpetas[:] = [s for s in subcarpetas if s not in OCULTOS_RECORRIDO
                          and os.path.join(carpeta, s) != str(DATOS)
                          and not (excluir and os.path.normcase(os.path.join(carpeta, s)) == os.path.normcase(str(excluir)))]
        for a in archivos:
            ruta = os.path.join(carpeta, a)
            try:
                res[ruta] = os.stat(ruta).st_mtime
            except FileNotFoundError:  # borrado entre listar y mirar: no es un archivo del turno
                pass
    return res


def matar(proc):
    """Mata el proceso del CLI. En Windows también sus hijos (bash, herramientas): allí no hay grupo de procesos
    y kill() solo termina claude.exe, dejando huérfanos que siguen trabajando."""
    if proc.returncode is not None:
        return
    if WIN:
        try:
            hijos = psutil.Process(proc.pid).children(recursive=True)
        except psutil.NoSuchProcess:
            hijos = []
        for h in hijos:
            try:
                h.kill()
            except psutil.NoSuchProcess:
                pass
    proc.kill()


def arg_sistema(texto: str, nombre: str) -> list:
    """Argumentos para añadir el prompt de sistema. En Windows va por archivo: la línea de órdenes tiene un
    límite de 32 767 caracteres y PowerShell 5.1 rompe las comillas dobles al pasárselas a un programa nativo."""
    if not WIN:
        return ["--append-system-prompt", texto]
    f = DATOS / "prompts-sistema" / f"{nombre}.txt"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(texto, encoding="utf-8")
    return ["--append-system-prompt-file", str(f)]


def claude_bin():
    b = shutil.which("claude") or str(Path.home() / ".local" / "bin" / ("claude.exe" if WIN else "claude"))
    if not Path(b).exists():
        raise RuntimeError("No se encuentra el ejecutable 'claude'")
    return b


# ---------- escritura atómica ----------
# Varias conversaciones escriben a la vez: cada escritura va a un temporal único en la misma carpeta,
# se vuelca a disco y se sustituye de golpe. En Windows os.replace falla con PermissionError si otro
# proceso tiene el destino abierto en ese instante: se reintenta un momento y, si persiste, se propaga.
# Dentro del proceso (bucle de eventos + hilos de FastAPI) un cerrojo serializa la sustitución y las
# lecturas, para que un lector propio nunca tenga abierto el destino mientras otro lo sustituye.
_REINTENTOS, _PAUSA = 100, 0.02
_CERROJO_JSON = threading.Lock()


def escribir_json(ruta, datos, indent=None):
    ruta = Path(ruta)
    fd, tmp = tempfile.mkstemp(prefix=f".{ruta.name}.", suffix=".tmp", dir=ruta.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        with _CERROJO_JSON:
            for i in range(_REINTENTOS):
                try:
                    os.replace(tmp, ruta)
                    return
                except PermissionError:
                    if i == _REINTENTOS - 1:
                        raise
                    time.sleep(_PAUSA)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def leer_json(ruta):
    ruta = Path(ruta)
    for i in range(_REINTENTOS):
        try:
            with _CERROJO_JSON:
                texto = ruta.read_text(encoding="utf-8")
            return json.loads(texto)
        except PermissionError:
            if i == _REINTENTOS - 1:
                raise
            time.sleep(_PAUSA)


app = FastAPI(title="UI del asistente")
# Actividad de la interfaz: el lanzador de Windows apaga el servidor cuando no queda ninguna ventana viva
# (en Windows msedge.exe delega en otro proceso y termina enseguida: su PID no sirve para saber si la ventana sigue).
ACTIVIDAD = {"ultima": time.time(), "ws": 0}


@app.middleware("http")
async def solo_local(request: Request, call_next):
    """Loopback (IP y Host) entra sin más; desde la red (M11) hace falta Host de la lista, Origin = Host, IP no
    bloqueada y sesión. Sin sesión solo se sirve la pantalla de entrada."""
    ip = request.client.host if request.client else ""
    exigir = request.method not in ("GET", "HEAD", "OPTIONS") and not acceso_lan.es_loopback(ip)
    v = ACCESO.evaluar(ip, request.headers.get("host"), request.headers.get("origin"),
                       request.cookies.get(acceso_lan.COOKIE), exigir)
    if v == 403:
        return PlainTextResponse("Acceso denegado", status_code=403)
    request.state.local = v == "local"
    ruta = request.url.path
    if v == "anonimo" and ruta not in acceso_lan.RUTAS_PUBLICAS:
        if ruta.startswith(("/api/", "/grafo/", "/ws/")):
            return JSONResponse({"detail": "Falta iniciar sesión"}, status_code=401)
        return HTMLResponse(acceso_lan.pagina_entrada(nombre_asistente(), ACCESO.configurado()), status_code=401,
                            headers={"Content-Security-Policy": acceso_lan.CSP_ENTRADA, "Cache-Control": "no-store"})
    if v != "anonimo":
        ACTIVIDAD["ultima"] = time.time()
    resp = await call_next(request)
    # Sin esto la ventana reutiliza app.js/estilo.css viejos tras una actualización
    # (caché heurística por Last-Modified); no-cache obliga a revalidar (304 si no cambió).
    resp.headers.setdefault("Cache-Control", "no-cache")
    return resp


# ---------- conversaciones ----------

def conv_path(cid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f\-]{36}", cid):
        raise HTTPException(400, "id inválido")
    return CONV_DIR / f"{cid}.json"


def leer_conv(cid):
    p = conv_path(cid)
    if not p.exists():
        raise HTTPException(404, "Conversación no encontrada")
    return leer_json(p)


def guardar_conv(c):
    c["actualizada"] = time.time()
    escribir_json(conv_path(c["id"]), c, indent=1)


@app.get("/api/conversaciones")
def listar_conversaciones():
    out = []
    for p in CONV_DIR.glob("*.json"):
        c = leer_json(p)
        out.append({k: c.get(k) for k in ("id", "titulo", "actualizada", "personalidad", "modelo", "modo")})
    return sorted(out, key=lambda c: c["actualizada"], reverse=True)


@app.get("/api/conversaciones/{cid}")
async def obtener_conversacion(cid: str):  # async: se serializa en el bucle, sin carreras con el turno que la escribe
    if cid in TURNOS:
        return TURNOS[cid].c
    c = leer_conv(cid)
    # Un mensaje 'en_curso' sin turno vivo es de un servidor que se cerró a mitad: se marca, no se deja colgado.
    if c["mensajes"] and c["mensajes"][-1].get("estado") == "en_curso":
        c["mensajes"][-1]["estado"] = "error"
        c["mensajes"][-1]["error"] = "Turno interrumpido: la aplicación se cerró mientras trabajaba."
        guardar_conv(c)
    return c


@app.patch("/api/conversaciones/{cid}")
async def renombrar_conversacion(cid: str, request: Request):
    c = TURNOS[cid].c if cid in TURNOS else leer_conv(cid)
    datos = await request.json()
    for k in ("titulo", "personalidad", "modelo"):
        if k in datos:
            c[k] = datos[k]
    guardar_conv(c)
    return c


@app.delete("/api/conversaciones/{cid}")
def borrar_conversacion(cid: str):
    if cid in TURNOS:
        raise HTTPException(409, "Esa conversación está trabajando: detenla antes de borrarla")
    conv_path(cid).unlink()
    return {"ok": True}


@app.get("/api/conversaciones/{cid}/exportar")
def exportar_conversacion(cid: str):
    c = leer_conv(cid)
    lineas = [f"# {c['titulo']}\n"]
    for m in c["mensajes"]:
        quien = "Tú" if m["rol"] == "usuario" else (m.get("autor") or nombre_asistente())
        lineas.append(f"## {quien} — {datetime.fromtimestamp(m['hora']).strftime('%d/%m/%Y %H:%M')}\n\n{m['texto']}\n")
    return PlainTextResponse("\n".join(lineas), media_type="text/markdown",
                             headers={"Content-Disposition": f'attachment; filename="{c["id"]}.md"'})


@app.post("/api/conversaciones/{cid}/remoto")
def continuar_en_remoto(cid: str):
    """Abre un terminal con esta conversación en Claude Code interactivo y Remote Control activo.

    Remote Control solo existe en sesiones interactivas (esta interfaz usa `claude -p`, un proceso por
    mensaje). El terminal lo elige el escritorio: un .desktop con Terminal=true lanzado con `gio launch`.
    """
    c = leer_conv(cid)
    sid = c.get("session_id")
    if not sid:
        raise HTTPException(409, "Esta conversación aún no tiene sesión: envía un mensaje primero.")
    if not re.fullmatch(r"[0-9a-f\-]{36}", sid):
        raise HTTPException(500, f"session_id inválido: {sid!r}")
    nombre = re.sub(r"[^\w .,-]", "", c.get("titulo") or "").strip()[:60] or nombre_asistente()
    args = [claude_bin(), "--resume", sid, "--remote-control", nombre, "--model", c["modelo"]]
    sistema = prompt_personalidad(c.get("personalidad")) + prompt_modo(c.get("modo"))
    if sistema.strip():
        args += arg_sistema(sistema, f"remoto-{cid}")
    d = DATOS / "remoto"
    d.mkdir(parents=True, exist_ok=True)
    if WIN:
        # El prompt de sistema va por un archivo: por la línea de órdenes rompería con comillas y saltos de línea.
        ps1 = d / f"{cid}.ps1"
        def q(t):  # literal de PowerShell entre comillas simples
            return "'" + str(t).replace("'", "''") + "'"
        lineas = ["Remove-Item Env:CLAUDECODE,Env:CLAUDE_CODE_CHILD_SESSION,Env:CLAUDE_CODE_ENTRYPOINT -ErrorAction SilentlyContinue",
                  f"Set-Location -LiteralPath {q(raiz())}"]
        lineas.append("& " + " ".join(q(a) for a in args))
        ps1.write_text("\n".join(lineas) + "\n", encoding="utf-8-sig")  # BOM: PowerShell 5.1 lee UTF-8 solo con él
        subprocess.Popen(["powershell.exe", "-NoExit", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
        return {"ok": True, "nombre": nombre}
    gio = shutil.which("gio")
    if not gio:
        raise HTTPException(500, "No se encuentra 'gio' (GLib) para abrir el terminal.")
    script = d / f"{cid}.sh"
    script.write_text("#!/bin/bash\nunset CLAUDECODE CLAUDE_CODE_CHILD_SESSION CLAUDE_CODE_ENTRYPOINT\n"
                      f"cd {shlex.quote(str(raiz()))} || exit 1\n"
                      f"exec {' '.join(shlex.quote(a) for a in args)}\n")
    desktop = d / f"{cid}.desktop"
    desktop.write_text("[Desktop Entry]\nType=Application\n"
                       f"Name={nombre} (Remote Control)\nExec=/bin/bash {script}\nTerminal=true\n")
    r = subprocess.run([gio, "launch", str(desktop)], capture_output=True, text=True, timeout=15)
    if r.returncode != 0:
        raise HTTPException(500, f"No se pudo abrir el terminal: {(r.stderr or r.stdout).strip()}")
    return {"ok": True, "nombre": nombre}


# ---------- skills ----------

def leer_frontmatter(md: Path):
    m = re.match(r"---\n(.*?)\n---", md.read_text(encoding="utf-8"), re.S)
    campos = {}
    if m:
        for linea in m.group(1).splitlines():
            k, sep, v = linea.partition(":")
            if sep and not linea.startswith(" "):
                campos[k.strip()] = v.strip()
    return campos


_cache_transcripciones = {}  # ruta -> (mtime, tamaño, Counter)


def usos_en_transcripciones():
    """Cuenta invocaciones de la herramienta Skill en las transcripciones de Claude Code."""
    total = {}
    if not TRANSCRIPCIONES.exists():
        return total
    for f in TRANSCRIPCIONES.glob("*/*.jsonl"):
        st = f.stat()
        previo = _cache_transcripciones.get(f)
        if not previo or previo[:2] != (st.st_mtime, st.st_size):
            cuenta = {}
            for linea in f.read_text(errors="ignore").splitlines():
                if '"Skill"' not in linea:
                    continue
                try:
                    contenido = json.loads(linea).get("message", {}).get("content")
                except json.JSONDecodeError:
                    continue  # línea parcial de una transcripción aún abierta
                if not isinstance(contenido, list):
                    continue
                for b in contenido:
                    if b.get("type") == "tool_use" and b.get("name") == "Skill" and b.get("input", {}).get("skill"):
                        cuenta[b["input"]["skill"]] = cuenta.get(b["input"]["skill"], 0) + 1
            previo = _cache_transcripciones[f] = (st.st_mtime, st.st_size, cuenta)
        for k, n in previo[2].items():
            total[k] = total.get(k, 0) + n
    return total


def usos_por_boton():
    return leer_json(USO_SKILLS_F) if USO_SKILLS_F.exists() else {}


def leer_fijadas():
    return leer_json(FIJADAS_SKILLS_F) if FIJADAS_SKILLS_F.exists() else []


@app.get("/api/skills")
def listar_skills():
    """Todas las skills conocidas. `fijada` = el usuario la eligió como botón; se devuelven ordenadas:
    fijadas (en el orden elegido), luego las creadas por el usuario y el resto, por uso."""
    propias, descripciones = set(), {}
    if SKILLS_DIR.exists():
        for md in SKILLS_DIR.rglob("SKILL.md"):
            fm = leer_frontmatter(md)
            nombre = fm.get("name") or md.parent.name
            descripciones[nombre] = fm.get("description", "")
            if md.parent.parent == SKILLS_DIR:
                propias.add(nombre)
    etiquetas = leer_json(ETIQUETAS_SKILLS_F) if ETIQUETAS_SKILLS_F.exists() else {}
    usos = usos_en_transcripciones()
    for k, n in usos_por_boton().items():
        usos[k] = usos.get(k, 0) + n
    fijadas = leer_fijadas()
    filas = []
    for nombre in set(descripciones) | {k for k, n in usos.items() if n > 0} | set(fijadas):
        corto = nombre.split(":")[-1]
        desc = etiquetas.get(nombre) or etiquetas.get(corto) or descripciones.get(nombre) or descripciones.get(corto, "")
        desc = re.split(r"(?<=[.!?])\s", desc, maxsplit=1)[0]
        filas.append({"nombre": nombre, "etiqueta": corto, "descripcion": desc[:110], "usos": usos.get(nombre, 0),
                      "propia": nombre in propias, "fijada": nombre in fijadas})
    filas.sort(key=lambda f: (fijadas.index(f["nombre"]) if f["fijada"] else len(fijadas),
                              not f["propia"], -f["usos"], f["nombre"]))
    return filas


COMANDOS_AYUDA_F = BASE / "comandos-ayuda.json"  # ayuda en español de los comandos «/» (va con el código)
COMANDOS_CLI_F = DATOS / "comandos-cli.json"  # lo que declaró el CLI en su último init


def guardar_comandos_cli(init: dict):
    datos = {"slash_commands": init.get("slash_commands") or [], "terminal": init.get("terminal_slash_commands") or [],
             "skills": init.get("skills") or [], "version": init.get("claude_code_version")}
    if not COMANDOS_CLI_F.exists() or leer_json(COMANDOS_CLI_F) != datos:
        escribir_json(COMANDOS_CLI_F, datos, indent=1)


async def descubrir_comandos_cli():
    """Lee el init del CLI enviándole /context: es un comando local (no llama al modelo) y la sesión no se guarda."""
    proc = await asyncio.create_subprocess_exec(
        claude_bin(), "-p", "--output-format", "stream-json", "--input-format", "stream-json", "--verbose",
        "--no-session-persistence", cwd=str(raiz()), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=16 * 1024 * 1024, **KW_PROC)
    try:
        proc.stdin.write((json.dumps({"type": "user", "message": {"role": "user", "content": "/context"}}) + "\n").encode())
        await proc.stdin.drain()
        while True:
            linea = await asyncio.wait_for(proc.stdout.readline(), 30)
            if not linea:
                raise RuntimeError("el CLI terminó sin emitir su mensaje init")
            d = json.loads(linea)
            if d.get("type") == "system" and d.get("subtype") == "init":
                guardar_comandos_cli(d)
                return
    finally:
        if proc.returncode is None:
            matar(proc)
        await proc.wait()


def primera_frase(texto: str) -> str:
    return re.split(r"(?<=[.!?])\s", texto, maxsplit=1)[0][:110]


@app.get("/api/comandos")
async def listar_comandos():
    """Comandos «/» para el desplegable: los de la interfaz y los que el CLI declara (menos los que aquí no
    sirven), con la ayuda de comandos-ayuda.json o, si no la hay, la descripción de la skill o del comando propio."""
    if not COMANDOS_CLI_F.exists():
        try:
            claude_bin()
        except RuntimeError as e:
            raise HTTPException(503, f"{e}: instala Claude Code para ver sus comandos")
        await descubrir_comandos_cli()
    cli = leer_json(COMANDOS_CLI_F)
    ayuda = leer_json(COMANDOS_AYUDA_F)
    etiquetas = leer_json(ETIQUETAS_SKILLS_F) if ETIQUETAS_SKILLS_F.exists() else {}
    fm_skill, fm_propio = {}, {}
    for base in (SKILLS_DIR, raiz() / ".claude" / "skills"):
        if base.exists():
            for md in base.rglob("SKILL.md"):
                fm = leer_frontmatter(md)
                fm_skill[fm.get("name") or md.parent.name] = fm
    for base in (Path.home() / ".claude" / "commands", raiz() / ".claude" / "commands"):
        if base.exists():
            for md in base.rglob("*.md"):
                fm_propio[":".join(md.relative_to(base).with_suffix("").parts)] = leer_frontmatter(md)
    ocultos = set(ayuda["ocultar"]) | set(cli["terminal"]) | set(ayuda["interfaz"])
    filas = [{"nombre": n, "tipo": "interfaz", "corto": primera_frase(v["desc"]), **v} for n, v in ayuda["interfaz"].items()]
    for n in cli["slash_commands"]:
        if n in ocultos or n.startswith("_"):
            continue
        corto = n.split(":")[-1]
        fm = fm_skill.get(n) or fm_skill.get(corto) or fm_propio.get(n) or {}
        cur = ayuda["cli"].get(n, {})
        desc = cur.get("desc") or fm.get("description", "").strip("\"'")
        pista = fm.get("argument-hint", "").strip("\"'")
        filas.append({
            "nombre": n,
            "tipo": "skill" if n in cli["skills"] else ("propio" if n in fm_propio else "cli"),
            "desc": desc or "Sin descripción disponible. Escríbelo solo, sin argumentos, para ver su uso.",
            "corto": etiquetas.get(n) or etiquetas.get(corto) or primera_frase(desc),
            "uso": cur.get("uso") or f"/{n}" + (f" {pista}" if pista else ""),
            "ejemplos": cur.get("ejemplos", []),
        })
    return filas


@app.put("/api/skills/fijadas")
async def guardar_fijadas(req: Request):
    nombres = (await req.json()).get("nombres")
    if not isinstance(nombres, list) or len(nombres) > 12 or not all(isinstance(n, str) and RE_SKILL.match(n) for n in nombres):
        raise HTTPException(400, "Lista de skills no válida (máx. 12)")
    escribir_json(FIJADAS_SKILLS_F, list(dict.fromkeys(nombres)), indent=1)
    return {"ok": True}


@app.post("/api/skills/uso")
async def registrar_uso_skill(req: Request):
    nombre = (await req.json()).get("nombre", "")
    if not RE_SKILL.match(nombre):
        raise HTTPException(400, "Nombre de skill no válido")
    usos = usos_por_boton()
    usos[nombre] = usos.get(nombre, 0) + 1
    escribir_json(USO_SKILLS_F, usos, indent=1)
    return {"ok": True}


# ---------- personalidades ----------

def dir_personalidades() -> Path:
    return raiz() / "personalidades"


def leer_personalidad(d: Path):
    md = d / "CLAUDE.md"
    if not md.exists():
        return None
    texto = md.read_text(encoding="utf-8")
    m = re.search(r"^#\s+(.+)$", texto, re.M)
    cab = m.group(1) if m else d.name
    partes = re.split(r"\s+[—-]\s+", cab, maxsplit=1)
    nombre, rol = partes[0].strip(), (partes[1].strip() if len(partes) > 1 else "")
    desc = ""
    m2 = re.search(r"^##\s+Qu[eé] eres\s*\n+(.+?)(\n\n|\Z)", texto, re.M | re.S)
    if m2:
        desc = " ".join(m2.group(1).replace("*", "").split())
        desc = re.split(r"(?<=\.)\s", desc, maxsplit=1)[0]
    avatar = next((f.name for f in d.iterdir() if f.stem == "avatar" and f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".svg")), None)
    return {"id": d.name, "nombre": nombre, "rol": rol, "descripcion": desc[:160], "avatar": avatar}


@app.get("/api/personalidades")
def listar_personalidades():
    d = dir_personalidades()
    if not d.exists():
        return []
    return [p for p in (leer_personalidad(x) for x in sorted(d.iterdir()) if x.is_dir()) if p]


@app.get("/api/personalidades/{pid}/avatar")
def avatar_personalidad(pid: str):
    p = leer_personalidad(dir_personalidades() / pid)
    if not p or not p["avatar"] or not dentro(dir_personalidades() / pid, dir_personalidades()):
        raise HTTPException(404)
    return FileResponse(dir_personalidades() / pid / p["avatar"])


def prompt_modo(modo):
    if not modo:
        return ""
    if modo not in MODOS:
        raise HTTPException(400, f"Modo desconocido: {modo}")
    texto = MODOS[modo].read_text(encoding="utf-8")
    return "\n\n" + (texto.replace("{personalidades}", str(dir_personalidades())).replace("{raiz}", str(raiz()))
                      .replace("{skills}", str(SKILLS_DIR)).replace("{etiquetas_skills}", str(ETIQUETAS_SKILLS_F))
                      .replace("{skill_ordenar}", str(skill_incluida("ordenar-carpeta")))
                      .replace("{kit}", str((kit_incluido() or {}).get("ruta", "(no hay kit incluido)"))))


def skill_incluida(nombre):
    """La skill instalada en ~/.claude/skills; si no está, la copia que trae la interfaz en prompts/skills/
    (llega con la autoactualización, que no toca ~/.claude)."""
    propia = SKILLS_DIR / nombre
    return propia if (propia / "SKILL.md").exists() else BASE / "prompts" / "skills" / nombre


def prompt_personalidad(pid):
    if not pid:
        return ""
    d = dir_personalidades() / pid
    if not dentro(d, dir_personalidades()) or not (d / "CLAUDE.md").exists():
        raise HTTPException(404, "Personalidad no encontrada")
    trozos = [f"\n\n=== PERSONALIDAD ACTIVA: responde con esta identidad, método y formato ===\n"]
    for f in sorted(d.glob("*.md")):
        if f.name != "DECISIONES.md":
            trozos.append(f"\n--- {f.name} ---\n{f.read_text(encoding='utf-8')}")
    return "".join(trozos)


# ---------- archivos / proyectos ----------

@app.get("/api/arbol")
def arbol(ruta: str = ""):
    base = raiz()
    d = (base / ruta).resolve()
    if not dentro(d, base) or not d.is_dir():
        raise HTTPException(404, "Carpeta no encontrada")
    items = []
    for x in d.iterdir():
        if x.name.startswith(".") or x.name in OCULTOS:
            continue
        item = {"nombre": x.name, "ruta": str(x.relative_to(base)), "dir": x.is_dir()}
        if x.is_dir():
            desc_f = x / "DESCRIPCION.md"
            if desc_f.is_file():
                item["desc"] = desc_f.read_text(encoding="utf-8")[:600].strip()
        items.append(item)
    items.sort(key=lambda i: (not i["dir"], i["nombre"].lower()))
    return {"raiz": base.name, "items": items}


# ---------- proyectos compartidos (servidor de actualizaciones) ----------
# Mismo servidor que el autoupdate (ajuste actualizaciones_servidor). Todo lo que hay en su
# raíz es un proyecto compartido salvo la carpeta del propio kit de actualización
# (actualizaciones_carpeta) y las de backup: ver memoria servidor-archivos-lan-55.

def ajustes_compartidos():
    a = cargar_ajustes()
    return a["actualizaciones_servidor"].rstrip("/"), a["actualizaciones_carpeta"].strip("/")


def oculto_compartido(nombre: str, carpeta_update: str) -> bool:
    bajo = nombre.lower()
    return bajo == carpeta_update.lower() or "backup" in bajo or nombre == "System Volume Information"


def validar_ruta_compartida(ruta: str, carpeta_update: str) -> str:
    ruta = ruta.strip("/")
    primera = ruta.split("/", 1)[0] if ruta else ""
    if not primera or oculto_compartido(primera, carpeta_update):
        raise HTTPException(403, "Carpeta no compartida")
    return ruta


def url_compartido(servidor: str, ruta: str) -> str:
    return f"{servidor}/sd{urllib.parse.quote('/' + ruta.strip('/'))}"


@app.get("/api/compartidos/arbol")
def compartidos_arbol(ruta: str = ""):
    servidor, carpeta_update = ajustes_compartidos()
    if not servidor:
        raise HTTPException(404, "No hay servidor de proyectos compartidos configurado")
    ruta = ruta.strip("/")
    try:
        with urllib.request.urlopen(f"{servidor}/api/ls?dir={urllib.parse.quote('/' + ruta)}", timeout=8) as r:
            datos = json.loads(r.read())
    except (urllib.error.URLError, urllib.error.HTTPError) as e:
        raise HTTPException(502, f"No se pudo listar {servidor}/{ruta}: {e}")
    items = []
    for it in datos:
        nombre = it.get("name", "")
        if not ruta and oculto_compartido(nombre, carpeta_update):
            continue
        item = {"nombre": nombre, "ruta": f"{ruta}/{nombre}" if ruta else nombre, "dir": bool(it.get("dir"))}
        # El propio Servergon ya rellena "desc" leyendo el .md con el mismo nombre que el
        # archivo (ver memoria servidor-archivos-lan-55, p.ej. screencast-studio.html/.md
        # en /multimedia): no hay que inventar convención nueva, solo pasarlo tal cual.
        if it.get("desc"):
            item["desc"] = it["desc"].strip()
        items.append(item)
    items.sort(key=lambda i: (not i["dir"], i["nombre"].lower()))
    return {"raiz": "Proyectos compartidos", "items": items}


@app.get("/api/compartidos/archivo")
def compartidos_archivo(ruta: str, descargar: bool = False):
    servidor, carpeta_update = ajustes_compartidos()
    if not servidor:
        raise HTTPException(404, "No hay servidor de proyectos compartidos configurado")
    ruta = validar_ruta_compartida(ruta, carpeta_update)
    nombre = ruta.rsplit("/", 1)[-1]
    try:
        with urllib.request.urlopen(url_compartido(servidor, ruta), timeout=20) as r:
            cuerpo = r.read()
    except urllib.error.HTTPError as e:
        raise HTTPException(e.code, f"No se pudo leer {nombre}: {e}")
    except urllib.error.URLError as e:
        raise HTTPException(502, f"No se pudo contactar {servidor}: {e}")
    tipo = mimetypes.guess_type(nombre)[0] or "application/octet-stream"
    if descargar:
        return Response(cuerpo, media_type=tipo, headers={"Content-Disposition": f'attachment; filename="{nombre}"'})
    if tipo.startswith(("image/", "video/", "audio/")) or tipo == "application/pdf":
        return Response(cuerpo, media_type=tipo)
    if len(cuerpo) > 2_000_000:
        raise HTTPException(413, "Archivo demasiado grande para previsualizar")
    try:
        return PlainTextResponse(cuerpo.decode())
    except UnicodeDecodeError:
        raise HTTPException(415, "Archivo binario: descárgalo para abrirlo")


@app.get("/api/compartidos/archivo/info")
def compartidos_archivo_info(ruta: str):
    servidor, carpeta_update = ajustes_compartidos()
    if not servidor:
        raise HTTPException(404, "No hay servidor de proyectos compartidos configurado")
    ruta = validar_ruta_compartida(ruta, carpeta_update)
    padre, _, nombre = ruta.rpartition("/")
    try:
        with urllib.request.urlopen(f"{servidor}/api/ls?dir={urllib.parse.quote('/' + padre)}", timeout=8) as r:
            datos = json.loads(r.read())
    except (urllib.error.URLError, urllib.error.HTTPError) as e:
        raise HTTPException(502, f"No se pudo leer {ruta}: {e}")
    it = next((x for x in datos if x.get("name") == nombre), None)
    if it is None:
        raise HTTPException(404, "Archivo no encontrado")
    return {"nombre": nombre, "ruta": ruta, "tam": it.get("size", 0),
            "tipo": mimetypes.guess_type(nombre)[0] or "",
            "ext": nombre.rsplit(".", 1)[-1].lower() if "." in nombre else ""}


def resolver_archivo(ruta: str) -> Path:
    if WIN and (m := re.match(r"^/([a-zA-Z])(/|$)", ruta)):  # /c/Users/... (Git Bash) → C:/Users/...
        ruta = f"{m.group(1).upper()}:/{ruta[3:]}"
    p = Path(ruta).expanduser()
    p = (p if p.is_absolute() else raiz() / p).resolve()
    if not (dentro(p, Path.home()) or dentro(p, raiz()) or dentro(p, ADJUNTOS)):
        raise HTTPException(403, "Fuera de las carpetas permitidas")
    if not p.is_file():
        raise HTTPException(404, "Archivo no encontrado")
    return p


@app.get("/api/archivo")
def archivo(ruta: str, descargar: bool = False):
    p = resolver_archivo(ruta)
    if descargar:
        return FileResponse(p, filename=p.name)
    tipo = mimetypes.guess_type(p.name)[0] or ""
    # Vídeo/audio también como bytes: <video>/<audio src=...> los piden directo; por el camino de
    # texto de abajo acabarían en 415 y el reproductor se quedaría vacío.
    if tipo.startswith(("image/", "video/", "audio/")) or tipo == "application/pdf":
        return FileResponse(p, media_type=tipo or None)
    if p.stat().st_size > 2_000_000:
        raise HTTPException(413, "Archivo demasiado grande para previsualizar")
    try:
        return PlainTextResponse(p.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        raise HTTPException(415, "Archivo binario: descárgalo para abrirlo")


@app.get("/api/archivo/info")
def archivo_info(ruta: str):
    p = resolver_archivo(ruta)
    return {"nombre": p.name, "ruta": str(p), "tam": p.stat().st_size,
            "tipo": mimetypes.guess_type(p.name)[0] or "", "ext": p.suffix.lower().lstrip(".")}


@app.post("/api/adjuntar")
async def adjuntar(fichero: UploadFile):
    nombre = re.sub(r"[^\w.\- ]", "_", Path(fichero.filename or "adjunto").name)
    destino = ADJUNTOS / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{nombre}"
    with destino.open("wb") as f:
        shutil.copyfileobj(fichero.file, f)
    return {"ruta": str(destino), "nombre": nombre, "tam": destino.stat().st_size}


# ---------- agentes, skills, modelos, ajustes, sistema ----------

def frontmatter(texto):
    m = re.match(r"^---\n(.*?)\n---", texto, re.S)
    out = {}
    if m:
        for linea in m.group(1).splitlines():
            if ":" in linea and not linea.startswith(" "):
                k, v = linea.split(":", 1)
                out[k.strip()] = v.strip().strip('"')
    return out


def catalogo(patron_dirs, archivo_glob):
    out = []
    for origen, d in patron_dirs:
        if not d.exists():
            continue
        for f in sorted(d.glob(archivo_glob)):
            fm = frontmatter(f.read_text(encoding="utf-8"))
            out.append({"nombre": fm.get("name") or f.stem if archivo_glob == "*.md" else fm.get("name") or f.parent.name,
                        "descripcion": fm.get("description", ""), "herramientas": fm.get("tools", ""),
                        "modelo": fm.get("model", ""), "origen": origen, "ruta": str(f)})
    return out


@app.get("/api/agentes")
def agentes():
    return catalogo([("global", Path.home() / ".claude/agents"), ("proyecto", raiz() / ".claude/agents")], "*.md")


@app.get("/api/skills")
def skills():
    return catalogo([("global", Path.home() / ".claude/skills"), ("proyecto", raiz() / ".claude/skills")], "*/SKILL.md")


@app.get("/api/modelos")
def modelos():
    return MODELOS


@app.get("/api/ajustes")
def get_ajustes():
    return {**cargar_ajustes(), "opciones_permisos": PERMISOS}


@app.put("/api/ajustes")
async def put_ajustes(request: Request):
    datos = await request.json()
    a = cargar_ajustes()
    if "raiz" in datos:
        r = Path(datos["raiz"]).expanduser()
        if not r.is_dir():
            raise HTTPException(400, f"La carpeta {r} no existe")
        a["raiz"] = str(r.resolve())
    if "modelo" in datos:
        if datos["modelo"] not in {m["id"] for m in MODELOS}:
            raise HTTPException(400, "Modelo desconocido")
        a["modelo"] = datos["modelo"]
    if "permisos" in datos:
        if datos["permisos"] not in PERMISOS:
            raise HTTPException(400, "Modo de permisos desconocido")
        a["permisos"] = datos["permisos"]
    if "tema" in datos:
        a["tema"] = datos["tema"]
    if "nombre" in datos:
        nombre = str(datos["nombre"]).strip()
        if not nombre or len(nombre) > 40:
            raise HTTPException(400, "El nombre debe tener entre 1 y 40 caracteres")
        a["nombre"] = nombre
    if "actualizaciones_servidor" in datos:
        s = str(datos["actualizaciones_servidor"]).strip().rstrip("/")
        if s and not re.fullmatch(r"https?://[\w.\-]+(:\d+)?", s):
            raise HTTPException(400, "Servidor de actualizaciones: usa http://equipo[:puerto], sin ruta")
        a["actualizaciones_servidor"] = s
    if "tts_voz" in datos:
        if not re.fullmatch(r"[a-z]{2,3}-[A-Z]{2}-\w+Neural", str(datos["tts_voz"])):
            raise HTTPException(400, f"Voz no válida: {datos['tts_voz']!r}")
        a["tts_voz"] = datos["tts_voz"]
    if "tts_velocidad" in datos:
        v = int(datos["tts_velocidad"])
        if not -50 <= v <= 100:
            raise HTTPException(400, "La velocidad de lectura va de -50 a 100 %")
        a["tts_velocidad"] = v
    if "paralelo" in datos:
        v = datos["paralelo"]
        if v in (None, ""):
            a["paralelo"] = None
        else:
            v = int(v)
            if not 1 <= v <= 8:
                raise HTTPException(400, "El tope de conversaciones en paralelo va de 1 a 8 (vacío: automático)")
            a["paralelo"] = v
    escribir_json(AJUSTES_F, a, indent=1)
    if "paralelo" in datos:  # un tope mayor puede dar paso a turnos en cola
        await avisar_hueco()
        difundir_estado()
    return a


# ---------- lectura en voz alta (edge-tts: voces neuronales de Microsoft; el texto sale a sus servidores) ----------
_voces_tts = None


@app.get("/api/tts/voces")
async def voces_tts():
    """Voces en español y multilingües (estas también leen español), con el idioma y el género."""
    global _voces_tts
    if _voces_tts is None:
        import edge_tts
        try:
            todas = await edge_tts.list_voices()
        except Exception as e:  # sin red o servicio caído: se informa, no se inventa una lista
            raise HTTPException(502, f"No se pudo obtener la lista de voces de edge-tts: {e}")
        _voces_tts = sorted(({"id": v["ShortName"], "idioma": v["Locale"], "genero": v["Gender"]} for v in todas
                             if v["Locale"].startswith("es-") or "Multilingual" in v["ShortName"]),
                            key=lambda v: (not v["idioma"].startswith("es-ES"), not v["idioma"].startswith("es-"), v["id"]))
    return _voces_tts


@app.post("/api/tts")
async def tts(request: Request):
    """Sintetiza el texto con la voz y velocidad de Ajustes (o las que vengan en la petición) y devuelve MP3."""
    import edge_tts
    datos = await request.json()
    texto = str(datos.get("texto", "")).strip()
    if not texto:
        raise HTTPException(400, "No hay texto que leer")
    if len(texto) > 30000:
        raise HTTPException(413, "Texto demasiado largo para leerlo (máx. 30 000 caracteres)")
    a = cargar_ajustes()
    voz = datos.get("voz") or a["tts_voz"]
    if not re.fullmatch(r"[a-z]{2,3}-[A-Z]{2}-\w+Neural", voz):
        raise HTTPException(400, f"Voz no válida: {voz!r}")
    vel = int(datos.get("velocidad", a["tts_velocidad"]))
    audio = bytearray()
    try:
        async for trozo in edge_tts.Communicate(texto, voz, rate=f"{vel:+d}%").stream():
            if trozo["type"] == "audio":
                audio += trozo["data"]
    except Exception as e:
        raise HTTPException(502, f"edge-tts falló: {e}")
    if not audio:
        raise HTTPException(502, "edge-tts no devolvió audio")
    return Response(bytes(audio), media_type="audio/mpeg")


def leer_cpu():
    return round(psutil.cpu_percent(interval=None))  # % desde la llamada anterior (la primera da 0)


def leer_gpu():
    if not shutil.which("nvidia-smi"):
        return None
    r = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu",
                        "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5, creationflags=CF)
    if r.returncode != 0:
        return None
    usada, total, util = map(float, r.stdout.split("\n")[0].split(","))
    return {"usada": usada / 1024, "total": total / 1024, "uso": util}


_version = None
ARRANQUE = uuid.uuid4().hex  # cambia en cada arranque del servidor: la interfaz recarga modelos y comandos


def version_instalacion():
    """Versión del kit instalada, leída en cada consulta: primero la línea «- Kit: vX.Y …» de
    ~/.claude/instalacion-claudio.md (la escribe la skill actualizar), y si no la hay, la marca del CLAUDE.md global
    («<!-- prompt-inicial v2.5 · 2026-10-02 -->»). None si no hay ninguna."""
    f = Path.home() / ".claude" / "CLAUDE.md"
    m = re.search(r"<!-- prompt-inicial (v[\d.]+) · ([\d-]+) -->", f.read_text(encoding="utf-8")) if f.exists() else None
    marca = {"version": m.group(1), "fecha": m.group(2)} if m else None
    inst = Path.home() / ".claude" / "instalacion-claudio.md"
    k = re.search(r"^- Kit: (v[\d.]+)(.*)$", inst.read_text(encoding="utf-8"), re.M) if inst.exists() else None
    if not k:
        return marca
    if marca and marca["version"] == k.group(1):
        return marca
    fecha = re.search(r"(\d{4}-\d{2}-\d{2})", k.group(2))
    return {"version": k.group(1), "fecha": fecha.group(1) if fecha else None}


@app.get("/api/actualizacion")
def comprobar_actualizacion():
    """¿Hay una versión publicada más nueva que la instalada? Compara la huella del código local con la de
    version.json; si difieren pero la última versión publicada o instalada aquí es igual o posterior a la remota,
    son cambios locales sin publicar, no una actualización."""
    a = cargar_ajustes()
    # En el .exe de Windows la interfaz no se actualiza sola (decisión del proyecto): solo el kit y Claude Code.
    # Una versión nueva de la interfaz se instala con un instalador nuevo.
    if getattr(sys, "frozen", False) or not a["actualizaciones_servidor"]:
        return {"configurado": False}
    try:
        remota = actualizar.leer_remota(a["actualizaciones_servidor"], a["actualizaciones_carpeta"])
    except Exception as e:  # se informa a la interfaz, no se oculta
        raise HTTPException(502, f"No se pudo leer version.json de {a['actualizaciones_servidor']}: {e}")
    local = actualizar.leer_local(BASE)
    if actualizar.huella(BASE) == remota["contenido"]:
        estado = "al_dia"
    elif local and local["version"] >= remota["version"]:
        estado = "cambios_locales"
    else:
        estado = "disponible"
    return {"configurado": True, "estado": estado, "instalada": local and local["version"],
            "remota": {k: remota[k] for k in ("version", "publicado", "tamano", "archivos")}}


def chats_en_curso():
    """Turnos vivos (trabajando, esperando permiso o en cola): no se actualiza ni se apaga con alguno."""
    return len(TURNOS)
ESTADO_ACT_F = DATOS / "actualizacion.json"
EN_CURSO_ACT = {"iniciando", "descargando", "comprobando", "instalando", "reiniciando", "revirtiendo"}


def unidad_propia():
    """Servicio de usuario systemd en el que corre este backend (p. ej. claudio-ui.service), o None."""
    if WIN:
        return None
    for linea in Path("/proc/self/cgroup").read_text(encoding="utf-8").splitlines():
        ultimo = linea.rsplit("/", 1)[-1]
        if "/user@" in linea and ultimo.endswith(".service"):
            return ultimo
    return None


@app.get("/api/actualizacion/estado")
def estado_actualizacion():
    return leer_json(ESTADO_ACT_F) if ESTADO_ACT_F.exists() else {"estado": "ninguna"}


@app.post("/api/actualizacion/instalar")
def instalar_actualizacion():
    """Lanza autoactualizar/instalar.py en otra unidad de systemd (el reinicio de este servicio no la corta)."""
    a = cargar_ajustes()
    if getattr(sys, "frozen", False):
        raise HTTPException(409, "En Windows la interfaz se actualiza con un instalador nuevo, no desde aquí.")
    if not a["actualizaciones_servidor"]:
        raise HTTPException(409, "No hay servidor de actualizaciones configurado (Ajustes).")
    unidad = unidad_propia()
    if not unidad:
        raise HTTPException(409, "Esta interfaz no corre como servicio de usuario de systemd: no se puede reiniciar sola.")
    previo = estado_actualizacion()
    if previo.get("estado") in EN_CURSO_ACT and time.time() - previo.get("hora", 0) < 900:
        raise HTTPException(409, f"Ya hay una actualización en marcha ({previo['estado']}).")
    vivos = chats_en_curso()
    if vivos:
        raise HTTPException(409, f"Hay {vivos} respuesta(s) en curso: espera a que terminen o páralas antes de actualizar.")
    tarea = f"{unidad.removesuffix('.service')}-actualizar-{datetime.now():%Y%m%d%H%M%S}"
    escribir_json(ESTADO_ACT_F, {"estado": "iniciando", "mensaje": "Lanzando el instalador", "hora": time.time()})
    # Sin --collect: así `systemctl --user status <tarea>` conserva el resultado real si falla.
    r = subprocess.run(["systemd-run", "--user", f"--unit={tarea}", f"--working-directory={BASE}",
                        sys.executable, str(BASE / "autoactualizar" / "instalar.py"), "--base", str(BASE),
                        "--unidad", unidad, "--puerto", str(PUERTO), "--servidor", a["actualizaciones_servidor"],
                        "--carpeta", a["actualizaciones_carpeta"], "--python", sys.executable],
                       capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        escribir_json(ESTADO_ACT_F, {"estado": "error", "mensaje": f"systemd-run: {r.stderr.strip()}", "hora": time.time()})
        raise HTTPException(500, f"No se pudo lanzar el instalador: {r.stderr.strip()}")
    return {"ok": True, "tarea": tarea}




def version_num(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or ""))


KIT_REPO = "golosw/Claudio"  # kit v3: versiones = etiquetas publicadas en GitHub (modulos/04-interfaz.md, actualizar.md)
KIT_CACHE_F = DATOS / "kit-github.json"


def ultima_etiqueta_kit():
    """Última versión publicada del kit: releases/latest y, si no hay releases, la etiqueta mayor. Caché de 24 h."""
    if KIT_CACHE_F.exists():
        c = leer_json(KIT_CACHE_F)
        if time.time() - c["hora"] < 86400:
            return c["remoto"]
    cab = {"Accept": "application/vnd.github+json", "User-Agent": "claudio-ui"}

    def pedir(ruta):
        with urllib.request.urlopen(urllib.request.Request(f"https://api.github.com/repos/{KIT_REPO}/{ruta}", headers=cab),
                                    timeout=15) as r:
            return json.load(r)
    try:
        rel = pedir("releases/latest")
        remoto = {"version": rel["tag_name"], "fecha": (rel.get("published_at") or "")[:10], "url": rel.get("html_url")}
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        etiquetas = [t["name"] for t in pedir("tags") if re.fullmatch(r"v\d+(\.\d+)*", t["name"])]
        if not etiquetas:
            return None
        v = max(etiquetas, key=version_num)
        remoto = {"version": v, "fecha": "", "url": f"https://github.com/{KIT_REPO}/tree/{v}"}
    escribir_json(KIT_CACHE_F, {"hora": time.time(), "remoto": remoto})
    return remoto


def dir_kits():
    """Kits locales: los que trae el instalador de Windows y los que se descargan después de GitHub, en
    <carpeta del exe>/kit/<versión>/ (instalación por usuario: se puede escribir). En desarrollo, descargas/kit/."""
    return Path(sys.executable).parent / "kit" if getattr(sys, "frozen", False) else BASE / "descargas" / "kit"


def kit_incluido():
    """Versión mayor de kit local con promptinicial.md, o None."""
    base = dir_kits()
    cands = [d for d in base.glob("v*") if (d / "promptinicial.md").is_file()] if base.is_dir() else []
    if not cands:
        return None
    d = max(cands, key=lambda d: version_num(d.name))
    return {"version": d.name, "ruta": str(d)}


def descargar_kit(version):
    """Descarga la etiqueta `version` del kit (zip de GitHub por HTTPS) a dir_kits()/<version>. Extrae en una
    carpeta temporal hermana, rechaza rutas que salgan de ella y solo la renombra si trae promptinicial.md:
    una descarga cortada no deja un kit a medias. Devuelve la ruta."""
    if not re.fullmatch(r"v\d+(\.\d+)*", version):
        raise ValueError(f"Versión de kit no válida: {version!r}")
    destino = dir_kits() / version
    if (destino / "promptinicial.md").is_file():
        return destino
    import io, zipfile
    url = f"https://codeload.github.com/{KIT_REPO}/zip/refs/tags/{version}"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "claudio-ui"}), timeout=60) as r:
        datos = r.read()
    tmp = dir_kits() / f".{version}.descarga"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    with zipfile.ZipFile(io.BytesIO(datos)) as z:
        nombres = [n for n in z.namelist() if not n.endswith("/")]
        raiz_zip = nombres[0].split("/")[0] + "/"  # GitHub mete todo en «Claudio-3.2/»
        for n in nombres:
            if not n.startswith(raiz_zip):
                raise ValueError(f"Zip del kit con entrada inesperada: {n}")
            rel = n[len(raiz_zip):]
            sal = (tmp / rel).resolve()
            if not dentro(sal, tmp.resolve()):
                raise ValueError(f"Zip del kit con ruta fuera de la carpeta: {n}")
            sal.parent.mkdir(parents=True, exist_ok=True)
            sal.write_bytes(z.read(n))
    if not (tmp / "promptinicial.md").is_file():
        shutil.rmtree(tmp)
        raise ValueError(f"La etiqueta {version} de {KIT_REPO} no contiene promptinicial.md")
    tmp.rename(destino)
    return destino


@app.get("/api/kit")
def comprobar_kit():
    """¿Hay en GitHub una versión del kit más nueva que la marca del CLAUDE.md global? Si la hay y aún no está en
    dir_kits(), la descarga; aplicarla es cosa del botón, que pide al asistente la skill `actualizar` (enseña los
    cambios y pregunta antes). Si no hay ninguna instalación y hay un kit local, se ofrece instalarlo (sin red: aviso)."""
    local = version_instalacion()
    error_red = None
    try:
        remoto = ultima_etiqueta_kit()
        # Si hay una versión nueva que aún no está en local, se descarga sola; aplicarla sigue siendo con el
        # usuario delante (el kit fusiona y pregunta, no sustituye).
        incl = kit_incluido()
        if remoto and (incl is None or version_num(remoto["version"]) > version_num(incl["version"])):
            descargar_kit(remoto["version"])
    except Exception as e:  # sin red, el kit incluido sigue sirviendo; el error se devuelve, no se oculta
        remoto, error_red = None, f"No se pudo consultar o descargar el kit de GitHub ({KIT_REPO}): {e}"
    incluido = kit_incluido()
    if local is None and incluido:
        return {"configurado": True, "instalar": True, "incluido": incluido, "aviso": error_red}
    if error_red:
        raise HTTPException(502, error_red)
    if remoto is None:
        return {"configurado": True, "publicado": False}
    disponible = local is None or version_num(remoto["version"]) > version_num(local["version"])
    return {"configurado": True, "publicado": True, "disponible": disponible,
            "instalada": local and local["version"], "remoto": remoto, "incluido": incluido}


@app.get("/api/sistema")
def sistema():
    global _version
    vm = psutil.virtual_memory()
    total, usada = vm.total / 2**30, (vm.total - vm.available) / 2**30
    if not _version:  # solo se guarda si se obtuvo: así detecta un claude instalado con la interfaz ya abierta
        try:
            r = subprocess.run([claude_bin(), "--version"], capture_output=True, text=True, timeout=20, creationflags=CF)
            _version = r.stdout.strip() if r.returncode == 0 else ""
        except RuntimeError:  # no está instalado: listo=false y la interfaz lo muestra
            _version = ""
    return {"ram": {"usada": usada, "total": total}, "cpu": leer_cpu(), "gpu": leer_gpu(),
            "claude": _version, "listo": bool(_version), "usuario": os.environ.get("USERNAME" if WIN else "USER", ""),
            "chats_activos": chats_en_curso(), "arranque": ARRANQUE,
            "instalacion": version_instalacion()}


_limites = {"hora": 0.0, "datos": None}
_limites_lock = asyncio.Lock()


# ---------- cuentas de Claude (cambio rápido; ver cuentas.py) ----------
@app.get("/api/cuentas")
def get_cuentas():
    return cuentas.listar()


@app.post("/api/cuentas/activar")
async def activar_cuenta(request: Request):
    email = str((await request.json()).get("email", ""))
    if chats_en_curso():
        raise HTTPException(409, "Hay una respuesta en curso: espera a que termine para cambiar de cuenta")
    try:
        r = cuentas.activar(email)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e))
    _limites.update(hora=0.0, datos=None)  # los límites eran de la otra cuenta
    LIMITES_ULTIMO_F.unlink(missing_ok=True)
    return r


@app.post("/api/cuentas/quitar")
async def quitar_cuenta(request: Request):
    email = str((await request.json()).get("email", ""))
    try:
        return cuentas.quitar(email)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/cuentas/login")
async def login_cuenta(request: Request):
    email = str((await request.json()).get("email", "")).strip()
    try:
        l = cuentas.iniciar_login(email, claude_bin())
    except ValueError as e:
        raise HTTPException(400, str(e))
    for _ in range(60):  # hasta 15 s para que el CLI enseñe la URL
        if l.url or l.estado == "error":
            break
        await asyncio.sleep(0.25)
    return l.info()


@app.get("/api/cuentas/login/{id_}")
def estado_login(id_: str):
    try:
        return cuentas.login(id_).info()
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.post("/api/cuentas/login/{id_}/codigo")
async def codigo_login(id_: str, request: Request):
    try:
        l = cuentas.login(id_)
        l.enviar_codigo(str((await request.json()).get("codigo", "")))
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(409, str(e))
    return l.info()


LIMITES_ULTIMO_F = DATOS / "limites-ultimo.json"  # último valor bueno, por si /usage deja de darlos


async def leer_usage():
    """usage_report de `claude -p /usage` (comando local: sin modelo, ~1,5 s). Fallo → RuntimeError con el motivo."""
    proc = await asyncio.create_subprocess_exec(
        claude_bin(), "-p", "/usage", "--output-format", "stream-json", "--verbose",
        "--no-session-persistence", cwd=str(raiz()), stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=16 * 1024 * 1024, **KW_PROC)
    try:
        salida, error = await asyncio.wait_for(proc.communicate(), 30)
    except asyncio.TimeoutError:
        raise RuntimeError("/usage no respondió en 30 s") from None
    finally:
        if proc.returncode is None:
            matar(proc)
            await proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(f"/usage falló (código {proc.returncode}): {error.decode().strip()[-300:]}")
    informe = next((d["usage_report"] for d in map(json.loads, salida.decode().splitlines())
                    if d.get("usage_report")), None)
    if informe is None:
        raise RuntimeError("/usage no devolvió usage_report (¿cambió el formato del CLI?)")
    return informe


@app.get("/api/limites")
async def limites():
    """Límites de la suscripción (sesión y semana) según /usage. Se cachea 60 s. Con clave de API no hay límites
    (lista vacía). Si /usage falla o no trae los límites (pasa al cambiar de ventana), se devuelve el último valor
    bueno marcado como `obsoleto`, con su hora y el motivo; sin valor previo, el error o `sin_datos`."""
    async with _limites_lock:
        if _limites["datos"] is not None and time.time() - _limites["hora"] < 60:
            return _limites["datos"]
        # Backend que no es la API de Anthropic (modelo local vía ANTHROPIC_BASE_URL): no hay límites de
        # suscripción y /usage fallaría siempre; «sin datos», no «error» fijo.
        base = os.environ.get("ANTHROPIC_BASE_URL", "")
        if base and "anthropic.com" not in base:
            datos = {"limites": [], "obsoleto": False, "sin_datos": True,
                     "motivo": f"el modelo no es de Anthropic ({base}): sin límites de suscripción"}
            _limites.update(hora=time.time(), datos=datos)
            return datos
        motivo = None
        try:
            informe = await leer_usage()
            lista = [{"tipo": l["kind"], "grupo": l["group"], "pct": l["percent"],
                      "reinicio": l["resets_at"], "activo": l["is_active"]}
                     for l in ((informe.get("rate_limits") or {}).get("limits") or [])]
            if lista or not informe.get("rate_limits"):
                datos = {"limites": lista, "obsoleto": False}
                if lista:
                    escribir_json(LIMITES_ULTIMO_F, {"hora": time.time(), "limites": lista})
            else:
                motivo = "el CLI no ha devuelto los límites (suele pasar al cambiar de ventana)"
        except RuntimeError as e:
            motivo = str(e)
        if motivo:
            if LIMITES_ULTIMO_F.exists():
                ultimo = leer_json(LIMITES_ULTIMO_F)
                datos = {"limites": ultimo["limites"], "obsoleto": True, "desde": ultimo["hora"], "motivo": motivo}
            elif motivo.startswith("el CLI"):
                datos = {"limites": [], "obsoleto": False, "sin_datos": True, "motivo": motivo}
            else:
                raise HTTPException(502, motivo)
        _limites.update(hora=time.time(), datos=datos)
        return datos


# ---------- chat ----------

def resumen_herramienta(nombre, entrada):
    e = entrada or {}
    if nombre in ("Read", "Write", "Edit", "NotebookEdit"):
        return e.get("file_path", "")
    if nombre == "Bash":
        return e.get("description") or e.get("command", "")[:120]
    if nombre in ("Grep", "Glob"):
        return e.get("pattern", "")
    if nombre in ("WebFetch",):
        return e.get("url", "")
    if nombre == "WebSearch":
        return e.get("query", "")
    if nombre in ("Agent", "Task"):
        return e.get("description", "")
    return ""


def recortar(obj, n=2000):
    if isinstance(obj, str):
        return obj if len(obj) <= n else obj[:n] + f"\n… ({len(obj) - n} caracteres más)"
    if isinstance(obj, dict):
        return {k: recortar(v, n) for k, v in obj.items()}
    if isinstance(obj, list):
        return [recortar(v, n) for v in obj[:50]]
    return obj


def texto_resultado(contenido, n=3000):
    if isinstance(contenido, list):
        partes = [b.get("text", "") if b.get("type") == "text" else f"[{b.get('type')}]" for b in contenido]
        contenido = "\n".join(partes)
    return recortar(str(contenido or ""), n)


# ---------- chat: un turno por conversación, varias conversaciones a la vez ----------
# El proceso del CLI pertenece a la conversación, no al WebSocket: cerrar o recargar la página no corta nada.
# Cada turno guarda sus eventos para repetírselos a quien se suscriba después y escribe la respuesta parcial
# en el JSON de la conversación según avanza (estado 'en_curso').

RAM_POR_CLI = 250 * 1024 * 1024  # memoria de un claude.exe trabajando (medida: ver ESTADO.md)


def tope_paralelo():
    v = cargar_ajustes().get("paralelo")
    if v:
        return int(v)
    return max(1, min(6, int(psutil.virtual_memory().total * 0.25 // RAM_POR_CLI)))


class Conexion:
    """Un WebSocket abierto. Todo envío pasa por una cola con un único escritor: el orden queda garantizado
    y un cliente lento no frena a los turnos."""

    def __init__(self, ws: WebSocket):
        self.ws = ws
        self.cola = asyncio.Queue()
        self.viva = True

    def enviar(self, msg):
        if self.viva:
            self.cola.put_nowait(msg)

    async def escritor(self):
        while True:
            msg = await self.cola.get()
            try:
                await self.ws.send_json(msg)
            except (WebSocketDisconnect, RuntimeError, OSError):  # la página se cerró: deja de recibir
                self.viva = False
                return


CONEXIONES: set = set()
TURNOS: dict = {}     # id de conversación -> Turno vivo (en cola, trabajando o esperando permiso)
COLA: list = []       # ids esperando hueco, por orden de llegada
_hueco = asyncio.Condition()
GUARDADO_FORZADO = {"herramienta", "resultado", "permiso", "permiso_resuelto", "aviso"}


class Turno:
    def __init__(self, c, resp):
        self.c, self.resp, self.cid = c, resp, c["id"]
        self.estado = "cola"
        self.eventos = []
        self.subs = set()
        self.pendientes = {}
        self.proc = None
        self.parado = False
        self.ultimo_guardado = 0.0

    def emitir(self, msg, buffer=True):
        msg = {**msg, "conv": self.cid}
        if buffer:
            ult = self.eventos[-1] if self.eventos else None
            if ult and msg["tipo"] == "texto" and ult["tipo"] == "texto":
                self.eventos[-1] = {**ult, "t": ult["t"] + msg["t"]}
            elif ult and msg["tipo"] == "pensamiento" and msg.get("fase") == "tokens" and ult["tipo"] == "pensamiento" \
                    and ult.get("fase") == "tokens":
                self.eventos[-1] = msg
            else:
                self.eventos.append(msg)
        for cx in list(self.subs):
            cx.enviar(msg)
        if buffer:
            self.guardar(forzar=msg["tipo"] in GUARDADO_FORZADO)

    def guardar(self, forzar=False):
        ahora = time.monotonic()
        if forzar or ahora - self.ultimo_guardado >= 1.0:
            self.resp["texto"] = "\n\n".join(x["texto"].strip() for x in self.resp["segmentos"] if x["tipo"] == "texto")
            guardar_conv(self.c)
            self.ultimo_guardado = ahora

    async def a_claude(self, obj):
        if self.proc is None or self.proc.stdin.is_closing():
            return
        self.proc.stdin.write((json.dumps(obj) + "\n").encode())
        await self.proc.stdin.drain()


def difundir_estado():
    msg = {"tipo": "estado", "activos": {cid: t.estado for cid, t in TURNOS.items()}, "tope": tope_paralelo()}
    for cx in list(CONEXIONES):
        cx.enviar(msg)


async def avisar_hueco():
    async with _hueco:
        _hueco.notify_all()


def trabajando():
    return sum(t.estado in ("trabajando", "permiso") for t in TURNOS.values())


async def esperar_hueco(t: Turno):
    COLA.append(t.cid)
    try:
        posicion = None
        async with _hueco:
            while not t.parado and not (COLA[0] == t.cid and trabajando() < tope_paralelo()):
                if COLA.index(t.cid) + 1 != posicion:
                    posicion = COLA.index(t.cid) + 1
                    t.emitir({"tipo": "cola", "posicion": posicion, "tope": tope_paralelo()})
                await _hueco.wait()
            if not t.parado:
                t.estado = "trabajando"  # dentro del candado: otro turno ya cuenta este hueco como ocupado
    finally:
        COLA.remove(t.cid)
        await avisar_hueco()


@app.websocket("/ws/chat")
async def chat(ws: WebSocket):
    v = ACCESO.evaluar(ws.client.host if ws.client else "", ws.headers.get("host"), ws.headers.get("origin"),
                       ws.cookies.get(acceso_lan.COOKIE), exigir_origen=True)
    if v == 403:  # rechazo en el saludo: el navegador ve un 403, no llega a abrirse
        await ws.close(code=4403)
        return
    if v == "anonimo":  # se acepta solo para poder cerrar con 4401: la página lo ve y vuelve a la entrada
        await ws.accept()
        await ws.close(code=4401)
        return
    await ws.accept()
    ACTIVIDAD["ws"] += 1
    cx = Conexion(ws)
    CONEXIONES.add(cx)
    escritor = asyncio.create_task(cx.escritor())
    cx.enviar({"tipo": "estado", "activos": {cid: t.estado for cid, t in TURNOS.items()}, "tope": tope_paralelo()})
    try:
        while cx.viva:
            m = await ws.receive_json()
            tipo = m.get("tipo")
            if tipo == "enviar":
                await iniciar_turno(cx, m)
            elif tipo == "suscribir":
                suscribir(cx, m.get("conv"), m.get("seq"))
            elif tipo == "parar":
                await parar_turno(m.get("conv"))
            elif tipo == "permiso":
                await responder_permiso(m)
    except WebSocketDisconnect:
        pass  # cerrar o recargar la página solo la desuscribe: los turnos siguen
    finally:
        cx.viva = False
        CONEXIONES.discard(cx)
        for t in TURNOS.values():
            t.subs.discard(cx)
        escritor.cancel()
        ACTIVIDAD["ws"] -= 1
        ACTIVIDAD["ultima"] = time.time()


def suscribir(cx: Conexion, cid, seq=None):
    """La página muestra una sola conversación: se suscribe a ella y deja las demás.
    `seq` vuelve tal cual: la página descarta respuestas de suscripciones anteriores a su último envío
    (la suscripción interna de iniciar_turno va sin seq y la página la ignora: ya pintó su respuesta en curso)."""
    for t in TURNOS.values():
        t.subs.discard(cx)
    t = TURNOS.get(cid)
    if t:
        t.subs.add(cx)
    cx.enviar({"tipo": "suscrito", "conv": cid, "seq": seq, "activo": bool(t), "estado": t.estado if t else None,
               "eventos": list(t.eventos) if t else []})


async def parar_turno(cid):
    t = TURNOS.get(cid)
    if not t:
        return
    t.parado = True
    if t.proc:
        matar(t.proc)
    else:
        await avisar_hueco()  # estaba en cola: sale sin llegar a lanzar el CLI


async def responder_permiso(m):
    t = TURNOS.get(m.get("conv"))
    if not t or m.get("id") not in t.pendientes:
        return
    req, seg = t.pendientes.pop(m["id"])
    if m.get("permitir"):
        r = {"behavior": "allow", "updatedInput": req["input"]}
        if m.get("respuestas"):
            r["updatedInput"] = {**req["input"], "answers": m["respuestas"]}
            seg["respuesta"] = " · ".join(m["respuestas"].values())
        else:
            seg["respuesta"] = "Permitido (siempre)" if m.get("siempre") else "Permitido"
        if m.get("siempre") and req.get("permission_suggestions"):
            r["updatedPermissions"] = req["permission_suggestions"]
    else:
        r = {"behavior": "deny", "message": m.get("motivo") or "El usuario lo ha denegado desde la interfaz."}
        seg["respuesta"] = "Omitido" if req["tool_name"] == "AskUserQuestion" else "Denegado"
    await t.a_claude({"type": "control_response", "response": {
        "subtype": "success", "request_id": m["id"], "response": r}})
    t.emitir({"tipo": "permiso_resuelto", "id": m["id"], "respuesta": seg["respuesta"]})
    if not t.pendientes and t.estado == "permiso":
        t.estado = "trabajando"
        difundir_estado()


async def iniciar_turno(cx: Conexion, pet):
    cid = pet.get("conv") or ""
    if not re.fullmatch(r"[0-9a-f\-]{36}", cid):
        cx.enviar({"tipo": "error", "conv": cid, "texto": "Identificador de conversación no válido"})
        return
    if cid in TURNOS:
        cx.enviar({"tipo": "error", "conv": cid, "texto": "Esta conversación ya está trabajando: espera o detenla."})
        return
    aj = cargar_ajustes()
    texto = (pet.get("texto") or "").strip()
    if conv_path(cid).exists():
        c = leer_conv(cid)
    else:
        c = {"id": cid, "titulo": texto.splitlines()[0][:60] if texto else "Conversación",
             "creada": time.time(), "session_id": None, "mensajes": []}
    c["modo"] = pet.get("modo") or c.get("modo")
    c["personalidad"] = None if c["modo"] else (pet.get("personalidad") or None)
    if c["modo"] in TITULOS_MODO and not c["mensajes"]:
        c["titulo"] = TITULOS_MODO[c["modo"]]
    c["modelo"] = pet.get("modelo") or aj["modelo"]
    pers = next((p for p in listar_personalidades() if p["id"] == c["personalidad"]), None)
    autor = f"{pers['nombre']}" if pers else nombre_asistente()
    c["mensajes"].append({"rol": "usuario", "texto": texto, "hora": time.time(),
                          "adjuntos": pet.get("adjuntos", [])})
    resp = {"rol": "asistente", "autor": autor, "texto": "", "hora": time.time(), "segmentos": [],
            "archivos": [], "estado": "en_curso"}
    c["mensajes"].append(resp)
    t = Turno(c, resp)
    TURNOS[cid] = t
    suscribir(cx, cid)
    guardar_conv(c)
    t.emitir({"tipo": "conv", "conv_datos": {k: c[k] for k in ("id", "titulo", "personalidad", "modelo", "modo")}},
             buffer=False)
    difundir_estado()

    prompt = texto
    if pet.get("adjuntos"):
        prompt += "\n\nArchivos adjuntos por el usuario:\n" + "\n".join(f"- {a}" for a in pet["adjuntos"])
    asyncio.create_task(ejecutar_turno(t, aj, prompt))


async def ejecutar_turno(t: Turno, aj, prompt):
    c, resp = t.c, t.resp
    segs = resp["segmentos"]
    resultado = None
    err = ""
    rel = lambda: 0.0
    carpetas_vigiladas, excluida = carpetas_tarjeta()
    archivos_antes = {}
    try:
        await esperar_hueco(t)
        if t.parado:
            return
        difundir_estado()
        otros = [x for x in TURNOS.values() if x is not t and x.estado in ("trabajando", "permiso")]
        if otros:
            t.emitir({"tipo": "aviso", "texto": f"Otra conversación («{otros[0].c.get('titulo')}») trabaja a la vez en la "
                                                f"misma carpeta ({raiz()}): cuidado si las dos tocan los mismos archivos."})
        args = [claude_bin(), "-p", "--output-format", "stream-json", "--input-format", "stream-json",
                "--permission-prompt-tool", "stdio", "--forward-subagent-text", "--verbose", "--include-partial-messages",
                "--model", c["modelo"], "--permission-mode", aj["permisos"], "--add-dir", str(ADJUNTOS),
                *(["--add-dir", kit_incluido()["ruta"]] if c.get("modo") in ("instalar_kit", "actualizar_kit") and kit_incluido() else []),
                *arg_sistema(PROMPT_UI.replace("{nombre}", aj["nombre"]) + prompt_personalidad(c["personalidad"]) + prompt_modo(c["modo"]), c["id"])]
        if c.get("session_id"):
            args += ["--resume", c["session_id"]]
        for b in carpetas_vigiladas:
            archivos_antes.update(await asyncio.to_thread(mtimes_de, b, excluida))
        t.proc = proc = await asyncio.create_subprocess_exec(
            *args, cwd=str(raiz()), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=16 * 1024 * 1024, **KW_PROC)
        if t.parado:  # «Detener» llegó mientras arrancaba
            matar(proc)
        await t.a_claude({"type": "user", "message": {"role": "user", "content": prompt}})

        t0 = time.monotonic()
        rel = lambda: round(time.monotonic() - t0, 1)
        por_id = {}          # id de herramienta (también de subagentes) -> segmento raíz
        bloques = {}         # índice de bloque del stream -> tipo

        def poner_texto(txt):
            if segs and segs[-1]["tipo"] == "texto":
                segs[-1]["texto"] += txt
            else:
                segs.append({"tipo": "texto", "texto": txt})
            t.emitir({"tipo": "texto", "t": txt})

        async for linea in proc.stdout:
            try:
                d = json.loads(linea)
            except json.JSONDecodeError:
                continue
            tp = d.get("type")
            padre = d.get("parent_tool_use_id")
            if tp == "control_request":
                req = d["request"]
                if req.get("subtype") == "can_use_tool":
                    seg = {"tipo": "permiso", "id": d["request_id"], "herramienta": req["tool_name"],
                           "descripcion": req.get("description") or resumen_herramienta(req["tool_name"], req["input"]),
                           "entrada": recortar(req["input"]), "siempre": bool(req.get("permission_suggestions")), "t": rel()}
                    segs.append(seg)
                    t.pendientes[d["request_id"]] = (req, seg)
                    t.estado = "permiso"
                    t.emitir({"tipo": "permiso", **seg})
                    difundir_estado()
                else:
                    await t.a_claude({"type": "control_response", "response": {
                        "subtype": "error", "request_id": d["request_id"],
                        "error": f"La interfaz no soporta '{req.get('subtype')}'"}})
            elif tp == "system" and d.get("subtype") == "init":
                c["session_id"] = d["session_id"]
                guardar_comandos_cli(d)
            elif tp == "system" and d.get("subtype") == "thinking_tokens" and not padre:
                abiertos = [x for x in segs if x["tipo"] == "pensamiento" and "dur" not in x]
                if not abiertos:
                    segs.append({"tipo": "pensamiento", "t": rel(), "tokens": 0})
                    abiertos = [segs[-1]]
                abiertos[-1]["tokens"] = d.get("estimated_tokens") or abiertos[-1]["tokens"]
                t.emitir({"tipo": "pensamiento", "fase": "tokens", "tokens": abiertos[-1]["tokens"]})
            elif tp == "stream_event" and not padre:
                ev = d["event"]
                if ev["type"] == "content_block_start":
                    tipo_b = ev["content_block"]["type"]
                    bloques[ev.get("index")] = tipo_b
                    if tipo_b == "text" and segs and segs[-1]["tipo"] == "texto" and not segs[-1]["texto"].endswith("\n\n"):
                        poner_texto("\n\n")
                    elif tipo_b in ("thinking", "redacted_thinking"):
                        segs.append({"tipo": "pensamiento", "t": rel(), "tokens": 0})
                        t.emitir({"tipo": "pensamiento", "fase": "ini"})
                elif ev["type"] == "content_block_stop" and bloques.get(ev.get("index")) in ("thinking", "redacted_thinking"):
                    for x in reversed(segs):
                        if x["tipo"] == "pensamiento" and "dur" not in x:
                            x["dur"] = round(rel() - x["t"], 1)
                            t.emitir({"tipo": "pensamiento", "fase": "fin", "dur": x["dur"], "tokens": x["tokens"]})
                            break
                elif ev["type"] == "content_block_delta" and ev["delta"]["type"] == "text_delta":
                    poner_texto(ev["delta"]["text"])
            elif tp == "assistant":
                for b in d["message"].get("content", []):
                    if b.get("type") == "tool_use" and not padre:
                        seg = {"tipo": "herramienta", "id": b["id"], "nombre": b["name"],
                               "resumen": resumen_herramienta(b["name"], b.get("input")),
                               "entrada": recortar(b.get("input") or {}), "t": rel(), "sub": []}
                        segs.append(seg)
                        por_id[b["id"]] = seg
                        t.emitir({"tipo": "herramienta", **seg})
                        if b["name"] in ("Write", "Edit", "NotebookEdit"):
                            fp = (b.get("input") or {}).get("file_path") or (b.get("input") or {}).get("notebook_path")
                            if fp and fp not in resp["archivos"]:
                                resp["archivos"].append(fp)
                    elif padre and padre in por_id:
                        raiz_seg = por_id[padre]
                        item = None
                        if b.get("type") == "tool_use":
                            por_id[b["id"]] = raiz_seg
                            item = {"nombre": b["name"], "resumen": resumen_herramienta(b["name"], b.get("input"))}
                        elif b.get("type") == "text" and b.get("text", "").strip():
                            item = {"texto": b["text"][:1500]}
                        if item and len(raiz_seg["sub"]) < 200:
                            item["t"] = rel()
                            raiz_seg["sub"].append(item)
                            t.emitir({"tipo": "sub", "id": raiz_seg["id"], "item": item})
            elif tp == "user" and not padre:
                contenido = d["message"].get("content")
                for b in contenido if isinstance(contenido, list) else []:
                    if b.get("type") == "tool_result" and b.get("tool_use_id") in por_id:
                        seg = por_id[b["tool_use_id"]]
                        seg["resultado"] = texto_resultado(b.get("content"))
                        seg["error"] = bool(b.get("is_error"))
                        seg["dur"] = round(rel() - seg["t"], 1)
                        t.emitir({"tipo": "resultado", "id": seg["id"], "resultado": seg["resultado"],
                                  "error": seg["error"], "dur": seg["dur"]})
            elif tp == "result":
                resultado = d
                # Los comandos locales del CLI (/context, /usage…) no llegan en streaming: su salida
                # solo viene aquí. Si no ha llegado ningún texto, se muestra este.
                if not any(x["tipo"] == "texto" for x in segs) and isinstance(d.get("result"), str) and d["result"].strip() \
                        and not d.get("is_error"):
                    poner_texto(d["result"])
                proc.stdin.close()
        await proc.wait()
        err = (await proc.stderr.read()).decode(errors="replace").strip()
    except Exception as e:  # p. ej. no se encuentra 'claude': el turno acaba en error visible, no en silencio
        traceback.print_exc()
        err = f"{type(e).__name__}: {e}"
        if t.proc:
            matar(t.proc)
    finally:
        proc = t.proc
        if resultado and not resultado.get("is_error"):
            resp["estado"] = "ok"
        elif t.parado or (proc is not None and proc.returncode is not None and proc.returncode < 0):
            resp["estado"] = "parado"
        else:
            resp["estado"] = "error"
            resp["error"] = (resultado or {}).get("result") or err[-1500:] or \
                f"claude terminó con código {proc.returncode if proc else '?'}"
        for x in segs:
            if x["tipo"] == "pensamiento" and "dur" not in x:
                x["dur"] = round(rel() - x["t"], 1)
        for x in segs:  # permisos que quedaron sin contestar (detenido o error)
            if x["tipo"] == "permiso" and "respuesta" not in x:
                x["respuesta"] = "Sin respuesta"
        if proc is not None:
            # Archivos nuevos o cambiados durante el turno, aunque los creara Bash (tarjeta descargable).
            for b in carpetas_vigiladas:
                for ruta, mtime in (await asyncio.to_thread(mtimes_de, b, excluida)).items():
                    if ruta not in resp["archivos"] and archivos_antes.get(ruta) != mtime:
                        resp["archivos"].append(ruta)
        resp["archivos"] = [a for a in resp["archivos"] if Path(a).is_file()
                            and es_de_tarjeta(a, carpetas_vigiladas, excluida)]
        if resultado:
            resp["coste"] = resultado.get("total_cost_usd")
            resp["duracion"] = resultado.get("duration_ms")
        t.guardar(forzar=True)
        del TURNOS[t.cid]
        t.emitir({"tipo": "fin", "mensaje": resp}, buffer=False)
        difundir_estado()
        await avisar_hueco()


# ---------- acceso desde la red local (M11) ----------

def solo_equipo(request: Request):
    if not getattr(request.state, "local", False):
        raise HTTPException(403, "Esto solo se puede cambiar desde el propio equipo")


@app.get("/acceso")
def acceso_pagina(request: Request):
    if request.state.local:
        return RedirectResponse("/")
    return HTMLResponse(acceso_lan.pagina_entrada(nombre_asistente(), ACCESO.configurado()),
                        headers={"Content-Security-Policy": acceso_lan.CSP_ENTRADA, "Cache-Control": "no-store"})


@app.post("/api/acceso/entrar")
async def acceso_entrar(request: Request):
    d = await request.json()
    ip = request.client.host if request.client else ""
    codigo, cookie, espera = await asyncio.to_thread(ACCESO.entrar, ip, d.get("usuario"), d.get("contrasena"))
    if codigo == 429:
        return JSONResponse({"detail": f"Demasiados intentos: espera {espera} s"}, status_code=429,
                            headers={"Retry-After": str(espera)})
    if codigo != 200:
        motivo = "Falta configurar el acceso" if not ACCESO.configurado() else "Usuario o contraseña incorrectos"
        return JSONResponse({"detail": motivo}, status_code=codigo)
    r = JSONResponse({"ok": True})
    r.set_cookie(acceso_lan.COOKIE, cookie, max_age=acceso_lan.MAX_EDAD, httponly=True, samesite="lax", path="/")
    return r


@app.post("/api/acceso/salir")
def acceso_salir(request: Request):
    ACCESO.cerrar_sesion(request.cookies.get(acceso_lan.COOKIE))
    r = JSONResponse({"ok": True})
    r.delete_cookie(acceso_lan.COOKIE, path="/")
    return r


@app.get("/api/acceso/yo")
def acceso_yo(request: Request):
    return {"local": request.state.local, "sesion": ACCESO.sesion_valida(request.cookies.get(acceso_lan.COOKIE))}


@app.get("/api/acceso")
def acceso_estado(request: Request):
    solo_equipo(request)
    return ACCESO.estado()


@app.put("/api/acceso")
async def acceso_guardar(request: Request):
    solo_equipo(request)
    d = await request.json()
    try:
        await asyncio.to_thread(ACCESO.guardar_ajustes, d)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return ACCESO.estado()


@app.post("/api/acceso/ip")
async def acceso_ip(request: Request):
    solo_equipo(request)
    d = await request.json()
    try:
        ACCESO.accion_ip(str(d.get("accion")), str(d.get("ip")))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return ACCESO.estado()


@app.post("/api/acceso/cerrar-todas")
def acceso_cerrar_todas(request: Request):
    solo_equipo(request)
    ACCESO.cerrar_todas()
    return {"ok": True}


# ---------- canal de mensajería: bot de Telegram (M12) ----------
BUCLE = {"loop": None}


class BotConexion:
    """Hace de «página» para un turno lanzado desde el bot: del flujo de eventos solo le interesan el final,
    los permisos (se aprueban en el equipo) y los errores."""

    def __init__(self, chat_id):
        self.chat_id, self.viva, self.avisados = chat_id, True, set()

    def enviar(self, msg):
        tipo = msg.get("tipo")
        if tipo == "fin":
            r = msg["mensaje"]
            texto = r.get("texto") or ""
            if r.get("estado") == "error":
                texto = (texto + "\n\n" if texto else "") + f"Error: {r.get('error', '')}"
            elif r.get("estado") == "parado":
                texto = (texto + "\n\n" if texto else "") + "(Detenido)"
            if r.get("archivos"):
                texto += "\n\nArchivos (quedan en el equipo, no viajan por aquí):\n" + \
                         "\n".join(f"- {a}" for a in r["archivos"])
            BOT.encolar(self.chat_id, texto or "(respuesta vacía)")
            self.viva = False
        elif tipo == "permiso" and msg.get("id") not in self.avisados:
            self.avisados.add(msg.get("id"))
            BOT.encolar(self.chat_id, f"Esperando permiso en el equipo ({msg.get('herramienta', '')}).")
        elif tipo == "error":
            BOT.encolar(self.chat_id, msg.get("texto") or "Error")


def turno_desde_bot(chat_id, conv, texto, modelo):
    """Lo llama el hilo de sondeo: el turno corre en el bucle del servidor como uno de la página."""
    if BUCLE["loop"] is None:
        raise RuntimeError("El servidor aún no ha arrancado su bucle")
    pet = {"conv": conv, "texto": texto, "modelo": modelo}
    asyncio.run_coroutine_threadsafe(iniciar_turno(BotConexion(chat_id), pet), BUCLE["loop"]).result(timeout=30)


BOT = telegram_bot.Telegram(DATOS, turno_desde_bot)


@app.on_event("startup")
async def arrancar_bot():
    BUCLE["loop"] = asyncio.get_running_loop()
    await asyncio.to_thread(BOT.iniciar)


@app.on_event("shutdown")
async def parar_bot():
    await asyncio.to_thread(BOT.detener)


def servicio_remoto() -> bool:
    """M11 escuchando en la red o M12 en marcha: el lanzador no apaga el servidor aunque no haya ventana."""
    return (ESCUCHA_LAN and ACCESO.cfg["activo"]) or BOT.vivos() > 0


@app.get("/api/telegram")
def telegram_estado(request: Request):
    solo_equipo(request)
    return BOT.estado()


@app.put("/api/telegram")
async def telegram_guardar(request: Request):
    solo_equipo(request)
    d = await request.json()
    try:
        recargado = await asyncio.to_thread(BOT.guardar_ajustes, d, {m["id"] for m in MODELOS})
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {**BOT.estado(), "recargado": recargado}


@app.post("/api/telegram/chat")
async def telegram_chat(request: Request):
    solo_equipo(request)
    d = await request.json()
    accion, cid = d.get("accion"), int(d.get("id"))
    f = {"autorizar": BOT.autorizar, "rechazar": BOT.rechazar, "desautorizar": BOT.desautorizar}.get(accion)
    if not f:
        raise HTTPException(400, f"Acción desconocida: {accion}")
    await asyncio.to_thread(f, cid)
    return BOT.estado()


@app.post("/api/telegram/prueba")
async def telegram_prueba(request: Request):
    solo_equipo(request)
    try:
        await asyncio.to_thread(BOT.prueba)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except telegram_bot.ErrorApi as e:
        raise HTTPException(502, f"Telegram respondió {e}")
    return {"ok": True}


# ---------- grafo de memoria (M10) ----------
# Se importa el módulo instalado por el kit (no va dentro del .exe): si no está, 404 y la página oculta el panel.
GRAFO_PY = Path.home() / ".local" / "share" / "memoria-grafo" / "memoria_grafo.py"
GRAFO_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
             "img-src 'self' data:; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
_grafo_mod = {"mtime": None, "mod": None}


def modulo_grafo():
    if not GRAFO_PY.is_file():
        raise HTTPException(404, "El grafo de memoria (M10) no está instalado")
    mt = GRAFO_PY.stat().st_mtime
    if _grafo_mod["mtime"] != mt:
        import importlib.util
        spec = importlib.util.spec_from_file_location("memoria_grafo_ui", GRAFO_PY)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _grafo_mod.update(mtime=mt, mod=mod)
    return _grafo_mod["mod"]


@app.get("/grafo/")
def grafo_pagina():
    mod = modulo_grafo()
    html = mod.HTML.replace("INCRUSTADO", "null")
    return Response(html, media_type="text/html; charset=utf-8", headers={"Content-Security-Policy": GRAFO_CSP})


@app.get("/grafo/datos.json")
def grafo_datos():
    import sqlite3
    mod = modulo_grafo()
    db = Path(mod.dbpath(mod.vault()))
    if not db.is_file():
        raise HTTPException(404, f"No existe el índice del grafo ({db}): ejecuta «memoria-grafo sync»")
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        datos = mod.datos_grafo(con)
    finally:
        con.close()
    return JSONResponse(datos, headers={"Content-Security-Policy": GRAFO_CSP, "Cache-Control": "no-store"})

app.mount("/", StaticFiles(directory=BASE / "static", html=True), name="static")
