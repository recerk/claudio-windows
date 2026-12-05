"""Criterios de aceptación (kit 3.6) sobre conversaciones en paralelo, recorriendo la interfaz real
con un navegador automatizado (Playwright: pip install playwright).
Usa Claude Code de verdad (consume uso de la cuenta): arranca antes ClaudioUI con CLAUDIO_DATOS apuntando a una
carpeta de pruebas y pasa su URL y esa carpeta.
Uso: python prueba_paralelo_ui.py <url> <carpeta_datos> <salida.txt>
Escribe cada resultado según avanza y termina con la línea FIN."""
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

URL, DATOS, SALIDA = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
SALIDA.write_text("", encoding="utf-8")
resultados = []


def log(txt):
    with SALIDA.open("a", encoding="utf-8") as f:
        f.write(txt + "\n")


def check(nombre, ok, detalle=""):
    resultados.append(ok)
    log(f"[{'OK' if ok else 'FALLO'}] {nombre}" + (f" — {detalle}" if detalle else ""))


def esperar(page, js, timeout=120, paso=0.5):
    fin = time.time() + timeout
    while time.time() < fin:
        if page.evaluate(js):
            return True
        time.sleep(paso)
    return False


def enviar(page, texto, modelo="haiku"):
    page.select_option("#sel-modelo", modelo)
    page.fill("#texto", texto)
    page.click("#btn-enviar")


def conv_json(cid):
    return json.loads((DATOS / "conversaciones" / f"{cid}.json").read_text(encoding="utf-8"))


def ajustes(page, datos):
    return page.evaluate("""async d => { const r = await fetch('/api/ajustes', {method: 'PUT',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify(d)}); return [r.status, await r.json()]; }""", datos)


LARGO = ("Ejecuta exactamente esta orden con la herramienta Bash, sin cambiarla: "
         "for i in $(seq 1 {n}); do echo $i; sleep 1; done  — y cuando termine responde solo «hecho {x}».")

