; Instalador de Claudio para Windows: ClaudioUI + Claude Code (descarga oficial verificada) + kit de Claudio.
; Por usuario, sin administrador. Compilar desde Linux:  makensis -DVERSION=AAAA.MM.DD -DKIT=v3.6 instalador/ClaudioUI.nsi
Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"

!ifndef VERSION
  !define VERSION "dev"
!endif
!ifndef KIT
  !define KIT "v3.6"
!endif
!define NOMBRE "Claudio"
!define CLAVE_DESINST "Software\Microsoft\Windows\CurrentVersion\Uninstall\ClaudioUI"

Name "${NOMBRE}"
OutFile "..\dist\Claudio-instalador-${VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\ClaudioUI"
InstallDirRegKey HKCU "Software\ClaudioUI" "Carpeta"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ShowInstDetails show
ShowUninstDetails show
BrandingText "Claudio ${VERSION}"

!define MUI_ICON "claudio.ico"
!define MUI_UNICON "claudio.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "Instalar Claudio"
!define MUI_WELCOMEPAGE_TEXT "Instala para tu usuario (sin permisos de administrador):$\r$\n$\r$\n\
  • ClaudioUI, la interfaz de escritorio.$\r$\n\
  • Claude Code, descargado de Anthropic y verificado con su suma SHA256 (unos 380 MB; se omite si ya lo tienes).$\r$\n\
  • El kit de Claudio ${KIT} (reglas, memoria, agentes y skills), que se configura desde la interfaz con una entrevista corta.$\r$\n$\r$\n\
  Necesitas conexión a Internet y una cuenta de Claude (Pro, Max, Team o Enterprise)."
!define MUI_FINISHPAGE_TITLE "Claudio está instalado"
!define MUI_FINISHPAGE_TEXT "Al abrir ClaudioUI:$\r$\n$\r$\n\
  1. Si no has iniciado sesión en Claude, elige «Añadir cuenta…» en el selector de cuenta (arriba).$\r$\n\
  2. Pulsa «Instalar Claudio» (arriba) y responde a la entrevista.$\r$\n$\r$\n\
  La primera vez que uses «Continuar en remoto», Claude Code pregunta en su ventana el tema, las notas de seguridad y si confías en la carpeta ~\Claudio: es una sola vez."
!define MUI_FINISHPAGE_RUN "$INSTDIR\ClaudioUI.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Abrir ClaudioUI ahora"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Spanish"

VIProductVersion "1.0.0.0"
VIAddVersionKey /LANG=${LANG_SPANISH} "ProductName" "Claudio"
VIAddVersionKey /LANG=${LANG_SPANISH} "FileDescription" "Instalador de Claudio (ClaudioUI + Claude Code + kit)"
VIAddVersionKey /LANG=${LANG_SPANISH} "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=${LANG_SPANISH} "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=${LANG_SPANISH} "LegalCopyright" "Kit de Claudio: MIT (golosw)"

; Si ClaudioUI está abierta, sus archivos están bloqueados: se pide cerrarla en vez de dejar una instalación a medias.
; En modo silencioso (/S) no hay nadie que conteste: se aborta (código de salida 2) en vez de quedarse colgado.
!macro EsperaCerrada EXE
  ${Do}
    ClearErrors
    ${IfNot} ${FileExists} "${EXE}"
      ${Break}
    ${EndIf}
    FileOpen $9 "${EXE}" a
    ${IfNot} ${Errors}
      FileClose $9
      ${Break}
    ${EndIf}
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "ClaudioUI está abierta. Ciérrala (también su ventana del navegador) y pulsa Reintentar." /SD IDCANCEL IDRETRY +3
    SetErrorLevel 2
    Abort
  ${Loop}
!macroend

