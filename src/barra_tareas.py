"""Agrupa la ventana de Edge (--app) de Claudio UI con el icono de Claudio UI en la barra de tareas de Windows.

Sin esto, Windows ve dos aplicaciones distintas: el acceso directo/anclado de ClaudioUI.exe (que no tiene ventana) y la
ventana de msedge.exe, y muestra dos iconos. Solución: misma AppUserModelID en la ventana y en los accesos directos.
Todo con ctypes (sin dependencias). Cualquier fallo se devuelve/lanza: el llamador decide qué registrar.
"""
import ctypes
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

AUMID = "Claudio.ClaudioUI"
_PSGUID = "{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"  # System.AppUserModel.*
_PID_RELAUNCH_CMD, _PID_RELAUNCH_ICON, _PID_RELAUNCH_NAME, _PID_ID = 2, 3, 4, 5
VT_LPWSTR = 31


class GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("p", ctypes.c_void_p), ("p2", ctypes.c_void_p)]


def _guid(s):
    g = GUID()
    if ctypes.windll.ole32.CLSIDFromString(s, ctypes.byref(g)) != 0:
        raise OSError(f"GUID no válido: {s}")
    return g


def _clave(pid):
    return PROPERTYKEY(_guid(_PSGUID), pid)


def _metodo(obj, indice, *tipos):
    tabla = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *tipos)(tabla[indice])


def _liberar(obj):
    _metodo(obj, 2)(obj)


