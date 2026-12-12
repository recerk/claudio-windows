'use strict';

const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const E = {
  conv: null,            // conversación abierta (objeto completo) o null
  personalidad: null,    // id o null (asistente general)
  personalidades: [],
  modelos: [],
  ajustes: null,
  ws: null,
  enCurso: null,         // {el, texto, herramientas} del mensaje en streaming de la conversación abierta
  activos: {},           // id de conversación -> 'trabajando' | 'permiso' | 'cola' (insignias de la lista)
  seqEnvio: 0,           // sube en cada envío: descarta respuestas de suscripción anteriores
  adjuntos: [],
  usuario: '',
};

// ---------- utilidades ----------
function aviso(texto, tipo = '') {
  const d = document.createElement('div');
  d.className = `aviso ${tipo}`;
  d.textContent = texto;
  $('#avisos').append(d);
  setTimeout(() => d.remove(), tipo === 'error' ? 7000 : 3500);
}

async function api(ruta, opciones = {}) {
  const r = await fetch(ruta, {
    ...opciones,
    headers: opciones.body && !(opciones.body instanceof FormData) ? { 'Content-Type': 'application/json' } : undefined,
  });
  if (r.status === 401 && !ruta.startsWith('/api/acceso/')) { location.reload(); throw new Error('Sesión caducada'); }  // M11: vuelve a la pantalla de entrada
  if (!r.ok) {
    let detalle = r.statusText;
    try { detalle = (await r.json()).detail || detalle; } catch { detalle = (await r.text().catch(() => '')) || detalle; }
    throw new Error(`${r.status}: ${detalle}`);
  }
  const tipo = r.headers.get('content-type') || '';
  return tipo.includes('json') ? r.json() : r.text();
}

function conError(fn) {
  return async (...a) => { try { return await fn(...a); } catch (e) { aviso(e.message, 'error'); console.error(e); } };
}

function fecha(ts, conHora = true) {
  const d = new Date(ts * 1000), hoy = new Date();
  const hh = d.toLocaleTimeString('es-ES', { hour: '2-digit', minute: '2-digit' });
  const dias = Math.floor((new Date(hoy.toDateString()) - new Date(d.toDateString())) / 864e5);
  if (dias === 0) return conHora ? `Hoy ${hh}` : hh;
  if (dias === 1) return `Ayer ${hh}`;
  return d.toLocaleDateString('es-ES', { day: '2-digit', month: 'short', year: 'numeric' });
}
const hora = ts => new Date(ts * 1000).toLocaleTimeString('es-ES', { hour: '2-digit', minute: '2-digit' });
const tam = b => b < 1024 ? `${b} B` : b < 1048576 ? `${Math.round(b / 1024)} KB` : `${(b / 1048576).toFixed(1)} MB`;
const iniciales = n => (n || '?').trim().split(/\s+/).map(p => p[0]).join('').slice(0, 2).toUpperCase();
const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

// ---------- tema ----------
function aplicarTema() {
  const t = E.ajustes?.tema || 'sistema';
  const oscuro = t === 'oscuro' || (t === 'sistema' && matchMedia('(prefers-color-scheme: dark)').matches);
  document.documentElement.dataset.tema = oscuro ? 'oscuro' : 'claro';
  $('#hl-claro').disabled = oscuro;
  $('#hl-oscuro').disabled = !oscuro;
  const cambio = document.documentElement.dataset.tema !== aplicarTema.ultimo;
  aplicarTema.ultimo = document.documentElement.dataset.tema;
  if (cambio && E.conv && !E.enCurso) pintarConversacion();
}
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', aplicarTema);

// ---------- markdown y gráficas ----------
marked.use({
  gfm: true, breaks: false,
  renderer: {
    code(codigo, lang) {
      if ((lang || '').trim() === 'grafica') {
        return `<div class="grafica-slot" data-g="${encodeURIComponent(codigo)}"></div>`;
      }
      const l = (lang || '').trim().split(/\s/)[0];
      let html;
      try { html = l && hljs.getLanguage(l) ? hljs.highlight(codigo, { language: l }).value : hljs.highlightAuto(codigo).value; }
      catch { html = esc(codigo); }
      return `<pre><code class="hljs">${html}</code></pre>`;
    },
  },
});

function renderMd(el, texto, final) {
  el.innerHTML = DOMPurify.sanitize(marked.parse(texto || ''));
  el.querySelectorAll('pre').forEach(pre => {
    const b = document.createElement('button');
    b.className = 'ico-btn peq copiar'; b.title = 'Copiar'; b.innerHTML = icono('copiar');
    b.onclick = () => { navigator.clipboard.writeText(pre.innerText); aviso('Copiado'); };
    pre.append(b);
  });
  el.querySelectorAll('img').forEach(img => {
    const src = img.getAttribute('src') || '';
    if (!/^(https?:|data:|\/api\/)/.test(src)) img.src = `/api/archivo?ruta=${encodeURIComponent(src)}`;
  });
  el.querySelectorAll('a').forEach(a => {
    const href = a.getAttribute('href') || '';
    if (/^https?:/.test(href)) { a.target = '_blank'; a.rel = 'noopener'; }
    else if (href && !href.startsWith('#')) { a.onclick = e => { e.preventDefault(); abrirArchivo(decodeURIComponent(href)); }; }
  });
  el.querySelectorAll('.grafica-slot').forEach(slot => {
    const fuente = decodeURIComponent(slot.dataset.g);
    if (!final) { slot.innerHTML = '<div class="grafica-pend">Generando gráfica…</div>'; return; }
    try { dibujarGrafica(slot, JSON.parse(fuente)); }
    catch (e) { slot.innerHTML = `<div class="error-detalle">Gráfica no válida: ${esc(e.message)}</div><pre><code>${esc(fuente)}</code></pre>`; }
  });
}

const COLORES = { rojo: '#ef4444', verde: '#22c55e', naranja: '#f59e0b', azul: '#2563eb', morado: '#8b5cf6' };
const PALETA = ['#2563eb', '#16a34a', '#f59e0b', '#8b5cf6', '#ef4444', '#0891b2', '#db2777', '#65a30d'];

function dibujarGrafica(slot, g) {
  if (!Array.isArray(g.series) || !g.series.length) throw new Error('faltan "series"');
  const tipo = { linea: 'line', barras: 'bar', tarta: 'pie' }[g.tipo] || 'line';
  slot.innerHTML = `<div class="grafica">${g.titulo ? `<h4>${esc(g.titulo)}</h4>` : ''}<div class="lienzo"><canvas></canvas></div></div>`;
  const texto = css('--texto-2'), rejilla = css('--borde-suave');
  const datasets = g.series.map((s, i) => {
    const c = PALETA[i % PALETA.length];
    return tipo === 'pie'
      ? { label: s.nombre, data: s.datos, backgroundColor: PALETA, borderColor: css('--tarjeta') }
      : { label: s.nombre, data: s.datos, borderColor: c, backgroundColor: tipo === 'bar' ? c : c, tension: .25, pointRadius: 3, borderWidth: 2 };
  });
  if (tipo !== 'pie' && Array.isArray(g.destacados)) {
    const grupos = {};
    for (const d of g.destacados) {
      const clave = `${d.nombre || 'Destacado'}|${d.color || 'rojo'}`;
      grupos[clave] ??= Array(g.etiquetas?.length || g.series[0].datos.length).fill(null);
      grupos[clave][d.indice] = g.series[d.serie || 0].datos[d.indice];
    }
    for (const [clave, datos] of Object.entries(grupos)) {
      const [nombre, color] = clave.split('|');
      const c = COLORES[color] || color;
      datasets.push({ type: 'line', label: nombre, data: datos, showLine: false, pointRadius: 6, pointHoverRadius: 7, backgroundColor: c, borderColor: c });
    }
  }
  new Chart(slot.querySelector('canvas'), {
    type: tipo,
    data: { labels: g.etiquetas || g.series[0].datos.map((_, i) => i + 1), datasets },
    options: {
      responsive: true, maintainAspectRatio: false, animation: { duration: 400 },
      plugins: { legend: { position: tipo === 'pie' ? 'right' : 'right', labels: { color: texto, boxWidth: 10, usePointStyle: true, font: { size: 11 } } } },
      scales: tipo === 'pie' ? {} : {
        x: { ticks: { color: texto, font: { size: 11 }, maxTicksLimit: 10 }, grid: { display: false } },
        y: { ticks: { color: texto, font: { size: 11 } }, grid: { color: rejilla } },
      },
    },
  });
}

// ---------- mensajes ----------
function avatarHtml(autorPers, esUsuario) {
  if (esUsuario) return `<div class="avatar">${esc(iniciales(E.usuario || 'Tú'))}</div>`;
  const p = E.personalidades.find(x => x.id === autorPers);
  if (p?.avatar) return `<div class="avatar"><img src="/api/personalidades/${encodeURIComponent(p.id)}/avatar" alt=""></div>`;
  if (p) return `<div class="avatar asist">${esc(iniciales(p.nombre))}</div>`;
  return `<div class="avatar asist" style="background:none"><img src="logo.svg" alt=""></div>`;
}

function segmentosDe(m) {
  if (m.segmentos) return m.segmentos;
  const segs = (m.herramientas || []).map(h => ({ tipo: 'herramienta', ...h }));
  if (m.texto) segs.push({ tipo: 'texto', texto: m.texto });
  return segs;
}

const seg1 = n => Number(n || 0).toFixed(1).replace('.', ',');

function htmlItemHerr(s) {
  const sub = (s.sub || []).map(x => x.texto
    ? `<div class="act-subtxt">${esc(x.texto)}</div>`
    : `<div class="act-linea"><b>${esc(x.nombre)}</b><span class="res">${esc(x.resumen || '')}</span><em>+${seg1(x.t)} s</em></div>`).join('');
  const estado = s.dur == null ? '<span class="girando mini"></span>' : `${seg1(s.dur)} s`;
  return `<div class="act-linea"><b>${esc(s.nombre)}</b><span class="res" title="${esc(s.resumen)}">${esc(s.resumen || '')}</span>
      <em><span class="solo-avz">+${seg1(s.t)} s · </span>${estado}</em></div>
    <div class="act-detalle">
      <div class="etq">Entrada</div>${detallePermiso({ herramienta: s.nombre, entrada: s.entrada || {} })}
      ${sub ? `<div class="etq">Actividad del subagente (${s.sub.length})</div><div class="act-sub">${sub}</div>` : ''}
      ${s.resultado != null ? `<div class="etq">${s.error ? 'Error' : 'Resultado'}</div><pre class="resultado${s.error ? ' err' : ''}"><code>${esc(s.resultado || '(vacío)')}</code></pre>` : ''}
    </div>`;
}

function htmlItemPens(s) {
  const tokens = s.tokens ? ` · ~${s.tokens} tokens` : '';
  const txt = s.dur == null ? `Pensando…${tokens}` : `Pensó ${seg1(s.dur)} s${tokens}`;
  return `<div class="act-linea">${icono('bombilla')}<span class="res">${txt}</span><em>+${seg1(s.t)} s</em></div>`;
}

function grupoActividad(cont) {
  const u = cont.lastElementChild;
  if (u?.classList.contains('actividad')) return u;
  const g = document.createElement('div');
  g.className = 'actividad';
  g.innerHTML = `<button class="act-resumen">${icono('herramienta')}<span></span>${icono('flecha', 'flecha')}</button><div class="act-lista"></div>`;
  g.querySelector('.act-resumen').onclick = () => g.classList.toggle('abierta');
  cont.append(g);
  return g;
}

function resumirGrupo(g) {
  const n = g.querySelectorAll('.act-item.herr').length, errs = g.querySelectorAll('.act-item.herr.err').length;
  g.querySelector('.act-resumen span').textContent = `${n} ${n === 1 ? 'acción' : 'acciones'}${errs ? ` · ${errs} con error` : ''}`;
  g.classList.toggle('solo-pens', n === 0);
}

function pintarItem(cont, s) {
  const previo = s.id && cont.querySelector(`.act-item[data-id="${CSS.escape(s.id)}"]`);
  const it = document.createElement('div');
  it.className = `act-item ${s.tipo === 'pensamiento' ? 'pens' : 'herr'}${s.error ? ' err' : ''}`;
  if (s.id) it.dataset.id = s.id;
  it.innerHTML = s.tipo === 'pensamiento' ? htmlItemPens(s) : htmlItemHerr(s);
  if (previo) { previo.replaceWith(it); resumirGrupo(it.closest('.actividad')); return it; }
  const g = grupoActividad(cont);
  g.querySelector('.act-lista').append(it);
  resumirGrupo(g);
  return it;
}

function pintarSegmento(cont, s, final) {
  if (s.tipo === 'texto') {
    const md = document.createElement('div');
    md.className = 'md';
    cont.append(md);
    renderMd(md, s.texto, final);
    return md;
  }
  if (s.tipo === 'permiso') {
    if (final || s.respuesta) {
      const r = document.createElement('div');
      r.className = 'permiso resuelto';
      const ok = s.respuesta && !/^(Denegado|Omitido)/.test(s.respuesta);
      r.innerHTML = `<div class="resuelto-txt">${icono(ok ? 'check' : 'x')}${esc(s.herramienta === 'AskUserQuestion' ? 'Tu respuesta' : s.herramienta)}: ${esc(s.respuesta || 'sin respuesta')}</div>`;
      cont.append(r);
      return r;
    }
    const card = s.herramienta === 'AskUserQuestion' ? tarjetaPregunta(s) : tarjetaPermiso(s);
    cont.append(card);
    return card;
  }
  return pintarItem(cont, s);
}

function htmlEstado(m) {
  if (m.estado === 'ok') return `<div class="estado-msg ok">${icono('check')}Completado</div>`;
  if (m.estado === 'parado') return `<div class="estado-msg parado">${icono('alerta')}Detenido por ti</div>`;
  if (m.estado === 'error') return `<div class="estado-msg error">${icono('alerta')}Error</div><div class="error-detalle">${esc(m.error)}</div>`;
  return `<div class="estado-msg curso"><span class="girando"></span><span class="fase">Pensando…</span></div>`;
}

