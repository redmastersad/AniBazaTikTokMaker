'use strict';
/* AniBaza TikTok Studio UI. Talks to Python through window.pywebview.api (see app.py, class Api). */

const S = {
  screen: 'new', settings: null, presets: {}, builtin: [], fonts: [], logos: [], music: [], categories: [],
  channel: null, system: null, prog: { running: false, paused: false, jobs: [], uploads: { items: [] }, tiktok: { items: [] } },
  tt: null, ttFocus: false, ttKeys: false,
  log: [], logSeq: 0, clips: [], clipsDir: '', clipSel: new Set(), clipFilter: 'all', clipsDone: -1,
  layer: 'subs', safe: 'tiktok', loadedFonts: new Set(), logoUri: {}, upFocus: false,
};
const LAYERS = { subs: 'Субтитры', title: 'Заголовок', hook: 'Хук', logo: 'Логотип' };
const STEPS = ['Расшифровка', 'Поиск моментов', 'Монтаж и субтитры'];
const MODELS = ['qwen-uncensored', 'qwen3.5:27b', 'qwen2.5:14b', 'llama3.1', 'gemma2:9b', 'mistral'];
const SAMPLE = 'ты ещё не понял с кем связался?'.split(' ');
const SAFE = {
  tiktok: [[84, 36, 16, 44], [0, 85, 100, 15], [0, 0, 100, 7]],
  shorts: [[82, 46, 18, 40], [0, 87, 100, 13]],
};

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
/* Все вызовы Python идут через обёртку: сбой попадает в баннер ошибки (по-русски), а не пропадает молча. */
const API_RU = {
  init: 'загрузить программу', pick_videos: 'добавить серии', start: 'запустить нарезку', pause: 'поставить на паузу', resume: 'продолжить', cancel: 'отменить обработку',
  queue_remove: 'убрать серию', queue_clear_finished: 'очистить список', job_pick_subs: 'прикрепить субтитры', job_clear_subs: 'убрать субтитры', job_set_timecodes: 'сохранить таймкоды',
  pick_out_dir: 'выбрать папку', pick_music: 'добавить трек', pick_logo: 'добавить логотип', pick_font: 'добавить шрифт', system_fonts: 'прочитать шрифты Windows', add_system_font: 'добавить шрифт',
  save_settings: 'сохранить настройки', save_preset: 'сохранить пресет', delete_preset: 'удалить пресет', clips: 'загрузить список клипов', open_clip: 'открыть клип', open_folder: 'открыть папку',
  delete_clips: 'удалить клипы', open_url: 'открыть ссылку', upload_enqueue: 'поставить клипы в очередь на YouTube', upload_start: 'запустить заливку на YouTube', upload_update: 'изменить запись в очереди',
  upload_remove: 'убрать из очереди', upload_clear_done: 'очистить очередь', yt_login: 'войти в YouTube', update_now: 'обновить программу',
  tt_account: 'получить данные TikTok', tt_save_keys: 'сохранить ключи TikTok', tt_login: 'войти в TikTok', tt_add_folder: 'добавить папку в TikTok', tt_add_files: 'добавить файлы в TikTok',
  tt_add_gdrive: 'прочитать Google Диск', tt_add_clips: 'поставить клипы в очередь TikTok', tt_start: 'запустить заливку в TikTok', tt_stop: 'остановить заливку', tt_clear_done: 'убрать готовые',
  tt_update: 'изменить запись в очереди TikTok', tt_remove: 'убрать из очереди TikTok',
  review_submit: 'запустить монтаж', review_skip: 'пропустить серию', set_clip_title: 'сохранить название клипа', rerender_clip: 'запустить перемонтаж', rerender_cancel: 'отменить перемонтаж',
};
const API_QUIET = new Set(['init', 'progress', 'system', 'update_info', 'font_data', 'logo_data', 'app_music', 'review_text', 'review_frame']);   // эти сбои обрабатывает вызывающий код
function ruErr(e) {
  const m = String((e && e.message) || e || '').trim();
  if (/^HTTP \d+/.test(m)) return `программа не ответила (${m})`;
  if (/^(TypeError: )?Failed to fetch|^NetworkError/i.test(m)) return 'нет связи с программой';
  if (e instanceof TypeError || /^(Reference|Type|Syntax)Error/.test(m)) return 'внутренняя ошибка интерфейса (' + m + ')';
  return m || 'неизвестная ошибка';
}
let _apiRaw, _apiWrapped;
const api = () => {
  const raw = window.pywebview.api;
  if (_apiRaw === raw) return _apiWrapped;
  _apiRaw = raw;
  return _apiWrapped = new Proxy({}, {
    get: (_, name) => (...args) => {
      const onFail = e => {
        if (!API_QUIET.has(name)) showError(`Не удалось ${API_RU[name] || 'выполнить действие'}: ${ruErr(e)}`, { key: 'api:' + name });
        if (API_QUIET.has(name)) console.warn(name, e);
        const err = e instanceof Error ? e : new Error(String(e)); err.shown = !API_QUIET.has(name) || name === 'init'; throw err;
      };
      let p; try { p = Promise.resolve(raw[name](...args)); } catch (e) { p = Promise.reject(e); }
      return p.catch(onFail);
    },
  });
};
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const fmtT = s => { s = Math.max(0, Math.round(s || 0)); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60; return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(x).padStart(2, '0'); };
const fmtSize = b => b > 1e9 ? (b / 1e9).toFixed(1) + ' ГБ' : Math.round(b / 1e6) + ' МБ';
const stars = n => n ? '★'.repeat(n) + '☆'.repeat(5 - n) : '';
const catLabel = id => (S.categories.find(c => c.id === id) || {}).label || '';
const plural = (n, a, b, c) => { const m10 = n % 10, m100 = n % 100; return m10 === 1 && m100 !== 11 ? a : (m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20) ? b : c); };
const epName = j => j.show + (j.episode ? ' — ' + j.episode : '');
/* иконки в стиле навигации: 24x24, обводка currentColor */
const IC = {
  chat: '<path d="M4 5h16v11H9l-5 4z"/>', clock: '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2.5 2M9 2h6"/>', folder: '<path d="M3 6h6l2 2h10v11H3z"/>',
  folderopen: '<path d="M3 19V5h6l2 2h8v3M3 19l3-9h16l-3 9z"/>', trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/>', film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
  monitor: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>', eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  eyeoff: '<path d="M3 3l18 18M10.6 5.1A9.7 9.7 0 0 1 12 5c6 0 10 7 10 7a17 17 0 0 1-3.2 3.9M6.2 6.2A17 17 0 0 0 2 12s4 7 10 7a9.6 9.6 0 0 0 4-.9"/>',
  plus: '<path d="M12 5v14M5 12h14"/>', x: '<path d="M6 6l12 12M18 6L6 18"/>', play: '<path d="M7 4l13 8-13 8z"/>', pause: '<path d="M8 5v14M16 5v14"/>',
  music: '<path d="M9 18V5l11-2v13"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="17.5" cy="16" r="2.5"/>', upload: '<path d="M12 16V4M6 10l6-6 6 6M4 20h16"/>',
  refresh: '<path d="M20 12a8 8 0 1 1-2.5-5.8M20 4v5h-5"/>', spark: '<path d="M12 3l2.2 6.3L21 12l-6.8 2.7L12 21l-2.2-6.3L3 12l6.8-2.7z"/>',
  alert: '<circle cx="12" cy="12" r="9"/><path d="M12 7v6M12 16.5v.5"/>', inbox: '<path d="M3 13l3-8h12l3 8v6H3zM3 13h5l1 3h6l1-3h5"/>', clip: '<rect x="6" y="3" width="12" height="18" rx="2"/><path d="M10 9l4 3-4 3z"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4"/>',
  link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
};
const ico = n => `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">${IC[n] || ''}</svg>`;
const emptyHTML = (icon, title, text, cls = '') => `<div class="card empty ${cls}"><div class="ei"><svg viewBox="0 0 24 24" aria-hidden="true">${IC[icon] || IC.inbox}</svg></div><b>${esc(title)}</b><div>${esc(text)}</div></div>`;

function toast(msg) {   // короткое информационное сообщение
  const t = $('#toast'); t.textContent = msg; t.classList.add('on');
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.remove('on'), 2600);
}
/* Баннер ошибки: висит, пока его не закроют (или пока причина не пропадёт). key склеивает повторы. */
function showError(msg, o = {}) {
  const box = $('#errbar'), key = o.key || msg;
  let it = [...box.children].find(x => x.dataset.ek === key);
  if (it) { if (it._msg === msg) return; it._n = (it._n || 1) + 1; }
  else {
    it = document.createElement('div'); it.className = 'eitem'; it.dataset.ek = key; it.setAttribute('role', 'alert'); it._n = 1;
    box.prepend(it);
    while (box.children.length > 3) { const old = [...box.children].reverse().find(x => !x._fn && x.dataset.ek !== 'conn') || box.lastElementChild; old.remove(); }
  }
  it._fn = o.action && o.action.fn; it._msg = msg;
  it.innerHTML = `<span class="ei2">${ico('alert')}</span><div class="et">${o.title ? `<b>${esc(o.title)}</b>` : ''}<span>${esc(msg)}</span>${it._n > 1 ? `<span class="cnt">×${it._n}</span>` : ''}</div>` +
    (o.action ? `<button class="btn sm" data-eact>${esc(o.action.label)}</button>` : '') + `<button class="btn sm ghost" data-eclose title="Закрыть" aria-label="Закрыть">${ico('x')}</button>`;
}
function hideError(key) { const it = [...$('#errbar').children].find(x => x.dataset.ek === key); if (it) it.remove(); }
const fail = msg => showError(msg);
$('#errbar').addEventListener('click', e => {
  const it = e.target.closest('.eitem'); if (!it) return;
  if (e.target.closest('[data-eact]')) { const f = it._fn; it.remove(); if (f) f(); } else if (e.target.closest('[data-eclose]')) it.remove();
});
window.addEventListener('error', e => showError('Ошибка в интерфейсе: ' + (e.message || 'неизвестная'), { key: 'js:' + e.message }));
window.addEventListener('unhandledrejection', e => { if (e.reason && e.reason.shown) return; showError('Что-то пошло не так: ' + ruErr(e.reason), { key: 'rej:' + ruErr(e.reason) }); });
function modal(html) {
  return new Promise(resolve => {
    $('#modalBody').innerHTML = html; $('#modal').classList.add('on');
    const inp = $('#modalBody textarea') || $('#modalBody input'); setTimeout(() => (inp || $('#modalBody [data-m="no"]') || $('#modalBody button') || $('#modalBody')).focus(), 30);
    const prev = document.activeElement;
    const done = v => { const ai = $('#tcAi'); if (ai) editTimecodes._ai = ai.checked; $('#modal').classList.remove('on'); modal._cancel = null; if (prev && prev.focus && document.contains(prev)) prev.focus(); resolve(v); };
    modal._cancel = () => done(null);
    $('#modalBody').onclick = e => {
      const b = e.target.closest('[data-m]'); if (!b) return;
      done(b.dataset.m === 'ok' ? (inp ? inp.value : true) : null);
    };
    $('#modalBody').onkeydown = e => {
      if (e.key === 'Enter' && e.target.tagName !== 'BUTTON' && (e.target.tagName !== 'TEXTAREA' || e.ctrlKey)) done(inp ? inp.value : true);
      if (e.key === 'Escape') done(null);
    };
  });
}
$('#modal').addEventListener('keydown', e => {   // Tab не уходит за пределы окна
  if (e.key !== 'Tab') return;
  const f = $$('#modalBody button, #modalBody input, #modalBody textarea, #modalBody select, #modalBody [tabindex="0"]').filter(x => !x.disabled && x.offsetParent);
  if (!f.length) return;
  const a = document.activeElement;
  if (e.shiftKey && a === f[0]) { e.preventDefault(); f[f.length - 1].focus(); } else if (!e.shiftKey && a === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
});
$('#modal').addEventListener('mousedown', e => { if (e.target.id === 'modal' && modal._cancel) modal._cancel(); });   // клик по фону
document.addEventListener('keydown', e => { if (e.key === 'Escape' && $('#modal').classList.contains('on') && modal._cancel) modal._cancel(); });
const confirmBox = (title, text, ok = 'Да') => modal(`<b style="font-size:16px">${esc(title)}</b><div class="mute">${esc(text)}</div>
  <div style="display:flex;gap:10px;justify-content:flex-end"><button class="btn" data-m="no">Отмена</button><button class="btn p" data-m="ok">${esc(ok)}</button></div>`);

/* ------------------------------------------------------------------ settings */
let saveTimer;
function save() { clearTimeout(saveTimer); saveTimer = setTimeout(() => api().save_settings(S.settings), 350); }
function set(key, val) { S.settings[key] = val; save(); }
function setStyle(layer, key, val, rerender = true) {
  S.settings.style[layer][key] = val;
  S.settings.preset = '';
  save();
  if (rerender) refreshPreviews();
}

/* ------------------------------------------------------------------ fonts & logo */
async function ensureFont(name) {
  if (S.loadedFonts.has(name)) return;
  const f = S.fonts.find(x => x.name === name); if (!f) return;
  S.loadedFonts.add(name);
  try {
    const uri = await api().font_data(f.file);
    if (!uri) return;
    const face = new FontFace(name, `url(${uri})`);
    await face.load(); document.fonts.add(face);
    refreshPreviews(); if (S.screen === 'style') renderFontList();
  } catch (e) { console.warn(e); }
}
async function logoUri(name) {
  const key = name || '';
  if (!(key in S.logoUri)) { S.logoUri[key] = null; try { S.logoUri[key] = await api().logo_data(key); } catch (e) { S.logoUri[key] = ''; } refreshPreviews(); }
  return S.logoUri[key];
}
const ratio = name => (S.fonts.find(f => f.name === name) || {}).em_ratio || 0.82;

/* ------------------------------------------------------------------ preview */
function isLight(c) { const h = (c || '#fff').replace('#', ''); const v = [0, 2, 4].map(i => parseInt(h.substr(i, 2), 16) || 0); return 0.299 * v[0] + 0.587 * v[1] + 0.114 * v[2] > 150; }
function caseText(t, c) { return c === 'upper' ? t.toUpperCase() : c === 'lower' ? t.toLowerCase() : t; }
function textCss(L, k) {
  const sw = 2 * (+L.outline || 0) * k;
  return `font-family:'${L.font}';font-size:${(L.size * ratio(L.font) * k).toFixed(2)}px;color:${L.color};` +
    `letter-spacing:${(L.spacing * k).toFixed(2)}px;-webkit-text-stroke:${sw.toFixed(2)}px ${L.outline_color};` +
    (L.shadow ? `text-shadow:${(4 * k).toFixed(1)}px ${(4 * k).toFixed(1)}px 0 rgba(0,0,0,.5);` : '') +
    `left:${L.x}%;top:${L.y}%;max-width:${L.width}%;width:max-content;`;
}
function sampleTitle() {
  for (const j of [...S.prog.jobs].reverse()) if (j.moments && j.moments.length) return j.moments[0].title;
  return 'Годзё против всех';
}
function previewBg() {
  const j = S.prog.jobs.find(x => x.thumb);
  return j ? `url(${j.thumb})` : 'radial-gradient(circle at 60% 40%,#7cf7ff 0,#2b7fff 25%,#1a1f5c 55%,#07081a 90%)';
}
function previewHTML(H, edit) {
  const st = S.settings.style, k = H / 1920, W = Math.round(H * 9 / 16);
  const bg = previewBg();
  const cls = ['pv', edit ? 'edit' : '', S.settings.mirror ? 'mirror' : '', S.settings.filters ? 'fx' : ''].join(' ');
  let h = `<div class="${cls}" style="width:${W}px;height:${H}px;box-sizing:content-box" data-k="${k}">
    <div class="bgl" style="background-image:${bg}"></div><div class="fgl" style="background-image:${bg}"></div>`;
  if (edit && S.safe) for (const [x, y, w, hh] of SAFE[S.safe]) h += `<div class="safe" style="left:${x}%;top:${y}%;width:${w}%;height:${hh}%"></div>`;
  if (edit) h += `<div class="guide"></div>`;
  const L = st.logo, uri = S.logoUri[L.file || ''];
  if (L.visible) {
    if (uri === undefined) logoUri(L.file);
    h += `<div class="el logo ${S.layer === 'logo' ? 'sel' : ''}" data-layer="logo" style="left:${L.x}%;top:${L.y}%;width:${L.width}%">${uri ? `<img src="${uri}">` : ''}</div>`;
  }
  const T = st.title;
  if (T.visible) {
    ensureFont(T.font);
    h += `<div class="el ${S.layer === 'title' ? 'sel' : ''}" data-layer="title" style="${textCss(T, k)}">${esc(caseText(sampleTitle(), T.case))}</div>`;
  }
  const HK = st.hook;
  if (HK && HK.visible) {
    ensureFont(HK.font);
    h += `<div class="el hk ${S.layer === 'hook' ? 'sel' : ''}" data-layer="hook" style="${textCss(HK, k)}">${esc(caseText(sampleTitle(), HK.case))}</div>`;
  }
  const U = st.subs;
  if (U.visible) {
    ensureFont(U.font);
    const n = clamp(+U.words || 3, 1, SAMPLE.length), active = n > 1 ? 1 : 0;
    const words = SAMPLE.slice(0, n).map((w, i) => {
      const t = esc(caseText(w, U.case));
      if (i !== active || U.anim === 'none') return t;
      const box = U.anim === 'box';
      return `<span class="aw a-${esc(U.anim)}" style="color:${box ? (isLight(U.hl) ? '#000' : '#fff') : U.hl};${box ? `background:${U.hl};` : ''}">${t}</span>`;
    });
    h += `<div class="el an-${esc(U.anim)} ${S.layer === 'subs' ? 'sel' : ''}" data-layer="subs" style="${textCss(U, k)}">${words.join(' ')}</div>`;
  }
  if (edit) {
    const sel = st[S.layer];
    if (sel && sel.visible) h += `<div class="badge" style="left:${sel.x}%;top:${clamp(+sel.y + 7, 2, 95)}%">X ${Math.round(sel.x)}% · Y ${Math.round(sel.y)}%</div>`;
  }
  return h + '</div>';
}
function refreshPreviews() {
  const mini = $('#miniPv'); if (mini) mini.innerHTML = previewHTML(300, false);
  const big = $('#bigPv'); if (big) big.innerHTML = previewHTML(bigH(), true);
}
function bigH() {
  const stage = $('#stage'); if (!stage) return 540;
  const col = getComputedStyle(stage).flexDirection === 'column';   // узкое окно: подсказки под превью
  const byW = (stage.clientWidth - (col ? 40 : 140 + 24 + 40)) * 16 / 9;
  const byH = stage.clientHeight - (col ? 40 + 12 + ($('.tips', stage) ? $('.tips', stage).offsetHeight : 90) : 40);
  return Math.round(Math.max(240, Math.min(byH, byW, 900)));
}

/* drag in the big preview */
let drag = null;
document.addEventListener('pointerdown', e => {
  const el = e.target.closest('#bigPv .el'); if (!el) return;
  const layer = el.dataset.layer;
  if (layer !== S.layer) { S.layer = layer; renderStyleSide(); renderLayers(); refreshPreviews(); }
  const pv = $('#bigPv .pv'), r = pv.getBoundingClientRect(), L = S.settings.style[layer];
  drag = { layer, r, dx: e.clientX - (r.left + r.width * L.x / 100), dy: e.clientY - (r.top + r.height * L.y / 100) };
  e.preventDefault();
});
document.addEventListener('pointermove', e => {
  if (!drag) return;
  const { r, layer } = drag, L = S.settings.style[layer];
  let x = (e.clientX - drag.dx - r.left) / r.width * 100, y = (e.clientY - drag.dy - r.top) / r.height * 100;
  x = clamp(x, 0, 100); y = clamp(y, 0, 100);
  const snap = Math.abs(x - 50) < 1.6; if (snap) x = 50;
  L.x = Math.round(x * 10) / 10; L.y = Math.round(y * 10) / 10;
  const el = $(`#bigPv .el[data-layer="${layer}"]`); if (el) { el.style.left = L.x + '%'; el.style.top = L.y + '%'; }
  const b = $('#bigPv .badge'); if (b) { b.style.left = L.x + '%'; b.style.top = clamp(L.y + 7, 2, 95) + '%'; b.textContent = `X ${Math.round(L.x)}% · Y ${Math.round(L.y)}%`; }
  const g = $('#bigPv .guide'); if (g) g.classList.toggle('on', snap);
});
document.addEventListener('pointerup', () => {
  if (!drag) return; drag = null;
  S.settings.preset = ''; save(); refreshPreviews(); renderStyleSide(); renderPresets();
});
document.addEventListener('keydown', e => {
  if (S.screen !== 'style' || /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) return;
  const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key]; if (!d) return;
  e.preventDefault();
  const L = S.settings.style[S.layer], step = e.shiftKey ? 2 : 0.5;
  L.x = clamp(Math.round((+L.x + d[0] * step) * 10) / 10, 0, 100); L.y = clamp(Math.round((+L.y + d[1] * step) * 10) / 10, 0, 100);
  S.settings.preset = ''; save(); refreshPreviews(); renderStyleSide(); renderPresets();
});

