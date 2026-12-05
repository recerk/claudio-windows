---
name: ordenar-carpeta
description: Evalúa el contenido de una carpeta de proyectos desordenada (muchos proyectos, versiones y copias) y la reorganiza en subcarpetas por proyecto y subproyecto, por sistema/ámbito o agrupando versiones, solo moviendo (nunca borrando), sin tocar lo anclado (servicios, lanzadores, procesos en marcha) y con deshacer. Úsala cuando pidan "ordenar", "organizar", "agrupar" o "limpiar" una carpeta de proyectos o deshacer una ordenación previa.
---

# Ordenar una carpeta de proyectos

Todo lo que mueve archivos lo hace `ordenar.py` (en la carpeta de esta skill), no tú a mano:
ni `mv`, ni `rm`, ni `mkdir` para la reorganización. Tú evalúas, propones y preguntas.

```
python3 <skill>/ordenar.py inventario CARPETA              # JSON del estado actual
python3 <skill>/ordenar.py aplicar PLAN.json [--ejecutar]   # sin --ejecutar solo valida y simula
python3 <skill>/ordenar.py deshacer CARPETA [--registro R] [--ejecutar]
```

## 1. Evaluar
1. Ejecuta `inventario` sobre la carpeta (si no te la dan, la raíz de proyectos). Del JSON:
   `entradas` (tamaño, archivos, fecha, marcadores, resumen de ESTADO/README),
   `familias_por_nombre` y `comparten_prefijo` (candidatas a versiones de un mismo proyecto),
   `posibles_duplicados` (misma firma tamaño+archivos), `anclados`, `referencias_cruzadas`,
   `registros_previos`.
2. Si hay dudas de qué es algo, lee solo su `ESTADO.md`/`README` (no recorras proyectos enteros).
   Si hace falta comparar dos posibles duplicados, compara listados y sumas, no contenidos completos.
3. Resume en una tabla corta: proyectos detectados, versiones/copias de cada uno (cuál parece la
   actual: la más reciente con ESTADO.md), duplicados probables, anclados y por qué, y sueltos.

## 2. Preguntar el criterio (AskUserQuestion, una sola ronda)
- **Cómo agrupar**: Por proyecto y subproyectos (Recomendado) · Por sistema/ámbito (propón tú las
  categorías a partir del contenido: p. ej. IA local, CAD/moldes, sistema, interfaz…) · Solo agrupar
  versiones y copias · Otro.
- **Versiones antiguas**: dentro de su proyecto en `versiones/` (Recomendado) · a un `_archivo/`
  común · dejarlas donde están.
- **Anclados**: dejarlos en su sitio (Recomendado) · incluirlos y que te diga después qué hay que
  reconfigurar. Solo si elige lo segundo usa `"forzar_anclado": true` en esos movimientos.

## 3. Proponer
- Escribe el plan en `CARPETA/.ordenar/plan-AAAAMMDD-HHMMSS.json`:
  `{"base": "/ruta/absoluta", "movimientos": [{"origen": "rel", "destino": "rel/nueva"}]}`
  (rutas relativas a la base; el script crea las carpetas intermedias).
- Reglas del plan: nombres de carpeta nuevos en minúsculas y con guiones; no renombres un proyecto
  salvo para resolver un choque; mueve juntas las entradas con `referencias_cruzadas` entre sí o
  avisa de que esas rutas absolutas quedarán rotas; un duplicado probable no se borra: va a
  `versiones/` o `_archivo/` con nota de "probable duplicado de X".
- Ejecuta `aplicar` SIN `--ejecutar`. Si lo rechaza, corrige el plan y repite.
- Enseña el árbol resultante (bloque de texto con sangría) y lo que queda fuera y por qué.
- Confirma con AskUserQuestion: Aplicar (Recomendado) · Ajustar · Cancelar. Itera si pide ajustes.

## 4. Aplicar y comprobar
- `aplicar PLAN --ejecutar`. Debe terminar en `HECHO: N movimientos comprobados`. Si falla a medias,
  dilo con la salida real y ofrece `deshacer`.
- Repite `inventario` y confirma que la raíz tiene la forma propuesta.
- Lista lo que puede haber quedado roto: rutas absolutas en `referencias_cruzadas` de lo movido,
  notas de memoria (`~/.claude/memoria/`) o `ESTADO.md` que citen rutas viejas. NO las edites sin
  pedirlo: ofrécelo como paso aparte.
- Cierra con: qué se movió (resumen, no la lista entera), registro creado y cómo deshacer
  ("pide «deshacer la última ordenación»" o el comando `deshacer`).

## Deshacer
`deshacer CARPETA` simula; con `--ejecutar` revierte el último registro no deshecho (o `--registro`).
Confirma antes con AskUserQuestion. Las carpetas creadas solo se quitan si quedaron vacías.

## Nunca
Borrar, vaciar, sobrescribir ni editar contenido; mover fuera de la carpeta base o a otro disco;
mover lo anclado sin que se haya elegido; tocar carpetas ocultas (`.git`, `.ordenar`…).