function crearMensaje(m, persId) {
  const usuario = m.rol === 'usuario';
  const el = document.createElement('div');
  el.className = 'msg';
  const coste = m.coste != null ? `<span class="coste" title="Coste y duración">${m.coste.toFixed(3)} $ · ${Math.round((m.duracion || 0) / 1000)} s</span>` : '';
  el.innerHTML = `${avatarHtml(persId, usuario)}<div class="cuerpo">
    <div class="quien"><b>${esc(usuario ? 'Tú' : m.autor || E.ajustes.nombre)}</b><time>${hora(m.hora)}</time>${coste}</div>
    ${usuario ? '<div class="md"></div>' : `<div class="estado">${htmlEstado(m)}</div><div class="segs"></div>`}
    <div class="archivos"></div></div>`;
  if (usuario) {
    el.querySelector('.md').innerHTML = DOMPurify.sanitize(marked.parse(m.texto));
    if (m.adjuntos?.length) pintarArchivos(el.querySelector('.archivos'), m.adjuntos);
  } else {
    const cont = el.querySelector('.segs'), final = m.estado !== 'en_curso';
    for (const s of segmentosDe(m)) pintarSegmento(cont, s, final);
    if (m.archivos?.length) pintarArchivosRespuesta(el.querySelector('.archivos'), m.archivos);
    if (final) pintarAccionesMsg(el.querySelector('.cuerpo'), m, cont);
  }
  return el;
}

// ---------- copiar y leer en voz alta cada respuesta ----------
function pintarAccionesMsg(cuerpo, m, segs) {
  const md = segmentosDe(m).filter(s => s.tipo === 'texto').map(s => s.texto).join('\n\n').trim();
  if (!md) return;
  const barra = document.createElement('div');
  barra.className = 'acciones-msg';
  barra.innerHTML = `<button class="ico-btn peq" data-acc="copiar" title="Copiar respuesta">${icono('copiar')}</button>
    <button class="ico-btn peq" data-acc="leer" title="Leer en voz alta">${icono('altavoz')}</button>`;
  barra.querySelector('[data-acc=copiar]').onclick = async () => {
    await navigator.clipboard.writeText(md);
    aviso('Respuesta copiada');
  };
  barra.querySelector('[data-acc=leer]').onclick = e => leerEnVoz(e.currentTarget, textoParaVoz(segs));
  cuerpo.append(barra);
}

// Texto que se lee: lo renderizado, sin bloques de código, gráficas ni botones (no se leen en voz alta).
function textoParaVoz(segs) {
  const c = document.createElement('div');
  segs.querySelectorAll(':scope > .md').forEach(md => c.append(md.cloneNode(true)));
  c.querySelectorAll('pre, canvas, button, .grafica, svg').forEach(n => n.remove());
  c.querySelectorAll('p, li, h1, h2, h3, h4, h5, h6, tr, blockquote').forEach(n => n.append('. '));
  return c.textContent.replace(/\.\s*\./g, '.').replace(/\s+/g, ' ').trim();
}

const VOZ = { audio: null, btn: null };
function pararVoz() {
  if (VOZ.audio) { VOZ.audio.pause(); URL.revokeObjectURL(VOZ.audio.src); }
  if (VOZ.btn) { VOZ.btn.classList.remove('activo', 'cargando'); VOZ.btn.innerHTML = icono('altavoz'); VOZ.btn.title = 'Leer en voz alta'; }
  VOZ.audio = VOZ.btn = null;
}
async function leerEnVoz(btn, texto, extra = {}) {
  const eraEste = VOZ.btn === btn;
  pararVoz();
  if (eraEste) return;  // segundo clic en el mismo altavoz: detener
  if (!texto) { aviso('No hay texto que leer', 'error'); return; }
  VOZ.btn = btn;
  btn.classList.add('activo', 'cargando'); btn.innerHTML = icono('parar'); btn.title = 'Detener lectura';
  try {
    const r = await fetch('/api/tts', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ texto, ...extra }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
    const blob = await r.blob();
    if (VOZ.btn !== btn) return;  // se paró o se pidió otra mientras se sintetizaba
    btn.classList.remove('cargando');
    VOZ.audio = new Audio(URL.createObjectURL(blob));
    VOZ.audio.onended = pararVoz;
    await VOZ.audio.play();
  } catch (e) {
    if (VOZ.btn === btn) pararVoz();
    aviso(`No se pudo leer en voz alta: ${e.message}`, 'error');
  }
}