with sync_playwright() as p:
    try:
        nav = p.chromium.launch(channel="chrome", headless=True)
    except Exception:
        nav = p.chromium.launch(channel="msedge", headless=True)
    page = nav.new_page(viewport={"width": 1300, "height": 900})
    errores = []
    page.on("pageerror", lambda e: errores.append(str(e)))
    page.on("console", lambda m: errores.append(m.text) if m.type == "error" else None)
    page.goto(URL)
    page.wait_for_selector("#texto")
    time.sleep(1)
    check("página carga sin errores de JavaScript", not errores, "; ".join(errores[:3]))

    # ---------- 1. Paralelo: A larga, B corta mientras A trabaja ----------
    st, _ = ajustes(page, {"paralelo": 3})
    check("ajuste paralelo=3 aceptado", st == 200, str(st))
    enviar(page, LARGO.format(n=30, x="A"))
    ok = esperar(page, "E.conv && E.activos[E.conv.id] === 'trabajando'", 60)
    a = page.evaluate("E.conv.id")
    check("A arranca y su insignia dice trabajando", ok)
    esperar(page, "document.querySelectorAll('#mensajes .act-item.herr').length > 0", 60)
    tam_a1 = (DATOS / "conversaciones" / f"{a}.json").stat().st_size
    page.keyboard.press("Control+n")
    time.sleep(0.5)
    check("abrir conversación nueva con A trabajando no da aviso de bloqueo", page.evaluate("E.conv === null && !E.enCurso"))
    enviar(page, "Responde solo con la palabra: hola B")
    b_ok = esperar(page, "E.conv && !E.enCurso && E.conv.mensajes.at(-1)?.estado === 'ok'", 120)
    b = page.evaluate("E.conv?.id")
    a_viva = page.evaluate(f"E.activos['{a}']")
    check("B responde mientras A trabaja", b_ok and b != a, f"A sigue: {a_viva}")
    check("A sigue trabajando tras terminar B", a_viva in ("trabajando", "permiso"))

    # ---------- 2. Recargar durante A y volver a ella ----------
    page.reload()
    page.wait_for_selector("#lista-conv li[data-id]")
    esperar(page, f"!!document.querySelector('#lista-conv li[data-id=\"{a}\"] .insignia.trabajando')", 15)
    check("tras recargar, A sigue marcada como trabajando en la lista",
          page.evaluate(f"!!document.querySelector('#lista-conv li[data-id=\"{a}\"] .insignia')"))
    page.click(f"#lista-conv li[data-id='{a}']")
    ok = esperar(page, "!!E.enCurso && E.enCurso.cont.children.length > 0", 15)
    check("al abrir A se rehace su respuesta en curso con los eventos repetidos", ok)
    fin_a = esperar(page, "!E.enCurso && E.conv.mensajes.at(-1)?.rol === 'asistente' && E.conv.mensajes.at(-1)?.estado !== 'en_curso'", 150)
    ca = conv_json(a)
    ult = ca["mensajes"][-1]
    check("A termina completa tras la recarga", fin_a and ult["estado"] == "ok" and "hecho A" in ult.get("texto", ""),
          f"estado={ult['estado']} texto={ult.get('texto', '')[-60:]!r}")
    check("modelo elegido guardado en la conversación", ca.get("modelo") == "haiku", ca.get("modelo"))
    tam_a2 = (DATOS / "conversaciones" / f"{a}.json").stat().st_size  # una orden Bash larga no emite eventos: se mide el turno entero
    check("el JSON de A se guardó en segundo plano hasta el final", tam_a2 > tam_a1, f"{tam_a1} → {tam_a2} bytes")

    # ---------- 3. Permiso (pregunta) en segundo plano ----------
    page.keyboard.press("Control+n")
    enviar(page, "Usa la herramienta AskUserQuestion para preguntarme si prefiero «Rojo» o «Azul» (dos opciones). "
                 "Cuando conteste, responde solo con el color elegido.")
    esperar(page, "!!E.conv", 10)
    c = page.evaluate("E.conv.id")
    time.sleep(1)
    page.keyboard.press("Control+n")
    ok = esperar(page, f"!!document.querySelector('#lista-conv li[data-id=\"{c}\"] .insignia.permiso')", 120)
    check("la pregunta de C en segundo plano marca su insignia de permiso", ok)
    page.click(f"#lista-conv li[data-id='{c}']")
    ok = esperar(page, "!!document.querySelector('#mensajes .permiso.pregunta')", 15)
    check("al abrir C aparece la tarjeta de la pregunta", ok)
    if ok:
        page.click("#mensajes .permiso.pregunta label.opcion >> nth=1")
        page.click("#mensajes .permiso.pregunta [data-r=si]")
        fin_c = esperar(page, "!E.enCurso && E.conv.mensajes.at(-1)?.estado === 'ok'", 120)
        ult = conv_json(c)["mensajes"][-1]
        check("C continúa y termina tras responder", fin_c and "azul" in ult.get("texto", "").lower(), repr(ult.get("texto", "")[-60:]))

    # ---------- 4. Cola por encima del tope ----------
    st, _ = ajustes(page, {"paralelo": 1})
    check("ajuste paralelo=1 aceptado", st == 200, str(st))
    page.keyboard.press("Control+n")
    enviar(page, LARGO.format(n=12, x="E"))
    esperar(page, "!!E.conv", 10)
    e = page.evaluate("E.conv.id")
    esperar(page, f"E.activos['{e}'] === 'trabajando'", 60)
    page.keyboard.press("Control+n")
    enviar(page, "Responde solo con la palabra: hola F")
    ok = esperar(page, "E.conv && E.activos[E.conv.id] === 'cola'", 15)
    f_id = page.evaluate("E.conv?.id")
    fase = page.evaluate("E.enCurso?.fase.textContent || ''")
    check("F queda en cola visible por encima del tope", ok and "cola" in fase.lower(), repr(fase))
    check("insignia de cola en la lista",
          esperar(page, f"!!document.querySelector('#lista-conv li[data-id=\"{f_id}\"] .insignia.cola')", 10))
    fin_f = esperar(page, "!E.enCurso && E.conv.mensajes.at(-1)?.estado === 'ok'", 180)
    ce, cf = conv_json(e)["mensajes"][-1], conv_json(f_id)["mensajes"][-1]
    check("E y F terminan sin error (F tras salir de la cola)", fin_f and ce["estado"] == "ok" and cf["estado"] == "ok",
          f"E={ce['estado']} F={cf['estado']}")
    st, _ = ajustes(page, {"paralelo": 4})
    check("ajuste paralelo=4 guardado para la prueba de reinicio", st == 200)
    page.screenshot(path=str(SALIDA.with_suffix(".png")))
    check("sin errores de JavaScript en todo el recorrido", not errores, "; ".join(errores[:3]))
    nav.close()

log(f"RESUMEN {sum(resultados)}/{len(resultados)} correctas")
log("FIN")