/* ------------------------------------------------------------------ navigation */
function go(screen) {
  if (S.screen === 'run' && screen !== 'run') renderRun._shown = false;
  S.screen = screen;
  $$('.nav').forEach(n => { n.classList.toggle('on', n.dataset.s === screen); if (n.dataset.s === screen) n.setAttribute('aria-current', 'page'); else n.removeAttribute('aria-current'); });
  $$('.main').forEach(m => m.classList.toggle('on', m.id === 's-' + screen));
  ({ new: renderNew, style: renderStyle, run: renderRun, clips: loadClips, up: renderUp, tt: renderTT, settings: renderSettings })[screen]();
}
$$('.nav').forEach(n => n.onclick = () => go(n.dataset.s));

/* ------------------------------------------------------------------ sidebar */
function renderSys() {
  const s = S.system || {}, g = s.gpu, o = s.ollama || {};
  const model = S.settings.ollama_model, eff = s.model_effective, has = !!eff;   // eff: what the analysis would really use (fallback included)
  const shown = eff && eff.replace(/:latest$/, '') !== String(model).replace(/:latest$/, '') ? `${model} → ${eff}` : model;
  $('#sys').innerHTML = (g
    ? `<div class="t"><span><span class="dot"></span>${esc(g.name)}</span><span>${g.used.toFixed(1)}/${g.total.toFixed(0)} ГБ</span></div><div class="bar"><i style="width:${Math.round(g.used / g.total * 100)}%"></i></div>`
    : `<div class="t"><span><span class="dot off"></span>Видеокарта не найдена</span></div><div style="height:10px"></div>`) +
    `<div class="t"><span><span class="dot ${o.ok && has ? '' : 'off'}"></span>Ollama · ${esc(shown)}</span><span>${!o.ok ? 'выкл' : has ? 'готов' : 'нет модели'}</span></div>` +
    (S.upd && S.upd.available ? `<div class="upd" data-act="update">${ico('refresh')}Есть обновление — обновить</div>`
      : S.upd && S.upd.version ? `<div class="t ver"><span>Версия ${esc(S.upd.version)}</span></div>` : '');
}
async function checkUpdate() {
  try {
    S.upd = await api().update_info(); renderSys();
    if (S.upd.just_updated && S.upd.just_updated.length) toast(`Программа обновилась · ${S.upd.just_updated.length} ${plural(S.upd.just_updated.length, 'файл', 'файла', 'файлов')}`);
  } catch (e) { console.warn('update_info', e); }
}
function renderBadges() {
  const jobs = S.prog.jobs, q = jobs.filter(j => j.status === 'queued').length;
  $('#bQueue').textContent = q && !S.prog.running ? q : '';
  const nrev = jobs.filter(j => j.status === 'review').length;
  $('#bRun').textContent = nrev ? `${nrev} ${plural(nrev, 'ждёт', 'ждут', 'ждут')} проверки` : S.prog.running ? (S.prog.paused ? 'II' : jobs.filter(j => j.status === 'queued' || j.status === 'running').length) : '';
  $('#bClips').textContent = S.clips.length || '';
  const u = (S.prog.uploads.items || []).filter(x => x.status === 'queued' || x.status === 'running').length;
  $('#bUp').textContent = u || '';
  const tq = ((S.prog.tiktok || {}).items || []).filter(x => ['queued', 'running', 'download'].includes(x.status)).length;
  $('#bTT').textContent = tq || '';
}