// Archivos de una respuesta: solo los principales como tarjeta (máx. 3); el resto (o todos, si son muchos, p. ej.
// una tanda de cambios de código) y los de mantenimiento (estado del proyecto, memoria en ~/.claude) quedan en un
// desplegable compacto «N archivos más».
const MAX_TARJETAS = 3;
function esMantenimiento(ruta) { return /\/\.claude\//.test(ruta) || /\/(ESTADO|DECISIONES)\.md$/.test(ruta); }
function pintarArchivosRespuesta(cont, rutas) {
  let principales = rutas.filter(r => !esMantenimiento(r));
  if (principales.length > MAX_TARJETAS) principales = [];
  const resto = rutas.filter(r => !principales.includes(r));
  pintarArchivos(cont, principales);
  if (!resto.length) return;
  const det = document.createElement('details');
  det.className = 'archivos-plegados';
  det.innerHTML = `<summary>${icono('doc')}${principales.length ? `${resto.length} archivo${resto.length > 1 ? 's' : ''} más` : `${resto.length} archivos creados o editados`}</summary><ul></ul>`;
  det.querySelector('ul').innerHTML = resto.map(r => `<li data-ruta="${esc(r)}"><span class="n">${esc(r.split('/').pop())}</span>
    <small>${esc(r.replace(/\/[^/]+$/, ''))}</small>
    <a class="ico-btn peq" title="Descargar" href="/api/archivo?descargar=1&ruta=${encodeURIComponent(r)}">${icono('descargar')}</a></li>`).join('');
  det.querySelectorAll('li').forEach(li => li.onclick = e => { if (!e.target.closest('a')) abrirArchivo(li.dataset.ruta); });
  cont.append(det);
}

async function pintarArchivos(cont, rutas) {
  for (const ruta of rutas) {
    const card = document.createElement('div');
    card.className = 'archivo-card';
    card.innerHTML = `${icono('doc', 'ico-doc')}<div><div class="n">${esc(ruta.split('/').pop())}</div><small>…</small></div>
      <div class="der"><a class="ico-btn" title="Descargar" href="/api/archivo?descargar=1&ruta=${encodeURIComponent(ruta)}">${icono('descargar')}</a></div>`;
    card.onclick = e => { if (!e.target.closest('a')) abrirArchivo(ruta); };
    cont.append(card);
    try {
      const i = await api(`/api/archivo/info?ruta=${encodeURIComponent(ruta)}`);
      card.querySelector('small').textContent = `${(i.ext || 'archivo').toUpperCase()} · ${tam(i.tam)}`;
    } catch (e) {
      card.querySelector('small').textContent = `No disponible (${e.message})`;
    }
  }
}

// Autodesplazamiento: sigue el final mientras el usuario esté abajo. Si sube, se queda donde
// está (aunque siga llegando texto) y aparece el botón para volver al final.
let pegado = true, ultimoTop = 0;
function cercaDelFinal(m) { return m.scrollHeight - m.scrollTop - m.clientHeight < 40; }
function pintarBtnFinal() { $('#btn-final').hidden = pegado; }
function abajo(forzar = false) {
  const m = $('#mensajes');
  if (forzar) pegado = true;
  if (pegado) m.scrollTo({ top: m.scrollHeight, behavior: 'instant' });
  pintarBtnFinal();
}
function eventosDesplazamiento() {
  const m = $('#mensajes');
  m.addEventListener('wheel', e => { if (e.deltaY < 0) { pegado = false; pintarBtnFinal(); } }, { passive: true });
  m.addEventListener('scroll', () => {
    if (m.scrollTop < ultimoTop - 2) pegado = false;   // ha subido (rueda, teclado, barra, táctil)
    else if (cercaDelFinal(m)) pegado = true;          // ha vuelto al final
    ultimoTop = m.scrollTop;
    pintarBtnFinal();
  });
  $('#btn-final').onclick = () => { pegado = true; pintarBtnFinal(); m.scrollTo({ top: m.scrollHeight, behavior: 'smooth' }); };
}

function pintarConversacion() {
  const cont = $('#mensajes');
  cont.querySelectorAll('.msg').forEach(n => n.remove());
  const c = E.conv;
  $('#bienvenida').hidden = !!c?.mensajes?.length;
  $('#titulo-conv').textContent = c?.titulo || 'Nueva conversación';
  pintarEtiquetaModo(c?.modo);
  for (const m of c?.mensajes || []) cont.append(crearMensaje(m, c.personalidad));
  if (c?.modelo) $('#sel-modelo').value = c.modelo;
  abajo(true);
  $$('#lista-conv li').forEach(li => li.classList.toggle('activo', li.dataset.id === c?.id));
}

// ---------- conversaciones ----------
const cargarConversaciones = conError(async () => {
  const lista = await api('/api/conversaciones');
  const filtro = $('#filtro-conv').value.toLowerCase();
  const ul = $('#lista-conv');
  ul.innerHTML = '';
  const vis = lista.filter(c => !filtro || c.titulo.toLowerCase().includes(filtro));
  if (!vis.length) ul.innerHTML = `<li class="vacio">${filtro ? 'Sin resultados' : 'Aún no hay conversaciones'}</li>`;
  for (const c of vis) {
    const li = document.createElement('li');
    li.dataset.id = c.id;
    li.className = c.id === E.conv?.id ? 'activo' : '';
    li.innerHTML = `${icono('chat')}<div><span class="t">${esc(c.titulo)}</span><span class="f">${fecha(c.actualizada)}</span></div>`
      + `<button class="ico-btn pts" title="Opciones" aria-label="Opciones de la conversación">${icono('puntos')}</button>`;
    li.onclick = () => { if (c.id !== E.conv?.id) abrirConversacion(c.id); };
    li.querySelector('.pts').onclick = e => { e.stopPropagation(); abrirMenuLista(c, li, e.currentTarget); };
    ul.append(li);
  }
  pintarInsignias();
});

const TITULO_INSIGNIA = { trabajando: 'Trabajando', permiso: 'Esperando tu permiso', cola: 'En cola' };
function pintarInsignias() {
  for (const li of $$('#lista-conv li[data-id]')) {
    const estado = E.activos[li.dataset.id];
    let s = li.querySelector('.insignia');
    if (!estado) { if (s) s.remove(); continue; }
    if (!s) { s = document.createElement('span'); li.querySelector('.pts').before(s); }
    s.className = `insignia ${estado}`;
    s.title = TITULO_INSIGNIA[estado] || estado;
  }
}

// ---------- menú de cada conversación (tres puntos) ----------
function cerrarMenuLista() {
  $('#menu-lista').hidden = true;
  $$('#lista-conv li.menu-abierto').forEach(li => li.classList.remove('menu-abierto'));
}

function abrirMenuLista(c, li, boton) {
  const m = $('#menu-lista');
  const estabaAbierto = !m.hidden && m.dataset.id === c.id;
  cerrarMenuLista();
  if (estabaAbierto) return;
  m.dataset.id = c.id;
  li.classList.add('menu-abierto');
  const r = boton.getBoundingClientRect();
  m.hidden = false;
  m.style.left = `${Math.min(r.left, window.innerWidth - m.offsetWidth - 8)}px`;
  m.style.top = `${Math.min(r.bottom + 4, window.innerHeight - m.offsetHeight - 8)}px`;
  m.onclick = e => {
    const accion = e.target.dataset.accion;
    if (!accion) return;
    e.stopPropagation();
    cerrarMenuLista();
    if (accion === 'renombrar') renombrarEnLista(c, li);
    if (accion === 'exportar') location.href = `/api/conversaciones/${c.id}/exportar`;
    if (accion === 'borrar') borrarConversacion(c);
  };
}

const renombrarEnLista = c => {
  const li = $(`#lista-conv li[data-id="${c.id}"]`);
  const t = li.querySelector('.t');
  t.contentEditable = 'true';
  t.classList.add('editando');
  t.focus();
  document.getSelection().selectAllChildren(t);
  const cerrar = () => { t.contentEditable = 'false'; t.classList.remove('editando'); };
  t.onclick = e => e.stopPropagation();
  t.onblur = conError(async () => {
    cerrar();
    const nuevo = t.textContent.trim();
    if (!nuevo || nuevo === c.titulo) { t.textContent = c.titulo; return; }
    await api(`/api/conversaciones/${c.id}`, { method: 'PATCH', body: JSON.stringify({ titulo: nuevo }) });
    if (E.conv?.id === c.id) { E.conv.titulo = nuevo; $('#titulo-conv').textContent = nuevo; }
    cargarConversaciones();
  });
  t.onkeydown = e => {
    if (e.key === 'Enter') { e.preventDefault(); t.blur(); }
    if (e.key === 'Escape') { t.textContent = c.titulo; t.blur(); }
  };
};

const borrarConversacion = conError(async c => {
  if (!(await confirmar(`¿Borrar la conversación «${c.titulo}»? No se puede deshacer.`))) return;
  await api(`/api/conversaciones/${c.id}`, { method: 'DELETE' });
  if (E.conv?.id === c.id) { E.conv = null; pintarConversacion(); }
  cargarConversaciones();
  aviso('Conversación borrada');
});

// Abrir otra conversación no corta la que trabaja: su proceso sigue en el servidor y la lista muestra su insignia.
const abrirConversacion = conError(async id => {
  const c = await api(`/api/conversaciones/${id}`);
  // La respuesta en curso no se pinta desde el JSON: se rehace con los eventos que repite el servidor al suscribirse.
  const ult = c.mensajes[c.mensajes.length - 1];
  c.enCursoQuitado = ult?.estado === 'en_curso' ? c.mensajes.pop() : null;
  E.enCurso = null;
  E.conv = c;
  E.personalidad = E.conv.personalidad || null;
  pintarPersonalidades();
  pintarConversacion();
  modoEnviar(false);
  irA('chat');
  suscribirAbierta();
});

function nuevaConversacion() {
  E.enCurso = null;
  E.conv = null;
  pintarConversacion();
  modoEnviar(false);
  suscribirAbierta();
  irA('chat');
  $('#texto').focus();
}

function suscribirAbierta() {
  if (E.ws?.readyState === WebSocket.OPEN) E.ws.send(JSON.stringify({ tipo: 'suscribir', conv: E.conv?.id || null, seq: E.seqEnvio }));
  else conectar().catch(e => aviso(e.message, 'error'));  // al abrir, el propio socket se suscribe
}

function crearEnCurso(autor) {
  const msg = { rol: 'asistente', autor, texto: '', hora: Date.now() / 1000, segmentos: [], estado: 'en_curso' };
  const el = crearMensaje(msg, E.conv?.personalidad ?? E.personalidad);
  $('#bienvenida').hidden = true;
  $('#mensajes').append(el);
  E.enCurso = { msg, el, cont: el.querySelector('.segs'), md: null, fase: el.querySelector('.fase') };
  modoEnviar(true);
}

// ---------- chat / websocket ----------
function conectar() {
  return new Promise((ok, mal) => {
    if (E.ws?.readyState === WebSocket.OPEN) return ok(E.ws);
    const ws = new WebSocket(`ws://${location.host}/ws/chat`);
    ws.onopen = () => {
      E.ws = ws;
      ws.send(JSON.stringify({ tipo: 'suscribir', conv: E.conv?.id || null, seq: E.seqEnvio }));
      ok(ws);
    };
    ws.onerror = () => mal(new Error('No se pudo conectar con el servidor de ' + E.ajustes.nombre));
    ws.onclose = ev => {
      if (ev.code === 4401) { location.reload(); return; }  // M11: sin sesión válida → pantalla de entrada
      if (E.ws === ws) E.ws = null;
      if (E.cerrandoAdrede) return;
      // El turno sigue en el servidor: se reconecta y la suscripción repite lo que falte.
      if (E.enCurso) E.enCurso.fase.textContent = 'Conexión perdida: reconectando…';
      if (!E.reconexion) E.reconexion = setTimeout(() => {
        E.reconexion = null;
        conectar().catch(() => {});  // si falla, su onclose vuelve a programar el intento
      }, 2000);
    };
    ws.onmessage = ev => recibir(JSON.parse(ev.data));
  });
}

let pendienteRender = false;
function recibir(d, repitiendo = false) {
  if (d.tipo === 'estado') { E.activos = d.activos || {}; pintarInsignias(); return; }
  if (d.tipo === 'suscrito') return alSuscribir(d);
  if (d.tipo === 'error') {
    aviso(d.texto, 'error');
    if (d.conv && d.conv === E.conv?.id) abrirConversacion(d.conv);  // la vista no coincidía con el servidor: se rehace
    return;
  }
  if (d.conv && d.conv !== E.conv?.id) {  // otra conversación: solo interesa que termine
    if (d.tipo === 'fin') cargarConversaciones();
    return;
  }
  if (d.tipo === 'conv') {
    Object.assign(E.conv, d.conv_datos);
    $('#titulo-conv').textContent = d.conv_datos.titulo;
    cargarConversaciones();
    return;
  }
  const ec = E.enCurso;
  if (!ec) return;
  const segs = ec.msg.segmentos, ultimo = segs[segs.length - 1];
  if (d.tipo === 'texto') {
    if (ultimo?.tipo === 'texto') ultimo.texto += d.t;
    else {
      segs.push({ tipo: 'texto', texto: d.t });
      ec.cont.querySelectorAll('.md.cursor').forEach(x => x.classList.remove('cursor'));
      ec.md = pintarSegmento(ec.cont, segs[segs.length - 1], false);
    }
    ec.fase.textContent = 'Escribiendo…';
    if (!pendienteRender) {
      pendienteRender = true;
      requestAnimationFrame(() => {
        pendienteRender = false;
        if (E.enCurso !== ec) return;
        const s = segs.filter(x => x.tipo === 'texto').pop();
        renderMd(ec.md, s.texto, false);
        ec.md.classList.add('cursor');
        abajo();
      });
    }
    return;
  }
  ec.cont.querySelectorAll('.md.cursor').forEach(x => x.classList.remove('cursor'));
  if (d.tipo === 'pensamiento') {
    let p = [...segs].reverse().find(x => x.tipo === 'pensamiento' && x.dur == null);
    if (!p || d.fase === 'ini') { p = { tipo: 'pensamiento', id: `p${segs.length}`, t: (Date.now() / 1000 - ec.msg.hora), tokens: 0 }; segs.push(p); }
    if (d.tokens != null) p.tokens = d.tokens;
    if (d.fase === 'fin') p.dur = d.dur;
    ec.fase.textContent = p.dur == null ? `Pensando…${p.tokens ? ` (~${p.tokens} tokens)` : ''}` : 'Pensando…';
    pintarItem(ec.cont, p);
  }
  if (d.tipo === 'herramienta') {
    const s = { ...d, tipo: 'herramienta' };
    segs.push(s);
    ec.fase.textContent = `${d.nombre}${d.resumen ? ': ' + d.resumen : ''}`;
    pintarItem(ec.cont, s);
  }
  if (d.tipo === 'resultado' || d.tipo === 'sub') {
    const s = segs.find(x => x.id === d.id);
    if (!s) return;
    if (d.tipo === 'resultado') Object.assign(s, { resultado: d.resultado, error: d.error, dur: d.dur });
    else { (s.sub ??= []).push(d.item); ec.fase.textContent = `${s.nombre} → ${d.item.nombre || 'escribiendo'}${d.item.resumen ? ': ' + d.item.resumen : ''}`; }
    pintarItem(ec.cont, s);
  }
  if (d.tipo === 'permiso') {
    const s = { ...d, tipo: 'permiso' };
    segs.push(s);
    ec.fase.textContent = d.herramienta === 'AskUserQuestion' ? 'Esperando tu respuesta…' : 'Esperando tu permiso…';
    pintarSegmento(ec.cont, s, false).dataset.perm = d.id;
  }
  if (d.tipo === 'permiso_resuelto') {  // contestado aquí, en otra ventana o antes de recargar
    const s = segs.find(x => x.tipo === 'permiso' && x.id === d.id);
    const card = ec.cont.querySelector(`[data-perm="${CSS.escape(d.id)}"]`);
    if (s && card) {
      s.respuesta = d.respuesta;
      card.replaceWith(pintarSegmento(document.createElement('div'), s, true));
    }
    ec.fase.textContent = 'Continuando…';
  }
  if (d.tipo === 'cola') ec.fase.textContent = `En cola: ${d.posicion}.ª en espera (tope de ${d.tope} conversaciones trabajando a la vez)`;
  if (d.tipo === 'aviso' && !repitiendo) aviso(d.texto);
  if (d.tipo === 'fin') { finalizar(d.mensaje); sondearLimites(); }
  abajo();
}

function detallePermiso(d) {
  const e = d.entrada || {};
  const recorta = (t, n = 30) => { const l = String(t ?? '').split('\n'); return l.slice(0, n).join('\n') + (l.length > n ? `\n… (${l.length - n} líneas más)` : ''); };
  if (d.herramienta === 'Bash') return `<pre><code>${esc(e.command)}</code></pre>`;
  if (d.herramienta === 'Write') return `<div class="ruta">${esc(e.file_path)}</div><pre><code>${esc(recorta(e.content))}</code></pre>`;
  if (d.herramienta === 'Edit') return `<div class="ruta">${esc(e.file_path)}</div><pre class="diff"><code><span class="del">${esc(recorta(e.old_string, 12))}</span>\n<span class="add">${esc(recorta(e.new_string, 12))}</span></code></pre>`;
  return `<pre><code>${esc(recorta(JSON.stringify(e, null, 2)))}</code></pre>`;
}

// Respuesta a la suscripción: si la conversación abierta está trabajando, se rehace su respuesta en curso
// con los eventos acumulados (vale igual tras recargar la página, cambiar de conversación o reconectar).
function alSuscribir(d) {
  if (d.conv !== (E.conv?.id || null) || d.seq !== E.seqEnvio) return;  // respuesta vieja: ya se envió otra cosa
  if (!d.activo) {
    if (E.enCurso || E.conv?.enCursoQuitado) abrirConversacion(E.conv.id);  // terminó mientras tanto: se lee entera
    return;
  }
  if (E.enCurso) E.enCurso.el.replaceWith();
  crearEnCurso(E.conv.enCursoQuitado?.autor || E.ajustes.nombre);
  if (d.estado === 'cola') E.enCurso.fase.textContent = 'En cola…';
  for (const ev of d.eventos) recibir(ev, true);
  abajo(true);
}

function responderPermiso(card, d, datos, texto) {
  E.ws?.send(JSON.stringify({ tipo: 'permiso', conv: d.conv || E.conv?.id, id: d.id, ...datos }));
  card.classList.add('resuelto');
  card.innerHTML = `<div class="resuelto-txt">${icono(datos.permitir ? 'check' : 'x')}${esc(texto)}</div>`;
  if (E.enCurso) E.enCurso.fase.textContent = 'Continuando…';
}

function tarjetaPermiso(d) {
  const card = document.createElement('div');
  card.className = 'permiso';
  card.innerHTML = `<div class="perm-cab">${icono('alerta')}<b>${esc(E.ajustes.nombre)} quiere usar ${esc(d.herramienta)}</b><span>${esc(d.descripcion)}</span></div>
    ${detallePermiso(d)}
    <div class="fila-botones"><button class="primario" data-r="si">Permitir</button>
    ${d.siempre ? '<button class="secundario" data-r="siempre">Permitir siempre</button>' : ''}
    <button class="secundario" data-r="no">Denegar</button></div>`;
  card.querySelectorAll('button').forEach(b => b.onclick = () => {
    const r = b.dataset.r;
    responderPermiso(card, d, { permitir: r !== 'no', siempre: r === 'siempre' },
      r === 'no' ? `Denegado: ${d.herramienta}` : `Permitido${r === 'siempre' ? ' (siempre)' : ''}: ${d.herramienta} ${d.descripcion || ''}`);
  });
  return card;
}

function tarjetaPregunta(d) {
  const card = document.createElement('div');
  card.className = 'permiso pregunta';
  const preguntas = d.entrada?.questions || [];
  card.innerHTML = preguntas.map((q, i) => `<div class="preg" data-i="${i}">
      <div class="perm-cab">${icono('info')}<b>${esc(q.question)}</b></div>
      <div class="opciones">${(q.options || []).map(o => `<label class="opcion"><input type="${q.multiSelect ? 'checkbox' : 'radio'}" name="p${i}" value="${esc(o.label)}"><span><b>${esc(o.label)}</b><small>${esc(o.description || '')}</small></span></label>`).join('')}
      <label class="opcion"><input type="${q.multiSelect ? 'checkbox' : 'radio'}" name="p${i}" value="__otro"><span><b>Otro</b><input class="otro" placeholder="Escribe tu respuesta"></span></label></div></div>`).join('') +
    `<div class="fila-botones"><button class="primario" data-r="si">Responder</button><button class="secundario" data-r="no">Omitir</button></div>`;
  card.querySelectorAll('.otro').forEach(inp => inp.onfocus = () => { inp.closest('.opcion').querySelector('input').checked = true; });
  card.querySelector('[data-r=si]').onclick = () => {
    const respuestas = {};
    for (const [i, q] of preguntas.entries()) {
      const marcadas = [...card.querySelectorAll(`[name=p${i}]:checked`)].map(x => x.value === '__otro' ? x.closest('.opcion').querySelector('.otro').value.trim() : x.value).filter(Boolean);
      if (!marcadas.length) return aviso(`Responde: ${q.question}`, 'error');
      respuestas[q.question] = marcadas.join(', ');
    }
    responderPermiso(card, d, { permitir: true, respuestas }, Object.values(respuestas).join(' · '));
  };
  card.querySelector('[data-r=no]').onclick = () => responderPermiso(card, d, { permitir: false, motivo: 'El usuario ha omitido la pregunta.' }, 'Pregunta omitida');
  return card;
}

// Aviso si el turno termina con la pestaña fuera de foco (turnos largos: builds, instalaciones, modelo
// local). Título + notificación del navegador; el título vuelve solo al regresar (ver iniciar()).
function avisarRespuestaLista(m) {
  document.title = `✓ Respuesta lista — ${E.ajustes.nombre}`;
  if (typeof Notification === 'undefined' || Notification.permission !== 'granted') return;
  const resumen = (m.texto || '').replace(/\s+/g, ' ').trim().slice(0, 140) || '(sin texto)';
  const n = new Notification(`${m.autor || E.ajustes.nombre} respondió`, { body: resumen });
  n.onclick = () => { window.focus(); n.close(); };
}

function finalizar(m) {
  const ec = E.enCurso;
  if (!ec) return;
  E.enCurso = null;
  if (document.hidden) avisarRespuestaLista(m);
  const nuevo = crearMensaje(m, E.conv?.personalidad);
  ec.el.replaceWith(nuevo);
  E.conv?.mensajes?.push(m);
  modoEnviar(false);
  abajo();
  cargarConversaciones();
  cargarPersonalidades();
  cargarSkills();
  refrescarArbolAbierto();
}

function modoEnviar(enCurso) {
  const b = $('#btn-enviar');
  b.classList.toggle('parar', enCurso);
  b.innerHTML = icono(enCurso ? 'parar' : 'enviar');
  b.title = enCurso ? 'Detener' : 'Enviar (Enter)';
}

const enviar = conError(async () => {
  if (E.enCurso) {
    E.ws?.send(JSON.stringify({ tipo: 'parar', conv: E.conv?.id }));
    return;
  }
  const texto = $('#texto').value.trim();
  if (!texto) return;
  if (texto.startsWith('/') && await comandoInterfaz(texto)) return;
  registrarUsoSkill(texto);
  const ws = await conectar();
  const persAutor = E.personalidades.find(p => p.id === E.personalidad);
  const u = { rol: 'usuario', texto, hora: Date.now() / 1000, adjuntos: E.adjuntos.map(a => a.ruta) };
  $('#bienvenida').hidden = true;
  $('#mensajes').append(crearMensaje(u));
  // El id lo pone la página: así la conversación nueva se puede suscribir desde el primer evento.
  if (!E.conv) E.conv = { id: crypto.randomUUID(), titulo: texto.split('\n')[0].slice(0, 60), mensajes: [], personalidad: E.personalidad };
  E.conv.mensajes.push(u);
  E.conv.enCursoQuitado = null;
  E.seqEnvio++;
  crearEnCurso(persAutor?.nombre || E.ajustes.nombre);
  abajo(true);
  ws.send(JSON.stringify({
    tipo: 'enviar', conv: E.conv.id, texto, modelo: $('#sel-modelo').value,
    personalidad: E.personalidad, adjuntos: u.adjuntos, modo: E.conv?.modo || E.modoPendiente || null,
  }));
  E.modoPendiente = null;
  $('#texto').value = '';
  autoAltura();
  E.adjuntos = [];
  pintarAdjuntos();
});

const ETIQUETAS_MODO = { crear_personalidad: 'Creando personalidad', crear_skill: 'Creando skill', actualizar_kit: 'Actualizando el kit', ordenar_carpeta: 'Ordenando proyectos', instalar_kit: 'Instalando Claudio' };

function pintarEtiquetaModo(modo) {
  $('#etq-modo').hidden = !ETIQUETAS_MODO[modo];
  $('#etq-modo').textContent = ETIQUETAS_MODO[modo] || '';
}

function iniciarModo(modo, texto) {
  nuevaConversacion();
  E.modoPendiente = modo;
  E.personalidad = null;
  pintarPersonalidades();
  pintarEtiquetaModo(modo);
  $('#texto').value = texto;
  enviar();
}

const crearPersonalidad = idea => iniciarModo('crear_personalidad',
  'Quiero crear una personalidad nueva.' + (idea ? ` Idea inicial: ${idea}` : ' Aún no tengo clara la idea: ayúdame a definirla.'));

const crearSkill = idea => iniciarModo('crear_skill',
  'Quiero crear una skill nueva.' + (idea ? ` Idea inicial: ${idea}` : ' Aún no tengo clara la idea: ayúdame a definirla.'));

const ordenarCarpeta = async () => {
  if (!await confirmar('Jade evaluará la carpeta de proyectos y te propondrá cómo agruparla. Nada se mueve sin que apruebes el plan, y se puede deshacer. ¿Empezar?', 'Empezar')) return;
  iniciarModo('ordenar_carpeta', 'Ordena mi carpeta de proyectos: evalúa su contenido y propónme cómo agruparla.');
};

// ---------- skills rápidas ----------
const cargarSkills = conError(async () => {
  E.skills = await api('/api/skills');
  const cont = $('#skills-rapidas');
  cont.innerHTML = '';
  for (const s of E.skills.filter(x => x.fijada)) {
    const b = document.createElement('button');
    b.title = s.descripcion || s.nombre;
    b.innerHTML = `${icono('bombilla')}<b>${esc(s.etiqueta)}</b><small>${esc(s.descripcion || 'Skill')}</small>`;
    b.onclick = () => { $('#texto').value = `/${s.nombre} `; $('#texto').focus(); autoAltura(); };
    cont.append(b);
  }
  const nueva = document.createElement('button');
  nueva.className = 'nueva';
  nueva.innerHTML = `${icono('mas')}<b>Añadir skill</b><small>El asistente te entrevista y la crea</small>`;
  nueva.onclick = () => { $('#form-skill').reset(); $('#dlg-skill').showModal(); };
  const elegir = document.createElement('button');
  elegir.className = 'nueva';
  elegir.innerHTML = `${icono('check')}<b>Elegir skills</b><small>Qué botones aparecen aquí</small>`;
  elegir.onclick = abrirElegirSkills;
  cont.append(nueva, elegir);
});

function abrirElegirSkills() {
  const lista = $('#lista-elegir-skills');
  lista.innerHTML = '';
  const grupo = (titulo, skills) => {
    if (!skills.length) return;
    const h = document.createElement('h4');
    h.textContent = titulo;
    lista.append(h);
    for (const s of skills) {
      const l = document.createElement('label');
      l.className = 'opcion';
      l.innerHTML = `<input type="checkbox" value="${esc(s.nombre)}" ${s.fijada ? 'checked' : ''}><span><b>${esc(s.etiqueta)}</b><small>${esc(s.descripcion || '')}</small></span>`;
      lista.append(l);
    }
  };
  grupo('Tus skills', E.skills.filter(s => s.propia));
  grupo('Otras skills', E.skills.filter(s => !s.propia));
  $('#dlg-elegir-skills').showModal();
}

const registrarUsoSkill = conError(async texto => {
  const nombre = /^\/([\w.:-]+)/.exec(texto)?.[1];
  if (nombre && E.skills?.some(s => s.nombre === nombre)) await api('/api/skills/uso', { method: 'POST', body: JSON.stringify({ nombre }) });
});

function autoAltura() { const t = $('#texto'); t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight, 200) + 'px'; }

