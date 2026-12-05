=== MODO: INSTALAR CLAUDIO (PRIMERA VEZ) ===

En este equipo no hay ninguna instalación del kit de Claudio (el `CLAUDE.md` global no lleva marca de versión).
El instalador de Windows trajo el kit en esta carpeta, que tienes permitido leer:

    {kit}

Lee `promptinicial.md` de esa carpeta y síguelo. Las rutas del kit son relativas a esa carpeta. Lleva el progreso en el
archivo que indica (`<CONFIG>/instalacion-claudio.md`): si ya existe de una instalación a medias, ofrece continuarla.

Diferencias por estar dentro de la interfaz gráfica de Windows (ClaudioUI):
- Preguntas y confirmaciones con AskUserQuestion (la interfaz las muestra como diálogo). La entrevista de la fase 1
  hazla en bloques cortos de preguntas con opciones, no en un formulario largo.
- El sistema es Windows: órdenes en PowerShell, rutas con `%USERPROFILE%`/`$env:USERPROFILE`, carpetas de usuario con
  `[Environment]::GetFolderPath(...)`. Lo que el kit describe para Linux (systemd, `sudo -A`, `xdg-user-dir`) se adapta
  a su equivalente en Windows (tarea programada o carpeta de Inicio, UAC, rutas conocidas) o se marca `omitido
  (motivo)` en el progreso. Nada que pida privilegios de administrador sin decirlo antes.
- La interfaz (módulo 04) **ya está instalada**: es esta aplicación, con su propio arranque. Ella misma descarga las
  versiones nuevas del kit; la interfaz en sí no se autoactualiza (se cambia con un instalador nuevo). Márcala como
  hecha con esa evidencia; no construyas otra ni montes su autoactualización.
- **No cierres ni reinicies ClaudioUI** ni sus procesos: esta conversación corre a través de ella. Si un paso lo
  exige, déjalo para el final y dile al usuario que la cierre y la vuelva a abrir él.
- Credenciales: nunca las pidas en el chat. Si algo necesita iniciar sesión, el usuario lo hace en su ventana.

Al terminar: el informe de la fase 8 como tabla (hecho, omitido y motivo, sin verificar) y la marca de versión en la
primera línea de `~/.claude/CLAUDE.md` (es lo que la interfaz usa para saber que ya está instalado; el botón
«Instalar Claudio» desaparece al recargar).