/* ------------------------------------------------------------------ NEW */
function renderNew() {
  const st = S.settings;
  const presetNames = Object.keys(S.presets);
  const installed = (S.system && S.system.ollama && S.system.ollama.models) || [];
  const models = [...new Set([...installed, st.ollama_model, ...MODELS])];
  $('#s-new').innerHTML = `
  <div class="head"><div><h1>Новая нарезка</h1><div class="sub">Кидай серии — ИИ найдёт лучшие моменты и сам смонтирует шортсы</div></div></div>
  <div class="grid2">
    <div style="display:flex;flex-direction:column;gap:12px;min-height:0">
      <div class="drop" id="drop"><div class="ic"><svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 16V4M6 10l6-6 6 6M4 20h16"/></svg></div>
        <div style="flex:1"><b style="font-size:15px">${BRIDGE ? 'Выбери серии' : 'Перетащи серии сюда'}</b><div class="mute small">${BRIDGE ? 'Кнопка справа · можно сразу пачкой' : 'MP4, MKV, MOV, AVI, WEBM · можно сразу пачкой'}</div></div>
        <button class="btn" data-act="pick">Выбрать файлы</button></div>
      <div class="mute small" id="qInfo" style="display:flex;justify-content:space-between"></div>
      <div class="eplist scroll" id="eplist" style="flex:1"></div>
      <div class="card" style="padding:16px 18px;flex:none">
        <div class="sec">Что искать</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap" id="cats">${S.categories.map(c => `<span class="chip ${st.categories.includes(c.id) ? 'on' : ''}" data-cat="${c.id}">${esc(c.label)}</span>`).join('')}</div>
        <div class="tcols3">
          <div><div class="kv"><span>Клип от</span><b id="vMin">${st.clip_min} сек</b></div><input type="range" min="10" max="60" step="5" value="${st.clip_min}" data-num="clip_min"></div>
          <div><div class="kv"><span>Клип до</span><b id="vMax">${st.clip_max} сек</b></div><input type="range" min="20" max="180" step="5" value="${st.clip_max}" data-num="clip_max"></div>
          <div><div class="kv"><span>Клипов с серии</span><b id="vCnt">до ${st.max_clips}</b></div><input type="range" min="1" max="12" value="${st.max_clips}" data-num="max_clips"></div>
        </div>
      </div>
      <button class="btn p big" id="startBtn" data-act="start"></button>
    </div>
    <div class="card scroll" style="padding:18px;display:flex;flex-direction:column;gap:4px">
      <div class="sec" style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">Стиль клипа <span class="btn sm ghost" data-act="gostyle" style="font-family:'Golos UI';letter-spacing:0;text-transform:none;font-size:12px">Настроить →</span></div>
      <div style="display:flex;gap:16px;align-items:flex-start">
        <div id="miniPv" style="cursor:pointer" data-act="gostyle"></div>
        <div style="flex:1;display:flex;flex-direction:column;gap:10px;font-size:12px;min-width:0">
          <div><div class="mute">Пресет</div><select data-set="preset" style="min-width:0;width:100%;margin-top:4px">${st.preset ? '' : '<option value="" selected>Свой</option>'}${presetNames.map(n => `<option ${n === st.preset ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select></div>
          <div><div class="mute">Субтитры</div><b>${esc(st.style.subs.font)}</b></div>
          <div><div class="mute">Слов на экране</div><b>${st.style.subs.words}</b></div>
        </div>
      </div>
      <div class="row" style="margin-top:10px"><span>Музыка</span><div style="display:flex;gap:6px"><select data-set="music" style="min-width:0;max-width:190px"><option value="">Без музыки</option>${S.music.map(m => `<option ${m === st.music ? 'selected' : ''}>${esc(m)}</option>`).join('')}</select><button class="btn sm" data-act="pickmusic" title="Добавить свой трек">${ico('plus')}</button></div></div>
      <div class="row" style="gap:12px"><span class="mute small" style="white-space:nowrap">Громкость</span><input type="range" min="-40" max="0" step="1" value="${st.music_volume}" data-num="music_volume"><span class="small" id="vVol" style="white-space:nowrap">${st.music_volume} дБ</span></div>
      <div class="row"><span>Вырезать тишину <span class="mute small">&gt; ${st.silence_gap} сек</span></span><div class="tg ${st.remove_silence ? 'on' : ''}" data-tg="remove_silence"></div></div>
      <div class="row"><span>Зеркалить кадр <span class="mute small">против копирайта</span></span><div class="tg ${st.mirror ? 'on' : ''}" data-tg="mirror"></div></div>
      <div class="row"><span>Срезать вшитые сабы <span class="mute small">низ кадра ${st.hardsub_band}%</span></span><div class="tg ${st.cut_hardsubs ? 'on' : ''}" data-tg="cut_hardsubs"></div></div>
      <div class="row"><span>Умный кадр <span class="mute small">следить за лицами</span></span><div class="tg ${st.smart_crop ? 'on' : ''}" data-tg="smart_crop"></div></div>
      <div class="row"><span>Приглушать музыку под речь</span><div class="tg ${st.duck_music ? 'on' : ''}" data-tg="duck_music"></div></div>
      <div class="row"><span>Цвет, зерно, виньетка</span><div class="tg ${st.filters ? 'on' : ''}" data-tg="filters"></div></div>
      <div class="row"><span>Проверять моменты перед монтажом <span class="mute small">поправить границы и названия</span></span><div class="tg ${st.review_moments ? 'on' : ''}" data-tg="review_moments"></div></div>
      <div class="row"><span>Нейросеть</span><select data-set="ollama_model" style="min-width:0;max-width:190px">${models.map(m => `<option value="${esc(m)}" ${m === st.ollama_model ? 'selected' : ''}>${esc(m)}${installed.length && !installed.includes(m) ? ' (не скачана)' : ''}</option>`).join('')}</select></div>
      <div class="row"><span>Папка для клипов</span><span class="btn sm" data-act="outdir" title="${esc(st.out_dir)}" style="max-width:190px;overflow:hidden;text-overflow:ellipsis">${ico('folder')}${esc(st.out_dir.split(/[\\/]/).pop() || st.out_dir)}</span></div>
    </div>
  </div>`;
  renderQueue(); refreshPreviews();
  const drop = $('#drop');
  ['dragenter', 'dragover'].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add('hover'); }));
  ['dragleave', 'drop'].forEach(ev => drop.addEventListener(ev, () => drop.classList.remove('hover')));
}
function renderQueue() {
  const box = $('#eplist'); if (!box) return;
  const jobs = S.prog.jobs.filter(j => j.status === 'queued');
  const dur = jobs.reduce((a, j) => a + (j.duration || 0), 0);
  $('#qInfo').innerHTML = jobs.length ? `<span>В очереди: ${jobs.length} ${plural(jobs.length, 'серия', 'серии', 'серий')} · ${fmtT(dur)} видео</span><span>${S.prog.running ? 'идёт обработка' : ''}</span>` : '';
  box.innerHTML = jobs.length ? jobs.map(j => `
    <div class="ep"><div class="th" style="${j.thumb ? `background-image:url(${j.thumb})` : ''}"><b>${j.duration ? fmtT(j.duration) : '…'}</b></div>
      <div style="min-width:0"><b>${esc(epName(j))}</b><div class="mute small" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(j.path)} · ${fmtSize(j.size)}</div>
        <div class="epx">
          <span class="chip ${j.subs_file ? 'on' : ''}" data-subs="${j.id}" title="${j.subs_file ? esc(j.subs_file) : 'Готовые .ass / .srt вместо распознавания речи'}">${ico('chat')}${j.subs_file ? esc(j.subs_file.split(/[\\/]/).pop()) : 'Свои субтитры'}${j.subs_file ? `<i data-nosubs="${j.id}" title="Убрать, распознать речь">×</i>` : ''}</span>
          <span class="chip ${j.manual.length ? 'on' : ''}" data-tc="${j.id}" title="Свои моменты вместо выбора нейросетью">${ico('clock')}${j.manual.length ? `Таймкоды: ${j.manual.length}` : 'Таймкоды вручную'}</span>
        </div></div>
      <span class="chip">${j.manual.length && !j.manual_plus_ai ? `${j.manual.length} ${plural(j.manual.length, 'клип', 'клипа', 'клипов')}` : j.manual.length ? `${j.manual.length} + до ${S.settings.max_clips} клипов` : `до ${S.settings.max_clips} клипов`}</span><span class="x" data-rm="${j.id}" title="Убрать">×</span></div>`).join('')
    : emptyHTML('inbox', 'Очередь пустая', 'Добавь серии кнопкой или перетаскиванием.');
  const b = $('#startBtn');
  if (b) {
    b.disabled = !jobs.length;
    b.innerHTML = S.prog.running ? (jobs.length ? `${ico('spark')}Добавить ${jobs.length} в обработку` : 'Идёт обработка…') : jobs.length ? `${ico('spark')}Нарезать ${jobs.length} ${plural(jobs.length, 'серию', 'серии', 'серий')}` : `${ico('spark')}Нарезать`;
  }
}

async function editTimecodes(id) {
  const j = S.prog.jobs.find(x => x.id === id); if (!j) return;
  let text = j.timecodes || '', errors = [], plusAi = j.manual.length ? j.manual_plus_ai : true;
  for (;;) {
    const v = await modal(`<b style="font-size:16px">Таймкоды · ${esc(epName(j))}</b>
      <div class="mute small">Один клип на строку: <b>начало - конец</b> и, если хочешь, название.</div>
      <textarea class="tcbox" spellcheck="false" placeholder="12:30 - 13:15 Годжо всех разносит&#10;18:02 - 18:40&#10;1:02:10 - 1:02:55 Финал">${esc(text)}</textarea>
      <label class="tcai"><input type="checkbox" id="tcAi" ${plusAi ? 'checked' : ''}> Нейросеть тоже ищет моменты в серии <span class="mute small">(выключи — будут только эти куски)</span></label>
      ${errors.length ? `<div class="tcerr">${errors.map(esc).join('<br>')}</div>` : ''}
      <div style="display:flex;gap:10px;justify-content:space-between;align-items:center"><span class="mute small">${j.duration ? 'Серия ' + fmtT(j.duration) + ' · ' : ''}Ctrl+Enter — сохранить</span>
      <span style="display:flex;gap:10px"><button class="btn" data-m="no">Отмена</button><button class="btn p" data-m="ok">Сохранить</button></span></div>`);
    if (v === null || v === true) return;
    text = v; plusAi = editTimecodes._ai;
    const r = await api().job_set_timecodes(id, text, plusAi);
    if (r && r.errors) { errors = r.errors; continue; }
    if (r && r.error) { fail(r.error); return; }
    toast(r.count ? `${r.count} ${plural(r.count, 'момент', 'момента', 'моментов')} вручную${plusAi ? ' + нейросеть' : ''}` : 'Моменты выберет нейросеть');
    return;
  }
}

/* ------------------------------------------------------------------ STYLE */
function renderStyle() {
  $('#s-style').innerHTML = `
  <div class="head"><div><h1>Стиль и шрифты</h1><div class="sub">Двигай субтитры, заголовок и лого мышкой прямо по превью или стрелками</div></div>
    <div class="presets" id="presets"></div></div>
  <div class="sgrid">
    <div class="card scroll" style="padding:16px;display:flex;flex-direction:column;gap:4px">
      <div class="sec">Слои</div><div id="layers"></div>
      <div class="sec" style="margin-top:14px" id="fontSec">Шрифт</div><div id="fontList"></div>
    </div>
    <div class="stage" id="stage">
      <div id="bigPv"></div>
      <div class="tips">
        <div>Перетащи мышкой или двигай стрелками ←↑→↓ (Shift — шаг больше)</div>
        <div><span class="dot" style="background:var(--cyan);box-shadow:none"></span>липнет к центру</div>
        <div><span class="dot" style="background:var(--red);box-shadow:none"></span>тут площадка закрывает видео кнопками</div>
        <div class="seg" id="safeSeg"><span data-safe="tiktok">TikTok</span><span data-safe="shorts">Shorts</span><span data-safe="">Нет</span></div>
      </div>
    </div>
    <div class="card scroll" style="padding:16px 18px;display:flex;flex-direction:column;gap:12px" id="styleSide"></div>
  </div>`;
  renderPresets(); renderLayers(); renderFontList(); renderStyleSide(); renderSafe();
  requestAnimationFrame(refreshPreviews);
}
function renderSafe() { $$('#safeSeg span').forEach(s => s.classList.toggle('on', s.dataset.safe === S.safe)); }
function renderPresets() {
  const box = $('#presets'); if (!box) return;
  const cur = S.settings.preset;
  box.innerHTML = `<div class="seg">${Object.keys(S.presets).map(n => `<span class="${n === cur ? 'on' : ''}" data-preset="${esc(n)}">${esc(n)}${S.builtin.includes(n) ? '' : `<b class="del" data-delpreset="${esc(n)}" title="Удалить">×</b>`}</span>`).join('')}${cur ? '' : '<span class="on">Свой*</span>'}</div>
    <button class="btn p" data-act="savepreset">Сохранить пресет</button>`;
}
function renderLayers() {
  const box = $('#layers'); if (!box) return;
  const st = S.settings.style, icons = { subs: 'Аа', title: 'T', hook: '!', logo: '◆' };
  box.innerHTML = Object.entries(LAYERS).map(([id, label]) => `<div class="lay ${S.layer === id ? 'on' : ''}" data-layer-pick="${id}"><i>${icons[id]}</i>${label}${id === 'title' ? ' <span class="mute small">от ИИ</span>' : id === 'hook' ? ' <span class="mute small">первые 2.5 с</span>' : ''}<span class="e ${st[id].visible ? '' : 'off'}" data-vis="${id}" title="Показать/скрыть">${ico(st[id].visible ? 'eye' : 'eyeoff')}</span></div>`).join('');
}
function renderFontList() {
  const box = $('#fontList'); if (!box) return;
  if (S.layer === 'logo') {
    $('#fontSec').textContent = 'Логотип';
    const cur = S.settings.style.logo.file;
    box.innerHTML = S.logos.map((l, i) => `<div class="font ${(cur || S.logos[0]) === l ? 'on' : ''}" data-logo="${esc(l)}"><span style="font-size:13px">${esc(l.replace(/\.png$/i, ''))}</span></div>`).join('') +
      `<button class="btn" data-act="picklogo" style="width:100%;margin-top:4px">${ico('plus')}Загрузить PNG</button><div class="hint" style="margin-top:6px">Лучше PNG с прозрачным фоном</div>`;
    return;
  }
  $('#fontSec').textContent = 'Шрифт';
  const L = S.settings.style[S.layer];
  const sample = esc(caseText(S.layer === 'title' ? 'Годзё' : 'Ты ещё', L.case));
  box.innerHTML = S.fonts.map(f => { ensureFont(f.name); return `<div class="font ${f.name === L.font ? 'on' : ''}" data-font="${esc(f.name)}"><span style="font-family:'${esc(f.name)}'">${sample}</span><span class="mute small">${esc(f.name)}${f.cyrillic ? '' : ' · без кириллицы'}</span></div>`; }).join('') +
    `<button class="btn" data-act="sysfonts" style="width:100%;margin-top:4px">${ico('monitor')}Шрифты Windows</button>
     <button class="btn" data-act="pickfont" style="width:100%;margin-top:6px">${ico('plus')}Загрузить свой .ttf / .otf</button>
     <div class="hint" style="margin-top:6px">Шрифт вшивается в ролик сам — ставить его в Windows не нужно</div>`;
}
function slider(label, key, val, min, max, step, unit = '') {
  return `<div><div class="kv"><span>${label}</span><b data-out="${key}">${val}${unit}</b></div><input type="range" min="${min}" max="${max}" step="${step}" value="${val}" data-sty="${key}" data-unit="${unit}"></div>`;
}
function renderStyleSide() {
  const box = $('#styleSide'); if (!box) return;
  const L = S.settings.style[S.layer], isText = S.layer !== 'logo';
  const pos9 = [[25, 12], [50, 12], [75, 12], [25, 50], [50, 50], [75, 50], [25, 80], [50, 80], [75, 80]];
  let h = `<div class="sec" style="margin:0">Положение · ${LAYERS[S.layer]}</div>
    <div style="display:flex;gap:16px;align-items:center"><div class="pos9">${pos9.map(([x, y]) => `<i class="${Math.abs(L.x - x) < 3 && Math.abs(L.y - y) < 3 ? 'on' : ''}" data-pos="${x},${y}"></i>`).join('')}</div>
      <div style="flex:1;display:flex;flex-direction:column;gap:6px">${slider('По высоте', 'y', L.y, 0, 100, 0.5, '%')}${slider(isText ? 'Ширина строки' : 'Ширина', 'width', L.width, 10, 100, 1, '%')}</div></div>`;
  if (isText) {
    h += `<div class="sec" style="margin:6px 0 0">Текст</div>
      ${slider('Размер', 'size', L.size, 20, 220, 1)}
      ${slider('Межбуквенный', 'spacing', L.spacing, -10, 30, 0.5)}
      <div class="row" style="padding:4px 0"><span>Регистр</span><div class="seg">${[['upper', 'АА'], ['as_is', 'Аа'], ['lower', 'аа']].map(([v, l]) => `<span class="${L.case === v ? 'on' : ''}" data-styseg="case" data-v="${v}">${l}</span>`).join('')}</div></div>
      <div class="row" style="padding:4px 0"><span>Цвет${S.layer === 'subs' ? ' / подсветка слова' : ''}</span><div style="display:flex;gap:8px"><input type="color" value="${L.color}" data-stycolor="color" title="Цвет текста">${S.layer === 'subs' ? `<input type="color" value="${L.hl}" data-stycolor="hl" title="Цвет активного слова">` : ''}</div></div>
      <div class="row" style="padding:4px 0;gap:12px"><span>Обводка</span><input type="range" min="0" max="12" step="0.5" value="${L.outline}" data-sty="outline" data-unit=" px" style="max-width:110px"><b class="small" data-out="outline" style="width:38px;text-align:right">${L.outline} px</b><input type="color" value="${L.outline_color}" data-stycolor="outline_color"></div>
      <div class="row" style="padding:4px 0"><span>Тень</span><div class="tg ${L.shadow ? 'on' : ''}" data-stytg="shadow"></div></div>`;
    if (S.layer === 'subs') {
      h += `<div class="row" style="padding:4px 0"><span>Анимация</span><div class="seg">${[['pop', 'Поп'], ['bounce', 'Прыжок'], ['slide', 'Подъезд'], ['box', 'Плашка'], ['karaoke', 'Караоке'], ['none', 'Нет']].map(([v, l]) => `<span class="${L.anim === v ? 'on' : ''}" data-styseg="anim" data-v="${v}">${l}</span>`).join('')}</div></div>
        <div class="row" style="padding:4px 0"><span>Слов на экране</span><div class="seg">${[1, 2, 3, 4, 5].map(v => `<span class="${+L.words === v ? 'on' : ''}" data-styseg="words" data-v="${v}">${v}</span>`).join('')}</div></div>`;
    } else if (S.layer === 'hook') {
      h += `<div class="hint">Крупный текст в первые секунды клипа (выезжает с «хлопком»). Берётся из названия клипа от ИИ, не мешает заголовку.</div>`;
    } else {
      h += `<div class="hint">Заголовок пишет ИИ для каждого клипа и висит весь ролик.</div>`;
    }
  } else {
    h += `<div class="hint">Логотип выбирается слева. Размер — ползунок «Ширина».</div>`;
  }
  box.innerHTML = h;
}

/* ------------------------------------------------------------------ RUN */
/* Экран обработки собирается один раз; дальше обновляются только изменившиеся куски,
   поэтому не сбрасываются прокрутка и выделение текста, а журнал дописывается, а не перерисовывается. */
const setHTML = (el, html) => { if (el && el._h !== html) { el._h = html; el.innerHTML = html; } };
function overallProgress(jobs) {
  const act = jobs.filter(j => j.status !== 'cancelled');
  const known = act.filter(j => j.duration).map(j => j.duration), avg = known.length ? known.reduce((a, b) => a + b, 0) / known.length : 1;
  let sum = 0, w = 0, done = 0;
  for (const j of act) {
    const wt = j.duration || avg, fin = ['done', 'empty', 'error', 'skipped'].includes(j.status);
    w += wt; sum += wt * (fin ? 1 : j.status === 'running' ? (j.percent || 0) : 0); if (fin) done++;
  }
  return { total: act.length, done, pct: w ? Math.round(sum / w * 100) : 0 };
}
function renderRun() {
  const box = $('#s-run'); if (S.screen !== 'run') return;
  if (reviewScreen()) return;
  if (!renderRun._shown) { renderRun._shown = true; if (syncLog._stick !== false) requestAnimationFrame(scrollLog); }
  if (!box._built) {
    box._built = true; syncLog._seq = 0; syncLog._init = false;
    box.innerHTML = `<div class="head" id="rHead"></div>
      <div class="card total" id="rTotal" hidden><div class="t" id="rTotalT"></div><div class="bar"><i id="rTotalBar" style="width:0"></i></div></div>
      <div class="card job" id="rJob" hidden>
        <div style="display:flex;gap:14px;align-items:center"><div id="rJobHead" style="display:contents"></div><div id="rPct" style="font:800 28px 'Unbounded UI';color:var(--pink)"></div></div>
        <div class="bar" style="height:8px;margin:14px 0 0"><i id="rBar" style="width:0"></i></div>
        <div class="steps" id="rSteps"></div>
      </div>
      <div class="rgrid" id="rGrid">
        <div class="card scroll" id="rMomCard" style="padding:16px 18px"><div class="sec">ИИ нашёл моменты</div><div id="rMoms"></div></div>
        <div class="rcol">
          <div class="card scroll" id="rQueue" style="padding:16px 18px;max-height:45%" hidden></div>
          <div class="card empty" id="rEmpty" hidden></div>
          ${logHTML()}
        </div>
      </div>`;
  }
  const jobs = S.prog.jobs, cur = jobs.find(j => j.status === 'running') || [...jobs].reverse().find(j => j.started);
  const waiting = jobs.filter(j => j.status === 'queued');
  const live = jobs.filter(j => j.status !== 'cancelled'), total = live.length, idx = cur ? live.indexOf(cur) + 1 : 0;
  let sub = 'Пока ничего не обрабатывается';
  if (S.prog.running && cur) sub = `Серия ${idx} из ${total}` + (cur.eta ? ` · осталось около ${Math.max(1, Math.round((cur.eta + waiting.reduce((a, j) => a + (j.duration || 1400) * 0.35, 0)) / 60))} мин` : '');
  else if (cur) sub = { done: 'Готово', empty: 'ИИ не нашёл моментов', error: 'Ошибка', cancelled: 'Отменено', skipped: 'Серия пропущена' }[cur.status] || '';
  setHTML($('#rHead'), `<div><h1>Обработка</h1><div class="sub">${sub}${S.prog.paused ? ' · <span style="color:var(--amber)">пауза после текущего шага</span>' : ''}</div></div>
    <div style="display:flex;gap:10px;flex-wrap:wrap">${S.prog.running ? `${S.prog.paused ? `<button class="btn" data-act="resume">${ico('play')}Продолжить</button>` : `<button class="btn" data-act="pause">${ico('pause')}Пауза</button>`}<button class="btn danger" data-act="cancel">${ico('x')}Отменить</button>` : `<button class="btn" data-act="clearjobs">Очистить список</button><button class="btn p" data-act="go-new">${ico('plus')}Новая нарезка</button>`}</div>`);

  // общий прогресс по всей очереди (для одной серии он совпал бы с прогрессом серии, поэтому от двух и больше)
  const ov = overallProgress(jobs), showTotal = !!cur && ov.total > 1;
  $('#rTotal').hidden = !showTotal;
  if (showTotal) {
    setHTML($('#rTotalT'), `<span>Вся очередь · готово <b>${ov.done} из ${ov.total}</b> ${plural(ov.total, 'серии', 'серий', 'серий')}</span><b>${ov.pct}%</b>`);
    $('#rTotalBar').style.width = ov.pct + '%';
  }

  $('#rJob').hidden = !cur;
  $('#rMomCard').hidden = !cur;
  $('#rGrid').classList.toggle('solo', !cur);
  $('#rEmpty').hidden = !!cur;
  if (!cur) {
    const e = $('#rEmpty'); setHTML(e, `<div class="ei"><svg viewBox="0 0 24 24" aria-hidden="true">${IC.inbox}</svg></div><b>Очередь пуста</b><div>Добавь серии в «Новой нарезке» и нажми «Нарезать».</div>`);
    $('#rQueue').hidden = true; syncLog(); return;
  }
  const pct = Math.round((cur.percent || 0) * 100);
  setHTML($('#rJobHead'), `<div class="th" style="width:96px;${cur.thumb ? `background-image:url(${cur.thumb})` : ''}"><b>${cur.duration ? fmtT(cur.duration) : ''}</b></div>
      <div style="flex:1;min-width:0"><b style="font-size:var(--fs-lg)">${esc(epName(cur))}</b><div class="mute small">${cur.status === 'error' ? `<span style="color:var(--red)">${esc(cur.error)}</span>` : esc(cur.file)}</div></div>`);
  $('#rPct').textContent = pct + '%'; $('#rBar').style.width = pct + '%';
  const steps = STEPS.map((n, i) => {
    const state = cur.status === 'done' || i < cur.step ? 'done' : i === cur.step && cur.status === 'running' ? 'run' : '';
    let b = '', d = '';
    if (i === 0) { b = 'Whisper ' + esc(S.settings.whisper_model); d = cur.words ? `${cur.words} слов` : state === 'run' ? Math.round(cur.step_progress * 100) + '%' : ''; }
    if (i === 1) { b = cur.moments.length ? `Найдено ${cur.moments.length} ${plural(cur.moments.length, 'момент', 'момента', 'моментов')}` : 'ИИ читает серию'; d = esc(S.settings.ollama_model) + (state === 'run' && cur.note ? ' · ' + esc(cur.note) : ''); }
    if (i === 2) { b = cur.moments.length ? `Клип ${Math.max(1, Math.min(cur.clip_index + 1, cur.moments.length))} из ${cur.moments.length}` : 'Ждёт'; d = `${cur.clips} готово`; }
    return `<div class="st ${state}"><div class="n">${state === 'done' ? '✓' : state === 'run' ? '●' : '○'} ${n}</div><b>${b}</b><div class="mute small">${d}</div>${state === 'run' ? `<div class="bar" style="margin:6px 0 0"><i style="width:${Math.round(cur.step_progress * 100)}%"></i></div>` : ''}</div>`;
  }).join('');
  setHTML($('#rSteps'), steps);
  const moments = cur.moments.length ? cur.moments.map(m => `<div class="moment ${m.status === 'run' ? 'run' : ''}"><span class="time">${fmtT(m.start)}–${fmtT(m.end)}</span>
      <div style="min-width:0"><b>${esc(m.title)}</b><div class="mute small">${esc(catLabel(m.category))}${m.why ? ' · ' + esc(m.why) : ''}</div></div>
      ${m.status === 'done' ? '<span class="pill g">готов</span>' : m.status === 'run' ? `<span class="pill p">монтаж ${Math.round((m.progress || 0) * 100)}%</span>` : '<span class="pill m">в очереди</span>'}</div>`).join('')
    : `<div class="mute small">${cur.status === 'empty' ? 'ИИ прочитал серию и не нашёл подходящих моментов. Попробуй больше категорий или другую серию.' : cur.status === 'error' && cur.step === 1 ? `<span style="color:var(--red)">ИИ не сработал: ${esc(cur.error)}</span>` : 'Моменты появятся после расшифровки.'}</div>`;
  setHTML($('#rMoms'), moments);
  const q = $('#rQueue'); q.hidden = !waiting.length;
  if (waiting.length) setHTML(q, `<div class="sec">Дальше в очереди</div>${waiting.map(j => `<div class="ep" style="margin-bottom:8px"><div class="th" style="${j.thumb ? `background-image:url(${j.thumb})` : ''}"><b>${j.duration ? fmtT(j.duration) : ''}</b></div><div><b>${esc(epName(j))}</b><div class="mute small">ждёт</div></div><span></span><span class="x" data-rm="${j.id}" title="Убрать">×</span></div>`).join('')}`);
  syncLog();
}
function logHTML() {
  return `<div class="log" id="log" style="flex:1"><div class="sec" style="margin-bottom:6px">Журнал</div><div id="logBody"></div></div>`;
}
/* дописывает только новые строки; прокручивает вниз, только если пользователь и так был внизу */
function syncLog() {
  const l = $('#log'), body = $('#logBody'); if (!l || !body) return;
  const last = syncLog._seq || 0, fresh = S.log.filter(x => x.seq > last);
  if (!fresh.length) return;
  const atBottom = !syncLog._init || syncLog._stick !== false || l.scrollHeight - l.scrollTop - l.clientHeight < 28;
  const frag = document.createDocumentFragment();
  for (const x of fresh) {
    const c = /error|ошибк|failed|traceback/i.test(x.text) ? 'err' : /found highlight|найден/i.test(x.text) ? 'ai' : /saved|complete|done|готов/i.test(x.text) ? 'ok' : '';
    const d = document.createElement('div'); d.className = c; d.innerHTML = `<span class="t">${esc(x.t)}</span>${esc(x.text)}`; frag.appendChild(d);
  }
  body.appendChild(frag);
  while (body.childElementCount > 200) body.firstElementChild.remove();
  syncLog._seq = fresh[fresh.length - 1].seq; syncLog._init = true;
  if (atBottom) l.scrollTop = l.scrollHeight;
}
document.addEventListener('scroll', e => { if (e.target && e.target.id === 'log') { const l = e.target; syncLog._stick = l.scrollHeight - l.scrollTop - l.clientHeight < 28; } }, true);
function scrollLog() { const l = $('#log'); if (l) l.scrollTop = l.scrollHeight; }

/* ------------------------------------------------------------------ CLIPS */
async function loadClips() {
  if (S.screen === 'clips' && !S.clips.length) $('#s-clips').innerHTML = `<div class="head"><div><h1>Готовые клипы</h1><div class="sub">Загружаю…</div></div></div><div class="scroll" style="flex:1"><div class="clips">${'<div class="sk clipsk"></div>'.repeat(8)}</div></div>`;
  let r;
  try { r = await api().clips(); } catch (e) { S.clipsFailed = true; if (S.screen === 'clips') renderClips(); return; }
  S.clipsFailed = false; S.clips = r.items; S.clipsDir = r.out_dir;
  const files = new Set(S.clips.map(c => c.file)); S.clipSel.forEach(f => files.has(f) || S.clipSel.delete(f));
  renderBadges(); if (S.screen === 'clips') renderClips();
}
function clipGroup(c) { return c.show ? c.show + (c.episode ? ' ' + c.episode : '') : 'Без серии'; }
function renderClips() {
  const groups = [...new Set(S.clips.map(clipGroup))];
  if (S.clipFilter !== 'all' && !groups.includes(S.clipFilter)) S.clipFilter = 'all';
  const list = S.clips.filter(c => S.clipFilter === 'all' || clipGroup(c) === S.clipFilter);
  const sel = S.clips.filter(c => S.clipSel.has(c.file)), selDur = sel.reduce((a, c) => a + (c.duration || 0), 0);
  $('#s-clips').innerHTML = `
  <div class="head"><div><h1>Готовые клипы</h1><div class="sub">${S.clips.length} ${plural(S.clips.length, 'клип', 'клипа', 'клипов')} в папке ${esc(S.clipsDir)} · отметь лучшие и отправь в публикацию</div></div>
    <div class="filters"><span class="${S.clipFilter === 'all' ? 'on' : ''}" data-cf="all">Все · ${S.clips.length}</span>${groups.length > 1 ? groups.map(g => `<span class="${S.clipFilter === g ? 'on' : ''}" data-cf="${esc(g)}">${esc(g)}</span>`).join('') : ''}</div></div>
  <div class="bulk"><b>${sel.length ? 'Выбрано ' + sel.length : 'Ничего не выбрано'}</b><span class="mute small">${sel.length ? '· ' + fmtT(selDur) : '· кликни по галочке на клипе'}</span><span style="flex:1"></span>
    <button class="btn sm" data-act="selall">${list.length && list.every(c => S.clipSel.has(c.file)) ? 'Снять все' : 'Выбрать все'}</button>
    <button class="btn sm" data-act="openfolder">${ico('folderopen')}Открыть папку</button>
    <button class="btn sm danger" data-act="delclips" ${sel.length ? '' : 'disabled'}>${ico('trash')}Удалить</button>
    <button class="btn sm" data-act="totiktok" ${sel.length ? '' : 'disabled'}>${ico('music')}В TikTok ${sel.length || ''}</button>
    <button class="btn p sm" data-act="publish" ${sel.length ? '' : 'disabled'}>${ico('upload')}YouTube ${sel.length || ''}</button></div>
  ${list.length ? `<div class="scroll" style="flex:1"><div class="clips">${list.map(c => `
    <div class="clip ${S.clipSel.has(c.file) ? 'sel' : ''}" data-clip="${esc(c.file)}">
      <div class="ph" style="${c.thumb ? `background-image:url(${c.thumb})` : ''}"><i class="ck ${S.clipSel.has(c.file) ? 'on' : ''}" data-ck="${esc(c.file)}"></i><span class="dur">${fmtT(c.duration)}</span>
        ${c.upload ? `<span class="upb pill ${c.upload === 'done' ? 'g' : c.upload === 'error' ? 'r' : 'p'}">${{ done: 'на YouTube', error: 'ошибка заливки', queued: 'в очереди', running: 'заливается' }[c.upload]}</span>` : ''}${c.tiktok ? `<span class="pill ${c.tiktok === 'done' ? 'g' : c.tiktok === 'error' ? 'r' : 'p'}" style="position:absolute;bottom:10px;right:10px;z-index:3">${{ done: 'в TikTok', error: 'TikTok: ошибка', queued: 'TikTok: очередь', running: 'TikTok…', download: 'TikTok…' }[c.tiktok]}</span>` : ''}<div class="play">${ico('play')}</div></div>
      <div class="info"><b title="${esc(c.why || '')}">${esc(c.title)}</b><span class="score">${stars(c.score)} ${esc(catLabel(c.category))}</span><span class="cacts"><button type="button" data-ctedit="${esc(c.file)}" title="Править название" aria-label="Править название">${ico('edit')}</button>${c.start != null ? `<button type="button" data-rr="${esc(c.file)}" title="Перемонтировать" aria-label="Перемонтировать">${ico('refresh')}</button>` : ''}</span></div></div>`).join('')}</div></div>`
    : S.clipsFailed ? emptyHTML('alert', 'Не получилось загрузить клипы', 'Проверь папку для клипов в «Настройках» и открой раздел заново.') : emptyHTML('clip', 'Клипов пока нет', 'Готовые шортсы появятся здесь сразу после монтажа.')}`;
}

/* ------------------------------------------------------------------ UPLOAD */
function renderUp(force) {
  if (S.screen !== 'up') return;
  if (!force && S.upFocus) return;
  const u = S.settings.upload, items = S.prog.uploads.items || [];
  const pill = it => it.status === 'done' ? `<span class="pill g">${it.link ? `<span data-link="${esc(it.link)}" style="cursor:pointer">опубликован ↗</span>` : 'опубликован'}</span>`
    : it.status === 'running' ? `<span class="pill p" title="${esc(it.detail)}">${esc(it.detail || 'загрузка')}</span>`
      : it.status === 'error' ? `<span class="pill r" title="${esc(it.detail)}">ошибка</span>` : '<span class="pill m">в очереди</span>';
  $('#s-up').innerHTML = `
  <div class="head"><div><h1>Публикация</h1><div class="sub">Робот сам заливает клипы в YouTube Shorts по очереди</div></div>
    <div style="display:flex;gap:10px"><button class="btn" data-act="clearup">Убрать опубликованные</button><button class="btn p" data-act="upstart" ${S.prog.uploads.running || !items.some(i => i.status === 'queued') ? 'disabled' : ''}>${S.prog.uploads.running ? 'Заливаю…' : `${ico('upload')}Запустить очередь`}</button></div></div>
  <div class="split">
    <div class="card scroll">
      <div class="up" style="padding:14px 16px"><span class="sec" style="margin:0">Название и описание</span><span class="sec" style="margin:0">Статус</span><span></span></div>
      ${items.length ? items.slice().reverse().map(it => `<div class="up">
        <div style="display:flex;flex-direction:column;gap:6px;min-width:0"><input class="inp" value="${esc(it.title)}" data-upf="title" data-id="${it.id}" ${it.status === 'running' || it.status === 'done' ? 'disabled' : ''} maxlength="100">
          <div class="mute small" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(it.description)}">${esc(it.file)} · ${esc(it.description.split('\n')[0])}</div></div>
        <div>${pill(it)}</div>
        <div style="display:flex;gap:6px;justify-content:flex-end">${it.status === 'error' ? `<button class="btn sm" data-retry="${it.id}" title="${esc(it.detail)}">${ico('refresh')}</button>` : ''}${it.status !== 'running' ? `<button class="btn sm ghost" data-uprm="${it.id}" title="Убрать">×</button>` : ''}</div>
      </div>`).join('') : emptyHTML('upload', 'Очередь пустая', 'Отметь клипы в «Готовых клипах» и нажми «YouTube».', 'bare')}
    </div>
    <div style="display:flex;flex-direction:column;gap:14px;min-height:0">
      <div class="card" style="padding:18px"><div class="sec">Аккаунт YouTube</div>
        <div style="display:flex;align-items:center;gap:12px"><div class="acc">${esc((S.channel || '?')[0])}</div>
          <div style="flex:1;min-width:0"><b>${esc(S.channel || 'Не подключён')}</b><div class="mute small">${S.channel ? '<span class="dot"></span>вход выполнен' : 'войди один раз через Chrome'}</div></div>
          <button class="btn sm" data-act="ytlogin">${S.channel ? 'Сменить' : 'Войти'}</button></div></div>
      <div class="card scroll" style="padding:18px;display:flex;flex-direction:column;gap:10px"><div class="sec">Шаблон для новых клипов</div>
        <div class="kv"><span>Название</span></div><input class="inp" value="${esc(u.title_tpl)}" data-tpl="title_tpl">
        <div class="kv"><span>Описание</span></div><textarea rows="5" data-tpl="desc_tpl">${esc(u.desc_tpl)}</textarea>
        <div class="hint">Подставляется само: <span class="var" data-var="{название}">{название}</span> — заголовок от ИИ, <span class="var" data-var="{тайтл}">{тайтл}</span> и <span class="var" data-var="{серия}">{серия}</span> — из имени файла серии</div>
        <div class="row"><span>Доступ</span><div class="seg">${[['PUBLIC', 'Публичный'], ['UNLISTED', 'По ссылке'], ['PRIVATE', 'Скрытый']].map(([v, l]) => `<span class="${u.visibility === v ? 'on' : ''}" data-vis2="${v}">${l}</span>`).join('')}</div></div>
      </div>
    </div>
  </div>`;
}

/* ------------------------------------------------------------------ TIKTOK */
const TT_PRIV = { PUBLIC_TO_EVERYONE: 'Все', MUTUAL_FOLLOW_FRIENDS: 'Друзья', FOLLOWER_OF_CREATOR: 'Подписчики', SELF_ONLY: 'Только я' };
async function loadTT(refresh) {
  try { S.tt = await api().tt_account(!!refresh); } catch (e) { S.ttFailed = true; if (S.screen === 'tt') renderTT(true); return; }
  S.ttFailed = false;
  S.ttKeys = S.ttKeys && !S.tt.keys;
  if (S.screen === 'tt') renderTT(true);
}
function renderTT(force) {
  if (S.screen !== 'tt') return;
  if (!S.tt && S.ttFailed) { $('#s-tt').innerHTML = `<div class="head"><div><h1>TikTok</h1><div class="sub">Не получилось загрузить данные аккаунта</div></div><button class="btn" data-act="ttrefresh">${ico('refresh')}Повторить</button></div>${emptyHTML('alert', 'Нет данных TikTok', 'Проверь интернет и нажми «Повторить».')}`; return; }
  if (!S.tt) { $('#s-tt').innerHTML = `<div class="head"><div><h1>TikTok</h1><div class="sub">Загружаю…</div></div></div><div class="split"><div class="card scroll"><div class="sk rowsk"></div><div class="sk rowsk"></div><div class="sk rowsk"></div></div><div class="rcol"><div class="sk" style="height:110px"></div><div class="sk" style="height:200px"></div></div></div>`; loadTT(); return; }
  if (!force && S.ttFocus) return;
  const q = S.prog.tiktok || { items: [] }, items = q.items || [], a = S.tt, ts = S.settings.tiktok;
  const active = items.filter(i => ['queued', 'running', 'download'].includes(i.status)).length;
  const pill = it => it.status === 'done' ? `<span class="pill g">${esc(it.detail || 'готово')}</span>`
    : it.status === 'running' || it.status === 'download' ? `<span class="pill p">${esc(it.detail || 'загрузка')}</span>`
      : it.status === 'error' ? `<span class="pill r" title="${esc(it.detail)}">ошибка</span>` : '<span class="pill m">в очереди</span>';
  const src = { gdrive: 'Google Диск', clips: 'клип', folder: 'файл' };
  const acc = !a.keys || S.ttKeys ? `
      <div class="hint" style="margin-bottom:8px">Вставь ключи приложения с developers.tiktok.com (Sandbox → App details). Они хранятся только на этом компьютере.</div>
      <input class="inp" id="ttKey" placeholder="Client key" style="margin-bottom:8px"><input class="inp" id="ttSecret" placeholder="Client secret" type="password" style="margin-bottom:10px">
      <div style="display:flex;gap:8px;justify-content:flex-end">${a.keys ? '<button class="btn sm" data-act="ttkeyscancel">Отмена</button>' : ''}<button class="btn p sm" data-act="ttkeys">Сохранить ключи</button></div>`
    : !a.logged ? `<div style="display:flex;align-items:center;gap:12px"><div class="acc">?</div><div style="flex:1"><b>Не подключён</b><div class="mute small">${esc(a.error || 'войди один раз через браузер')}</div></div><button class="btn p sm" data-act="ttlogin">Войти</button></div>`
      : `<div style="display:flex;align-items:center;gap:12px"><div class="acc" ${a.avatar ? `style="background:url(${esc(a.avatar)}) center/cover"` : ''}>${a.avatar ? '' : esc((a.nickname || '?')[0])}</div>
        <div style="flex:1;min-width:0"><b>${esc(a.nickname || 'TikTok')}</b><div class="mute small">${a.error ? esc(a.error) : `<span class="dot"></span>@${esc(a.username || '')}`}</div></div>
        <button class="btn sm" data-act="ttlogin">Сменить</button></div>
        <div style="display:flex;gap:12px;margin-top:10px"><span class="var small" data-act="ttkeysedit">ключи приложения</span><span class="var small" data-act="ttrefresh">обновить</span></div>`;
  const opts = a.privacy_options || [];
  $('#s-tt').innerHTML = `
  <div class="head"><div><h1>TikTok</h1><div class="sub">${esc(q.note || 'Видео заливаются в TikTok по очереди через официальный API')}</div></div>
    <div style="display:flex;gap:10px"><button class="btn" data-act="ttclear">Убрать готовые</button>
      ${q.running ? `<button class="btn" data-act="ttstop">${ico('pause')}Стоп после текущего</button>` : `<button class="btn p" data-act="ttstart" ${active && a.logged && (ts.mode !== 'post' || ts.privacy) ? '' : 'disabled'}>${ico('upload')}Запустить очередь</button>`}</div></div>
  <div class="split">
    <div class="card scroll">
      <div class="up" style="padding:14px 16px"><span class="sec" style="margin:0">Подпись</span><span class="sec" style="margin:0">Статус</span><span></span></div>
      ${items.length ? items.map(it => `<div class="up">
        <div style="display:flex;flex-direction:column;gap:6px;min-width:0"><textarea rows="2" data-ttf="caption" data-id="${it.id}" ${['running', 'download', 'done'].includes(it.status) ? 'disabled' : ''} maxlength="2200">${esc(it.caption)}</textarea>
          <div class="mute small" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(it.path)}">${esc(src[it.source] || '')} · ${esc(it.file)}${it.status === 'error' ? ' · <span style="color:var(--red)">' + esc(it.detail) + '</span>' : ''}</div>
          ${it.status === 'running' ? `<div class="bar"><i style="width:${Math.round((it.progress || 0) * 100)}%"></i></div>` : ''}</div>
        <div>${pill(it)}</div>
        <div style="display:flex;gap:6px;justify-content:flex-end">${it.status === 'error' ? `<button class="btn sm" data-ttretry="${it.id}" title="${esc(it.detail)}">${ico('refresh')}</button>` : ''}${!['running', 'download'].includes(it.status) ? `<button class="btn sm ghost" data-ttrm="${it.id}" title="Убрать">×</button>` : ''}</div>
      </div>`).join('') : emptyHTML('music', 'Очередь пустая', 'Добавь папку, ссылку на Google Диск или отметь клипы в «Готовых клипах» → «В TikTok».', 'bare')}
    </div>
    <div class="scroll" style="display:flex;flex-direction:column;gap:14px;min-height:0">
      <div class="card" style="padding:18px"><div class="sec">Аккаунт TikTok</div>${acc}</div>
      <div class="card" style="padding:18px;display:flex;flex-direction:column;gap:10px"><div class="sec">Добавить видео</div>
        <div style="display:flex;gap:8px"><button class="btn sm" data-act="ttfolder" style="flex:1">${ico('folderopen')}Папка</button><button class="btn sm" data-act="ttfiles" style="flex:1">${ico('film')}Файлы</button><button class="btn sm" data-act="goclips" style="flex:1">Готовые клипы</button></div>
        <div class="kv" style="margin-top:4px"><span>Ссылка на папку Google Диска</span></div>
        <div style="display:flex;gap:8px"><input class="inp" id="ttGd" placeholder="https://drive.google.com/drive/folders/…"><button class="btn p sm" data-act="ttgdrive">Залить</button></div>
        <div class="hint">Папка должна быть открыта «всем, у кого есть ссылка». Видео пойдут по порядку имён: 01, 02, 03…</div></div>
      <div class="card" style="padding:18px;display:flex;flex-direction:column;gap:10px"><div class="sec">Как публиковать</div>
        <div class="seg">${[['draft', 'В черновики TikTok'], ['post', 'Сразу опубликовать']].map(([v, l]) => `<span class="${ts.mode === v ? 'on' : ''}" data-ttmode="${v}">${l}</span>`).join('')}</div>
        <div class="hint">${ts.mode === 'draft' ? 'Видео придёт в TikTok на телефоне (входящие), там добавишь звук и опубликуешь. TikTok держит не больше 5 неопубликованных черновиков за сутки.' : 'Пока TikTok не проверил приложение, можно только «Только я» и только с приватного аккаунта. Около 15 постов в день.'}</div>
        ${ts.mode === 'post' ? `<div class="kv"><span>Кто увидит</span></div>
          <div class="seg" style="flex-wrap:wrap">${(opts.length ? opts : ['SELF_ONLY']).map(o => `<span class="${ts.privacy === o ? 'on' : ''}" data-ttpriv="${o}">${TT_PRIV[o] || o}</span>`).join('')}</div>
          ${ts.privacy ? '' : '<div class="hint" style="color:var(--red)">Выбери, кто увидит видео</div>'}
          <div class="row"><span>Комментарии</span><i class="tg ${ts.allow_comments && !a.comment_disabled ? 'on' : ''}" data-act="ttcomments"></i></div>
          <div class="hint">Публикуя, ты соглашаешься с <span class="var" data-link="https://www.tiktok.com/legal/page/global/music-usage-confirmation/en">Music Usage Confirmation</span> TikTok.</div>` : ''}
        <div class="kv" style="margin-top:4px"><span>Подпись для новых видео</span></div><textarea rows="3" data-tttpl="caption_tpl">${esc(ts.caption_tpl)}</textarea>
        <div class="hint">Подставляется: <span class="var" data-ttvar="{название}">{название}</span> (заголовок от ИИ или имя файла), <span class="var" data-ttvar="{тайтл}">{тайтл}</span>, <span class="var" data-ttvar="{серия}">{серия}</span>. Файл .txt рядом с видео заменяет подпись целиком.</div>
        <div class="row"><span>Пауза между видео</span><select data-ttpause>${[15, 20, 30, 60, 120, 300].map(v => `<option value="${v}" ${+ts.pause === v ? 'selected' : ''}>${v < 60 ? v + ' с' : v / 60 + ' мин'}</option>`).join('')}</select></div>
      </div>
    </div>
  </div>`;
}
async function ttAction(a) {
  if (a === 'ttkeys') {
    const k = $('#ttKey').value.trim(), s = $('#ttSecret').value.trim();
    const r = await api().tt_save_keys(k, s); if (r.error) return fail(r.error);
    S.tt = r; S.ttKeys = false; renderTT(true); toast('Ключи сохранены, теперь войди'); return true;
  }
  if (a === 'ttkeysedit') { S.ttKeys = true; renderTT(true); return true; }
  if (a === 'ttkeyscancel') { S.ttKeys = false; renderTT(true); return true; }
  if (a === 'ttrefresh') { await loadTT(true); return true; }
  if (a === 'ttlogin') {
    toast('Открываю браузер: войди в TikTok и разреши доступ');
    const r = await api().tt_login(); if (r.error) fail(r.error); else toast('TikTok подключён');
    S.tt = r.error ? await api().tt_account(true) : r; renderTT(true); poll(); return true;
  }
  if (a === 'ttfolder' || a === 'ttfiles') {
    const n = await (a === 'ttfolder' ? api().tt_add_folder(false) : api().tt_add_files(false));
    if (n === null) return true;
    toast(n ? `Добавлено ${n} ${plural(n, 'видео', 'видео', 'видео')}` : 'Новых видео нет (уже в очереди или залиты)'); await poll(); renderTT(true); return true;
  }
  if (a === 'goclips') { go('clips'); return true; }
  if (a === 'ttgdrive') {
    const url = $('#ttGd').value.trim(); if (!url) return toast('Вставь ссылку');
    const r = await api().tt_add_gdrive(url); if (r.error) fail(r.error); else toast('Читаю Google Диск…'); return true;
  }
  if (a === 'ttstart') { await api().tt_start(); await poll(); return true; }
  if (a === 'ttstop') { await api().tt_stop(); toast('Остановлю после текущего видео'); return true; }
  if (a === 'ttclear') { await api().tt_clear_done(); await poll(); renderTT(true); return true; }
  if (a === 'ttcomments') { S.settings.tiktok.allow_comments = !S.settings.tiktok.allow_comments; save(); renderTT(true); return true; }
  if (a === 'totiktok') {
    if (!S.tt) S.tt = await api().tt_account(false);
    const n = await api().tt_add_clips([...S.clipSel], !!S.tt.logged); S.clipSel.clear(); await poll();
    if (!S.tt.logged) toast('Клипы в очереди. Подключи TikTok и запусти'); else toast(n ? `В TikTok: ${n}` : 'Эти клипы уже в очереди');
    go('tt'); return true;
  }
  return false;
}

/* ------------------------------------------------------------------ SETTINGS */
function renderSettings() {
  const st = S.settings, o = (S.system && S.system.ollama) || {}, g = S.system && S.system.gpu;
  $('#s-settings').innerHTML = `
  <div class="head"><div><h1>Настройки</h1><div class="sub">Всё сохраняется само</div></div></div>
  <div class="scroll" style="flex:1"><div class="setgrid">
    <div class="card" style="padding:18px 20px"><div class="sec">Файлы</div>
      <div class="row"><span>Папка для клипов</span><button class="btn sm" data-act="outdir" style="max-width:320px;overflow:hidden;text-overflow:ellipsis">${ico('folder')}${esc(st.out_dir)}</button></div>
      <div class="row"><span>Своя музыка</span><button class="btn sm" data-act="pickmusic">${ico('plus')}Добавить трек</button></div>
      <div class="row"><span>Свой логотип</span><button class="btn sm" data-act="picklogo">${ico('plus')}Загрузить PNG</button></div>
      <div class="row"><span>Свой шрифт</span><button class="btn sm" data-act="pickfont">${ico('plus')}.ttf / .otf</button></div>
    </div>
    <div class="card" style="padding:18px 20px"><div class="sec">Нейросети</div>
      <div class="row"><span>Видеокарта</span><span class="${g ? '' : 'mute'}">${g ? esc(g.name) + ` · ${g.total.toFixed(0)} ГБ` : 'не найдена (будет медленно на процессоре)'}</span></div>
      <div class="row"><span>Распознавание речи</span><select data-set="whisper_model">${[['large-v3', 'large-v3 · точнее (6+ ГБ)'], ['medium', 'medium · быстрее'], ['small', 'small · для слабых ПК']].map(([v, l]) => `<option value="${v}" ${v === st.whisper_model ? 'selected' : ''}>${l}</option>`).join('')}</select></div>
      <div class="row"><span>Ollama</span><span>${o.ok ? `<span class="dot"></span>работает · ${(o.models || []).length} моделей` : '<span class="dot off"></span>не запущена — открой Ollama'}</span></div>
      ${o.ok && S.system.model_effective && S.system.model_effective.replace(/:latest$/, '') !== String(st.ollama_model).replace(/:latest$/, '') ? `<div class="row"><span>Будет использована <span class="mute small">выбранной «${esc(st.ollama_model)}» нет в Ollama</span></span><b>${esc(S.system.model_effective)}</b></div>` : ''}
      <div class="row"><span>Память нейросети (контекст) <span class="mute small">больше = больше памяти; серия читается кусками по 8 минут</span></span><select data-num="num_ctx">${[[16384, '16k · рекомендуется'], [8192, '8k · для слабых ПК'], [32768, '32k · только для 24 ГБ видеопамяти']].map(([v, l]) => `<option value="${v}" ${v === +st.num_ctx ? 'selected' : ''}>${l}</option>`).join('')}</select></div>
      <div class="row"><span>Срез вшитых сабов <span class="mute small">сколько отрезать снизу</span></span><div style="display:flex;gap:10px;align-items:center;width:200px"><input type="range" min="8" max="35" step="1" value="${st.hardsub_band}" data-num="hardsub_band"><b id="vBand" class="small" style="width:46px">${st.hardsub_band}%</b></div></div>
      <div class="row"><span>Кодек <span class="mute small">NVENC быстрее, нужна видеокарта NVIDIA</span></span><select data-set="codec">${[['auto', 'Авто'], ['nvenc', 'NVENC (видеокарта)'], ['x264', 'x264 (процессор)']].map(([v, l]) => `<option value="${v}" ${v === st.codec ? 'selected' : ''}>${l}</option>`).join('')}</select></div>
      <div class="row"><span>Качество <span class="mute small">CRF/CQ: меньше — лучше и тяжелее</span></span><div style="display:flex;gap:10px;align-items:center;width:200px"><input type="range" min="16" max="28" step="1" value="${st.quality}" data-num="quality"><b id="vQ" class="small" style="width:46px">${st.quality}</b></div></div>
      <div class="row"><span>Порог тишины</span><div style="display:flex;gap:10px;align-items:center;width:200px"><input type="range" min="0.8" max="5" step="0.1" value="${st.silence_gap}" data-num="silence_gap"><b id="vGap" class="small" style="width:46px">${st.silence_gap} с</b></div></div>
    </div>
  </div>
  <div class="hint" style="margin-top:16px">Модель для ИИ выбирается в «Новой нарезке». По умолчанию это <code>qwen-uncensored</code> (Qwen 27B): она занимает видеокарту и оперативную память целиком и думает над серией несколько минут. Если выбранной модели нет в Ollama, берётся лучшая из установленных (в журнале будет написано, какая). Скачать такую же Qwen 27B из библиотеки Ollama: <code>ollama pull qwen3.5:27b</code> в командной строке; полегче: <code>ollama pull qwen2.5:14b</code>.</div></div>`;
}

/* ------------------------------------------------------------------ events */
document.addEventListener('click', async e => {
  const t = e.target;
  const act = t.closest('[data-act]'); const a = act && act.dataset.act;
  if (a && a.startsWith('tt') || a === 'goclips' || a === 'totiktok') { if (await ttAction(a)) return; }
  if (a === 'pick') { const n = await api().pick_videos(); if (n) toast(`Добавлено: ${n}`); return poll(); }
  if (a === 'start') {
    const ok = await api().start(S.settings);
    if (ok || S.prog.running) go('run'); else toast('Нечего обрабатывать');
    return poll();
  }
  if (a === 'gostyle') return go('style');
  if (a === 'go-new') return go('new');
  if (a === 'pause') { await api().pause(); return poll(); }
  if (a === 'resume') { await api().resume(); return poll(); }
  if (a === 'cancel') { if (await confirmBox('Остановить всю очередь?', 'Остановится обработка всех серий: текущий клип не сохранится, готовые останутся, серии в очереди не обработаются.', 'Остановить всё')) { await api().cancel(); poll(); } return; }
  if (a === 'clearjobs') { await api().queue_clear_finished(); return poll(); }
  if (a === 'outdir') { const d = await api().pick_out_dir(); if (d) { S.settings.out_dir = d; S.clips = []; go(S.screen); } return; }
  if (a === 'pickmusic') { const r = await api().pick_music(); if (r) { S.music = r.music; set('music', r.name); if (S.screen === 'new') renderNew(); toast('Трек добавлен'); } return; }
  if (a === 'picklogo') { const r = await api().pick_logo(); if (r) { S.logos = r.logos; setStyle('logo', 'file', r.name); renderFontList(); toast('Логотип добавлен'); } return; }
  if (a === 'pickfont') {
    const r = await api().pick_font(); if (!r) return;
    if (r.error) return fail(r.error);
    S.fonts = r.fonts; if (S.layer === 'logo') S.layer = 'subs';
    setStyle(S.layer, 'font', r.name); renderFontList(); toast(`Шрифт «${r.name}» добавлен`); return;
  }
  if (a === 'sysfonts') return openSystemFonts();
  if (a === 'savepreset') {
    const name = await modal(`<b style="font-size:16px">Сохранить пресет</b><input class="inp" placeholder="Например: Моя озвучка" maxlength="40">
      <div style="display:flex;gap:10px;justify-content:flex-end"><button class="btn" data-m="no">Отмена</button><button class="btn p" data-m="ok">Сохранить</button></div>`);
    if (!name || !name.trim()) return;
    const r = await api().save_preset(name.trim(), S.settings.style);
    if (r.error) return fail(r.error);
    S.presets = r.presets; S.settings.preset = name.trim(); save(); renderPresets(); toast('Пресет сохранён'); return;
  }
  if (a === 'selall') { const list = S.clips.filter(c => S.clipFilter === 'all' || clipGroup(c) === S.clipFilter); const all = list.every(c => S.clipSel.has(c.file)); list.forEach(c => all ? S.clipSel.delete(c.file) : S.clipSel.add(c.file)); return renderClips(); }
  if (a === 'openfolder') return api().open_folder();
  if (a === 'delclips') { const n = S.clipSel.size; if (await confirmBox(`Удалить ${n} ${plural(n, 'клип', 'клипа', 'клипов')}?`, 'Файлы удалятся с диска.', 'Удалить')) { await api().delete_clips([...S.clipSel]); S.clipSel.clear(); loadClips(); } return; }
  if (a === 'publish') {
    if (!S.channel) toast('Сначала войди в YouTube — кнопка справа');
    await api().upload_enqueue([...S.clipSel], !!S.channel); S.clipSel.clear(); await poll(); go('up'); return;
  }
  if (a === 'ytlogin') { toast('Открываю Chrome — войди в YouTube Studio'); const r = await api().yt_login(); if (r.channel) { S.channel = r.channel; renderUp(true); toast('Вход выполнен'); } else fail(r.error || 'Не получилось войти в YouTube'); return; }
  if (a === 'update') {
    if (!(await confirmBox('Обновить программу?', 'Окно закроется, скачается новая версия и программа откроется снова.', 'Обновить'))) return;
    const r = await api().update_now(); if (r && r.error) fail(r.error); return;
  }
  if (a === 'upstart') { await api().upload_start(); return poll(); }
  if (a === 'clearup') { await api().upload_clear_done(); return poll(); }

  let el;
  if ((el = t.closest('[data-rm]'))) { await api().queue_remove(el.dataset.rm); return poll(); }
  if ((el = t.closest('[data-nosubs]'))) { await api().job_clear_subs(el.dataset.nosubs); lastJobsSig = ''; return poll(); }
  if ((el = t.closest('[data-subs]'))) {
    const r = await api().job_pick_subs(el.dataset.subs);
    if (r && r.error) fail(r.error); else if (r) toast(`Субтитры: ${r.file} · ${r.words} слов`);
    lastJobsSig = ''; return poll();
  }
  if ((el = t.closest('[data-tc]'))) { await editTimecodes(el.dataset.tc); lastJobsSig = ''; return poll(); }
  if ((el = t.closest('[data-cat]'))) {
    const c = el.dataset.cat, cats = S.settings.categories;
    S.settings.categories = cats.includes(c) ? cats.filter(x => x !== c) : [...cats, c];
    if (!S.settings.categories.length) S.settings.categories = [c];
    $$('#cats .chip').forEach(ch => ch.classList.toggle('on', S.settings.categories.includes(ch.dataset.cat))); return save();
  }
  if ((el = t.closest('[data-tg]'))) { const k = el.dataset.tg; set(k, !S.settings[k]); el.classList.toggle('on', S.settings[k]); return refreshPreviews(); }
  if ((el = t.closest('[data-delpreset]'))) {
    e.stopPropagation(); const n = el.dataset.delpreset;
    if (await confirmBox(`Удалить пресет «${n}»?`, '', 'Удалить')) { const r = await api().delete_preset(n); if (r.presets) { S.presets = r.presets; if (S.settings.preset === n) S.settings.preset = ''; renderPresets(); } }
    return;
  }
  if ((el = t.closest('[data-preset]'))) { applyPreset(el.dataset.preset); return; }
  if ((el = t.closest('[data-vis]'))) { e.stopPropagation(); const l = el.dataset.vis; setStyle(l, 'visible', !S.settings.style[l].visible); renderLayers(); return; }
  if ((el = t.closest('[data-layer-pick]'))) { S.layer = el.dataset.layerPick; renderLayers(); renderFontList(); renderStyleSide(); refreshPreviews(); return; }
  if ((el = t.closest('[data-font]'))) { setStyle(S.layer, 'font', el.dataset.font); renderFontList(); renderPresets(); return; }
  if ((el = t.closest('[data-logo]'))) { setStyle('logo', 'file', el.dataset.logo); renderFontList(); renderPresets(); return; }
  if ((el = t.closest('[data-pos]'))) { const [x, y] = el.dataset.pos.split(',').map(Number); const L = S.settings.style[S.layer]; L.x = x; L.y = y; setStyle(S.layer, 'x', x); renderStyleSide(); renderPresets(); return; }
  if ((el = t.closest('[data-styseg]'))) { const k = el.dataset.styseg, v = k === 'words' ? +el.dataset.v : el.dataset.v; setStyle(S.layer, k, v); renderStyleSide(); renderPresets(); if (k === 'case') renderFontList(); return; }
  if ((el = t.closest('[data-stytg]'))) { const k = el.dataset.stytg; setStyle(S.layer, k, !S.settings.style[S.layer][k]); el.classList.toggle('on'); renderPresets(); return; }
  if ((el = t.closest('[data-safe]'))) { S.safe = el.dataset.safe; renderSafe(); refreshPreviews(); return; }
  if ((el = t.closest('[data-ck]'))) { e.stopPropagation(); const f = el.dataset.ck; S.clipSel.has(f) ? S.clipSel.delete(f) : S.clipSel.add(f); return renderClips(); }
  if ((el = t.closest('[data-ctedit]'))) { e.stopPropagation(); return startCardTitleEdit(el.dataset.ctedit); }
  if ((el = t.closest('[data-rr]'))) { e.stopPropagation(); return openRerender(el.dataset.rr); }
  if (t.closest('.ctinp')) return;
  if ((el = t.closest('[data-clip]'))) { return openPlayer(el.dataset.clip); }
  if ((el = t.closest('[data-cf]'))) { S.clipFilter = el.dataset.cf; return renderClips(); }
  if ((el = t.closest('[data-link]'))) { e.stopPropagation(); return api().open_url(el.dataset.link); }
  if ((el = t.closest('[data-ttretry]'))) { await api().tt_update(el.dataset.ttretry, { retry: true }); return poll(); }
  if ((el = t.closest('[data-ttrm]'))) { await api().tt_remove(el.dataset.ttrm); await poll(); return renderTT(true); }
  if ((el = t.closest('[data-ttmode]'))) { S.settings.tiktok.mode = el.dataset.ttmode; save(); if (el.dataset.ttmode === 'post' && S.tt && S.tt.logged) loadTT(true); return renderTT(true); }
  if ((el = t.closest('[data-ttpriv]'))) { S.settings.tiktok.privacy = el.dataset.ttpriv; save(); return renderTT(true); }
  if ((el = t.closest('[data-ttvar]'))) { const ta = $('[data-tttpl]'); ta.value += ' ' + el.dataset.ttvar; S.settings.tiktok.caption_tpl = ta.value; return save(); }
  if ((el = t.closest('[data-retry]'))) { await api().upload_update(el.dataset.retry, { retry: true }); return poll(); }
  if ((el = t.closest('[data-uprm]'))) { await api().upload_remove(el.dataset.uprm); return poll(); }
  if ((el = t.closest('[data-vis2]'))) { S.settings.upload.visibility = el.dataset.vis2; save(); return renderUp(true); }
  if ((el = t.closest('[data-var]'))) { const ta = $('[data-tpl="desc_tpl"]'); ta.value += el.dataset.var; S.settings.upload.desc_tpl = ta.value; return save(); }
});
async function openSystemFonts() {
  const body = $('#modalBody');
  body.style.width = '560px';
  body.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center"><b style="font-size:16px">Шрифты Windows</b><span class="x" data-sf-close>×</span></div>
    <input class="inp" id="sfSearch" placeholder="Поиск по названию…">
    <div class="scroll" id="sfList" style="max-height:52vh;display:flex;flex-direction:column;gap:6px"><div class="mute">Ищу шрифты…</div></div>
    <div class="hint">Выбранный шрифт скопируется в программу и будет вшиваться в ролики.</div>`;
  $('#modal').classList.add('on');
  const close = () => { $('#modal').classList.remove('on'); body.style.width = ''; body.onclick = null; modal._cancel = null; };
  modal._cancel = close;
  let fonts = [];
  const draw = () => {
    const q = $('#sfSearch').value.trim().toLowerCase();
    const list = fonts.filter(f => !q || f.name.toLowerCase().includes(q)).slice(0, 300);
    const sample = esc(caseText('Ты ещё не понял?', S.layer === 'logo' ? 'upper' : S.settings.style[S.layer].case));
    $('#sfList').innerHTML = list.length ? list.map(f => `<div class="font" data-sf="${esc(f.path)}"><span style="font-family:'${esc(f.name)}',sans-serif;font-size:18px">${sample}</span><span class="mute small">${esc(f.name)}${f.cyrillic ? '' : ' · без кириллицы'}</span></div>`).join('')
      : '<div class="mute">Ничего не нашлось</div>';
  };
  body.onclick = async e => {
    if (e.target.closest('[data-sf-close]')) return close();
    const el = e.target.closest('[data-sf]'); if (!el) return;
    el.style.opacity = .5;
    const r = await api().add_system_font(el.dataset.sf);
    if (r.error) { el.style.opacity = 1; return fail(r.error); }
    close();
    S.fonts = r.fonts; if (S.layer === 'logo') S.layer = 'subs';
    S.loadedFonts.delete(r.name);
    setStyle(S.layer, 'font', r.name); renderLayers(); renderFontList(); renderStyleSide(); renderPresets();
    toast(`Шрифт «${r.name}» добавлен`);
  };
  body.onkeydown = e => { if (e.key === 'Escape') close(); };
  $('#sfSearch').oninput = draw;
  setTimeout(() => $('#sfSearch').focus(), 30);
  fonts = await api().system_fonts();
  draw();
}
function applyPreset(name) {
  const p = S.presets[name]; if (!p) return;
  const keepLogo = S.settings.style.logo.file;
  S.settings.style = JSON.parse(JSON.stringify(p));
  if (!S.settings.style.logo.file) S.settings.style.logo.file = keepLogo;
  S.settings.preset = name; save();
  if (S.screen === 'style') { renderPresets(); renderLayers(); renderFontList(); renderStyleSide(); refreshPreviews(); } else renderNew();
}
document.addEventListener('input', e => {
  const t = e.target;
  if (t.dataset.num) {
    const k = t.dataset.num, v = +t.value; S.settings[k] = v;
    if (k === 'clip_min' && v > S.settings.clip_max - 5) { S.settings.clip_max = v + 5; const m = $('[data-num="clip_max"]'); if (m) m.value = v + 5; }
    if (k === 'clip_max' && v < S.settings.clip_min + 5) { S.settings.clip_min = Math.max(10, v - 5); const m = $('[data-num="clip_min"]'); if (m) m.value = S.settings.clip_min; }
    const out = { clip_min: '#vMin', clip_max: '#vMax', max_clips: '#vCnt', music_volume: '#vVol', silence_gap: '#vGap' };
    if ($('#vMin')) $('#vMin').textContent = S.settings.clip_min + ' сек';
    if ($('#vMax')) $('#vMax').textContent = S.settings.clip_max + ' сек';
    if (k === 'max_clips') { $('#vCnt').textContent = 'до ' + v; $$('.ep > .chip').forEach(c => { if (/^до /.test(c.textContent)) c.textContent = `до ${v} клипов`; }); }
    if (k === 'music_volume') $(out[k]).textContent = v + ' дБ';
    if (k === 'silence_gap') $(out[k]).textContent = v + ' с';
    if (k === 'quality' && $('#vQ')) $('#vQ').textContent = v;
    if (k === 'hardsub_band' && $('#vBand')) $('#vBand').textContent = v + '%';
    return save();
  }
  if (t.dataset.sty) {
    const k = t.dataset.sty, v = +t.value; setStyle(S.layer, k, v);
    const o = $(`[data-out="${k}"]`); if (o) o.textContent = v + (t.dataset.unit || '');
    if (k === 'y') $$('.pos9 i').forEach(i => i.classList.remove('on'));
    return renderPresets();
  }
  if (t.dataset.stycolor) { setStyle(S.layer, t.dataset.stycolor, t.value); return renderPresets(); }
  if (t.dataset.tpl) { S.settings.upload[t.dataset.tpl] = t.value; return save(); }
  if (t.dataset.tttpl) { S.settings.tiktok.caption_tpl = t.value; return save(); }
});
document.addEventListener('change', e => {
  const t = e.target;
  if (t.dataset.set === 'preset') { if (t.value) applyPreset(t.value); return; }
  if (t.dataset.set) { set(t.dataset.set, t.value); renderSys(); return; }
  if (t.dataset.upf) { api().upload_update(t.dataset.id, { [t.dataset.upf]: t.value }); }
  if (t.dataset.ttf) { api().tt_update(t.dataset.id, { [t.dataset.ttf]: t.value }); }
  if (t.hasAttribute('data-ttpause')) { S.settings.tiktok.pause = +t.value; save(); }
});
const isField = e => /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName);
document.addEventListener('focusin', e => { if (!isField(e)) return; if (e.target.closest('#s-up')) S.upFocus = true; if (e.target.closest('#s-tt')) S.ttFocus = true; });
document.addEventListener('focusout', e => { if (e.target.closest('#s-up')) { S.upFocus = false; } if (e.target.closest('#s-tt')) { S.ttFocus = false; } });
window.addEventListener('resize', () => { if (S.screen === 'style') refreshPreviews(); });
// let Python receive dropped files anywhere in the window
document.addEventListener('dragover', e => e.preventDefault());
document.addEventListener('drop', e => { e.preventDefault(); setTimeout(poll, 400); setTimeout(poll, 1500); });