// ---------- adjuntos ----------
function pintarAdjuntos() {
  const c = $('#adjuntos-pend');
  c.innerHTML = '';
  E.adjuntos.forEach((a, i) => {
    const s = document.createElement('span');
    s.className = 'chip';
    s.innerHTML = `${esc(a.nombre)}<button title="Quitar">${icono('x')}</button>`;
    s.querySelector('button').onclick = () => { E.adjuntos.splice(i, 1); pintarAdjuntos(); };
    c.append(s);
  });
}

const subir = conError(async files => {
  for (const f of files) {
    const fd = new FormData();
    fd.append('fichero', f);
    E.adjuntos.push(await api('/api/adjuntar', { method: 'POST', body: fd }));
    pintarAdjuntos();
  }
});

// ---------- personalidades ----------
function pintarPersonalidades() {
  const c = $('#lista-pers');
  c.innerHTML = '';
  const todas = [...E.personalidades, { id: null, nombre: 'Asistente general', rol: '', descripcion: E.ajustes.nombre + ', el orquestador: equilibrado, útil y versátil.' }];
  for (const p of todas) {
    const b = document.createElement('button');
    b.className = `pers ${E.personalidad === p.id ? 'activo' : ''}`;
    b.innerHTML = `${avatarHtml(p.id, false)}<div><b>${esc(p.nombre)}${p.rol ? ` (${esc(p.rol)})` : ''}</b><small>${esc(p.descripcion)}</small></div>${icono('check', 'marca-sel')}`;
    b.onclick = () => elegirPersonalidad(p.id);
    c.append(b);
  }
  const act = E.personalidades.find(p => p.id === E.personalidad);
  $('#nombre-activo').textContent = act?.nombre || E.ajustes.nombre;
}

const elegirPersonalidad = conError(async id => {
  E.personalidad = id;
  pintarPersonalidades();
  if (E.conv?.id) {
    await api(`/api/conversaciones/${E.conv.id}`, { method: 'PATCH', body: JSON.stringify({ personalidad: id }) });
    E.conv.personalidad = id;
  }
  const p = E.personalidades.find(x => x.id === id);
  aviso(p ? `Habla ${p.nombre}${p.rol ? ', ' + p.rol : ''}.` : 'Habla ' + E.ajustes.nombre + '.');
});

const cargarPersonalidades = conError(async () => {
  E.personalidades = await api('/api/personalidades');
  pintarPersonalidades();
});

// ---------- árbol de proyectos ----------
const abiertos = new Set();

// Popup de descripción al dejar el cursor 2s sobre un nodo con "desc" (DESCRIPCION.md local,
// o el campo que ya trae Servergon para lo compartido).
let elDescripcion = null;
function ocultarDescripcion() { elDescripcion?.remove(); elDescripcion = null; }
function mostrarDescripcion(n, texto) {
  ocultarDescripcion();
  elDescripcion = document.createElement('div');
  elDescripcion.className = 'tip-proyecto';
  elDescripcion.textContent = texto;
  document.body.append(elDescripcion);
  const r = n.getBoundingClientRect(), tr = elDescripcion.getBoundingClientRect();
  let left = Math.min(r.left, window.innerWidth - tr.width - 8);
  let top = r.bottom + 6;
  if (top + tr.height > window.innerHeight - 8) top = r.top - tr.height - 6;
  elDescripcion.style.left = `${Math.max(8, left)}px`;
  elDescripcion.style.top = `${Math.max(8, top)}px`;
}
function engancharDescripcion(n, texto) {
  let espera = null;
  n.addEventListener('mouseenter', () => { clearTimeout(espera); espera = setTimeout(() => mostrarDescripcion(n, texto), 2000); });
  n.addEventListener('mouseleave', () => { clearTimeout(espera); ocultarDescripcion(); });
  n.addEventListener('mousedown', () => { clearTimeout(espera); ocultarDescripcion(); });
}

async function pintarNivel(cont, ruta, remoto = false) {
  const r = await api(`${remoto ? '/api/compartidos/arbol' : '/api/arbol'}?ruta=${encodeURIComponent(ruta)}`);
  cont.innerHTML = '';
  for (const it of r.items) {
    const clave = (remoto ? 'compartido:' : '') + it.ruta;
    const fila = document.createElement('div');
    const n = document.createElement('div');
    n.className = 'nodo';
    const ext = it.nombre.split('.').pop().toLowerCase();
    n.innerHTML = it.dir
      ? `${icono('flecha', 'flecha')}${icono('carpeta', 'ico-c')}<span>${esc(it.nombre)}</span>`
      : `<span style="width:16px"></span>${icono('archivo', 'ico-f ' + ext)}<span>${esc(it.nombre)}</span>`;
    // Con descripción (DESCRIPCION.md local, o el "desc" que ya trae Servergon para lo
    // compartido) el popup al pasar 2s el cursor la sustituye; si no, el title nativo con la ruta.
    if (it.desc) engancharDescripcion(n, it.desc); else n.title = it.ruta;
    fila.append(n);
    if (it.dir) {
      const hijos = document.createElement('div');
      hijos.className = 'hijos';
      fila.append(hijos);
      const alternar = conError(async () => {
        if (abiertos.has(clave)) { abiertos.delete(clave); hijos.innerHTML = ''; n.classList.remove('abierto'); }
        else { abiertos.add(clave); n.classList.add('abierto'); await pintarNivel(hijos, it.ruta, remoto); }
      });
      n.onclick = alternar;
      if (abiertos.has(clave)) { n.classList.add('abierto'); await pintarNivel(hijos, it.ruta, remoto); }
    } else {
      n.onclick = () => abrirArchivo(it.ruta, remoto);
    }
    cont.append(fila);
  }
  return r;
}

// Nodo fijo "Proyectos compartidos": lo que hay en el servidor de actualizaciones aparte de su
// propia carpeta de actualización y las de backup. Mismo árbol, pero contra /api/compartidos/*
// en vez del sistema de archivos local (ver memoria servidor-archivos-lan-55).
function nodoCompartidos(cont) {
  const clave = 'compartido:';
  const fila = document.createElement('div');
  const n = document.createElement('div');
  n.className = 'nodo';
  n.innerHTML = `${icono('flecha', 'flecha')}${icono('carpeta', 'ico-c')}<span>Proyectos compartidos</span>`;
  n.title = 'Servidor · ' + E.ajustes.actualizaciones_servidor;
  fila.append(n);
  const hijos = document.createElement('div');
  hijos.className = 'hijos';
  fila.append(hijos);
  const alternar = conError(async () => {
    if (abiertos.has(clave)) { abiertos.delete(clave); hijos.innerHTML = ''; n.classList.remove('abierto'); }
    else { abiertos.add(clave); n.classList.add('abierto'); await pintarNivel(hijos, '', true); }
  });
  n.onclick = alternar;
  cont.append(fila);
  if (abiertos.has(clave)) { n.classList.add('abierto'); pintarNivel(hijos, '', true); }
}

const cargarArbol = conError(async () => {
  const r = await pintarNivel($('#arbol'), '');
  $('#raiz-nombre').textContent = r.raiz;
  if (E.ajustes?.actualizaciones_servidor) nodoCompartidos($('#arbol'));
});
function refrescarArbolAbierto() { cargarArbol(); }

// ---------- visor de archivos ----------
function tablaCsv(texto) {
  const filas = texto.split(/\r?\n/).filter(Boolean).slice(0, 301);
  const sep = (filas[0].match(/;/g) || []).length > (filas[0].match(/,/g) || []).length ? ';' : ',';
  const partir = l => l.split(sep).map(c => c.replace(/^"|"$/g, ''));
  const [cab, ...resto] = filas.map(partir);
  return `<table><thead><tr>${cab.map(c => `<th>${esc(c)}</th>`).join('')}</tr></thead><tbody>` +
    resto.map(f => `<tr>${f.map(c => `<td>${esc(c)}</td>`).join('')}</tr>`).join('') + '</tbody></table>' +
    (filas.length > 300 ? '<p class="sub">Mostrando las primeras 300 filas.</p>' : '');
}

