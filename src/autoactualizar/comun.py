"""Lo que comparten el publicador y la interfaz: qué archivos se actualizan y la huella de su contenido."""
import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

INCLUIR = ["app.py", "comandos-ayuda.json", "requirements.txt", "prompts", "static", "autoactualizar"]
IGNORAR = {"__pycache__", ".DS_Store"}
FORMATO = 1
VERSION_LOCAL = Path("datos") / "version-ui.json"  # última versión publicada o instalada aquí (relativa a la UI)


def archivos(origen: Path):
    out = []
    for nombre in INCLUIR:
        p = origen / nombre
        if not p.exists():
            raise FileNotFoundError(f"Falta {p}: ¿la carpeta es la de la interfaz?")
        if p.is_file():
            out.append(p)
        else:
            out += [f for f in p.rglob("*") if f.is_file() and not (IGNORAR & set(f.relative_to(origen).parts))
                    and f.suffix != ".pyc"]
    return sorted(out, key=lambda f: f.relative_to(origen).as_posix())


def huella(origen: Path, lista=None) -> str:
    """sha256 de rutas + sha256 de cada archivo: no depende del zip (fechas, compresión)."""
    h = hashlib.sha256()
    for f in lista or archivos(origen):
        h.update(f.relative_to(origen).as_posix().encode() + b"\0" + hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def url_sd(servidor: str, carpeta: str, nombre: str) -> str:
    return f"{servidor.rstrip('/')}/sd{urllib.parse.quote('/' + carpeta.strip('/') + '/' + nombre)}"


def leer_remota(servidor: str, carpeta: str, timeout=5) -> dict:
    with urllib.request.urlopen(url_sd(servidor, carpeta, "version.json"), timeout=timeout) as r:
        meta = json.loads(r.read())
    if meta.get("formato") != FORMATO:
        raise ValueError(f"version.json con formato {meta.get('formato')!r}; esta interfaz entiende el {FORMATO}")
    return meta


def leer_local(origen: Path):
    f = origen / VERSION_LOCAL
    return json.loads(f.read_text()) if f.exists() else None


def guardar_local(origen: Path, meta: dict):
    f = origen / VERSION_LOCAL
    f.parent.mkdir(exist_ok=True)
    f.write_text(json.dumps({k: meta[k] for k in ("version", "contenido", "publicado")}, indent=1))


def leer_kit_remoto(servidor: str, carpeta: str, timeout=5):
    """kit/kit.json publicado, o None si no hay ningún kit publicado."""
    try:
        with urllib.request.urlopen(url_sd(servidor, carpeta.rstrip("/") + "/kit", "kit.json"), timeout=timeout) as r:
            meta = json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    if meta.get("formato") != 1:
        raise ValueError(f"kit.json con formato {meta.get('formato')!r}; esta interfaz entiende el 1")
    return meta


def bajar_kit(servidor: str, carpeta: str, archivo: str) -> bytes:
    with urllib.request.urlopen(url_sd(servidor, carpeta.rstrip("/") + "/kit", archivo), timeout=120) as r:
        return r.read()
