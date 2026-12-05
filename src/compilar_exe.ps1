# Compila ClaudioUI.exe (PyInstaller) y el instalador (NSIS) en Windows. Equivale a compilar_exe.sh (Wine/Linux).
#   .\compilar_exe.ps1               -> exe + instalador  (dist\Claudio-instalador-AAAA.MM.DD.exe)
#   .\compilar_exe.ps1 -SoloExe      -> solo dist\ClaudioUI\ClaudioUI.exe (no necesita NSIS)
# Lanzar desacoplado: Start-Process powershell -ArgumentList '-File','compilar_exe.ps1' ; esperar a compilar.fin NUEVO.
# Log: compilar.log (lo escribe quien lo lanza). Marca de éxito: compilar.fin (se borra al empezar).
param(
    [switch]$SoloExe,
    [string]$Version = (Get-Date -Format 'yyyy.MM.dd'),
    [string]$Venv = (Join-Path $PSScriptRoot '..\venv')   # venv con requirements.txt + pyinstaller
)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
Remove-Item compilar.fin -ErrorAction SilentlyContinue

$py = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path $py)) { throw "No existe el venv de compilación: $py (ver README, apartado «Compilar»)" }

function Invoke-Paso([string]$nombre, [scriptblock]$orden) {
    Write-Host "== $nombre"
    & $orden
    if ($LASTEXITCODE -ne 0) { throw "$nombre falló (código $LASTEXITCODE)" }
}

foreach ($d in 'build', 'dist') {   # solo dentro de esta carpeta
    $ruta = Join-Path $PSScriptRoot $d
    if (Test-Path $ruta) { Remove-Item $ruta -Recurse -Force }
}

Invoke-Paso 'PyInstaller' {
    & $py -m PyInstaller --noconfirm --windowed --name ClaudioUI --icon instalador/claudio.ico `
        --add-data 'static;static' --add-data 'prompts;prompts' --add-data 'comandos-ayuda.json;.' `
        --collect-data certifi --collect-submodules edge_tts --collect-submodules uvicorn --collect-submodules websockets `
        --hidden-import psutil --exclude-module tkinter --exclude-module matplotlib --exclude-module numpy `
        claudio_win.py
}
$exe = Join-Path $PSScriptRoot 'dist\ClaudioUI\ClaudioUI.exe'
if (-not (Test-Path $exe)) { throw "PyInstaller terminó pero no existe $exe" }
Get-Item $exe | Select-Object FullName, Length, LastWriteTime | Format-List

if (-not $SoloExe) {
    $kit = Get-ChildItem descargas\kit -Directory -Filter 'v*' | Sort-Object { [version]($_.Name.TrimStart('v')) } | Select-Object -Last 1
    if (-not $kit -or -not (Test-Path (Join-Path $kit.FullName 'promptinicial.md'))) { throw 'No hay kit válido en descargas\kit (falta promptinicial.md)' }
    $mk = (Get-Command makensis -ErrorAction SilentlyContinue).Source
    if (-not $mk) { $mk = @("$env:ProgramFiles\NSIS\makensis.exe", "${env:ProgramFiles(x86)}\NSIS\makensis.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1 }
    if (-not $mk) { throw 'No está instalado NSIS (makensis.exe). winget install --id NSIS.NSIS (pide UAC)' }
    Invoke-Paso 'NSIS' { & $mk -V2 -INPUTCHARSET UTF8 "-DVERSION=$Version" "-DKIT=$($kit.Name)" instalador\ClaudioUI.nsi }
    $inst = Join-Path $PSScriptRoot "dist\Claudio-instalador-$Version.exe"
    if (-not (Test-Path $inst)) { throw "NSIS terminó pero no existe $inst" }
    Get-Item $inst | Select-Object FullName, Length, LastWriteTime | Format-List
    (Get-FileHash $inst -Algorithm SHA256) | Select-Object Hash | Format-List
}
'FIN_OK' | Set-Content compilar.fin
Write-Host 'FIN_OK'