const abrirArchivo = conError(async (ruta, remoto = false) => {
  const dlg = $('#dlg-archivo'), cuerpo = $('#dlg-archivo-cuerpo');
  const nombre = ruta.split('/').pop(), ext = nombre.split('.').pop().toLowerCase();
  const url = `${remoto ? '/api/compartidos/archivo' : '/api/archivo'}?ruta=${encodeURIComponent(ruta)}`;
  $('#dlg-archivo-titulo').textContent = nombre;
  $('#dlg-archivo-descargar').href = url + '&descargar=1';
  // Mencionar en el chat solo tiene sentido para archivos locales: Claude Code lee rutas de
  // este disco, no las del servidor de proyectos compartidos (que solo se sirve por HTTP).
  $('#dlg-archivo-mencionar').hidden = remoto;
  $('#dlg-archivo-mencionar').onclick = remoto ? null
    : () => { $('#texto').value += (/\s$|^$/.test($('#texto').value) ? '' : ' ') + ruta + ' '; dlg.close(); irA('chat'); $('#texto').focus(); };
  // El tipo real (mimetype) decide el visor: un .mp4 o un .zip no se intentan leer como texto.
  const info = await api(`${remoto ? '/api/compartidos/archivo/info' : '/api/archivo/info'}?ruta=${encodeURIComponent(ruta)}`);
  const tipo = info.tipo || '';
  const textual = !tipo || tipo.startsWith('text/') || /json|xml|javascript|x-sh|yaml|toml/.test(tipo);
  if (tipo.startsWith('image/') || ['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp'].includes(ext)) cuerpo.innerHTML = `<img src="${url}" alt="" style="max-width:100%">`;
  else if (tipo.startsWith('video/')) cuerpo.innerHTML = `<video src="${url}" controls style="max-width:100%;max-height:70vh"></video>`;
  else if (tipo.startsWith('audio/')) cuerpo.innerHTML = `<audio src="${url}" controls style="width:100%"></audio>`;
  else if (ext === 'pdf' || tipo === 'application/pdf') cuerpo.innerHTML = `<iframe src="${url}" style="width:100%;height:100%;border:0"></iframe>`;
  else if (!textual) cuerpo.innerHTML = `<p class="sub">No hay vista previa para este tipo de archivo (${esc(tipo)}). Usa el botón de descargar.</p>`;
  else {
    const texto = await api(url);
    if (ext === 'md') renderMd(cuerpo, texto, true);
    else if (ext === 'csv') cuerpo.innerHTML = tablaCsv(texto);
    else {
      const l = hljs.getLanguage(ext) ? ext : null;
      cuerpo.innerHTML = `<pre><code class="hljs">${l ? hljs.highlight(texto, { language: l }).value : esc(texto)}</code></pre>`;
    }
  }
  dlg.showModal();
});

// ---------- páginas ----------
function irA(vista) {
  $$('#nav button').forEach(b => b.classList.toggle('activo', b.dataset.vista === vista));
  $$('.vista').forEach(v => v.hidden = v.id !== `vista-${vista}`);
  if (vista === 'agentes') pintarCatalogo('/api/agentes', '#rej-agentes');
  if (vista === 'skills') pintarCatalogo('/api/skills', '#rej-skills');
  if (vista === 'modelos') pintarModelos();
  if (vista === 'ajustes') pintarAjustes();
}

const pintarCatalogo = conError(async (url, sel) => {
  const items = await api(url);
  $(sel).innerHTML = items.length ? items.map(i => `<div class="item"><h3>${esc(i.nombre)}<span class="etiqueta">${esc(i.origen)}</span></h3>
    <p>${esc(i.descripcion)}</p><div class="meta">${i.herramientas ? 'Herramientas: ' + esc(i.herramientas) : ''}${i.modelo ? ' · Modelo: ' + esc(i.modelo) : ''}</div></div>`).join('')
    : '<p class="sub">No hay ninguno instalado.</p>';
});

function pintarModelos() {
  $('#rej-modelos').innerHTML = E.modelos.map(m => `<div class="item seleccionable ${m.id === E.ajustes.modelo ? 'seleccionado' : ''}" data-id="${m.id}">
    <h3>${esc(m.nombre)}${m.id === E.ajustes.modelo ? '<span class="etiqueta">por defecto</span>' : ''}</h3><p>${esc(m.desc)}</p></div>`).join('');
  $$('#rej-modelos .item').forEach(el => el.onclick = conError(async () => {
    E.ajustes = await api('/api/ajustes', { method: 'PUT', body: JSON.stringify({ modelo: el.dataset.id }) });
    if (!E.conv) $('#sel-modelo').value = E.ajustes.modelo;
    pintarModelos();
    aviso('Modelo por defecto actualizado');
  }));
}

function pintarAjustes() {
  const f = $('#form-ajustes');
  f.nombre.value = E.ajustes.nombre;
  f.raiz.value = E.ajustes.raiz;
  f.permisos.innerHTML = E.ajustes.opciones_permisos.map(p => `<option>${p}</option>`).join('');
  f.permisos.value = E.ajustes.permisos;
  f.tema.value = E.ajustes.tema;
  f.actualizaciones_servidor.value = E.ajustes.actualizaciones_servidor || '';
  f.paralelo.value = E.ajustes.paralelo ?? '';
  f.tts_velocidad.value = E.ajustes.tts_velocidad;
  $('#tts-vel-txt').textContent = `${E.ajustes.tts_velocidad > 0 ? '+' : ''}${E.ajustes.tts_velocidad} %`;
  cargarVocesTts();
  pintarRemoto().catch(e => aviso(e.message, 'error'));
}

// ---------- M11 acceso desde la red y M12 bot de Telegram ----------
const lineas = t => t.split(/\r?\n/).map(x => x.trim()).filter(Boolean);

async function pintarRemoto() {
  const yo = await api('/api/acceso/yo');
  $('#acceso-solo-equipo').hidden = yo.local;
  $('#form-acceso').hidden = !yo.local;
  $('#form-telegram').hidden = !yo.local;
  $$('.remoto-titulo')[1].hidden = !yo.local;
  if (!yo.local) return;
  pintarAcceso(await api('/api/acceso'));
  pintarTelegram(await api('/api/telegram'));
}

function pintarAcceso(a) {
  const f = $('#form-acceso');
  f.activo.checked = a.activo;
  f.usuario.value = a.usuario;
  f.contrasena.value = '';
  f.contrasena.placeholder = a.configurado ? 'vacío: conserva la actual' : 'sin contraseña: nadie puede entrar desde la red';
  f.permitidas.value = a.permitidas.join('\n');
  f.bloqueadas.value = a.bloqueadas.join('\n');
  f.hosts_extra.value = a.hosts_extra.join('\n');
  $('#acceso-escucha').textContent = a.escucha_lan ? '· escuchando en la red' : '· solo en este equipo';
  const reiniciar = a.reiniciar ? ' Cierra y abre ClaudioUI para que el cambio de escucha tenga efecto.' : '';
  $('#acceso-dirs').textContent = (a.escucha_lan && a.direcciones.length ? `Desde otro equipo: ${a.direcciones.join(' · ')}` : '') + reiniciar;
  const acc = ip => `<button type="button" data-ip="${esc(ip)}" data-a="bloquear">Bloquear</button>
    <button type="button" data-ip="${esc(ip)}" data-a="desbloquear">Desbloquear</button>
    <button type="button" data-ip="${esc(ip)}" data-a="permitir_solo">Permitir solo esta IP</button>
    <button type="button" data-ip="${esc(ip)}" data-a="quitar_permiso">Quitar permiso</button>`;
  $('#acceso-intentos').innerHTML = a.intentos.length
    ? '<tr><th>Fecha</th><th>IP</th><th>Usuario</th><th>Resultado</th><th></th></tr>' + a.intentos.map(i =>
      `<tr><td>${esc(i.fecha)}</td><td>${esc(i.ip)}</td><td>${esc(i.usuario)}</td><td>${esc(i.resultado)}</td><td>${acc(i.ip)}</td></tr>`).join('')
    : '<tr><td>Sin intentos.</td></tr>';
  $$('#acceso-intentos button').forEach(b => b.onclick = conError(async () => {
    pintarAcceso(await api('/api/acceso/ip', { method: 'POST', body: JSON.stringify({ accion: b.dataset.a, ip: b.dataset.ip }) }));
    aviso('Hecho');
  }));
}

function pintarTelegram(t) {
  const f = $('#form-telegram');
  f.activo.checked = t.activo;
  f.token.value = '';
  f.token.placeholder = t.configurado ? 'guardado (vacío: lo conserva)' : 'pega aquí el token';
  $('#tg-token-info').textContent = t.configurado ? 'Hay un token guardado. No se muestra nunca.' : 'Sin token.';
  f.ids.value = t.ids.join('\n');
  f.modelo.innerHTML = '<option value="">El general</option>' + E.modelos.map(m => `<option value="${m.id}">${esc(m.nombre)}</option>`).join('');
  f.modelo.value = t.modelo || '';
  $('#tg-estado').textContent = t.en_marcha ? '· en marcha' : '· parado' + (t.error ? ` · último error: ${t.error}` : '');
  const btn = $('#tg-prueba');
  btn.disabled = t.prueba_restante > 0;
  if (t.prueba_restante > 0) setTimeout(() => { btn.disabled = false; }, t.prueba_restante * 1000);
  $('#tg-chats').innerHTML = t.ids.map(id => `<div>Chat ${id}
    ${t.chats[id] ? `<button type="button" data-conv="${esc(t.chats[id])}">Ver conversación</button>` : ''}
    <button type="button" data-id="${id}" data-a="desautorizar">Desautorizar</button></div>`).join('');
  $('#tg-intentos').innerHTML = t.intentos.length
    ? '<tr><th>Fecha</th><th>Nombre</th><th>@usuario</th><th>ID</th><th>Primeras palabras</th><th></th></tr>' + t.intentos.map(i =>
      `<tr><td>${esc(i.fecha)}</td><td>${esc(i.nombre)}</td><td>${esc(i.usuario)}</td><td>${i.id}</td><td>${esc(i.texto)}</td>
       <td><button type="button" data-id="${i.id}" data-a="autorizar">Autorizar</button>
       <button type="button" data-id="${i.id}" data-a="rechazar">Rechazar</button></td></tr>`).join('')
    : '<tr><td>Sin intentos.</td></tr>';
  $$('#tg-chats button[data-a], #tg-intentos button').forEach(b => b.onclick = conError(async () => {
    pintarTelegram(await api('/api/telegram/chat', { method: 'POST', body: JSON.stringify({ accion: b.dataset.a, id: b.dataset.id }) }));
    aviso('Hecho');
  }));
  $$('#tg-chats button[data-conv]').forEach(b => b.onclick = () => abrirConversacion(b.dataset.conv));
}

function eventosRemoto() {
  $('#form-acceso').onsubmit = conError(async e => {
    e.preventDefault();
    const f = e.target;
    const d = { activo: f.activo.checked, usuario: f.usuario.value, permitidas: lineas(f.permitidas.value),
      bloqueadas: lineas(f.bloqueadas.value), hosts_extra: lineas(f.hosts_extra.value) };
    if (f.contrasena.value) d.contrasena = f.contrasena.value;
    pintarAcceso(await api('/api/acceso', { method: 'PUT', body: JSON.stringify(d) }));
    aviso('Acceso guardado');
  });
  $('#acceso-cerrar-todas').onclick = conError(async () => {
    await api('/api/acceso/cerrar-todas', { method: 'POST' });
    aviso('Todas las sesiones de la red cerradas');
  });
  $('#acceso-salir').onclick = conError(async () => {
    await api('/api/acceso/salir', { method: 'POST' });
    location.reload();
  });
  $('#form-telegram').onsubmit = conError(async e => {
    e.preventDefault();
    const f = e.target;
    const d = { activo: f.activo.checked, ids: lineas(f.ids.value), modelo: f.modelo.value };
    if (f.token.value.trim()) d.token = f.token.value.trim();
    const t = await api('/api/telegram', { method: 'PUT', body: JSON.stringify(d) });
    pintarTelegram(t);
    aviso(t.recargado ? 'Bot guardado y recargado' : 'Sin cambios en el bot');
  });
  $('#tg-prueba').onclick = conError(async () => {
    $('#tg-prueba').disabled = true;
    try {
      await api('/api/telegram/prueba', { method: 'POST' });
      aviso('Prueba enviada al primer ID');
    } finally {
      pintarTelegram(await api('/api/telegram'));
    }
  });
}

async function cargarVocesTts() {
  const sel = $('#form-ajustes').tts_voz;
  sel.innerHTML = `<option value="${esc(E.ajustes.tts_voz)}">${esc(E.ajustes.tts_voz)}</option>`;
  sel.value = E.ajustes.tts_voz;
  try {
    const voces = await api('/api/tts/voces');
    const g = { Female: 'mujer', Male: 'hombre' };
    sel.innerHTML = voces.map(v => `<option value="${esc(v.id)}">${esc(v.id.split('-').slice(2).join('-').replace(/Neural$/, ''))} · ${esc(v.idioma)} · ${g[v.genero] || v.genero}</option>`).join('');
    if (!voces.some(v => v.id === E.ajustes.tts_voz)) sel.insertAdjacentHTML('afterbegin', `<option value="${esc(E.ajustes.tts_voz)}">${esc(E.ajustes.tts_voz)}</option>`);
    sel.value = E.ajustes.tts_voz;
  } catch (e) { $('#tts-estado').textContent = e.message; }
}

// ---------- actualizaciones ----------
// Al arrancar: ¿hay una versión publicada más nueva? (servidor en Ajustes; sin servidor no se mira nada)
async function comprobarActualizacion() {
  const b = $('#btn-update');
  b.hidden = true;
  E.actualizacion = null;
  try {
    const r = await api('/api/actualizacion');
    if (!r.configurado) return;
    E.actualizacion = r;
    if (r.estado === 'disponible') {
      b.hidden = false;
      b.title = `Versión ${r.remota.version} publicada (instalada: ${r.instalada || 'desconocida'})`;
    }
  } catch (e) {
    E.actualizacion = { error: e.message };
  }
  pintarVersion();
}

