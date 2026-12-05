"""Criterio de aceptación de M4 (kit 3.6): varios hilos escriben y leen a la vez ajustes.json
durante unos segundos; ningún lector obtiene un archivo vacío ni un JSON roto.
Uso: venv\\Scripts\\python.exe pruebas\\prueba_escritura_concurrente.py  (usa una carpeta de datos temporal)."""
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

datos = tempfile.mkdtemp(prefix="claudio-prueba-")
os.environ["CLAUDIO_DATOS"] = datos
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import app  # noqa: E402

DURACION = 5
fallos, escrituras, lecturas = [], [0], [0]
fin = time.time() + DURACION
app.escribir_json(app.AJUSTES_F, {"n": 0, "relleno": "x" * 5000})


def escritor(k):
    i = 0
    while time.time() < fin:
        i += 1
        try:
            app.escribir_json(app.AJUSTES_F, {"n": i, "hilo": k, "relleno": "x" * 5000}, indent=1)
        except Exception as e:  # una escritura que se rinde también es un fallo de la prueba
            fallos.append(f"escribir_json: {type(e).__name__}: {e}")
            return
        escrituras[0] += 1


def lector_helper():
    while time.time() < fin:
        try:
            d = app.leer_json(app.AJUSTES_F)
            assert isinstance(d, dict) and "n" in d
        except Exception as e:  # se anota y se informa al final: la prueba falla si hay alguno
            fallos.append(f"leer_json: {type(e).__name__}: {e}")
        lecturas[0] += 1


def lector_crudo():  # otro proceso (antivirus, indexador, editor) que no usa el cerrojo: ve lo que hay en disco
    while time.time() < fin:
        time.sleep(0.005)
        try:
            t = app.AJUSTES_F.read_text(encoding="utf-8")
            if not t.strip():
                fallos.append("archivo vacío")
            else:
                json.loads(t)
        except PermissionError:
            pass  # Windows: lectura coincidiendo con el os.replace; no es contenido roto
        except Exception as e:
            fallos.append(f"crudo: {type(e).__name__}: {e}")
        lecturas[0] += 1


hilos = [threading.Thread(target=escritor, args=(k,)) for k in range(4)]
hilos += [threading.Thread(target=lector_helper) for _ in range(3)]
hilos += [threading.Thread(target=lector_crudo)]
for h in hilos:
    h.start()
for h in hilos:
    h.join()
restos = [p.name for p in Path(datos).iterdir() if p.name.endswith(".tmp")]
print(f"hilos={len(hilos)} duracion={DURACION}s escrituras={escrituras[0]} lecturas={lecturas[0]} fallos={len(fallos)} temporales_sobrantes={len(restos)}")
for f in fallos[:10]:
    print("  ", f)
sys.exit(1 if fallos or restos else 0)