/* ------------------------------------------------------------------ a11y
   Элементы-«кнопки» из div/span/i получают role, tabindex и aria-* автоматически после любой перерисовки,
   Enter/Пробел их нажимает, а фокус после перерисовки возвращается на тот же элемент. */
const A11Y_CLICK = ['act', 'cat', 'subs', 'nosubs', 'tc', 'rm', 'tg', 'stytg', 'vis', 'vis2', 'layer-pick', 'font', 'logo', 'pos', 'styseg', 'safe', 'ck', 'clip', 'cf', 'link', 'preset', 'delpreset',
  'ttmode', 'ttpriv', 'ttvar', 'var', 'retry', 'uprm', 'ttretry', 'ttrm', 'sf', 'sf-close'].map(k => `[data-${k}]`).join(',');
const A11Y_PRESSED = '.chip[data-cat],.seg span,.lay,.font,.filters span,.pos9 i';
const A11Y_NATIVE = /^(BUTTON|INPUT|SELECT|TEXTAREA|A)$/;
function enhanceA11y() {
  for (const el of $$(A11Y_CLICK)) {
    if (A11Y_NATIVE.test(el.tagName)) continue;
    const sw = el.classList.contains('tg'), cb = el.classList.contains('ck');
    if (!el.hasAttribute('role')) el.setAttribute('role', sw ? 'switch' : cb ? 'checkbox' : 'button');
    if (!el.hasAttribute('tabindex')) el.tabIndex = 0;
    if (sw || cb) el.setAttribute('aria-checked', el.classList.contains('on'));
    else if (el.matches(A11Y_PRESSED)) el.setAttribute('aria-pressed', el.classList.contains('on'));
    if (!el.hasAttribute('aria-label') && !el.textContent.trim() && el.title) el.setAttribute('aria-label', el.title);
    if (el.matches('.x') && !el.hasAttribute('aria-label')) el.setAttribute('aria-label', el.title || 'Убрать');
  }
  for (const el of $$('.tg, .row select, .row input[type=range], .row input[type=color], .kv + input[type=range], input[type=color][data-stycolor]')) {   // имя берётся из подписи строки
    if (el.hasAttribute('aria-label') || el.hasAttribute('aria-labelledby')) continue;
    const row = el.closest('.row'), kv = el.previousElementSibling && el.previousElementSibling.classList.contains('kv') ? el.previousElementSibling : null;
    const lab = kv ? kv.firstElementChild : row && row.firstElementChild;
    if (!lab || lab === el || lab.contains(el)) continue;
    const own = [...lab.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join('').trim();
    const txt = own || lab.textContent.replace(/\s+/g, ' ').trim();
    if (txt) el.setAttribute('aria-label', txt);
  }
  for (const el of $$('.tg:not([role])')) { el.setAttribute('role', 'switch'); el.tabIndex = 0; el.setAttribute('aria-checked', el.classList.contains('on')); }
}
let a11yQ = 0;
new MutationObserver(() => { if (!a11yQ) a11yQ = requestAnimationFrame(() => { a11yQ = 0; enhanceA11y(); }); })
  .observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
document.addEventListener('keydown', e => {
  const el = e.target;
  if ((e.key !== 'Enter' && e.key !== ' ') || e.target !== document.activeElement || !el.getAttribute || !['button', 'switch', 'checkbox'].includes(el.getAttribute('role')) || A11Y_NATIVE.test(el.tagName)) return;
  e.preventDefault();
  const at = [...el.attributes].filter(a => a.name.startsWith('data-')), box = el.closest('main,#modalBody');
  el.click();
  if (at.length && box) setTimeout(() => {   // после перерисовки вернуть фокус на «тот же» элемент
    if (document.activeElement && document.activeElement !== document.body) return;
    const again = [...box.querySelectorAll(`[${at[0].name}]`)].find(x => at.every(a => x.getAttribute(a.name) === a.value)) || null;
    const target = again && again.isConnected ? again : null; if (target) target.focus();
  }, 120);
});

/* ------------------------------------------------------------------ polling */
let lastJobsSig = '', lastUpSig = '', lastTTSig = '', lastTTStat = '';
async function poll() {
  try {
    let p;
    try { p = await api().progress(S.logSeq); } catch (e) {
      console.warn(e);
      if (++pollFails >= 3) showError('Потеряна связь с программой. Пробую переподключиться…', { key: 'conn', title: 'Нет связи' });
      return;
    }
    pollFails = 0; hideError('conn'); hideError('render');
    S.prog = p;
    extraWatch(p);
    if (p.log.length) { S.log.push(...p.log); S.log = S.log.slice(-300); S.logSeq = p.log[p.log.length - 1].seq; }
    const doneClips = p.jobs.reduce((a, j) => a + (j.clips || 0), 0);
    if (doneClips !== S.clipsDone) { if (S.clipsDone >= 0 || !S.clips.length) loadClips(); S.clipsDone = doneClips; }
    const sig = JSON.stringify(p.jobs.map(j => [j.id, j.status, !!j.thumb, j.duration, j.subs_file, j.manual.length, j.manual_plus_ai]));
    if (sig !== lastJobsSig) { if (S.screen === 'new') renderQueue(); refreshPreviews(); }
    lastJobsSig = sig;
    if (S.screen === 'run') renderRun();
    const usig = JSON.stringify(p.uploads);
    if (S.screen === 'up' && usig !== lastUpSig) renderUp();
    lastUpSig = usig;
    const tsig = JSON.stringify(p.tiktok), tstat = JSON.stringify(((p.tiktok || {}).items || []).map(i => [i.path, i.status]));
    if (tsig !== lastTTSig && S.screen === 'tt') renderTT();
    if (tstat !== lastTTStat && lastTTStat && S.screen === 'clips' && S.clips.length) loadClips();
    lastTTSig = tsig; lastTTStat = tstat;
    renderBadges();
    reportJobErrors(p);
  } catch (e) { console.warn(e); showError('Ошибка при обновлении экрана: ' + ruErr(e), { key: 'render' }); }
}
let pollFails = 0, errSeeded = false; const errSeen = new Set();
/* новые ошибки серий / заливок попадают в баннер один раз; то, что было до запуска, молча запоминаем */
function reportJobErrors(p) {
  const found = [
    ...p.jobs.filter(j => j.status === 'error').map(j => ['j' + j.id, `Серия «${epName(j)}» не обработана: ${j.error || 'неизвестная ошибка'}`]),
    ...(p.uploads.items || []).filter(i => i.status === 'error').map(i => ['u' + i.id, `Не удалось залить на YouTube «${i.title}»: ${i.detail || 'неизвестная ошибка'}`]),
    ...((p.tiktok || {}).items || []).filter(i => i.status === 'error').map(i => ['t' + i.id, `Не удалось залить в TikTok «${i.file}»: ${i.detail || 'неизвестная ошибка'}`]),
  ];
  const now = new Set(found.map(f => f[0])); for (const k of [...errSeen]) if (!now.has(k)) errSeen.delete(k);   // ошибка ушла (повтор) — можно показать снова
  for (const [k, m] of found) if (!errSeen.has(k)) { errSeen.add(k); if (errSeeded) showError(m, { key: k }); }
  errSeeded = true;
}
async function pollSys() { try { S.system = await api().system(); renderSys(); } catch (e) { console.warn('system', e); } }

// ---- background music of the window (Assets/AppMusic), on/off button in the sidebar
let appAudio = null;
function musicBtn() {
  const b = $('#musicBtn'); if (!b) return;
  const on = !!S.settings.app_music;
  b.classList.toggle('on', on);
  b.title = on ? 'Выключить музыку' : 'Включить музыку';
  b.setAttribute('aria-pressed', on ? 'true' : 'false');
  b.querySelector('span').textContent = on ? 'Музыка вкл' : 'Музыка выкл';
}
function playAppMusic() {
  if (!appAudio || !S.settings.app_music) return;
  appAudio.play().catch(() => {
    // WebView blocks autoplay until the first click: start on it
    document.addEventListener('pointerdown', () => { if (S.settings.app_music && !S.pl) appAudio.play().catch(() => { }); }, { once: true });
  });
}
async function initAppMusic() {
  let m = null;
  try { m = await api().app_music(); } catch (e) { }
  const b = $('#musicBtn');
  if (!m || !m.uri) { if (b) b.hidden = true; return; }
  appAudio = new Audio(m.uri);
  appAudio.loop = true;
  appAudio.volume = Math.max(0, Math.min(1, Number(S.settings.app_music_volume ?? 0.3)));
  if (b) {
    b.hidden = false;
    b.addEventListener('click', e => {
      e.stopPropagation();
      S.settings.app_music = !S.settings.app_music;
      if (S.settings.app_music && !S.pl) playAppMusic(); else appAudio.pause();
      musicBtn(); save();
    });
  }
  musicBtn();
  playAppMusic();
}

async function boot() {
  let d;
  try { d = await api().init(); } catch (e) {
    showError(ruErr(e), { key: 'boot', title: 'Программа не запустилась', action: { label: 'Повторить', fn: boot } });
    return;
  }
  hideError('boot');
  Object.assign(S, { settings: d.settings, presets: d.presets, builtin: d.builtin_presets, fonts: d.fonts, logos: d.logos, music: d.music, categories: d.categories, channel: d.channel });
  logoUri(S.settings.style.logo.file).then(u => { if (u) $('#sideLogo').src = u; }).catch(() => { });
  initAppMusic();
  await Promise.all([poll(), pollSys()]);
  go('new');
  setInterval(poll, 700); setInterval(pollSys, 4000);
  checkUpdate(); setInterval(checkUpdate, 30 * 60 * 1000);
}
const BRIDGE = new URLSearchParams(location.search).get('bridge');
if (BRIDGE && !window.pywebview) {
  // browser mode (no pywebview): same Api over HTTP on 127.0.0.1
  window.pywebview = {
    api: new Proxy({}, {
      get: (_, name) => (...args) => fetch('/api/' + name, {
        method: 'POST', headers: { 'X-Studio-Token': BRIDGE, 'Content-Type': 'application/json' }, body: JSON.stringify(args),
      }).then(r => r.ok ? r.json() : Promise.reject(new Error('HTTP ' + r.status))),
    }),
  };
  document.documentElement.classList.add('browser-mode');
}
if (window.pywebview && window.pywebview.api) boot(); else window.addEventListener('pywebviewready', boot);

/* ================================================================== review of moments, player, re-render, title edit
   Everything below is new code; the old functions only call into it (see reviewScreen / reviewWatch / openPlayer / openRerender). */
var RV_KEEP = { seq: 0, timers: {}, queue: Promise.resolve() };

function fmtTs(s) {
  s = Math.max(0, Math.round((+s || 0) * 10) / 10);
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60;
  return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + (x < 10 ? '0' : '') + x.toFixed(1);
}
function parseTs(v) {
  const t = String(v).trim().replace(',', '.');
  if (!/^\d+(:\d{1,2}){0,2}(\.\d+)?$/.test(t)) return NaN;
  return t.split(':').reduce((a, p) => a * 60 + parseFloat(p), 0);
}

/* ---------- review: the job waits in status "review", the rows live in S.rv until «Монтировать» */
function reviewWatch(p) {
  const j = p.jobs.find(x => x.status === 'review' && x.review && x.id !== S.rvDone);
  if (!j) { if (S.rv) { S.rv = null; if (S.screen === 'run') renderRun(); } return; }
  if (!S.rv || S.rv.job !== j.id) {
    S.rv = { job: j.id, dur: j.duration || 0, busy: false, frames: {}, found: j.review.moments.length,
      moments: j.review.moments.map(m => Object.assign({}, m, { include: true, _k: ++RV_KEEP.seq })) };
    toast('Проверь моменты: серия ждёт тебя во вкладке «Обработка»');
    if (S.screen === 'new' || S.screen === 'run') go('run');
  }
}
function reviewScreen() {
  const j = S.rv && S.prog.jobs.find(x => x.id === S.rv.job && x.status === 'review'); if (!j) return false;
  const root = $('#rvRoot');
  if (!root || root.dataset.job !== S.rv.job) mountReview(j);   // another episode needs its own rows
  rvHead(j);   // обновляется только подпись: поля, фокус и прокрутка списка не трогаются
  return true;
}
function rvHead(j) {
  const more = S.prog.jobs.filter(x => x.status === 'review').length > 1;
  setHTML($('#rvSub'), `${esc(epName(j))} · ИИ нашёл ${S.rv.found} ${plural(S.rv.found, 'момент', 'момента', 'моментов')}. Поправь границы и названия, сними лишнее${more ? ' · другие серии тоже ждут проверки' : ''}`);
}
function mountReview(j) {
  const box = $('#s-run'); box._built = false;   // обычный экран «Обработка» после проверки соберётся заново
  box.innerHTML = `<div id="rvRoot" class="rvroot" data-job="${esc(j.id)}">
    <div class="head"><div><h1>Проверка моментов</h1><div class="sub" id="rvSub"></div></div>
      <div style="display:flex;gap:10px"><button class="btn danger" data-rv="cancelep" title="Пропустить только эту серию, остальные в очереди продолжатся">${ico('x')}Отменить</button></div></div>
    <div class="rvlist scroll" id="rvList"></div>
    <div class="rvbar"><button class="btn" data-rv="add">${ico('plus')}Добавить момент</button><span class="mute small" id="rvSum" role="status"></span><span style="flex:1"></span>
      <button class="btn" data-rv="skip">Пропустить серию</button><button class="btn p" id="rvGo" data-rv="go">Монтировать выбранные</button></div></div>`;
  $('#rvList').innerHTML = S.rv.moments.map(rvRow).join('');
  S.rv.moments.forEach(rvWantMedia);
  rvSummary();
}
function rvTime(m, k) {
  const nm = k === 'start' ? 'начала' : 'конца';
  const b = (d, l) => `<button type="button" class="btn sm rvn" data-rv="nudge" data-f="${k}" data-d="${d}" aria-label="Сдвинуть время ${nm}: ${l} с">${l}</button>`;
  return `<div class="rvt"><span class="mute small">${k === 'start' ? 'Начало' : 'Конец'}</span>${b(-2, '−2')}${b(-0.5, '−½')}<input class="inp rvtin" data-rv="tin" data-f="${k}" value="${fmtTs(m[k])}" title="мин:сек.десятые" aria-label="Время ${nm}, мин:сек">${b(0.5, '+½')}${b(2, '+2')}</div>`;
}
function rvRow(m) {
  const d = m.end - m.start, fr = S.rv.frames;
  return `<div class="rvrow ${m.include ? '' : 'off'} ${d < 1 ? 'bad' : ''}" data-k="${m._k}">
    <input type="checkbox" class="rvck" data-rv="inc" ${m.include ? 'checked' : ''} title="Монтировать этот момент" aria-label="Монтировать этот момент">
    <div class="rvmain">
      <input class="inp rvtitle" data-rv="title" value="${esc(m.title)}" maxlength="80" placeholder="Название клипа" aria-label="Название клипа">
      <div class="rvtimes">${rvTime(m, 'start')}${rvTime(m, 'end')}<span class="pill ${d < 1 ? 'r' : 'm'} rvdur">${d >= 0 ? d.toFixed(1) : '—'} с</span></div>
      <div class="rvtext small" data-text>${esc(m.text || '…')}</div>
      <div class="mute small">${m.id == null ? 'Добавлено вручную' : esc(catLabel(m.category)) + (m.why ? ' · ' + esc(m.why) : '')}</div>
    </div>
    <div class="rvfr"><div><img data-fr="start" ${fr[m.start] ? `src="${fr[m.start]}"` : ''} alt=""><span>начало</span></div><div><img data-fr="end" ${fr[m.end] ? `src="${fr[m.end]}"` : ''} alt=""><span>конец</span></div></div>
    ${m.id == null ? `<button type="button" class="btn sm ghost rvdel" data-rv="del" title="Убрать момент" aria-label="Убрать момент">${ico('x')}</button>` : '<span></span>'}</div>`;
}
function rvFind(el) { const row = el.closest('.rvrow'); return row && S.rv ? { row, m: S.rv.moments.find(x => x._k === +row.dataset.k) } : {}; }
function rvSummary() {
  if (!S.rv) return;
  const on = S.rv.moments.filter(m => m.include), dur = on.reduce((a, m) => a + Math.max(0, m.end - m.start), 0);
  const s = $('#rvSum'); if (s) s.textContent = `Выбрано ${on.length} из ${S.rv.moments.length} · ${fmtT(dur)} видео`;
  const g = $('#rvGo'); if (g) { g.disabled = S.rv.busy || !on.length; g.textContent = `Монтировать выбранные${on.length ? ' (' + on.length + ')' : ''}`; }
}
function rvRedraw(m) {   // one row after a bound changed
  const row = $(`.rvrow[data-k="${m._k}"]`); if (!row) return;
  const ae = document.activeElement, keep = ae && row.contains(ae) && ae.dataset.rv ? [ae.dataset.rv, ae.dataset.f, ae.dataset.d] : null;
  row.outerHTML = rvRow(m); rvSummary(); rvWantMedia(m);
  if (keep) {   // перерисовка строки не должна ронять фокус с кнопки или поля
    const sel = `.rvrow[data-k="${m._k}"] [data-rv="${keep[0]}"]` + (keep[1] ? `[data-f="${keep[1]}"]` : '') + (keep[2] != null ? `[data-d="${keep[2]}"]` : '');
    const n = $(sel); if (n) n.focus();
  }
}
function rvWantMedia(m) {   // transcript text and the two frames, debounced; ffmpeg runs one grab at a time
  clearTimeout(RV_KEEP.timers[m._k]);
  RV_KEEP.timers[m._k] = setTimeout(() => {
    const job = S.rv && S.rv.job; if (!job) return;
    api().review_text(job, m.start, m.end).then(t => {
      m.text = t || ''; const el = $(`.rvrow[data-k="${m._k}"] [data-text]`); if (el) el.textContent = m.text || 'Речи в этом куске нет';
    }).catch(() => { });
    ['start', 'end'].forEach(k => {
      const t = m[k]; if (S.rv.frames[t]) return;
      RV_KEEP.queue = RV_KEEP.queue.then(() => (S.rv && S.rv.job === job ? api().review_frame(job, t) : null)).then(uri => {
        if (!uri || !S.rv) return; S.rv.frames[t] = uri;
        $$(`.rvrow[data-k="${m._k}"] img[data-fr="${k}"]`).forEach(i => { if (m[k] === t) i.src = uri; });
      }).catch(() => { });
    });
  }, 300);
}
function rvSetTime(m, f, v) {
  v = Math.max(0, S.rv.dur ? Math.min(v, S.rv.dur) : v); m[f] = Math.round(v * 10) / 10; rvRedraw(m);
}
async function rvAdd() {
  const rv = S.rv; if (!rv) return;   // the job this dialog was opened for
  const last = S.rv.moments.length ? Math.max(...S.rv.moments.map(m => m.end)) : 0;
  const v = await modal(`<b style="font-size:16px">Добавить момент</b>
    <input class="inp" id="rvaT" placeholder="Название (можно пустое)" maxlength="80">
    <div style="display:flex;gap:10px"><label class="mute small" style="flex:1">Начало<input class="inp" id="rvaS" value="${fmtTs(last)}"></label><label class="mute small" style="flex:1">Конец<input class="inp" id="rvaE" value="${fmtTs(last + 30)}"></label></div>
    <div class="mute small">Время в формате мин:сек, например 12:30 или 1:02:10.5</div>
    <div style="display:flex;gap:10px;justify-content:flex-end"><button class="btn" data-m="no">Отмена</button><button class="btn p" data-m="ok">Добавить</button></div>`);
  if (v === null || !S.rv || S.rv !== rv) return;   // the review moved to another episode meanwhile
  const s = parseTs($('#rvaS').value), e = parseTs($('#rvaE').value);
  if (isNaN(s) || isNaN(e) || e - s < 1) return toast('Проверь время: конец должен быть позже начала');
  const m = { id: null, include: true, title: String(v === true ? '' : v).trim(), start: Math.round(s * 10) / 10, end: Math.min(Math.round(e * 10) / 10, S.rv.dur || 1e9), why: '', category: 'manual', score: 5, text: '', _k: ++RV_KEEP.seq };
  S.rv.moments.push(m); $('#rvList').insertAdjacentHTML('beforeend', rvRow(m)); rvSummary(); rvWantMedia(m);
  const l = $('#rvList'); if (l) l.scrollTop = l.scrollHeight;
}
async function rvGo() {
  const rv = S.rv; if (!rv || rv.busy) return;
  const bad = rv.moments.find(m => m.include && m.end - m.start < 1); if (bad) return toast('У одного из моментов конец раньше начала');
  rv.busy = true; rvSummary();
  let r;
  try { r = await api().review_submit(rv.job, rv.moments.map(m => ({ id: m.id, include: m.include, title: m.title, start: m.start, end: m.end }))); }
  catch (e) { rv.busy = false; rvSummary(); return; }   // баннер уже показан обёрткой api()
  if (r && r.error) { rv.busy = false; rvSummary(); return fail(r.error); }
  toast('Начинаю монтаж'); S.rvDone = rv.job; S.rv = null; await poll(); if (S.screen === 'run') renderRun();
}
async function rvSkip(cancel) {
  const rv = S.rv;
  if (!rv || !(await confirmBox(cancel ? 'Отменить эту серию?' : 'Пропустить серию?', 'Ничего не будет смонтировано' + (cancel ? ', остальные серии в очереди продолжатся' : '') + '. Анализ сохранится: при повторном добавлении серии расшифровка и моменты не пересчитаются.', cancel ? 'Отменить серию' : 'Пропустить'))) return;
  if (S.rv !== rv) return;
  try { await api().review_skip(rv.job); } catch (e) { return; }
  S.rvDone = rv.job; S.rv = null; await poll(); if (S.screen === 'run') renderRun();
}
document.addEventListener('click', e => {
  const el = e.target.closest('[data-rv]'); if (!el || !S.rv) return;
  const a = el.dataset.rv, { m } = rvFind(el);
  if (a === 'nudge' && m) return rvSetTime(m, el.dataset.f, m[el.dataset.f] + parseFloat(el.dataset.d));
  if (a === 'del' && m) { S.rv.moments = S.rv.moments.filter(x => x !== m); el.closest('.rvrow').remove(); return rvSummary(); }
  if (a === 'add') return rvAdd();
  if (a === 'go') return rvGo();
  if (a === 'skip') return rvSkip();
  if (a === 'cancelep') return rvSkip(true);
});
document.addEventListener('change', e => {
  const el = e.target.closest('[data-rv]'); if (!el || !S.rv) return;
  const { row, m } = rvFind(el); if (!m) return;
  if (el.dataset.rv === 'inc') { m.include = el.checked; row.classList.toggle('off', !m.include); return rvSummary(); }
  if (el.dataset.rv === 'tin') {
    const v = parseTs(el.value); if (isNaN(v)) { toast('Время пиши так: 1:23.5'); el.value = fmtTs(m[el.dataset.f]); return; }
    rvSetTime(m, el.dataset.f, v);
  }
});
document.addEventListener('input', e => {
  const el = e.target.closest('[data-rv="title"]'); if (!el || !S.rv) return;
  const { m } = rvFind(el); if (m) m.title = el.value;
});

/* ---------- clips: visible list, title edit, player, re-render */
function visibleClips() { return S.clips.filter(c => S.clipFilter === 'all' || clipGroup(c) === S.clipFilter); }
async function saveClipTitle(file, title) {
  title = String(title || '').trim(); const c = S.clips.find(x => x.file === file);
  if (!c || !title || title === c.title) return false;
  let r;
  try { r = await api().set_clip_title(file, title); } catch (e) { return false; }
  if (r && r.error) { fail(r.error); return false; }
  c.title = r.title; toast('Название сохранено'); return true;
}
function startCardTitleEdit(file) {
  const card = $(`.clip[data-clip="${CSS.escape(file)}"]`), b = card && $('b', card), c = S.clips.find(x => x.file === file); if (!b || !c) return;
  b.outerHTML = `<input class="inp ctinp" value="${esc(c.title)}" maxlength="100">`;
  const inp = $('.ctinp', card); inp.focus(); inp.select();
  let done = false;
  const finish = async ok => { if (done) return; done = true; if (ok) await saveClipTitle(file, inp.value); renderClips(); };
  inp.onkeydown = ev => { if (ev.key === 'Enter') finish(true); else if (ev.key === 'Escape') finish(false); ev.stopPropagation(); };
  inp.onblur = () => finish(true);
}
function openPlayer(file) {
  if (!S.clips.some(c => c.file === file)) return;
  const prev = document.activeElement;
  closePlayer();
  const ov = document.createElement('div'); ov.className = 'plov'; ov.id = 'pl'; document.body.appendChild(ov);
  S.pl = { file, ov, prev }; if (appAudio) appAudio.pause();   // the window music must not play over the clip
  drawPlayer();
}
function closePlayer() {
  if (!S.pl) return;
  const v = $('video', S.pl.ov); if (v) { v.pause(); v.removeAttribute('src'); v.load(); }   // lets go of the file (re-render replaces it)
  const prev = S.pl.prev;
  S.pl.ov.remove(); S.pl = null;
  if (S.settings.app_music) playAppMusic();
  if (prev && prev.focus && document.contains(prev)) prev.focus();   // фокус возвращается на карточку клипа
}
function drawPlayer() {
  const list = visibleClips(), i = list.findIndex(c => c.file === S.pl.file), c = list[i]; if (!c) return closePlayer();
  const old = $('video', S.pl.ov); if (old) { old.pause(); old.removeAttribute('src'); old.load(); }
  const was = document.activeElement && S.pl.ov.contains(document.activeElement) ? document.activeElement.dataset.pl : null;
  S.pl.ov.innerHTML = `<div class="plbox" role="dialog" aria-modal="true" aria-label="Просмотр клипа">
    <div class="plvid"><video id="plV" src="${esc(c.url || '')}" controls autoplay playsinline></video>
      <button type="button" class="plnav prev" data-pl="prev" ${i > 0 ? '' : 'disabled'} title="Предыдущий (←)" aria-label="Предыдущий клип">‹</button><button type="button" class="plnav next" data-pl="next" ${i < list.length - 1 ? '' : 'disabled'} title="Следующий (→)" aria-label="Следующий клип">›</button></div>
    <div class="plside">
      <div style="display:flex;justify-content:space-between;align-items:center"><span class="sec" style="margin:0">Клип ${i + 1} из ${list.length}</span><button type="button" class="btn sm ghost" data-pl="close" title="Закрыть (Esc)" aria-label="Закрыть">${ico('x')}</button></div>
      <input class="inp" id="plTitle" value="${esc(c.title)}" maxlength="100" title="Название клипа — Enter, чтобы сохранить" aria-label="Название клипа">
      <div class="hint">Название уходит в шаблоны заливки. Заголовок на самом видео поменяется после перемонтажа.</div>
      <div class="kv"><span>Оценка</span><b class="score">${stars(c.score) || '—'}</b></div>
      <div class="kv"><span>Категория</span><b>${esc(catLabel(c.category) || '—')}</b></div>
      <div class="kv"><span>Длина</span><b>${fmtT(c.duration)}</b></div>
      ${c.start != null ? `<div class="kv"><span>В серии</span><b>${fmtTs(c.start)} – ${fmtTs(c.end)}</b></div>` : ''}
      ${c.source ? `<div class="kv"><span>Серия</span><b style="max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(c.source)}">${esc(c.source)}</b></div>` : ''}
      <div class="sec" style="margin:6px 0 0">Почему этот момент</div><div class="plwhy">${esc(c.why || 'Нет описания')}</div>
      <div style="flex:1"></div>
      ${c.start != null ? `<button type="button" class="btn" data-pl="rerender">${ico('refresh')}Перемонтировать</button>` : ''}
      <button type="button" class="btn sm ghost" data-pl="external">Открыть во внешнем плеере</button></div></div>`;
  const back = (was && $(`[data-pl="${was}"]:not([disabled])`, S.pl.ov)) || $('[data-pl="close"]', S.pl.ov);
  if (back) back.focus();
}
function plStep(d) {
  const list = visibleClips(), i = list.findIndex(c => c.file === S.pl.file), n = list[i + d];
  if (n) { S.pl.file = n.file; drawPlayer(); }
}
document.addEventListener('click', e => {
  if (!S.pl) return;
  if (e.target === S.pl.ov) return closePlayer();
  const el = e.target.closest('[data-pl]'); if (!el || el.disabled) return;
  const a = el.dataset.pl;
  if (a === 'close') return closePlayer();
  if (a === 'prev') return plStep(-1);
  if (a === 'next') return plStep(1);
  if (a === 'external') return api().open_clip(S.pl.file).catch(() => { });
  if (a === 'rerender') { const f = S.pl.file; closePlayer(); return openRerender(f); }
});
document.addEventListener('keydown', e => {
  if (!S.pl) return;
  if (e.key === 'Escape') return closePlayer();
  if (e.key === 'Tab') {   // Tab не уходит за пределы окна плеера
    const f = $$('button, input, video[controls]', S.pl.ov).filter(x => !x.disabled && x.offsetParent);
    if (!f.length) return;
    const a = document.activeElement;
    if (!S.pl.ov.contains(a)) { e.preventDefault(); f[0].focus(); }
    else if (e.shiftKey && a === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
    else if (!e.shiftKey && a === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
    return;
  }
  if (e.target.id === 'plTitle') { if (e.key === 'Enter') { e.target.blur(); } return; }
  if (/INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
  if (e.key === 'ArrowLeft') plStep(-1); else if (e.key === 'ArrowRight') plStep(1);
});
document.addEventListener('focusout', async e => {
  if (!S.pl || e.target.id !== 'plTitle') return;
  const file = S.pl.file;
  if (await saveClipTitle(file, e.target.value) && S.screen === 'clips') renderClips();
});

async function openRerender(file) {
  const c = S.clips.find(x => x.file === file);
  if (!c || c.start == null) return toast('Для этого клипа нет данных о моменте: он сделан старой версией');
  const v = await modal(`<b style="font-size:16px">Перемонтировать клип</b>
    <div class="mute small">Серия: ${esc(c.source || '?')}. Клип смонтируется заново с текущим стилем, старый файл заменится. Распознавание речи берётся из кэша.</div>
    <input class="inp" id="rrT" value="${esc(c.title)}" maxlength="100" placeholder="Название и заголовок на видео">
    <div style="display:flex;gap:10px"><label class="mute small" style="flex:1">Начало<input class="inp" id="rrS" value="${fmtTs(c.start)}"></label><label class="mute small" style="flex:1">Конец<input class="inp" id="rrE" value="${fmtTs(c.end)}"></label></div>
    <div style="display:flex;gap:10px;justify-content:flex-end"><button class="btn" data-m="no">Отмена</button><button class="btn p" data-m="ok">Перемонтировать</button></div>`);
  if (v === null) return;
  const s = parseTs($('#rrS').value), e = parseTs($('#rrE').value);
  if (isNaN(s) || isNaN(e) || e - s < 1) return toast('Проверь время: конец должен быть позже начала');
  let r;
  try { r = await api().rerender_clip(file, s, e, String(v === true ? c.title : v).trim() || c.title); } catch (er) { return; }
  if (r && r.error) return fail(r.error);
  toast('Перемонтаж запущен'); poll();
}
function rerenderWatch(p) {
  const r = p.rerender || {}, was = S.rrWas; S.rrWas = r.status;
  let b = $('#rrBanner');
  if (r.status === 'running') {
    if (!b) {
      b = document.createElement('div'); b.id = 'rrBanner'; b.className = 'rrbanner';
      b.innerHTML = '<span role="status"></span> <button type="button" class="btn sm" data-rrcancel>Отменить</button>';
      b.querySelector('[data-rrcancel]').onclick = async () => { let ok; try { ok = await api().rerender_cancel(); } catch (er) { return; } if (ok) toast('Отменяю перемонтаж'); poll(); };
      document.body.appendChild(b);
    }
    b.firstChild.textContent = `Перемонтаж «${r.title}»: ${Math.round((r.progress || 0) * 100)}%` + (r.notice ? ' · ' + r.notice : '');
  } else if (b) b.remove();
  if (was === 'running' && r.status === 'done') { toast(r.message || 'Клип перемонтирован'); loadClips(); }
  if (was === 'running' && r.status === 'cancelled') toast('Перемонтаж отменён, старый клип не тронут');
  if (was === 'running' && r.status === 'error') showError('Перемонтаж не вышел: ' + (r.error || 'ошибка'), { key: 'rerender' });
  if (r.status === 'running') hideError('rerender');
}
function extraWatch(p) { reviewWatch(p); rerenderWatch(p); }