$('#btn-update').onclick = conError(async () => {
  const r = E.actualizacion;
  const ok = await confirmar(`¿Instalar la versión ${r.remota.version} (${r.remota.archivos} archivos, ${Math.round(r.remota.tamano / 1024)} KB)? `
    + 'Se hace copia de seguridad, se reinicia la interfaz unos segundos y, si algo falla, vuelve sola a la versión actual.', 'Instalar');
  if (!ok) return;
  await api('/api/actualizacion/instalar', { method: 'POST' });
  seguirActualizacion(r.remota.version);
});

// Mientras se instala, el servidor se reinicia: los fallos de conexión son normales y se reintenta.
async function seguirActualizacion(version) {
  const b = $('#btn-update');
  b.disabled = true;
  const fin = Date.now() + 5 * 60 * 1000;
  while (Date.now() < fin) {
    await new Promise(r => setTimeout(r, 1500));
    let s;
    try { s = await api('/api/actualizacion/estado'); } catch { b.textContent = 'reiniciando…'; continue; }
    b.textContent = { descargando: 'descargando…', comprobando: 'comprobando…', instalando: 'instalando…',
      reiniciando: 'reiniciando…', revirtiendo: 'revirtiendo…' }[s.estado] || b.textContent;
    b.title = s.mensaje || '';
    if (s.estado === 'ok') { aviso(`Actualizada a ${version}. Recargando…`); setTimeout(() => location.reload(), 1200); return; }
    if (s.estado === 'revertido' || s.estado === 'error') {
      b.disabled = false; b.textContent = 'update disponible';
      aviso(s.mensaje, 'error');
      return comprobarActualizacion();
    }
  }
  b.disabled = false; b.textContent = 'update disponible';
  aviso('La actualización no ha terminado en 5 minutos: mira datos/actualizacion.log.', 'error');
}

// Kit completo (reglas, agentes, skills): si hay uno publicado más nuevo que la marca del CLAUDE.md, botón que lo
// descarga y abre una conversación en la que el asistente lo aplica (fusiona y pregunta; no se sustituye nada).
async function comprobarKit() {
  const b = $('#btn-kit');
  b.hidden = true;
  try {
    const r = await api('/api/kit');
    if (r.instalar) {  // primera vez: el instalador trajo el kit y aún no hay ninguna instalación
      E.kit = r;
      b.textContent = 'Instalar Claudio';
      b.title = `Configura reglas, memoria, agentes y skills con el kit ${r.incluido.version} incluido en la instalación`;
      b.hidden = false;
      return;
    }
    if (!r.configurado || !r.publicado || !r.disponible) return;
    E.kit = r;
    b.textContent = `kit ${r.remoto.version} disponible`;
    b.title = `Kit ${r.remoto.version}${r.remoto.fecha ? ` (${r.remoto.fecha})` : ''} publicado en GitHub; instalado: ${r.instalada || 'sin marca'}`;
    b.hidden = false;
  } catch (e) {
    b.hidden = false; b.textContent = 'kit: error'; b.title = `No se pudo comprobar el kit: ${e.message}`; E.kit = null;
  }
}

$('#btn-kit').onclick = conError(async () => {
  if (!E.kit) return aviso($('#btn-kit').title, 'error');
  if (E.kit.instalar) {
    const ok = await confirmar(`¿Instalar Claudio (kit ${E.kit.incluido.version})? Se abre una conversación en la que `
      + 'el asistente detecta el equipo, te hace una entrevista corta y monta reglas, memoria, agentes y skills. '
      + 'Te pregunta antes de tocar nada que ya exista. Tienes que estar delante para responder.', 'Instalar');
    if (!ok) return;
    iniciarModo('instalar_kit', 'Instala Claudio en este equipo con el kit incluido en la instalación.');
    $('#btn-kit').hidden = true;
    return;
  }
  const ok = await confirmar(`¿Actualizar el kit a ${E.kit.remoto.version}? Se abre una conversación en la que `
    + `${E.ajustes.nombre} usa la skill «actualizar» con la versión ya descargada de GitHub: te enseña qué cambia y te pregunta `
    + 'antes de tocar nada que ya exista. Tienes que estar delante para aprobar.', 'Actualizar');
  if (!ok) return;
  iniciarModo('actualizar_kit', `Usa la skill «actualizar»: hay publicada la versión ${E.kit.remoto.version} del kit `
    + `(${E.kit.remoto.url}) y la instalada es ${E.kit.instalada || 'sin marca de versión'}.`);
  $('#btn-kit').hidden = true;
});

// ---------- sistema ----------
function pintarVersion() {
  const s = E.sistema, vi = $('#version-inst'), r = E.actualizacion;
  if (!s) return;
  $('#info-claude').textContent = [s.claude && `Motor: ${s.claude}`, r?.instalada && `Interfaz: ${r.instalada}`].filter(Boolean).join(' · ');
  vi.hidden = !s.instalacion;
  if (!s.instalacion) return;
  vi.textContent = s.instalacion.version;
  const ui = r?.error ? `No se pudo comprobar si hay actualizaciones: ${r.error}`
    : r?.estado === 'al_dia' ? `Interfaz al día (${r.remota.version})`
    : r?.estado === 'cambios_locales' ? `Interfaz con cambios sin publicar (última publicada: ${r.remota.version})`
    : r?.estado === 'disponible' ? `Interfaz: hay una versión nueva (${r.remota.version})` : '';
  vi.title = `Instalación ${s.instalacion.version} (${s.instalacion.fecha})${s.claude ? ' · ' + s.claude : ''}${ui ? '\n' + ui : ''}`;
}

function barra(fila, pct, texto) {
  const f = $(fila);
  f.querySelector('.barra div').style.width = `${Math.min(100, pct)}%`;
  const b = f.querySelector('.barra');
  b.classList.toggle('media', pct >= 75 && pct < 90);
  b.classList.toggle('alta', pct >= 90);
  f.querySelector('em').textContent = texto;
}

function pintarSelectorModelos(valor) {
  const sel = $('#sel-modelo');
  sel.innerHTML = E.modelos.map(m => `<option value="${m.id}">${esc(m.nombre)}</option>`).join('');
  sel.value = E.modelos.some(m => m.id === valor) ? valor : E.ajustes.modelo;
}

// El servidor se ha reiniciado (p. ej. tras actualizar el código) con esta ventana abierta: lo que solo se pedía al
// cargar la página (modelos, ajustes, comandos) puede haber cambiado. Se vuelve a pedir sin recargar la ventana.
async function servidorReiniciado() {
  try {
    const actual = $('#sel-modelo').value;
    [E.ajustes, E.modelos] = await Promise.all([api('/api/ajustes'), api('/api/modelos')]);
    pintarSelectorModelos(actual);
    if (!$('#vista-modelos').hidden) pintarModelos();
    await cargarComandos();
  } catch (e) {
    aviso('El servidor se reinició y no se pudo recargar la lista de modelos: ' + e.message, 'error');
  }
}

async function sondearSistema() {
  try {
    const s = await api('/api/sistema');
    if (E.sistema?.arranque && s.arranque !== E.sistema.arranque) servidorReiniciado();
    E.usuario = s.usuario;
    $('.sis-estado .punto').className = `punto ${s.listo ? 'ok' : 'mal'}`;
    $('#sis-texto').textContent = s.listo ? 'Sistema preparado' : 'No se encuentra claude';
    E.sistema = s;
    pintarVersion();
    $('#fila-gpu').hidden = $('#fila-vram').hidden = !s.gpu;
    if (s.gpu) {
      barra('#fila-gpu', s.gpu.uso, `${Math.round(s.gpu.uso)}%`);
      barra('#fila-vram', 100 * s.gpu.usada / s.gpu.total, `${s.gpu.usada.toFixed(1)} / ${Math.round(s.gpu.total)} GB`);
    }
    barra('#fila-ram', 100 * s.ram.usada / s.ram.total, `${s.ram.usada.toFixed(1)} / ${s.ram.total.toFixed(1)} GB`);
    if (s.cpu != null) barra('#fila-cpu', s.cpu, `${s.cpu}%`);
  } catch (e) {
    $('.sis-estado .punto').className = 'punto mal';
    $('#sis-texto').textContent = 'Servidor no disponible';
    return false;
  }
  return true;
}

// Reconectar: cierra el websocket (se rehace solo al enviar), vuelve a sondear y recarga cuentas y límites.
// Si el servidor está cerrado, una página no puede arrancarlo: hay que abrir Claudio UI desde su icono.
async function reconectar() {
  const b = $('#btn-reconectar');
  b.disabled = true;
  $('#sis-texto').textContent = 'Reconectando…';
  try {
    if (E.ws && !E.enCurso) { E.cerrandoAdrede = true; E.ws.close(); E.ws = null; E.cerrandoAdrede = false; }
    if (!await sondearSistema()) throw new Error('sin servidor');
    await cargarCuentas();
    if (E.cuentas.activa && !E.cuentas.activa_con_sesion) {
      aviso(`El servidor responde, pero la cuenta ${E.cuentas.activa} no tiene la sesión iniciada. ` +
        'Elige «Añadir cuenta…» con ese mismo correo para volver a entrar; Reconectar no puede renovarla.', 'error');
      return;
    }
    sondearLimites();
    if (!E.enCurso) await conectar();
    aviso('Conectado de nuevo con el servidor.');
  } catch (e) {
    aviso(e.message === 'sin servidor'
      ? 'El servidor de Claudio UI no responde. Cierra esta ventana y vuelve a abrir Claudio UI desde su icono.'
      : `El servidor responde, pero no se pudo reconectar del todo: ${e.message}`, 'error');
  } finally {
    b.disabled = false;
  }
}

// Límites de la suscripción (/usage del CLI). La barra es lo gastado; el texto, cuándo se reinicia.
function reinicio(iso) {
  const f = new Date(iso), hm = f.toLocaleTimeString('es-ES', { hour: '2-digit', minute: '2-digit' });
  return f.toDateString() === new Date().toDateString() ? hm : `${f.toLocaleDateString('es-ES', { weekday: 'short' })} ${hm}`;
}

// ---------- cuentas de Claude (cambio rápido) ----------
async function cargarCuentas() {
  const r = await api('/api/cuentas');
  E.cuentas = r;
  const sel = $('#sel-cuenta');
  sel.innerHTML = r.cuentas.map(c => `<option value="${esc(c.email)}">${esc(c.email.split('@')[0])}${c.plan ? ` · ${esc(c.plan)}` : ''}${c.sesion ? '' : ' · sin sesión'}</option>`).join('')
    + '<option value="__nueva">Añadir cuenta…</option>';
  if (!r.activa) sel.insertAdjacentHTML('afterbegin', '<option value="">Sin sesión</option>');
  sel.value = r.activa || '';
  sel.title = r.activa ? `Cuenta activa: ${r.activa}` : 'No hay ninguna cuenta con sesión iniciada';
}

async function cambiarCuenta(email) {
  const sel = $('#sel-cuenta');
  if (email === '__nueva') { sel.value = E.cuentas?.activa || ''; abrirDlgCuenta(); return; }
  if (email === E.cuentas?.activa) return;
  sel.disabled = true;
  try {
    await api('/api/cuentas/activar', { method: 'POST', body: JSON.stringify({ email }) });
    aviso(`Cuenta activa: ${email}. Los próximos mensajes usarán esta cuenta.`);
    $('#fila-sesion').hidden = $('#fila-semana').hidden = true;
    sondearLimites();
  } catch (e) {
    aviso(`No se pudo cambiar de cuenta: ${e.message}`, 'error');
  } finally {
    sel.disabled = false;
    await cargarCuentas();
  }
}

function abrirDlgCuenta() {
  const d = $('#dlg-cuenta'), f = $('#form-cuenta');
  f.reset();
  $('#cuenta-paso1').hidden = false; $('#cuenta-paso2').hidden = true; $('#cuenta-estado').textContent = '';
  E.loginCuenta = null;
  d.showModal();
  f.email.focus();
}

function abrirDlgQuitar() {
  const ul = $('#lista-quitar'), cs = E.cuentas?.cuentas || [];
  ul.innerHTML = cs.length ? cs.map(c => `<li><span>${esc(c.email)}</span>${c.activa
    ? '<em>en uso</em>' : `<button type="button" class="mini-btn" data-email="${esc(c.email)}">Quitar</button>`}</li>`).join('')
    : '<li><em>No hay cuentas guardadas.</em></li>';
  ul.querySelectorAll('button[data-email]').forEach(b => b.onclick = async () => {
    const email = b.dataset.email;
    if (!await confirmar(`¿Quitar la cuenta ${email}? Podrás volver a añadirla con «Añadir cuenta…».`, 'Quitar')) return;
    try {
      await api('/api/cuentas/quitar', { method: 'POST', body: JSON.stringify({ email }) });
      aviso(`Cuenta quitada: ${email}.`);
    } catch (e) { aviso(`No se pudo quitar la cuenta: ${e.message}`, 'error'); }
    await cargarCuentas();
    abrirDlgQuitar();
  });
  if (!$('#dlg-quitar-cuenta').open) $('#dlg-quitar-cuenta').showModal();
}