Section "ClaudioUI (interfaz)" SEC_UI
  SectionIn RO
  !insertmacro EsperaCerrada "$INSTDIR\ClaudioUI.exe"
  SetOutPath "$INSTDIR"
  RMDir /r "$INSTDIR\_internal"   ; restos de una versión anterior
  File /r "..\dist\ClaudioUI\*.*"
  File "instalar-claude.ps1"
  File "claudio.ico"
  ; kit\ no se vacía: conserva las versiones que ClaudioUI descargó de GitHub después
  SetOutPath "$INSTDIR\kit\${KIT}"
  File /r "..\descargas\kit\${KIT}\*.*"
  SetOutPath "$INSTDIR"

  CreateDirectory "$SMPROGRAMS\Claudio"
  CreateShortcut "$SMPROGRAMS\Claudio\ClaudioUI.lnk" "$INSTDIR\ClaudioUI.exe" "" "$INSTDIR\claudio.ico"
  CreateShortcut "$SMPROGRAMS\Claudio\Desinstalar ClaudioUI.lnk" "$INSTDIR\Desinstalar.exe"

  WriteUninstaller "$INSTDIR\Desinstalar.exe"
  WriteRegStr HKCU "Software\ClaudioUI" "Carpeta" "$INSTDIR"
  WriteRegStr HKCU "${CLAVE_DESINST}" "DisplayName" "Claudio (ClaudioUI)"
  WriteRegStr HKCU "${CLAVE_DESINST}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${CLAVE_DESINST}" "Publisher" "Claudio"
  WriteRegStr HKCU "${CLAVE_DESINST}" "DisplayIcon" "$INSTDIR\claudio.ico"
  WriteRegStr HKCU "${CLAVE_DESINST}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${CLAVE_DESINST}" "UninstallString" '"$INSTDIR\Desinstalar.exe"'
  WriteRegDWORD HKCU "${CLAVE_DESINST}" "NoModify" 1
  WriteRegDWORD HKCU "${CLAVE_DESINST}" "NoRepair" 1
SectionEnd

Section "Claude Code (descarga oficial, ~380 MB)" SEC_CLAUDE
  DetailPrint "Instalando Claude Code (puede tardar varios minutos según la conexión)..."
  nsExec::ExecToLog 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\instalar-claude.ps1" -Log "$INSTDIR\instalar-claude.log"'
  Pop $0
  ${If} $0 != 0
    MessageBox MB_OK|MB_ICONEXCLAMATION "No se pudo instalar Claude Code (código $0).$\r$\n$\r$\nDetalle en:$\r$\n$INSTDIR\instalar-claude.log$\r$\n$\r$\nClaudioUI queda instalada; puedes repetir este paso ejecutando de nuevo el instalador."
  ${EndIf}
SectionEnd

Section "Acceso directo en el escritorio" SEC_ESCRITORIO
  CreateShortcut "$DESKTOP\ClaudioUI.lnk" "$INSTDIR\ClaudioUI.exe" "" "$INSTDIR\claudio.ico"
SectionEnd

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_UI} "La interfaz de escritorio y el kit de Claudio ${KIT}."
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_CLAUDE} "Descarga Claude Code de downloads.claude.ai, comprueba su SHA256 y lo instala en tu usuario. Si ya está instalado, no descarga nada."
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_ESCRITORIO} "Icono de ClaudioUI en el escritorio."
!insertmacro MUI_FUNCTION_DESCRIPTION_END

; Desinstalar quita solo lo que puso el instalador. No toca Claude Code, ~\.claude (reglas, memoria, sesión),
; ~\Claudio (proyectos) ni %APPDATA%\Claudio UI (conversaciones y ajustes).
Section "Uninstall"
  !insertmacro EsperaCerrada "$INSTDIR\ClaudioUI.exe"
  RMDir /r "$INSTDIR\_internal"
  RMDir /r "$INSTDIR\kit"
  Delete "$INSTDIR\ClaudioUI.exe"
  Delete "$INSTDIR\instalar-claude.ps1"
  Delete "$INSTDIR\instalar-claude.log"
  Delete "$INSTDIR\claudio.ico"
  Delete "$INSTDIR\Desinstalar.exe"
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\Claudio\ClaudioUI.lnk"
  Delete "$SMPROGRAMS\Claudio\Desinstalar ClaudioUI.lnk"
  RMDir "$SMPROGRAMS\Claudio"
  Delete "$DESKTOP\ClaudioUI.lnk"
  DeleteRegKey HKCU "${CLAVE_DESINST}"
  DeleteRegKey HKCU "Software\ClaudioUI"
  DetailPrint "Se conservan Claude Code, ~\.claude, ~\Claudio y %APPDATA%\Claudio UI."
SectionEnd
