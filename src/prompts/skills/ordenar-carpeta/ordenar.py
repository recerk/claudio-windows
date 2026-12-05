#!/usr/bin/env python3
"""Inventario, aplicación y deshacer para reorganizar una carpeta de proyectos.

  ordenar.py inventario CARPETA            -> JSON con entradas, familias de versiones y anclajes
  ordenar.py aplicar PLAN.json [--ejecutar] -> valida el plan (simulación); con --ejecutar mueve
  ordenar.py deshacer CARPETA [--registro R] [--ejecutar]

Solo mueve (os.rename dentro del mismo sistema de archivos). Nunca borra ni modifica contenido.
Cada ejecución deja un registro en CARPETA/.ordenar/ que permite deshacerla.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

HOME = Path.home()
MARCADORES = ["ESTADO.md", "DECISIONES.md", "CLAUDE.md", "README.md", "README", ".git", "package.json",
              "pyproject.toml", "requirements.txt", "setup.py", "Cargo.toml", "go.mod", "CMakeLists.txt",
              "Makefile", "docker-compose.yml", "Dockerfile", "platformio.ini", "app.py", "main.py"]
NO_RECORRER = {".git", "node_modules", "__pycache__", ".venv", "venv", "build", "dist", ".cache", "target"}
TEXTO = {".md", ".txt", ".py", ".sh", ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".service",
         ".desktop", ".js", ".ts", ".html", ".css", ".env", ".bash", ""}
MAX_ARCHIVOS_ENTRADA = 20000      # recorrido por entrada para tamaño/fechas
MAX_ARCHIVOS_CRUCE = 30000        # archivos de texto revisados para referencias cruzadas
MAX_BYTES_TEXTO = 200_000
LIMITE = r"(?=$|[/\s\"'`:;,)\]])"   # fin de ruta: que /a/minijade no case con /a/minijade-proyectos
RUIDO = re.compile(r"(^|[-_. ])(v?\d+([._]\d+)*|copia|copy|old|viejo|vieja|antiguo|backup|bak|final|nuevo|nueva|"
                   r"new|tmp|test|prueba|\(\d+\)|\d{4}-?\d{2}-?\d{2})(?=$|[-_. ])", re.I)


def recorrer(p: Path, limite: int):
    """Tamaño, nº de archivos, última modificación y extensiones; corta en `limite` archivos."""
    tam = n = 0
    ultima = p.stat().st_mtime
    ext = Counter()
    pila = [p]
    while pila:
        d = pila.pop()
        try:
            it = list(os.scandir(d))
        except PermissionError:
            continue
        for e in it:
            if e.is_symlink():
                continue
            if e.is_dir():
                if e.name not in NO_RECORRER:
                    pila.append(e.path)
                continue
            st = e.stat()
            tam += st.st_size
            n += 1
            ultima = max(ultima, st.st_mtime)
            ext[Path(e.name).suffix.lower() or "(sin ext)"] += 1
            if n >= limite:
                return tam, n, ultima, ext, True
    return tam, n, ultima, ext, False


def resumen_doc(p: Path):
    for nombre in ("ESTADO.md", "README.md", "CLAUDE.md", "README"):
        f = p / nombre
        if f.is_file():
            lineas = [l.strip() for l in f.read_text(errors="replace").splitlines() if l.strip()][:4]
            return f"{nombre}: " + " | ".join(lineas)[:300]
    return None


def familia(nombre: str):
    base = Path(nombre).stem if "." in nombre[1:] else nombre
    limpio = RUIDO.sub("", base.lower())
    return re.sub(r"[-_. ]+", "-", limpio).strip("-") or base.lower()


def archivos_config():
    """Archivos del sistema/usuario que, si citan una ruta, la anclan (moverla rompería algo)."""
    res = []
    escritorio = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True).stdout.strip()
    patrones = [(HOME / ".config/systemd/user", "*.service"), (HOME / ".config/systemd/user", "*.timer"),
                (HOME / ".config/autostart", "*.desktop"), (HOME / ".local/share/applications", "*.desktop"),
                (HOME / ".local/bin", "*"), (HOME / ".claude/agents", "*.md"), (HOME / ".claude/skills", "*/SKILL.md")]
    if escritorio:
        patrones.append((Path(escritorio), "*.desktop"))
    for d, pat in patrones:
        if d.is_dir():
            res += [f for f in d.glob(pat) if f.is_file() and f.stat().st_size < MAX_BYTES_TEXTO]
    for f in (HOME / ".claude/CLAUDE.md", HOME / ".claude/settings.json", HOME / ".bashrc", HOME / ".profile"):
        if f.is_file():
            res.append(f)
    return res


def anclajes(base: Path, nombres):
    """nombre -> lista de motivos 'duros' (servicios, lanzadores, procesos, cron, CLAUDE.md...)."""
    rutas = {n: str(base / n) for n in nombres}
    out = defaultdict(list)

    def citar(texto, origen):
        for n, r in rutas.items():
            if re.search(re.escape(r) + LIMITE, texto):
                out[n].append(origen)

    for f in archivos_config():
        try:
            citar(f.read_text(errors="replace"), str(f).replace(str(HOME), "~"))
        except (OSError, UnicodeError):
            pass
    cron = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    if cron.returncode == 0:
        citar(cron.stdout, "crontab")
    raiz_claude = base / "CLAUDE.md"
    if raiz_claude.is_file():
        citar(raiz_claude.read_text(errors="replace"), str(raiz_claude))
    uid = os.getuid()
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != uid:
                continue
            cwd = os.readlink(proc / "cwd")
            cmd = (proc / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except (OSError, PermissionError):
            continue
        exe = cmd.split(" ")[0].rsplit("/", 1)[-1]
        for n, r in rutas.items():
            if cwd == r or cwd.startswith(r + "/") or (r + "/") in cmd or cmd.endswith(r):
                out[n].append(f"proceso en marcha {proc.name} ({exe})")
    return {n: sorted(set(v)) for n, v in out.items()}


def referencias_cruzadas(base: Path, nombres):
    """Entradas que citan por ruta absoluta a otra entrada (se rompería si solo se mueve una)."""
    rutas = {n: re.compile(re.escape(str(base / n)) + LIMITE) for n in nombres}
    cruces = defaultdict(set)
    vistos = 0
    truncado = False
    for n in nombres:
        p = base / n
        if not p.is_dir():
            continue
        pila = [p]
        while pila and not truncado:
            d = pila.pop()
            try:
                it = list(os.scandir(d))
            except PermissionError:
                continue
            for e in it:
                if e.is_symlink():
                    continue
                if e.is_dir():
                    if e.name not in NO_RECORRER:
                        pila.append(e.path)
                    continue
                if Path(e.name).suffix.lower() not in TEXTO or e.stat().st_size > MAX_BYTES_TEXTO:
                    continue
                vistos += 1
                if vistos > MAX_ARCHIVOS_CRUCE:
                    truncado = True
                    break
                try:
                    t = Path(e.path).read_text(errors="replace")
                except OSError:
                    continue
                for otro, r in rutas.items():
                    if otro != n and r.search(t):
                        cruces[n].add(otro)
    return {n: sorted(v) for n, v in cruces.items()}, truncado


def inventario(carpeta: str):
    base = Path(carpeta).resolve()
    if not base.is_dir():
        sys.exit(f"No es una carpeta: {base}")
    entradas = []
    nombres = sorted(x.name for x in base.iterdir() if not x.name.startswith("."))
    for nombre in nombres:
        p = base / nombre
        if p.is_symlink():
            entradas.append({"nombre": nombre, "tipo": "enlace", "apunta_a": os.readlink(p)})
            continue
        if p.is_file():
            st = p.stat()
            entradas.append({"nombre": nombre, "tipo": "archivo", "mb": round(st.st_size / 1e6, 2),
                             "modificado": time.strftime("%Y-%m-%d", time.localtime(st.st_mtime))})
            continue
        tam, n, ultima, ext, corto = recorrer(p, MAX_ARCHIVOS_ENTRADA)
        entradas.append({
            "nombre": nombre, "tipo": "carpeta", "mb": round(tam / 1e6, 1), "archivos": n,
            "recuento_parcial": corto,
            "modificado": time.strftime("%Y-%m-%d", time.localtime(ultima)),
            "marcadores": [m for m in MARCADORES if (p / m).exists()],
            "extensiones": dict(ext.most_common(6)),
            "subcarpetas": sorted(x.name for x in p.iterdir() if x.is_dir() and not x.name.startswith("."))[:15],
            "resumen": resumen_doc(p),
        })
    fam = defaultdict(list)
    for e in entradas:
        fam[familia(e["nombre"])].append(e["nombre"])
    prefijos = defaultdict(list)
    for e in entradas:
        prefijos[re.split(r"[-_. ]", e["nombre"].lower())[0]].append(e["nombre"])
    firmas = defaultdict(list)
    for e in entradas:
        if e["tipo"] == "carpeta" and e["mb"] >= 1:   # en carpetas pequeñas la firma coincide por azar
            firmas[(e["mb"], e["archivos"])].append(e["nombre"])
    cruces, truncado = referencias_cruzadas(base, nombres)
    return {
        "base": str(base),
        "dispositivo": base.stat().st_dev,
        "entradas": entradas,
        "familias_por_nombre": {k: v for k, v in fam.items() if len(v) > 1},
        "comparten_prefijo": {k: v for k, v in prefijos.items() if len(v) > 1},
        "posibles_duplicados": [v for v in firmas.values() if len(v) > 1],
        "anclados": anclajes(base, nombres),
        "referencias_cruzadas": cruces,
        "referencias_cruzadas_parcial": truncado,
        "registros_previos": sorted(x.name for x in (base / ".ordenar").glob("registro-*.json"))
        if (base / ".ordenar").is_dir() else [],
    }


# ---------- aplicar / deshacer ----------

def relativa_valida(base: Path, rel: str):
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        raise ValueError(f"ruta no válida (debe ser relativa a la base, sin '..'): {rel!r}")
    return base / rel


def validar(plan):
    base = Path(plan["base"]).resolve()
    if not base.is_dir():
        raise ValueError(f"la base no existe: {base}")
    movs = plan.get("movimientos") or []
    if not movs:
        raise ValueError("el plan no tiene movimientos")
    anc = anclajes(base, sorted(x.name for x in base.iterdir() if not x.name.startswith(".")))
    errores, destinos, origenes = [], set(), set()
    for m in movs:
        try:
            o = relativa_valida(base, m["origen"])
            d = relativa_valida(base, m["destino"])
        except (KeyError, ValueError) as ex:
            errores.append(str(ex))
            continue
        cab = Path(m["origen"]).parts[0]
        if not o.exists() and not o.is_symlink():
            errores.append(f"no existe el origen: {m['origen']}")
        elif cab in anc and not m.get("forzar_anclado"):
            errores.append(f"{m['origen']} está anclado ({'; '.join(anc[cab])}): no se mueve")
        elif o.lstat().st_dev != base.stat().st_dev:
            errores.append(f"{m['origen']} está en otro sistema de archivos")
        if d.exists() or d.is_symlink():
            errores.append(f"el destino ya existe: {m['destino']}")
        if m["destino"] in destinos:
            errores.append(f"destino repetido en el plan: {m['destino']}")
        if m["origen"] in origenes:
            errores.append(f"origen repetido en el plan: {m['origen']}")
        if Path(m["destino"]).parts[:len(Path(m["origen"]).parts)] == Path(m["origen"]).parts:
            errores.append(f"no se puede mover {m['origen']} dentro de sí misma")
        destinos.add(m["destino"])
        origenes.add(m["origen"])
    # un destino no puede caer dentro de un origen que también se mueve
    for dd in destinos:
        for oo in origenes:
            if Path(dd).parts[:len(Path(oo).parts)] == Path(oo).parts:
                errores.append(f"el destino {dd} queda dentro de {oo}, que también se mueve")
    return base, movs, errores


def guardar(f: Path, datos):
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=2))
    os.replace(tmp, f)


def aplicar(plan_f: str, ejecutar: bool):
    plan = json.loads(Path(plan_f).read_text())
    base, movs, errores = validar(plan)
    if errores:
        print("PLAN RECHAZADO:")
        for e in errores:
            print("  -", e)
        sys.exit(2)
    nuevas = sorted({str(Path(m["destino"]).parent) for m in movs if str(Path(m["destino"]).parent) != "."
                     and not (base / Path(m["destino"]).parent).exists()})
    print(f"Plan válido: {len(movs)} movimientos en {base}")
    for c in nuevas:
        print(f"  + carpeta nueva  {c}/")
    for m in movs:
        print(f"  {m['origen']}  ->  {m['destino']}")
    if not ejecutar:
        print("SIMULACIÓN: no se ha movido nada (añade --ejecutar).")
        return
    reg_dir = base / ".ordenar"
    reg_dir.mkdir(exist_ok=True)
    reg_f = reg_dir / f"registro-{time.strftime('%Y%m%d-%H%M%S')}.json"
    reg = {"base": str(base), "inicio": time.strftime("%Y-%m-%d %H:%M:%S"), "estado": "en_curso",
           "carpetas_creadas": [], "hechos": [], "plan": str(Path(plan_f).resolve())}
    guardar(reg_f, reg)
    for m in movs:
        o, d = base / m["origen"], base / m["destino"]
        faltan = []
        p = d.parent
        while not p.exists():
            faltan.append(p)
            p = p.parent
        for c in reversed(faltan):
            c.mkdir()
            reg["carpetas_creadas"].append(str(c.relative_to(base)))
        guardar(reg_f, reg)
        try:
            os.rename(o, d)
        except OSError as ex:
            reg["estado"] = "fallo"
            reg["error"] = f"{m['origen']} -> {m['destino']}: {ex}"
            guardar(reg_f, reg)
            print(f"FALLO en {m['origen']} -> {m['destino']}: {ex}")
            print(f"Hechos {len(reg['hechos'])} de {len(movs)}. Registro: {reg_f} (se puede deshacer).")
            sys.exit(1)
        reg["hechos"].append(m)
        guardar(reg_f, reg)
    reg["estado"] = "hecho"
    reg["fin"] = time.strftime("%Y-%m-%d %H:%M:%S")
    guardar(reg_f, reg)
    perdidos = [m["destino"] for m in movs if not (base / m["destino"]).exists()]
    if perdidos:
        print("COMPROBACIÓN FALLIDA, no existen:", perdidos)
        sys.exit(1)
    print(f"HECHO: {len(movs)} movimientos comprobados. Registro: {reg_f}")


def deshacer(carpeta: str, registro: str | None, ejecutar: bool):
    base = Path(carpeta).resolve()
    regs = sorted((base / ".ordenar").glob("registro-*.json"))
    if registro:
        reg_f = base / ".ordenar" / registro
    else:
        cand = [r for r in regs if json.loads(r.read_text())["estado"] != "deshecho"]
        if not cand:
            sys.exit("No hay ningún registro pendiente de deshacer.")
        reg_f = cand[-1]
    reg = json.loads(reg_f.read_text())
    if reg["estado"] == "deshecho":
        sys.exit(f"{reg_f.name} ya está deshecho.")
    errores = []
    for m in reg["hechos"]:
        if not (base / m["destino"]).exists():
            errores.append(f"ya no existe {m['destino']}")
        if (base / m["origen"]).exists():
            errores.append(f"el sitio original {m['origen']} está ocupado")
    if errores:
        print("NO SE PUEDE DESHACER:")
        for e in errores:
            print("  -", e)
        sys.exit(2)
    print(f"Deshacer {reg_f.name} ({reg['inicio']}): {len(reg['hechos'])} movimientos")
    for m in reversed(reg["hechos"]):
        print(f"  {m['destino']}  ->  {m['origen']}")
    if not ejecutar:
        print("SIMULACIÓN: no se ha movido nada (añade --ejecutar).")
        return
    for m in reversed(reg["hechos"]):
        os.rename(base / m["destino"], base / m["origen"])
    quedan = []
    for c in reversed(reg["carpetas_creadas"]):
        p = base / c
        if p.is_dir() and not any(p.iterdir()):
            p.rmdir()
        elif p.exists():
            quedan.append(c)
    reg["estado"] = "deshecho"
    reg["deshecho"] = time.strftime("%Y-%m-%d %H:%M:%S")
    guardar(reg_f, reg)
    print("DESHECHO." + (f" Carpetas creadas que no estaban vacías y se conservan: {quedan}" if quedan else ""))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="orden", required=True)
    a = sub.add_parser("inventario")
    a.add_argument("carpeta")
    b = sub.add_parser("aplicar")
    b.add_argument("plan")
    b.add_argument("--ejecutar", action="store_true")
    c = sub.add_parser("deshacer")
    c.add_argument("carpeta")
    c.add_argument("--registro")
    c.add_argument("--ejecutar", action="store_true")
    args = ap.parse_args()
    if args.orden == "inventario":
        print(json.dumps(inventario(args.carpeta), ensure_ascii=False, indent=1))
    elif args.orden == "aplicar":
        aplicar(args.plan, args.ejecutar)
    else:
        deshacer(args.carpeta, args.registro, args.ejecutar)


if __name__ == "__main__":
    main()
