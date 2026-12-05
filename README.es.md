# ClaudioUI para Windows

[English](README.md) · **Español**

Interfaz de escritorio para Windows del kit **[Claudio](https://github.com/golosw/Claudio)** de golosw: un asistente sobre Claude Code con reglas, memoria, agentes y skills. Esta versión empaqueta la interfaz como un `.exe` y añade un instalador que deja todo listo sin permisos de administrador.

- **Versión del kit incluida:** v3.6 (ver [`KIT_VERSION`](KIT_VERSION)).
- **Conversaciones en paralelo:** varias conversaciones pueden trabajar a la vez, cada una con su propio proceso de Claude Code. El tope se fija en Ajustes («Conversaciones en paralelo») o se calcula solo según la memoria libre.
- El kit y Claude Code se actualizan desde la propia interfaz; la interfaz se actualiza instalando una versión nueva de este repositorio.

## Instalación

1. En [Releases](../../releases), descarga **`Claudio-instalador-<versión>.exe`**. También está **`ClaudioUI-<versión>-portable.zip`**, que trae solo la interfaz, sin instalador.
2. Ejecútalo. Se instala solo para tu usuario y no pide administrador. Instala:
   - ClaudioUI;
   - el kit;
   - Claude Code, que se descarga de la fuente oficial y se verifica por su suma de comprobación.
3. Abre **ClaudioUI** desde el menú Inicio, inicia sesión con tu cuenta de Claude y sigue la entrevista inicial.

Para comprobar la descarga, compara su SHA256 con `SHA256SUMS.txt`:

```powershell
Get-FileHash .\Claudio-instalador-<versión>.exe
```

### Aviso de SmartScreen

El programa **no está firmado** con un certificado de firma de código, así que la primera vez Windows SmartScreen mostrará «Windows protegió su PC». Para continuar, pulsa **Más información** y después **Ejecutar de todas formas**.

Si prefieres no hacerlo, compílalo tú mismo desde el código (ver más abajo). Cada Release se compila en GitHub Actions a partir de este código, y el registro de la compilación es público.

### Requisitos

- Windows 10 u 11 de 64 bits.
- Una cuenta de Claude con acceso a Claude Code (Pro, Max, Team o Enterprise) o una clave de API.
- Microsoft Edge o Google Chrome. La interfaz se abre en una ventana de aplicación del navegador.

## Compilar

Necesitas Python 3.13 y [NSIS](https://nsis.sourceforge.io/) (`winget install NSIS.NSIS`). NSIS solo hace falta para el instalador.

```powershell
py -3.13 -m venv venv
venv\Scripts\python -m pip install -r src\requirements.txt pyinstaller==6.22.3
# el instalador lleva dentro el kit: descárgalo en src\descargas\kit\<versión>
.\src\compilar_exe.ps1                 # dist\ClaudioUI\ClaudioUI.exe + dist\Claudio-instalador-<fecha>.exe
.\src\compilar_exe.ps1 -SoloExe        # solo el .exe, sin NSIS ni kit
```

El flujo [`.github/workflows/release.yml`](.github/workflows/release.yml) hace lo mismo al subir una etiqueta `v*`: descarga el kit de `KIT_VERSION`, compila y crea una Release en borrador con el instalador, el zip portable y `SHA256SUMS.txt`.

## Pruebas

```powershell
venv\Scripts\python pruebas\prueba_escritura_concurrente.py   # escritura atómica de conversaciones con varios hilos
venv\Scripts\python pruebas\prueba_paralelo_ui.py <url> <carpeta_datos> <salida.txt>   # conversaciones en paralelo contra la interfaz real
```

La segunda prueba necesita Playwright (`pip install playwright`) y una instancia de ClaudioUI arrancada con `CLAUDIO_DATOS` apuntando a una carpeta de pruebas. Usa Claude Code de verdad, así que necesita una sesión iniciada y consume uso de tu cuenta.

## Privacidad

ClaudioUI escucha solo en `127.0.0.1`, valida las cabeceras `Host` y `Origin` (también en el WebSocket) y guarda las conversaciones en tu carpeta de datos local (`%APPDATA%\Claudio UI`). No envía nada a ningún sitio salvo lo que hace Claude Code con tu cuenta.

## Créditos y licencia

- El kit Claudio y su diseño original son de **[golosw](https://github.com/golosw/Claudio)** (MIT).
- La adaptación a Windows, el empaquetado y el instalador son de **recerk**.
- Licencia [MIT](LICENSE).

Este proyecto no está afiliado a Anthropic. Claude y Claude Code son marcas de Anthropic.
