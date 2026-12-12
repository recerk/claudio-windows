"""Lanzador de Claudio UI para Windows (también arranca en Linux, para pruebas).

Arranca el servidor local (127.0.0.1) y abre la interfaz en una ventana propia de Edge/Chrome (--app, perfil
dedicado). Al cerrar la ventana se cierra el servidor. Si ya hay una instancia en marcha, solo abre otra ventana.
"""
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

WIN = sys.platform == "win32"
DATOS = Path(os.environ.get("CLAUDIO_DATOS") or (
    (Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Claudio UI") if WIN
    else Path(__file__).resolve().parent / "datos"))
DATOS.mkdir(parents=True, exist_ok=True)

# Con --windowed no hay stdout/stderr: sin esto uvicorn y cualquier print fallan.
_log_f = DATOS / "claudio-ui.log"
if _log_f.exists() and _log_f.stat().st_size > 5_000_000:  # se guarda solo el anterior
    try:
        _log_f.replace(DATOS / "claudio-ui.log.1")
    except PermissionError:  # Windows: otra instancia lo tiene abierto; se rotará cuando arranque sola
        pass
_log = open(_log_f, "a", encoding="utf-8", buffering=1)
if sys.stdout is None or sys.stderr is None or WIN:
    sys.stdout = sys.stderr = _log


INACTIVIDAD = int(os.environ.get("CLAUDIO_INACTIVIDAD", "150"))


def puerto_libre(inicio=8765, n=20):
    for p in range(inicio, inicio + n):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    raise RuntimeError(f"No hay ningún puerto libre entre {inicio} y {inicio + n - 1}")


def es_claudio(puerto):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{puerto}/api/modelos", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def navegador():
    """Edge (siempre en Windows 10/11), Chrome o Chromium; None si no hay ninguno."""
    cand = []
    if WIN:
        for var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            base = os.environ.get(var)
            if base:
                cand += [Path(base) / "Microsoft/Edge/Application/msedge.exe", Path(base) / "Google/Chrome/Application/chrome.exe"]
    else:
        import shutil
        cand = [Path(p) for n in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge") if (p := shutil.which(n))]
    return next((str(c) for c in cand if c.exists()), None)


def abrir_ventana(url):
    """Devuelve el proceso lanzado (puede salir enseguida si delega en otro) o None si se abrió en el navegador por defecto."""
    nav = navegador()
    if not nav:
        webbrowser.open(url)
        return None
    perfil = DATOS / "navegador-perfil"
    proc = subprocess.Popen([nav, f"--app={url}", f"--user-data-dir={perfil}", "--no-first-run",
                             "--no-default-browser-check", "--window-size=1280,860"])
    if WIN:
        threading.Thread(target=_agrupar_en_barra, args=(perfil,), daemon=True).start()
    return proc


def _agrupar_en_barra(perfil):
    """Un solo icono en la barra de tareas: ver barra_tareas.py. Los fallos van al log, no se ocultan."""
    import traceback
    try:
        import barra_tareas
        n = barra_tareas.marcar_ventanas_del_perfil(perfil)
        print(f"barra de tareas: {n} ventana(s) marcada(s) con {barra_tareas.AUMID}")
        if getattr(sys, "frozen", False):
            r = barra_tareas.marcar_accesos_de(sys.executable)
            print(f"barra de tareas: accesos directos marcados: {len(r)}")
    except Exception:
        traceback.print_exc()


def main():
    puerto = int(os.environ.get("CLAUDIO_PUERTO", "8765"))
    if es_claudio(puerto):  # ya hay una instancia
        abrir_ventana(f"http://127.0.0.1:{puerto}/")
        return 0
    puerto = puerto_libre(puerto)
    os.environ["CLAUDIO_PUERTO"] = str(puerto)  # app.py lo lee al importarse (lista de Host permitidos)
    import uvicorn
    import app as claudio  # noqa: E402  (después de fijar el puerto)
    servidor = uvicorn.Server(uvicorn.Config(claudio.app, host="0.0.0.0" if claudio.ESCUCHA_LAN else "127.0.0.1", port=puerto, log_config=None, log_level="warning"))
    hilo = threading.Thread(target=servidor.run, daemon=True)
    hilo.start()
    for _ in range(150):
        if es_claudio(puerto):
            break
        time.sleep(0.2)
    else:
        print("El servidor no arrancó", file=sys.stderr)
        return 1
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} servidor en marcha en el puerto {puerto}")
    ventana = abrir_ventana(f"http://127.0.0.1:{puerto}/")
    perfil = DATOS / "navegador-perfil"
    # Se apaga cuando no queda ventana: ni el proceso lanzado vivo, ni procesos del navegador con nuestro perfil,
    # ni websockets abiertos, ni peticiones en INACTIVIDAD s (la página sondea /api/sistema cada 3 s; minimizada,
    # Edge la frena hasta ~1/min). No basta con ventana.wait(): en Windows msedge.exe delega en otro proceso y sale
    # al instante. Tras una suspensión (el reloj salta horas sin que la página haya podido sondear) se vuelve a
    # contar desde el despertar: antes se apagaba nada más despertar y la ventana quedaba sin servidor.
    anterior = time.time()
    motivo = "el servidor se detuvo"
    while hilo.is_alive():
        time.sleep(5)
        ahora = time.time()
        if ahora - anterior > 60:
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} reanudado tras {int(ahora - anterior)} s de suspensión")
            claudio.ACTIVIDAD["ultima"] = ahora
        anterior = ahora
        if ventana is not None and ventana.poll() is None:
            continue
        if ventana_abierta(perfil):
            continue
        if claudio.servicio_remoto():  # M11/M12 activos: se usa desde la red o el bot aunque no haya ventana
            claudio.ACTIVIDAD["ultima"] = ahora
            continue
        if claudio.chats_en_curso():  # una conversación sigue trabajando sin ventana: no se corta
            claudio.ACTIVIDAD["ultima"] = ahora
            continue
        if claudio.ACTIVIDAD["ws"] == 0 and ahora - claudio.ACTIVIDAD["ultima"] > INACTIVIDAD:
            motivo = f"sin ventana ni actividad en {INACTIVIDAD} s"
            break
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} apagando: {motivo}")
    servidor.should_exit = True
    hilo.join(timeout=5)
    return 0


def ventana_abierta(perfil):
    """¿Queda alguna ventana del navegador con el perfil de Claudio UI? Edge puede reiniciarse solo (actualización,
    al despertar) y entonces el proceso lanzado ya no es el de la ventana. En Windows se exige una ventana visible
    (minimizada cuenta): Edge puede dejar procesos en segundo plano con la ventana ya cerrada."""
    import psutil
    clave = f"--user-data-dir={perfil}"
    pids = set()
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        if (p.info["name"] or "").lower() in ("msedge.exe", "chrome.exe", "chromium", "google-chrome", "msedge") \
                and clave in (p.info["cmdline"] or []):
            pids.add(p.info["pid"])
    if not pids or not WIN:
        return bool(pids)
    import barra_tareas
    return bool(barra_tareas.ventanas_de(pids))


if __name__ == "__main__":
    sys.exit(main())