def _poner(almacen, pid, texto):
    buf = ctypes.create_unicode_buffer(texto)
    pv = PROPVARIANT(VT_LPWSTR, 0, 0, 0, ctypes.cast(buf, ctypes.c_void_p), 0)
    clave = _clave(pid)
    _metodo(almacen, 6, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(almacen, ctypes.byref(clave), ctypes.byref(pv))


def _leer(almacen, pid):
    pv = PROPVARIANT()
    clave = _clave(pid)
    _metodo(almacen, 5, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(almacen, ctypes.byref(clave), ctypes.byref(pv))
    if pv.vt != VT_LPWSTR or not pv.p:
        return None
    texto = ctypes.wstring_at(pv.p)
    ctypes.windll.ole32.PropVariantClear(ctypes.byref(pv))
    return texto


def _almacen_ventana(hwnd):
    ps = ctypes.c_void_p()
    iid = _guid("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")  # IPropertyStore
    ctypes.windll.shell32.SHGetPropertyStoreForWindow.argtypes = [wintypes.HWND, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
    hr = ctypes.windll.shell32.SHGetPropertyStoreForWindow(hwnd, ctypes.byref(iid), ctypes.byref(ps))
    if hr != 0:
        raise OSError(f"SHGetPropertyStoreForWindow falló (0x{hr & 0xFFFFFFFF:08X})")
    return ps


def marcar_ventana(hwnd, exe=None, icono=None):
    """AppUserModelID de la ventana (y, si se pasan, cómo relanzarla). Devuelve el ID leído de vuelta."""
    ps = _almacen_ventana(hwnd)
    try:
        if exe:  # estas tres propiedades solo valen si van con el ID
            _poner(ps, _PID_RELAUNCH_CMD, f'"{exe}"')
            _poner(ps, _PID_RELAUNCH_NAME, "Claudio UI")
            if icono:
                _poner(ps, _PID_RELAUNCH_ICON, f"{icono},0")
        _poner(ps, _PID_ID, AUMID)
        return _leer(ps, _PID_ID)
    finally:
        _liberar(ps)


def ventanas_de(pids):
    """Ventanas visibles con título de Edge/Chrome que pertenecen a esos procesos."""
    res = []
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    u = ctypes.windll.user32

    def cb(hwnd, _):
        if not u.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in pids:
            return True
        clase = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(hwnd, clase, 64)
        if clase.value == "Chrome_WidgetWin_1" and u.GetWindowTextLengthW(hwnd) > 0:
            res.append(hwnd)
        return True
    u.EnumWindows(EnumProc(cb), 0)
    return res


def marcar_ventanas_del_perfil(perfil, espera=30):
    """Espera a que aparezca la ventana del perfil dado y la marca. Devuelve cuántas marcó (0 = no apareció)."""
    import psutil
    ctypes.windll.ole32.CoInitialize(None)
    exe = sys.executable if getattr(sys, "frozen", False) else None
    icono = None
    if exe:
        ico = Path(exe).parent / "claudio.ico"
        icono = str(ico) if ico.exists() else None
    ya = set()
    fin = time.time() + espera
    while time.time() < fin:
        pids = set()
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            if (p.info["name"] or "").lower() in ("msedge.exe", "chrome.exe") and any(str(perfil) in a for a in (p.info["cmdline"] or [])):
                pids.add(p.info["pid"])
        for h in ventanas_de(pids):
            if h not in ya:
                marcar_ventana(h, exe, icono)
                ya.add(h)
        if ya:
            return len(ya)
        time.sleep(0.5)
    return 0


def _carpetas_de_accesos():
    app = Path(os.environ.get("APPDATA", ""))
    # El escritorio puede estar redirigido a OneDrive: se resuelve con la API, no con "~\Desktop".
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) != 0:  # CSIDL_DESKTOPDIRECTORY
        raise OSError("No se pudo resolver la carpeta Escritorio")
    return [Path(buf.value),
            app / r"Microsoft\Windows\Start Menu\Programs",
            app / r"Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar"]


def marcar_acceso(lnk):
    """Pone la AppUserModelID a un .lnk existente. Devuelve el ID leído de vuelta."""
    ole = ctypes.windll.ole32
    ole.CoInitialize(None)
    clsid, iid = _guid("{00021401-0000-0000-C000-000000000046}"), _guid("{000214F9-0000-0000-C000-000000000046}")
    enlace = ctypes.c_void_p()
    hr = ole.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(enlace))
    if hr != 0:
        raise OSError(f"CoCreateInstance(ShellLink) falló (0x{hr & 0xFFFFFFFF:08X})")
    try:
        def consulta(guid):
            out = ctypes.c_void_p()
            g = _guid(guid)
            _metodo(enlace, 0, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))(enlace, ctypes.byref(g), ctypes.byref(out))
            return out
        fichero = consulta("{0000010B-0000-0000-C000-000000000046}")  # IPersistFile
        almacen = consulta("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")  # IPropertyStore
        try:
            _metodo(fichero, 5, wintypes.LPCWSTR, wintypes.DWORD)(fichero, str(lnk), 2)  # Load, STGM_READWRITE
            _poner(almacen, _PID_ID, AUMID)
            _metodo(almacen, 7)(almacen)  # Commit
            _metodo(fichero, 6, wintypes.LPCWSTR, wintypes.BOOL)(fichero, str(lnk), True)  # Save
            return _leer(almacen, _PID_ID)
        finally:
            _liberar(fichero)
            _liberar(almacen)
    finally:
        _liberar(enlace)


def marcar_accesos_de(exe):
    """Marca todos los accesos directos (escritorio, menú Inicio, barra de tareas) que apuntan a exe. Devuelve {ruta: id}."""
    import subprocess
    ps = ("$s=New-Object -ComObject WScript.Shell;"
          "foreach($d in $env:CLAUDIO_CARPETAS -split '\\|'){ if(Test-Path -LiteralPath $d){ "
          "Get-ChildItem -LiteralPath $d -Filter *.lnk -Recurse | % { "
          "if($s.CreateShortcut($_.FullName).TargetPath -ieq $env:CLAUDIO_EXE){ $_.FullName } } } }")
    carpetas = "|".join(str(c) for c in _carpetas_de_accesos())
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "CLAUDIO_EXE": str(exe), "CLAUDIO_CARPETAS": carpetas},
                       creationflags=subprocess.CREATE_NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(f"No se pudieron listar los accesos directos: {r.stderr.strip()[:300]}")
    return {l: marcar_acceso(l) for l in r.stdout.splitlines() if l.strip()}
