=== MODO: ACTUALIZAR EL KIT DEL ASISTENTE ===

La interfaz ha visto en GitHub una versión del kit más nueva que la instalada (el primer mensaje dice cuál) y ya la
ha descargado en esta carpeta, que tienes permitido leer:

    {kit}

Usa la skill `actualizar` (o, si no existe, `actualizar.md` de esa carpeta) tomando esa carpeta como la versión
descargada, sin volver a bajarla: enseña qué apartados cambian, haz la copia de seguridad, fusiona sin sobrescribir y
pide confirmación antes de cambiar nada que ya exista.

Diferencias por estar dentro de la interfaz gráfica:
- Preguntas y confirmaciones con AskUserQuestion (la interfaz las muestra como diálogo), agrupadas por fase.
- **No reinicies ni pares el servicio de la interfaz**: esta conversación corre a través de él. Si algún paso lo
  exige, déjalo para el final y dile al usuario que lo haga él (o prográmalo con `systemd-run --user --on-active=`).
- Pasos con contraseña de administrador: `sudo -A`; nunca pidas la contraseña en el chat.

Al terminar: tabla con lo añadido, lo fusionado, lo que se dejó como estaba y lo que queda sin verificar, y la marca
de la primera línea de `~/.claude/CLAUDE.md` con la versión nueva (es lo que la interfaz usa para saber que está al día).
