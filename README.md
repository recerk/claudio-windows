# ClaudioUI for Windows

**English** · [Español](README.es.md)

A Windows desktop interface for golosw's **[Claudio](https://github.com/golosw/Claudio)** kit, an assistant built on Claude Code with rules, memory, agents and skills. This port packages the interface as an `.exe` and adds an installer that sets everything up without administrator rights.

The interface itself is in Spanish, like the kit.

- **Bundled kit version:** v3.6 (see [`KIT_VERSION`](KIT_VERSION)).
- **Parallel conversations:** several conversations can work at the same time, each with its own Claude Code process. You can set the limit in Settings ("Conversaciones en paralelo"); otherwise it is worked out from free memory.
- The kit and Claude Code update from within the interface. The interface itself updates when you install a new release from this repository.

## Install

1. From [Releases](../../releases), download **`Claudio-instalador-<version>.exe`**. There is also **`ClaudioUI-<version>-portable.zip`**, which contains only the interface, with no installer.
2. Run it. It installs for your user only and does not ask for administrator rights. It installs:
   - ClaudioUI;
   - the kit;
   - Claude Code, downloaded from the official source and checked against its checksum.
3. Open **ClaudioUI** from the Start menu, sign in with your Claude account and follow the setup interview.

To verify a download, compare its SHA256 hash with `SHA256SUMS.txt`:

```powershell
Get-FileHash .\Claudio-instalador-<version>.exe
```

### SmartScreen warning

The program **is not code-signed**. The first time you run it, Windows SmartScreen will show "Windows protected your PC". To continue, click **More info**, then **Run anyway**.

If you would rather not do that, build it yourself (see below). Every release is built by GitHub Actions from this source, and the build log is public.

### Requirements

- Windows 10 or 11, 64-bit.
- A Claude account with Claude Code access (Pro, Max, Team or Enterprise) or an API key.
- Microsoft Edge or Google Chrome. The interface opens in a browser app window.

## Build

You need Python 3.13 and [NSIS](https://nsis.sourceforge.io/) (`winget install NSIS.NSIS`). NSIS is only needed for the installer.

```powershell
py -3.13 -m venv venv
venv\Scripts\python -m pip install -r src\requirements.txt pyinstaller==6.22.3
# the installer bundles the kit: download it into src\descargas\kit\<version>
.\src\compilar_exe.ps1                 # dist\ClaudioUI\ClaudioUI.exe + dist\Claudio-instalador-<date>.exe
.\src\compilar_exe.ps1 -SoloExe        # just the .exe, no NSIS or kit needed
```

The [`.github/workflows/release.yml`](.github/workflows/release.yml) workflow does the same when you push a `v*` tag. It downloads the kit named in `KIT_VERSION`, builds everything and creates a draft release with the installer, the portable zip and `SHA256SUMS.txt`.

## Tests

```powershell
venv\Scripts\python pruebas\prueba_escritura_concurrente.py   # atomic conversation writes from several threads
venv\Scripts\python pruebas\prueba_paralelo_ui.py <url> <data_folder> <output.txt>   # parallel conversations against the real interface
```

The second test needs Playwright (`pip install playwright`) and a ClaudioUI instance started with `CLAUDIO_DATOS` pointing to a test folder. It uses the real Claude Code, so you must be signed in, and it uses up some of your account's usage.

## Privacy

ClaudioUI listens only on `127.0.0.1` and checks the `Host` and `Origin` headers, including on the WebSocket. It stores your conversations in your local data folder (`%APPDATA%\Claudio UI`). It sends nothing anywhere apart from what Claude Code itself does with your account.

## Credits and license

- The Claudio kit and its original design are by **[golosw](https://github.com/golosw/Claudio)** (MIT).
- The Windows port, packaging and installer are by **recerk**.
- Licensed under [MIT](LICENSE).

This project is not affiliated with Anthropic. Claude and Claude Code are trademarks of Anthropic.