// Sigue el inicio de sesión desde que aparece la dirección: si la autorización vuelve sola al CLI (ventana privada),
// termina sin código. Dura lo mismo que el servidor (15 min). Un error deja el diálogo en el paso 1 con el motivo.
async function seguirLogin(id) {
  const fin = Date.now() + 905_000;
  while (Date.now() < fin && $('#dlg-cuenta').open && E.loginCuenta === id) {
    let l;
    try { l = await api(`/api/cuentas/login/${id}`); }
    catch (e) { $('#cuenta-estado').textContent = `No se pudo consultar el inicio de sesión: ${e.message}`; await new Promise(r => setTimeout(r, 3000)); continue; }
    if (E.loginCuenta !== id) return;
    if (l.estado === 'hecho') {
      E.loginCuenta = null;
      $('#dlg-cuenta').close();
      aviso(`Cuenta añadida: ${l.email}. Elígela en el selector de cuenta cuando quieras usarla.`);
      await cargarCuentas();
      return;
    }
    if (l.estado === 'error') {
      E.loginCuenta = null;
      $('#cuenta-paso1').hidden = false; $('#cuenta-paso2').hidden = true;
      $('#cuenta-estado').textContent = `${l.error} Puedes volver a intentarlo.`;
      $('#cuenta-enviar').disabled = false;
      return;
    }
    await new Promise(r => setTimeout(r, 1500));
  }
  if (E.loginCuenta === id && $('#dlg-cuenta').open) {
    E.loginCuenta = null;
    $('#cuenta-paso1').hidden = false; $('#cuenta-paso2').hidden = true;
    $('#cuenta-estado').textContent = 'Se agotó el tiempo para iniciar sesión. Vuelve a intentarlo.';
  }
}

async function sondearLimites() {
  const filas = { session: '#fila-sesion', weekly_all: '#fila-semana' };
  try {
    const r = await api('/api/limites');
    const hm = ms => new Date(ms).toLocaleTimeString('es-ES', { hour: '2-digit', minute: '2-digit' });
    for (const [tipo, fila] of Object.entries(filas)) {
      const l = r.limites.find(x => x.tipo === tipo);
      $(fila).hidden = !l && !r.sin_datos;
      if (!l) {
        if (r.sin_datos) { barra(fila, 0, 'sin datos'); $(fila).title = `${r.motivo}; se reintenta en 1 min.`; }
        continue;
      }
      // Valor anterior cuando /usage no responde ahora: mismo dato con «!» y la explicación en el título.
      barra(fila, l.pct, `${l.pct}% · ${reinicio(l.reinicio)}${r.obsoleto ? ' !' : ''}`);
      const pasado = new Date(l.reinicio) < new Date();
      $(fila).title = (r.obsoleto ? `¡Último valor conocido, de las ${hm(r.desde * 1000)}! ${r.motivo}.`
        + (pasado ? ' Ese límite ya se ha reiniciado desde entonces.' : '') + ' Se reintenta en 1 min.\n' : '')
        + `${l.pct}% gastado (quedan ${100 - l.pct}%) · se reinicia ${new Date(l.reinicio).toLocaleString('es-ES', { weekday: 'long', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })}`;
    }
  } catch (e) {
    for (const fila of Object.values(filas)) {
      $(fila).hidden = false; $(fila).querySelector('em').textContent = 'error'; $(fila).title = `No se pudieron leer los límites: ${e.message}`;
    }
  }
}

// ---------- búsqueda en conversación ----------
function buscarEnConversacion(q) {
  $$('#mensajes mark').forEach(m => m.replaceWith(document.createTextNode(m.textContent)));
  $$('#mensajes .md').forEach(n => n.normalize());
  if (!q) { $('#buscar-cuenta').textContent = ''; return; }
  let total = 0;
  const ql = q.toLowerCase();
  $$('#mensajes .md').forEach(md => {
    const w = document.createTreeWalker(md, NodeFilter.SHOW_TEXT);
    const nodos = [];
    while (w.nextNode()) if (w.currentNode.data.toLowerCase().includes(ql)) nodos.push(w.currentNode);
    for (const t of nodos) {
      const frag = document.createDocumentFragment();
      let resto = t.data;
      for (let i; (i = resto.toLowerCase().indexOf(ql)) !== -1;) {
        frag.append(resto.slice(0, i));
        const m = document.createElement('mark');
        m.textContent = resto.slice(i, i + q.length);
        frag.append(m);
        resto = resto.slice(i + q.length);
        total++;
      }
      frag.append(resto);
      t.replaceWith(frag);
    }
  });
  const primero = $('#mensajes mark');
  primero?.scrollIntoView({ block: 'center' });
  $('#buscar-cuenta').textContent = `${total} coincidencia${total === 1 ? '' : 's'}`;
}

// ---------- eventos ----------
function confirmar(texto, boton = 'Borrar') {
  return new Promise(ok => {
    const d = $('#dlg-confirmar');
    $('#confirmar-texto').textContent = texto;
    d.querySelector('button[value=si]').textContent = boton;
    d.onclose = () => ok(d.returnValue === 'si');
    d.showModal();
  });
}

const renombrar = conError(async () => {
  if (!E.conv?.id) return aviso('Envía un primer mensaje para crear la conversación.');
  const h = $('#titulo-conv');
  h.contentEditable = 'true';
  h.focus();
  document.getSelection().selectAllChildren(h);
  const guardar = conError(async () => {
    h.contentEditable = 'false';
    const t = h.textContent.trim();
    if (!t || t === E.conv.titulo) { h.textContent = E.conv.titulo; return; }
    await api(`/api/conversaciones/${E.conv.id}`, { method: 'PATCH', body: JSON.stringify({ titulo: t }) });
    E.conv.titulo = t;
    cargarConversaciones();
  });
  h.onblur = guardar;
  h.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); h.blur(); } if (e.key === 'Escape') { h.textContent = E.conv.titulo; h.blur(); } };
});

const exportar = () => E.conv?.id ? (location.href = `/api/conversaciones/${E.conv.id}/exportar`) : aviso('No hay nada que exportar todavía.');

// Remote Control solo funciona en sesiones interactivas: el servidor abre un terminal con
// `claude --resume <sesión> --remote-control` y desde ahí se sigue en el móvil o en claude.ai.
const continuarEnRemoto = conError(async () => {
  if (!E.conv?.id) return aviso('Envía un mensaje primero: todavía no hay conversación que continuar.');
  if (E.enCurso) return aviso('Espera a que termine la respuesta en curso (o detenla).');
  await api(`/api/conversaciones/${E.conv.id}/remoto`, { method: 'POST' });
  aviso('Terminal abierto: la sesión aparecerá en la app de Claude (móvil o claude.ai/code).');
});

const borrar = conError(async () => {
  if (!E.conv?.id) return;
  if (!(await confirmar(`¿Borrar la conversación «${E.conv.titulo}»? No se puede deshacer.`))) return;
  await api(`/api/conversaciones/${E.conv.id}`, { method: 'DELETE' });
  E.conv = null;
  pintarConversacion();
  cargarConversaciones();
  aviso('Conversación borrada');
});

function modoAvanzado(activar) {
  $('#mensajes').classList.toggle('avanzado', activar);
  $('#btn-avanzado').classList.toggle('activo', activar);
  $('#btn-avanzado').title = activar ? 'Modo avanzado activado: ocultar el detalle' : 'Modo avanzado: ver qué está haciendo por dentro';
  try { localStorage.setItem('claudio-avanzado', activar ? '1' : '0'); } catch { /* sin almacenamiento: solo esta sesión */ }
}

// ── Desplegable de comandos «/» ── La lista la da el backend (lo que declara el CLI + los de la
// interfaz). Filtra mientras se escribe; tras 2 s con el ratón encima de uno, enseña su ayuda.
const CMD = { lista: null, filtrados: [], sel: 0, modo: 'cmd', actual: null, reloj: null };
const TIPOS_CMD = { interfaz: 'interfaz', skill: 'skill', propio: 'propio' };
async function cargarComandos() { CMD.lista = await api('/api/comandos'); }
function argsComando(c) { return c?.args === 'modelos' ? E.modelos.map(m => ({ nombre: m.id, corto: m.desc, desc: m.desc })) : null; }
function cerrarComandos() { $('#menu-comandos').hidden = true; ocultarAyudaComando(); CMD.filtrados = []; }
function filtrarComandos() {
  const v = $('#texto').value, m = v.match(/^\/(\S*)(\s+(\S*))?$/);
  if (!CMD.lista || !m) return cerrarComandos();
  const q = m[1].toLowerCase();
  if (m[2] === undefined) {
    const n = c => c.nombre.toLowerCase();
    CMD.modo = 'cmd';
    CMD.filtrados = [...CMD.lista.filter(c => n(c).startsWith(q)), ...CMD.lista.filter(c => !n(c).startsWith(q) && n(c).includes(q))];
  } else {
    const c = CMD.lista.find(x => x.nombre.toLowerCase() === q), ops = argsComando(c), a = (m[3] || '').toLowerCase();
    if (!ops) return cerrarComandos();
    CMD.modo = 'arg'; CMD.actual = c;
    CMD.filtrados = ops.filter(o => o.nombre.startsWith(a));
    if (CMD.filtrados.length === 1 && CMD.filtrados[0].nombre === a) return cerrarComandos();
  }
  if (!CMD.filtrados.length) return cerrarComandos();
  CMD.sel = Math.min(CMD.sel, CMD.filtrados.length - 1);
  pintarComandos();
}
function pintarComandos() {
  const menu = $('#menu-comandos');
  menu.innerHTML = CMD.filtrados.map((c, i) => `<div class="cmd ${i === CMD.sel ? 'sel' : ''}" data-i="${i}">
    <span class="cmd-n">${CMD.modo === 'arg' ? esc(c.nombre) : '/' + esc(c.nombre)}</span>
    <span class="cmd-d">${esc(c.corto || '')}</span>${TIPOS_CMD[c.tipo] ? `<span class="cmd-t">${TIPOS_CMD[c.tipo]}</span>` : ''}</div>`).join('');
  menu.hidden = false;
  menu.querySelector('.sel')?.scrollIntoView({ block: 'nearest' });
}
function elegirComando(i) {
  const c = CMD.filtrados[i], t = $('#texto');
  if (!c) return;
  if (CMD.modo === 'arg') {
    t.value = `/${CMD.actual.nombre} ${c.nombre}`;
    cerrarComandos();
  } else {
    const conArgs = !!argsComando(c) || (c.uso || '').trim() !== '/' + c.nombre;
    t.value = '/' + c.nombre + (conArgs ? ' ' : '');
    CMD.sel = 0;
    conArgs ? filtrarComandos() : cerrarComandos();
  }
  t.focus(); t.setSelectionRange(t.value.length, t.value.length); autoAltura();
}
function ocultarAyudaComando() { clearTimeout(CMD.reloj); $('#ayuda-comando').hidden = true; }
function mostrarAyudaComando(i) {
  const c = CMD.filtrados[i], ay = $('#ayuda-comando'), menu = $('#menu-comandos');
  if (!c) return;
  const nombre = CMD.modo === 'arg' ? `/${CMD.actual.nombre} ${c.nombre}` : '/' + c.nombre;
  const ejemplos = c.ejemplos?.length ? `<div class="ay-s">Ejemplos</div>${c.ejemplos.map(e => `<code>${esc(e)}</code>`).join('')}` : '';
  ay.innerHTML = `<div class="ay-t"><code>${esc(nombre)}</code>${TIPOS_CMD[c.tipo] ? `<span class="cmd-t">${TIPOS_CMD[c.tipo]}</span>` : ''}</div>
    <p>${esc(c.desc || c.corto || '')}</p>${c.uso ? `<div class="ay-s">Uso</div><code>${esc(c.uso)}</code>` : ''}${ejemplos}`;
  ay.hidden = false;
  // A la derecha del desplegable si cabe; si no, encima.
  const caja = ay.parentElement.getBoundingClientRect(), r = menu.getBoundingClientRect();
  if (r.right + ay.offsetWidth + 12 < caja.right) {
    ay.style.left = `${r.right - caja.left + 8}px`; ay.style.bottom = `${caja.bottom - r.bottom}px`;
  } else {
    ay.style.left = `${r.left - caja.left}px`; ay.style.bottom = `${caja.bottom - r.top + 8}px`;
  }
}
function eventosComandos() {
  const t = $('#texto'), menu = $('#menu-comandos');
  t.addEventListener('input', () => {
    CMD.sel = 0;
    if (t.value === '/') cargarComandos().then(filtrarComandos).catch(e => aviso('No se pudo cargar la lista de comandos: ' + e.message, 'error'));
    filtrarComandos();
  });
  t.addEventListener('blur', () => setTimeout(() => { if (document.activeElement !== t) cerrarComandos(); }, 150));
  // Se registra antes que el Enter de enviar: con el desplegable abierto, las teclas son suyas.
  t.addEventListener('keydown', e => {
    if (menu.hidden) return;
    const n = CMD.filtrados.length, coger = () => { e.preventDefault(); e.stopImmediatePropagation(); };
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      coger(); CMD.sel = (CMD.sel + (e.key === 'ArrowDown' ? 1 : n - 1)) % n; pintarComandos(); ocultarAyudaComando();
    } else if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey && !e.isComposing)) {
      const c = CMD.filtrados[CMD.sel];
      const yaEscrito = CMD.modo === 'cmd' && t.value.trim() === '/' + c.nombre && !argsComando(c);
      if (e.key === 'Enter' && yaEscrito) return cerrarComandos();  // comando completo: que se envíe
      coger(); elegirComando(CMD.sel);
    } else if (e.key === 'Escape') {
      coger(); cerrarComandos();
    }
  });
  menu.addEventListener('mousedown', e => {
    const it = e.target.closest('.cmd');
    e.preventDefault();
    if (it) elegirComando(+it.dataset.i);
  });
  menu.addEventListener('mouseover', e => {
    const it = e.target.closest('.cmd');
    if (!it || it.dataset.i === CMD.hover) return;
    CMD.hover = it.dataset.i; ocultarAyudaComando();
    CMD.reloj = setTimeout(() => mostrarAyudaComando(+it.dataset.i), 2000);
  });
  menu.addEventListener('mouseleave', () => { CMD.hover = null; ocultarAyudaComando(); });
}
// Comandos que resuelve la propia interfaz: cada mensaje es un proceso nuevo del CLI, así que
// un /model enviado a Claude no duraría más que ese mensaje.
async function comandoInterfaz(texto) {
  const [, nombre, resto = ''] = texto.match(/^\/(\S+)\s*([\s\S]*)$/) || [];
  const arg = resto.trim(), limpiar = () => { $('#texto').value = ''; autoAltura(); cerrarComandos(); };
  if (nombre === 'model') {
    const m = E.modelos.find(x => x.id === arg.toLowerCase() || x.nombre.toLowerCase() === arg.toLowerCase());
    if (!m) { aviso(`Modelo no válido: «${arg}». Opciones: ${E.modelos.map(x => x.id).join(', ')}`, 'error'); return true; }
    $('#sel-modelo').value = m.id;
    limpiar(); aviso(`Modelo: ${m.nombre} (desde el siguiente mensaje)`);
    return true;
  }
  if (nombre === 'clear') { limpiar(); nuevaConversacion(); return true; }
  if (nombre === 'rename') {
    if (!arg) { aviso('Uso: /rename <título>', 'error'); return true; }
    if (!E.conv?.id) { aviso('Envía un primer mensaje para crear la conversación.'); return true; }
    await api(`/api/conversaciones/${E.conv.id}`, { method: 'PATCH', body: JSON.stringify({ titulo: arg }) });
    E.conv.titulo = arg; $('#titulo-conv').textContent = arg; cargarConversaciones(); limpiar();
    return true;
  }
  return false;
}

