# Instala Claude Code (binario nativo oficial) para el usuario actual, sin administrador.
# Replica el flujo de https://claude.ai/install.ps1: versión publicada -> manifest -> descarga -> SHA256 -> `claude install`.
# Si ya hay un claude que responde, no descarga nada. Asegura %USERPROFILE%\.local\bin en el PATH del usuario.
# Registro en -Log. Código de salida != 0 si falla (el instalador lo muestra; no se oculta).
param([string]$Log = "$env:LOCALAPPDATA\Programs\ClaudioUI\instalar-claude.log")

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

New-Item -ItemType Directory -Force -Path (Split-Path $Log) | Out-Null
function Anota([string]$t) {
    $linea = "{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $t
    Write-Output $linea
    Add-Content -Path $Log -Value $linea -Encoding UTF8
}

$BIN = Join-Path $env:USERPROFILE ".local\bin"
$CLAUDE = Join-Path $BIN "claude.exe"

function Asegura-Path {
    $actual = [Environment]::GetEnvironmentVariable("Path", "User")
    $partes = @(); if ($actual) { $partes = $actual -split ";" | Where-Object { $_ } }
    if ($partes -notcontains $BIN) {
        [Environment]::SetEnvironmentVariable("Path", (($partes + $BIN) -join ";"), "User")
        Anota "Añadido al PATH del usuario: $BIN"
    } else {
        Anota "PATH del usuario ya contiene $BIN"
    }
}

function Version-Claude {
    if (-not (Test-Path $CLAUDE)) { return $null }
    # En PowerShell 5.1, con Stop, cualquier salida de error de un ejecutable se convierte en excepción
    $ErrorActionPreference = "Continue"
    $v = & $CLAUDE --version 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    return ($v | Select-Object -First 1)
}

try {
    if (-not [Environment]::Is64BitOperatingSystem) { throw "Claude Code no admite Windows de 32 bits." }
    Anota "=== Instalación de Claude Code ==="
    $previa = Version-Claude
    if ($previa) {
        Anota "Claude Code ya instalado ($previa): no se descarga nada."
        Asegura-Path
        exit 0
    }

    $BASE = "https://downloads.claude.ai/claude-code-releases"
    $plataforma = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "win32-arm64" } else { "win32-x64" }
    $version = [string](Invoke-RestMethod -Uri "$BASE/latest")
    $version = $version.Trim()
    if ($version -notmatch '^\d+\.\d+\.\d+') { throw "Respuesta inesperada al pedir la versión (¿sin red o región no admitida?): $version" }
    Anota "Versión publicada: $version ($plataforma)"

    $manifest = Invoke-RestMethod -Uri "$BASE/$version/manifest.json"
    $suma = $manifest.platforms.$plataforma.checksum
    if (-not $suma) { throw "La plataforma $plataforma no aparece en el manifest." }

    $descargas = Join-Path $env:USERPROFILE ".claude\downloads"
    New-Item -ItemType Directory -Force -Path $descargas | Out-Null
    $temporal = Join-Path $descargas "claude-$version-$plataforma.exe"
    Anota "Descargando (unos 380 MB)..."
    Invoke-WebRequest -Uri "$BASE/$version/$plataforma/claude.exe" -OutFile $temporal -UseBasicParsing
    $real = (Get-FileHash -Path $temporal -Algorithm SHA256).Hash.ToLower()
    if ($real -ne $suma.ToLower()) {
        Remove-Item -Force $temporal
        throw "La suma SHA256 no coincide (esperada $suma, obtenida $real). Descarga descartada."
    }
    Anota "SHA256 verificada: $real"

    try {
        $ErrorActionPreference = "Continue"
        & $temporal install latest 2>&1 | ForEach-Object { Anota "  $_" }
        $codigo = $LASTEXITCODE
    } finally {
        Start-Sleep -Seconds 1
        $ErrorActionPreference = "Stop"
        Remove-Item -Force $temporal -ErrorAction SilentlyContinue
        if (Test-Path $temporal) { Anota "Aviso: no se pudo borrar el temporal $temporal" }
    }
    if ($codigo -ne 0) { throw ('claude install terminó con código ' + $codigo) }

    Asegura-Path
    $nueva = Version-Claude
    if (-not $nueva) { throw "Tras instalar, $CLAUDE no responde a --version." }
    Anota "Instalado: $nueva"
    exit 0
} catch {
    Anota "ERROR: $($_.Exception.Message)"
    exit 1
}