function eventos() {
  eventosDesplazamiento();
  eventosComandos();
  $('#btn-avanzado').onclick = () => modoAvanzado(!$('#mensajes').classList.contains('avanzado'));
  let avz = false;
  try { avz = localStorage.getItem('claudio-avanzado') === '1'; } catch { /* sin almacenamiento */ }
  modoAvanzado(avz);
  $$('#nav button').forEach(b => b.onclick = () => irA(b.dataset.vista));
  $('#nueva-conv').onclick = nuevaConversacion;
  $('#btn-enviar').onclick = enviar;
  $('#texto').addEventListener('input', autoAltura);
  $('#texto').addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); enviar(); } });
  $('#btn-adjuntar').onclick = () => $('#fichero').click();
  $('#fichero').onchange = e => { subir([...e.target.files]); e.target.value = ''; };
  $('#centro').addEventListener('dragover', e => e.preventDefault());
  $('#centro').addEventListener('drop', e => { e.preventDefault(); if (e.dataTransfer.files.length) subir([...e.dataTransfer.files]); });
  $('#renombrar').onclick = renombrar;
  $('#btn-exportar').onclick = exportar;
  $('#btn-remoto').onclick = continuarEnRemoto;
  $('#btn-menu').onclick = e => { e.stopPropagation(); $('#menu-conv').hidden = !$('#menu-conv').hidden; };
  document.addEventListener('click', () => { $('#menu-conv').hidden = true; cerrarMenuLista(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') cerrarMenuLista(); });
  $('#lista-conv').addEventListener('scroll', cerrarMenuLista);
  $('#menu-conv').onclick = e => {
    const a = e.target.dataset.accion;
    if (a === 'exportar') exportar(); if (a === 'renombrar') renombrar(); if (a === 'borrar') borrar();
  };
  $('#btn-buscar').onclick = () => {
    const b = $('#barra-busqueda');
    b.hidden = !b.hidden;
    if (!b.hidden) $('#buscar-texto').focus(); else { $('#buscar-texto').value = ''; buscarEnConversacion(''); }
  };
  let tBusq;
  $('#buscar-texto').oninput = e => { clearTimeout(tBusq); tBusq = setTimeout(() => buscarEnConversacion(e.target.value.trim()), 200); };
  $('.cab-seccion span').ondblclick = () => { $('#filtro-conv').hidden = !$('#filtro-conv').hidden; };
  $('#filtro-conv').oninput = cargarConversaciones;
  $('#btn-panel').onclick = () => $('#derecha').classList.toggle('visible');
  $('#btn-lateral').onclick = e => { e.stopPropagation(); $('#lateral').classList.toggle('visible'); };
  // el cajón se cierra al elegir una vista o conversación, o al pulsar fuera
  document.addEventListener('click', e => {
    const lat = $('#lateral');
    if (!lat.classList.contains('visible')) return;
    if (!lat.contains(e.target) || e.target.closest('#nav button') || (e.target.closest('#lista-conv li') && !e.target.closest('.pts, .menu, input'))) lat.classList.remove('visible');
  });
  $('#refrescar-arbol').onclick = cargarArbol;
  $('#ordenar-arbol').onclick = ordenarCarpeta;
  $$('.dialogo .cerrar').forEach(b => b.onclick = () => b.closest('dialog').close());
  $('#crear-pers').onclick = () => { $('#form-pers').reset(); $('#dlg-pers').showModal(); };
  $('#form-pers').onsubmit = e => {
    e.preventDefault();
    const idea = new FormData(e.target).get('idea').trim();
    $('#dlg-pers').close();
    crearPersonalidad(idea);
  };
  $('#form-skill').onsubmit = e => {
    e.preventDefault();
    const idea = new FormData(e.target).get('idea').trim();
    $('#dlg-skill').close();
    crearSkill(idea);
  };
  $('#form-elegir-skills').onsubmit = conError(async e => {
    e.preventDefault();
    const marcadas = [...$$('#lista-elegir-skills input:checked')].map(i => i.value);
    // conserva el orden previo de las ya fijadas; las nuevas van al final
    const previas = E.skills.filter(s => s.fijada).map(s => s.nombre);
    const nombres = [...previas.filter(n => marcadas.includes(n)), ...marcadas.filter(n => !previas.includes(n))];
    await api('/api/skills/fijadas', { method: 'PUT', body: JSON.stringify({ nombres }) });
    $('#dlg-elegir-skills').close();
    await cargarSkills();
  });
  eventosRemoto();
  $('#form-ajustes').tts_velocidad.oninput =e => { const v = +e.target.value; $('#tts-vel-txt').textContent = `${v > 0 ? '+' : ''}${v} %`; };
  $('#tts-probar').onclick = e => {
    const f = $('#form-ajustes');
    leerEnVoz(e.currentTarget, `Hola, soy ${E.ajustes.nombre}. Así sonarán mis respuestas.`, { voz: f.tts_voz.value, velocidad: +f.tts_velocidad.value });
  };
  $('#sel-cuenta').onchange = e => cambiarCuenta(e.target.value);
  $('#btn-quitar-cuenta').onclick = abrirDlgQuitar;
  $('#btn-reconectar').onclick = reconectar;
  $('#form-cuenta').onsubmit = async e => {
    e.preventDefault();
    const email = e.target.email.value.trim();
    $('#cuenta-estado').textContent = 'Preparando el inicio de sesión…';
    try {
      const l = await api('/api/cuentas/login', { method: 'POST', body: JSON.stringify({ email }) });
      if (l.estado === 'error' || !l.url) throw new Error(l.error || 'El CLI no ha dado la dirección de inicio de sesión');
      E.loginCuenta = l.id;
      $('#cuenta-email').textContent = email;
      $('#cuenta-url').href = l.url;
      $('#cuenta-paso1').hidden = true; $('#cuenta-paso2').hidden = false; $('#cuenta-estado').textContent = '';
      $('#form-cuenta').codigo.value = ''; $('#cuenta-enviar').disabled = false;
      seguirLogin(l.id);
    } catch (err) { $('#cuenta-estado').textContent = err.message; }
  };
  // Ventana emergente: en la ventana de la interfaz (Firefox sin barra de pestañas) una pestaña nueva no se vería.
  $('#cuenta-url').onclick = e => { e.preventDefault(); window.open(e.currentTarget.href, 'login-claude', 'popup,width=560,height=780'); };
  $('#cuenta-enviar').onclick = async () => {
    const codigo = $('#form-cuenta').codigo.value.trim();
    if (!codigo) { $('#cuenta-estado').textContent = 'Pega el código que te da la página de Claude.'; return; }
    $('#cuenta-enviar').disabled = true;
    $('#cuenta-estado').textContent = 'Comprobando el código…';
    try {
      await api(`/api/cuentas/login/${E.loginCuenta}/codigo`, { method: 'POST', body: JSON.stringify({ codigo }) });
    } catch (err) { $('#cuenta-estado').textContent = err.message; $('#cuenta-enviar').disabled = false; }
  };
  $('#form-ajustes').onsubmit = async e => {
    e.preventDefault();
    const datos = Object.fromEntries(new FormData(e.target));
    try {
      E.ajustes = { ...E.ajustes, ...(await api('/api/ajustes', { method: 'PUT', body: JSON.stringify(datos) })) };
      aplicarTema();
      aplicarNombre();
      $('#ajustes-estado').textContent = 'Guardado ✓';
      setTimeout(() => $('#ajustes-estado').textContent = '', 2500);
      cargarArbol(); cargarPersonalidades(); comprobarActualizacion(); comprobarKit();
    } catch (err) { $('#ajustes-estado').textContent = err.message; }
  };
  document.addEventListener('keydown', e => {
    if (e.ctrlKey && e.key === 'n') { e.preventDefault(); nuevaConversacion(); }
    if (e.ctrlKey && e.key === 'f' && !$('#vista-chat').hidden) { e.preventDefault(); $('#barra-busqueda').hidden = false; $('#buscar-texto').focus(); }
  });
}

function aplicarNombre() {
  document.title = E.ajustes.nombre;
  document.querySelectorAll('.nombre-asistente').forEach(el => { el.textContent = E.ajustes.nombre; });
}

// ---------- arranque ----------
// ---------- paneles plegables y grafo de memoria (kit v3.7, M4) ----------
function leerPlegados() {
  try { return JSON.parse(localStorage.getItem('claudio-plegados') || '{}'); } catch { return {}; }
}

function plegarPanel(panel, plegado) {
  panel.classList.toggle('plegado', plegado);
  const p = leerPlegados(); p[panel.dataset.panel] = plegado;
  try { localStorage.setItem('claudio-plegados', JSON.stringify(p)); } catch { /* sin almacenamiento: solo esta sesión */ }
  if (panel.dataset.panel === 'memoria') grafoMini(!plegado);
}

function paneles() {
  const p = leerPlegados();
  $$('.panel.plegable').forEach(panel => {
    panel.classList.toggle('plegado', !!p[panel.dataset.panel]);
    panel.querySelector('.cab-panel').addEventListener('click', e => {
      if (e.target.closest('button, .info')) return;  // los botones de la cabecera hacen lo suyo
      plegarPanel(panel, !panel.classList.contains('plegado'));
    });
  });
}

// La miniatura solo existe mientras se ve: se descarga al plegar el panel o al abrir la grande.
function grafoMini(mostrar) {
  const caja = $('#grafo-mini-caja');
  if (!mostrar) { caja.replaceChildren(); return; }
  if (caja.firstChild) return;
  const f = document.createElement('iframe');
  f.src = '/grafo/?mini=1'; f.title = 'Grafo de memoria (miniatura)';
  caja.append(f);
}

function grafoAbrir() {
  grafoMini(false);
  const g = $('#grafo-completo');
  const f = document.createElement('iframe');
  f.src = '/grafo/'; f.title = 'Grafo de memoria';
  g.append(f); g.hidden = false;
}

function grafoCerrar() {
  const g = $('#grafo-completo');
  if (g.hidden) return;
  g.querySelector('iframe')?.remove(); g.hidden = true;
  if (!$('#panel-memoria').classList.contains('plegado')) grafoMini(true);
}

async function grafoMemoria() {
  const r = await fetch('/grafo/datos.json', { cache: 'no-store' });
  if (r.status === 404) return;  // M10 no instalado o sin índice: el panel no aparece
  if (!r.ok) throw new Error(`grafo de memoria: HTTP ${r.status}`);
  $('#panel-memoria').hidden = false;
  if (!$('#panel-memoria').classList.contains('plegado')) grafoMini(true);
  window.addEventListener('message', e => {
    if (e.origin === location.origin && e.data && e.data.grafo === 'abrir') grafoAbrir();
  });
  $('#grafo-cerrar').onclick = grafoCerrar;
  document.addEventListener('keydown', e => { if (e.key === 'Escape') grafoCerrar(); });
}

(async function iniciar() {
  pintarIconos();
  try {
    [E.ajustes, E.modelos] = await Promise.all([api('/api/ajustes'), api('/api/modelos')]);
  } catch (e) {
    document.body.innerHTML = `<p style="padding:40px">No se pudo contactar con el servidor: ${esc(e.message)}</p>`;
    return;
  }
  aplicarTema();
  aplicarNombre();
  pintarSelectorModelos(E.ajustes.modelo);
  eventos();
  paneles();
  grafoMemoria().catch(e => aviso(e.message, 'error'));
  modoEnviar(false);
  await Promise.all([cargarPersonalidades(), cargarSkills(), cargarConversaciones(), cargarArbol(), sondearSistema(), sondearLimites(),
    cargarCuentas().catch(e => aviso('No se pudieron leer las cuentas de Claude: ' + e.message, 'error'))]);
  comprobarActualizacion();
  comprobarKit();
  cargarComandos().catch(e => aviso('No se pudo cargar la lista de comandos: ' + e.message, 'error'));
  setInterval(sondearSistema, 3000);
  setInterval(comprobarKit, 24 * 3600 * 1000);  // «al arrancar y una vez al día» (kit v3.1, M4)
  setInterval(sondearLimites, 60000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { aplicarNombre(); sondearSistema(); } });
  if (typeof Notification !== 'undefined' && Notification.permission === 'default') {
    Notification.requestPermission().catch(e => aviso('Sin permiso de notificaciones: ' + e.message, 'error'));
  }
  conectar().catch(e => aviso(e.message, 'error'));
})();
