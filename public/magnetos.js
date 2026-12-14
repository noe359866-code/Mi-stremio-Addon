'use strict';

/* ===================== Orígenes ===================== */
const ADDONS = [
  { key: 'magnetar', name: 'Magnetar', base: 'https://7e2a912be9c9-magnetar.baby-beamup.club' },
  { key: 'torrentio', name: 'Torrentio', base: 'https://torrentio.strem.fun' },
  { key: 'peerflix', name: 'Peerflix', base: 'https://peerflix.mov' },
  { key: 'meteor', name: 'Meteor', base: 'https://meteorfortheweebs.midnightignite.me/stremio' },
];
const CINEMETA = 'https://v3-cinemeta.strem.io';
const KITSU = 'https://anime-kitsu.strem.fun';
const BASE_KEY = Object.assign({ [CINEMETA]: 'cinemeta', [KITSU]: 'kitsu' },
  ADDONS.reduce((acc, a) => { acc[a.base] = a.key; return acc; }, {}));

const DEFAULT_TRACKERS = [
  'udp://tracker.opentrackr.org:1337/announce',
  'udp://open.stealth.si:80/announce',
  'udp://tracker.torrent.eu.org:451/announce',
  'udp://open.demonii.com:1337/announce',
  'udp://exodus.desync.com:6969/announce',
  'udp://tracker.qu.ax:6969/announce',
  'http://tracker.opentrackr.org:1337/announce',
];

/* ===================== Estado ===================== */
const state = {
  results: [],
  current: null,
  videos: [],
  rawRows: [],
  rows: [],
  others: [],
  stats: {},
  pendingEpisode: null,
};

/* ===================== Utilidades ===================== */
const $ = (id) => document.getElementById(id);
const enc = encodeURIComponent;

function esc(str) {
  return String(str == null ? '' : str)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function humanSize(bytes) {
  if (bytes == null || isNaN(bytes)) return '—';
  if (bytes >= 1e9) return (bytes / 1e9).toFixed(2) + ' GB';
  if (bytes >= 1e6) return Math.round(bytes / 1e6) + ' MB';
  if (bytes >= 1e3) return Math.round(bytes / 1e3) + ' KB';
  return bytes + ' B';
}

function showToast(msg) {
  const t = $('toast');
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => { t.hidden = true; }, 2600);
}

async function copyText(text, okMsg) {
  try {
    await navigator.clipboard.writeText(text);
    showToast(okMsg || 'Copiado al portapapeles');
  } catch (_) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); showToast(okMsg || 'Copiado al portapapeles'); }
    catch (e) { showToast('No se pudo copiar'); }
    ta.remove();
  }
}

/* ===================== Red ===================== */
async function fetchJSON(base, path) {
  const url = base + '/' + path;
  try {
    const res = await fetch(url, { signal: AbortSignal.timeout(20000) });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    return await res.json();
  } catch (err) {
    // Fallback: proxy acotado del servidor (por si el navegador bloquea CORS).
    const key = BASE_KEY[base];
    if (!key) throw err;
    const res = await fetch('/api/magnets/' + key + '/' + path, { signal: AbortSignal.timeout(25000) });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    return await res.json();
  }
}

/* ===================== Búsqueda ===================== */
function toCard(meta, kind) {
  const info = meta.releaseInfo || meta.year || '';
  const year = String(info).match(/\d{4}/);
  return {
    id: meta.id,
    kind: kind,
    name: meta.name || meta.id,
    year: year ? year[0] : '',
    poster: meta.poster || '',
    imdb: meta.imdbRating || '',
    desc: (meta.description || '').replace(/\s+/g, ' ').trim(),
  };
}

function kindLabel(kind) {
  return kind === 'movie' ? 'Película' : kind === 'series' ? 'Serie' : 'Anime';
}

async function search(query) {
  const q = query.trim();
  if (!q) return;

  // IDs directos: tt1234567 / kitsu:123(:episodio)
  const tt = q.match(/^tt\d+$/i);
  if (tt) return searchDirectId(tt[0].toLowerCase(), null);
  const kitsu = q.match(/^(kitsu:\d+)(?::(\d+))?$/i);
  if (kitsu) return searchDirectId(kitsu[1].toLowerCase(), kitsu[2] || null);

  $('results-section').hidden = true;
  $('detail').hidden = true;
  setSearchStatus('<span class="spin"></span>Buscando en Cinemeta y Kitsu…');

  const jobs = [
    fetchJSON(CINEMETA, `catalog/movie/top/search=${enc(q)}.json`)
      .then(d => ((d && d.metas) || []).map(m => toCard(m, 'movie'))).catch(() => []),
    fetchJSON(CINEMETA, `catalog/series/top/search=${enc(q)}.json`)
      .then(d => ((d && d.metas) || []).map(m => toCard(m, 'series'))).catch(() => []),
    fetchJSON(KITSU, `catalog/anime/kitsu-anime-list/search=${enc(q)}.json`)
      .then(d => ((d && d.metas) || []).map(m => toCard(m, 'anime'))).catch(() => []),
  ];
  const [movies, series, anime] = await Promise.all(jobs);
  const all = movies.slice(0, 12).concat(series.slice(0, 12), anime.slice(0, 12));

  if (!all.length) {
    setSearchStatus('Sin resultados para <strong>' + esc(q) + '</strong>. Prueba con el nombre original (inglés) o con un ID <code>tt…</code>/<code>kitsu:…</code>.');
    return;
  }
  state.results = all;
  setSearchStatus(all.length + ' resultado(s) para <strong>' + esc(q) + '</strong>. Pulsa un título para ver sus enlaces.');
  renderResults();
}

async function searchDirectId(id, episode) {
  $('results-section').hidden = true;
  $('detail').hidden = true;
  setSearchStatus('<span class="spin"></span>Consultando metadatos del ID…');
  try {
    if (id.startsWith('tt')) {
      let card = null;
      try {
        const d = await fetchJSON(CINEMETA, `meta/movie/${id}.json`);
        card = toCard(d.meta, 'movie');
      } catch (_) {
        const d = await fetchJSON(CINEMETA, `meta/series/${id}.json`);
        card = toCard(d.meta, 'series');
      }
      setSearchStatus('1 resultado (ID directo).');
      state.results = [card];
      renderResults();
      openDetail(card);
      return;
    }
    const d = await fetchJSON(KITSU, `meta/anime/${id}.json`);
    const kind = d.meta && d.meta.videos && d.meta.videos.length ? 'anime' : 'movie';
    const card = toCard(d.meta, kind);
    state.pendingEpisode = episode;
    setSearchStatus('1 resultado (ID directo).');
    state.results = [card];
    renderResults();
    openDetail(card);
  } catch (err) {
    setSearchStatus('No se pudo resolver el ID <code>' + esc(id) + '</code>.');
  }
}

function setSearchStatus(html) {
  const el = $('search-status');
  el.hidden = !html;
  el.innerHTML = html || '';
}

function renderResults() {
  const wrap = $('results');
  wrap.innerHTML = state.results.map((c, i) => `
    <button class="result-card" type="button" data-index="${i}">
      ${c.poster
        ? `<img class="poster" src="${esc(c.poster)}" alt="" loading="lazy">`
        : `<div class="no-poster"><svg class="ic" style="width:34px;height:34px"><use href="#i-film"/></svg></div>`}
      <div class="cap">
        <b>${esc(c.name)}</b>
        <small>${kindLabel(c.kind)}${c.year ? ' · ' + esc(c.year) : ''}${c.imdb ? ' · ★ ' + esc(c.imdb) : ''}</small>
      </div>
    </button>`).join('');
  $('results-section').hidden = false;
  wrap.querySelectorAll('.result-card').forEach(btn => {
    btn.addEventListener('click', () => openDetail(state.results[Number(btn.dataset.index)]));
  });
}

/* ===================== Detalle ===================== */
async function openDetail(card) {
  state.current = card;
  state.rawRows = [];
  state.rows = [];
  state.others = [];
  $('streams').innerHTML = '';
  $('others').innerHTML = '';
  $('others-block').hidden = true;
  $('results-section').hidden = true;
  $('detail').hidden = false;

  $('detail-kind').textContent = kindLabel(card.kind);
  $('detail-id').textContent = card.id;
  $('detail-title').textContent = card.name;
  $('detail-sub').textContent = [card.year, card.imdb ? '★ ' + card.imdb : '', kindLabel(card.kind)]
    .filter(Boolean).join(' · ');
  $('detail-desc').textContent = card.desc || '';
  const poster = $('detail-poster');
  poster.hidden = !card.poster;
  if (card.poster) poster.src = card.poster;
  $('detail').scrollIntoView({ behavior: 'smooth', block: 'start' });

  if (card.kind === 'movie') {
    $('episode-card').hidden = true;
    loadStreams({ videoId: card.id, kind: 'movie', label: 'Película completa' });
    return;
  }

  setLoadStatus('<span class="spin"></span>Cargando lista de episodios…');
  try {
    state.videos = await loadVideos(card);
  } catch (err) {
    state.videos = [];
  }
  if (!state.videos.length) {
    // Sin episodios (p. ej. una película de anime en Kitsu): buscar como título completo.
    $('episode-card').hidden = true;
    setLoadStatus('');
    loadStreams({ videoId: card.id, kind: 'movie', label: 'Título completo' });
    return;
  }
  $('episode-card').hidden = false;
  populateEpisodes(card);
}

async function loadVideos(card) {
  const base = card.kind === 'anime' ? KITSU : CINEMETA;
  const type = card.kind === 'anime' ? 'anime' : 'series';
  const d = await fetchJSON(base, `meta/${type}/${card.id}.json`);
  return (d.meta && d.meta.videos) || [];
}

function populateEpisodes(card) {
  const videos = state.videos;
  const seasons = Array.from(new Set(videos.map(v => v.season || 1))).sort((a, b) => a - b);
  const seasonSel = $('season');
  const episodeSel = $('episode');
  seasonSel.innerHTML = seasons.map(s => `<option value="${s}">Temporada ${s}</option>`).join('');

  const fillEpisodes = (season) => {
    const eps = videos.filter(v => (v.season || 1) === season)
      .sort((a, b) => (a.episode || 0) - (b.episode || 0));
    episodeSel.innerHTML = eps.map(v =>
      `<option value="${esc(v.id)}">${v.episode != null ? 'E' + v.episode : ''} · ${esc(v.title || '')}</option>`).join('');
    return eps;
  };

  let startSeason = seasons[0];
  let pendingEp = state.pendingEpisode;
  state.pendingEpisode = null;
  if (pendingEp) {
    const match = videos.find(v => String(v.episode) === String(pendingEp));
    if (match) startSeason = match.season || 1;
  }
  seasonSel.value = String(startSeason);
  const eps = fillEpisodes(startSeason);
  if (pendingEp) {
    const match = eps.find(v => String(v.episode) === String(pendingEp));
    if (match) episodeSel.value = match.id;
  }

  const go = () => {
    const video = videos.find(v => v.id === episodeSel.value) || eps[0];
    if (!video) return;
    const label = (video.season != null || video.episode != null)
      ? `${video.season != null ? 'T' + video.season : ''}${video.episode != null ? 'E' + video.episode : ''}`
      : 'Episodio';
    loadStreams({ videoId: video.id, kind: card.kind, label: label + (video.title ? ' · ' + video.title : '') });
  };
  seasonSel.onchange = () => { fillEpisodes(Number(seasonSel.value)); go(); };
  episodeSel.onchange = go;
  go();
}

/* ===================== Streams ===================== */
function streamJobs(sel) {
  const jobs = [];
  const isKitsu = sel.videoId.startsWith('kitsu');
  if (!isKitsu) {
    const type = sel.kind === 'movie' ? 'movie' : 'series';
    for (const a of ADDONS) jobs.push({ addon: a, path: `stream/${type}/${sel.videoId}.json` });
  } else {
    // Kitsu solo lo entienden Torrentio y Meteor; se prueban ambos tipos de recurso.
    const variants = sel.kind === 'movie' ? ['movie', 'anime'] : ['series', 'anime'];
    for (const key of ['torrentio', 'meteor']) {
      const a = ADDONS.find(x => x.key === key);
      for (const t of variants) jobs.push({ addon: a, path: `stream/${t}/${sel.videoId}.json` });
    }
  }
  return jobs;
}

async function loadStreams(sel) {
  const jobs = streamJobs(sel);
  setLoadStatus('<span class="spin"></span>Consultando ' + (sel.kind === 'anime' ? 'Torrentio y Meteor' : 'los 4 addons') +
    '… <span class="muted">(' + esc(sel.label) + ')</span>');
  $('streams').innerHTML = '';
  $('others-block').hidden = true;

  const settled = await Promise.allSettled(jobs.map(j => fetchJSON(j.addon.base, j.path)));
  const stats = {};
  const streams = [];
  settled.forEach((res, i) => {
    const job = jobs[i];
    const key = job.addon.key;
    if (!stats[key]) stats[key] = { name: job.addon.name, ok: 0, err: false };
    if (res.status === 'fulfilled') {
      const list = (res.value && res.value.streams) || [];
      stats[key].ok += list.length;
      for (const s of list) streams.push({ s, addonKey: key });
    } else {
      stats[key].err = true;
    }
  });
  state.stats = stats;

  const rows = [];
  const others = [];
  for (const { s, addonKey } of streams) {
    const norm = normalizeStream(s, addonKey);
    if (!norm) continue;
    if (norm.other) { others.push(norm); continue; }
    const lang = classifyLang(s, addonKey, norm.text);
    if (!lang) continue;
    norm.lang = lang;
    rows.push(norm);
  }
  state.rawRows = mergeRows(rows);
  state.others = others;
  applyFilter();
}

function normalizeStream(s, addonKey) {
  const hints = s.behaviorHints || {};
  const text = [s.name || '', s.title || '', s.description || '', hints.bingeGroup || ''].join('\n');
  const extUrl = s.externalUrl ||
    (typeof s.url === 'string' && !s.url.startsWith('magnet:') ? s.url : null);

  let hash = String(s.infoHash || '').toLowerCase();
  if (!hash && typeof s.url === 'string' && s.url.startsWith('magnet:')) {
    const m = s.url.match(/btih:([a-f0-9]{40}|[a-z2-7]{32})/i);
    if (m) hash = m[1].toLowerCase();
  }
  if (!hash) {
    const label = String(s.title || s.name || '').split('\n')[0];
    if (extUrl && !/ko-fi|apóyanos|apoyanos|patreon|donat/i.test(text + ' ' + extUrl)) {
      return { other: true, url: extUrl, label: label || extUrl };
    }
    return null;
  }

  const lines = String(s.title || s.description || '').split('\n');
  const fileLine = lines.find(l => /\.(mkv|mp4|avi|ts|m4v|mov|webm|wmv)\b/i.test(l)) || '';
  const name = hints.filename || fileLine || lines[0] || String(s.name || '').replace(/\n/g, ' ') || 'enlace';
  const trackers = (s.sources || [])
    .filter(x => typeof x === 'string' && x.startsWith('tracker:'))
    .map(x => x.slice(8));

  return {
    hash: hash,
    name: name.trim(),
    text: text,
    addonKeys: [addonKey],
    trackers: trackers,
    quality: parseQuality(text, s),
    sizeBytes: parseSize(text, s),
    seeds: parseSeeds(text, s),
  };
}

/* ---------- Idioma: solo español y castellano ---------- */
const FLAG_PAIR_RE = /\p{RI}\p{RI}/gu;
const ES_FLAG = '\u{1F1EA}\u{1F1F8}'; // 🇪🇸
const ES_FLAGS = new Set([
  '\u{1F1EA}\u{1F1F8}', // 🇪🇸 España
  '\u{1F1F2}\u{1F1FD}', // 🇲🇽 México
  '\u{1F1E6}\u{1F1F7}', // 🇦🇷 Argentina
  '\u{1F1E8}\u{1F1F4}', // 🇨🇴 Colombia
  '\u{1F1E8}\u{1F1F1}', // 🇨🇱 Chile
  '\u{1F1F5}\u{1F1EA}', // 🇵🇪 Perú
  '\u{1F1FB}\u{1F1EA}', // 🇻🇪 Venezuela
  '\u{1F1EA}\u{1F1E8}', // 🇪🇨 Ecuador
  '\u{1F1FA}\u{1F1F8}', // 🇺🇾 Uruguay
  '\u{1F1F5}\u{1F1E6}', // 🇵🇦 Panamá
  '\u{1F1E8}\u{1F1F7}', // 🇨🇷 Costa Rica
  '\u{1F1E8}\u{1F1FA}', // 🇨🇺 Cuba
  '\u{1F1E9}\u{1F1F4}', // 🇩🇴 R. Dominicana
  '\u{1F1F8}\u{1F1FB}', // 🇸🇻 El Salvador
  '\u{1F1EC}\u{1F1F9}', // 🇬🇹 Guatemala
  '\u{1F1ED}\u{1F1F3}', // 🇭🇳 Honduras
  '\u{1F1F3}\u{1F1F1}', // 🇳🇮 Nicaragua
  '\u{1F1E7}\u{1F1F4}', // 🇧🇴 Bolivia
  '\u{1F1F5}\u{1F1F7}', // 🇵🇷 Puerto Rico
  '\u{1F1EC}\u{1F1F6}', // 🇬🇶 Guinea Ecuatorial
]);

function classifyLang(s, addonKey, text) {
  const out = { dual: false, sub: false };
  let esAudio = false, lat = false, cast = false;

  // 1) Banderas de idioma (🇪🇸 / 🇲🇽 / 🇦🇷…) fuera de líneas de subtítulos.
  for (const line of text.split('\n')) {
    const flags = line.match(FLAG_PAIR_RE);
    if (!flags || !flags.length) continue;
    const esFlags = flags.filter(f => ES_FLAGS.has(f));
    if (!esFlags.length) continue;
    const isSubLine = /^\s*💬/.test(line) || /\bsub/i.test(line);
    if (isSubLine) { out.sub = true; continue; }
    esAudio = true;
    if (esFlags.some(f => f === ES_FLAG)) cast = true;
    else lat = true;
  }

  // 2) Campos estructurados por addon.
  if (addonKey === 'peerflix') {
    const langs = (s.languages || []).concat(s.language || []);
    for (const raw of langs) {
      const v = String(raw).toLowerCase();
      if (v === 'es' || v.indexOf('es-') === 0) {
        esAudio = true;
        if (v === 'es-es') cast = true;
        else if (v !== 'es') lat = true;
      }
    }
  }

  // 3) Palabras clave en nombres de archivo / títulos.
  if (/\b(castellano|cast\b|es-es)/i.test(text)) { esAudio = true; cast = true; }
  if (/\b(latino|latín|latin\b|dublao?|\(lat\)|\[lat\])/i.test(text)) { esAudio = true; lat = true; }
  if (/\b(español|espanol|spanish|\[esp\]|\(esp\)|\besp\b|doblaje)\b/i.test(text)) esAudio = true;
  if (/\bdual\b|multi[ .-]?audio/i.test(text)) out.dual = true;

  // 4) Subtítulo en español (VOSE).
  if (/\b(spa|spanish|esp|español|espanol)\b[^a-z0-9]{0,3}(sub|subs|subbed|subtitul)/i.test(text) ||
      /\b(sub|subs|subbed)[ .-]*(spa|spanish|esp|español|espanol)\b/i.test(text) ||
      /\bsubtitulos? (en )?español\b/i.test(text) ||
      /\bvose?\b/i.test(text)) out.sub = true;

  // 5) Repartidores y webs en español (Wolfmax4k, MejorTorrent, Cinecalidad…).
  if (/\b(wolfmax|mejor[ .-]?torrent|cinecalidad|best[ .-]?torrents|bludv|cuevana|gnula|repelis|donpelis)/i.test(text)) {
    esAudio = true;
  }

  if (!esAudio) {
    if (out.sub) return { kind: 'sub', label: 'Sub Español', cats: new Set(['vose']), dual: false };
    return null; // descartado: ni audio ni subtítulos en español
  }
  if (out.dual && (lat || cast)) {
    const base = lat && cast ? 'Español' : lat ? 'Latino' : 'Castellano';
    return { kind: 'dual', label: 'Dual · ' + base, cats: new Set(['dual', lat ? 'latino' : 'castellano']), dual: true };
  }
  if (lat && cast) return { kind: 'espanol', label: 'Español (ambos)', cats: new Set(['espanol', 'castellano', 'latino']), dual: out.dual };
  if (lat) return { kind: 'latino', label: 'Latino', cats: new Set(['latino']), dual: out.dual };
  if (cast) return { kind: 'castellano', label: 'Castellano', cats: new Set(['castellano']), dual: out.dual };
  return { kind: 'espanol', label: out.dual ? 'Dual · Español' : 'Español', cats: new Set(['espanol'].concat(out.dual ? ['dual'] : [])), dual: out.dual };
}

/* ---------- Calidad, tamaño y semillas ---------- */
function parseQuality(text, s) {
  const q = String((s && s.quality) || '') + ' ' + text;
  if (/\b(2160p?|4k|uhd)\b/i.test(q)) return { label: '4K', rank: 0 };
  if (/\b1440p?\b/i.test(q)) return { label: '1440p', rank: 1 };
  if (/\b1080[ip]?\b/i.test(q)) return { label: '1080p', rank: 2 };
  if (/\b720p?\b/i.test(q)) return { label: '720p', rank: 3 };
  if (/\b(576|480|360)p?\b/i.test(q)) return { label: '480p', rank: 4 };
  return { label: 'SD', rank: 5 };
}

function parseSize(text, s) {
  const hints = (s && s.behaviorHints) || {};
  if (hints.videoSize) return hints.videoSize;
  if (s && s.sizebytes) return s.sizebytes;
  const m = text.match(/💾\s*([\d.,]+)\s*(TB|TiB|GB|GiB|MB|MiB|KB)/i);
  if (!m) return null;
  const n = parseFloat(m[1]);
  if (isNaN(n)) return null;
  const unit = m[2].toLowerCase();
  const factor = unit[0] === 't' ? 1e12 : unit[0] === 'g' ? 1e9 : unit[0] === 'm' ? 1e6 : 1e3;
  return Math.round(n * factor);
}

function parseSeeds(text, s) {
  const hints = (s && s.behaviorHints) || {};
  if (typeof hints.seeders === 'number') return hints.seeders;
  if (s && typeof s.seed === 'number') return s.seed;
  const m = text.match(/👤\s*([\d.,]+)/) || text.match(/👥\s*([\d.,]+)/i);
  if (!m) return null;
  const n = parseInt(m[1].replace(/[.,\s]/g, ''), 10);
  return isNaN(n) ? null : n;
}

/* ---------- Unión de duplicados y orden ---------- */
function mergeRows(rows) {
  const byHash = new Map();
  for (const r of rows) {
    const prev = byHash.get(r.hash);
    if (!prev) { byHash.set(r.hash, r); continue; }
    prev.addonKeys = Array.from(new Set(prev.addonKeys.concat(r.addonKeys)));
    prev.trackers = Array.from(new Set(prev.trackers.concat(r.trackers)));
    if ((r.seeds == null ? -1 : r.seeds) > (prev.seeds == null ? -1 : prev.seeds)) prev.seeds = r.seeds;
    if (!prev.sizeBytes && r.sizeBytes) prev.sizeBytes = r.sizeBytes;
    // conserva la fila con mejor clasificación de idioma
    const rank = { castellano: 0, dual: 1, latino: 2, espanol: 3, sub: 4 };
    if (r.lang && prev.lang && (rank[r.lang.kind] || 9) < (rank[prev.lang.kind] || 9)) {
      prev.lang = r.lang;
    }
  }
  return Array.from(byHash.values());
}

function buildMagnet(row) {
  const trackers = row.trackers.length ? row.trackers : DEFAULT_TRACKERS;
  let magnet = 'magnet:?xt=urn:btih:' + row.hash + '&dn=' + enc(row.name || '');
  for (const t of trackers.slice(0, 30)) magnet += '&tr=' + enc(t);
  return magnet;
}

/* ===================== Render de streams ===================== */
function enabledCats() {
  const cats = new Set();
  if ($('f-castellano').checked) cats.add('castellano');
  if ($('f-latino').checked) cats.add('latino');
  if ($('f-espanol').checked) { cats.add('espanol'); cats.add('dual'); }
  if ($('f-vose').checked) cats.add('vose');
  return cats;
}

function applyFilter() {
  const cats = enabledCats();
  const langRank = { castellano: 0, dual: 1, latino: 2, espanol: 3, sub: 4 };
  state.rows = state.rawRows
    .filter(r => r.lang && Array.from(r.lang.cats).some(c => cats.has(c)))
    .sort((a, b) =>
      ((langRank[a.lang.kind] != null ? langRank[a.lang.kind] : 9) - (langRank[b.lang.kind] != null ? langRank[b.lang.kind] : 9)) ||
      (a.quality.rank - b.quality.rank) ||
      ((b.seeds == null ? -1 : b.seeds) - (a.seeds == null ? -1 : a.seeds)));
  renderStreams();
}

function renderStreams() {
  const wrap = $('streams');
  const hidden = state.rawRows.length - state.rows.length;

  if (!state.rows.length) {
    wrap.innerHTML = '<div class="empty">' +
      (state.rawRows.length
        ? 'Los ' + state.rawRows.length + ' enlaces encontrados no cumplen los filtros activos. ' +
          (hidden ? 'Activa <strong>VOSE</strong> u otros filtros para verlos.' : '')
        : 'Sin enlaces en español o castellano para esta selección. Prueba activando <strong>VOSE</strong> o con otro episodio/título.') +
      '</div>';
  } else {
    wrap.innerHTML = state.rows.map((r, i) => `
      <div class="stream-row">
        <div class="stream-main">
          <div class="stream-badges">
            <span class="badge q">${esc(r.quality.label)}</span>
            <span class="badge lang-${esc(r.lang.kind)}">${esc(r.lang.label)}</span>
            ${r.addonKeys.map(k => `<span class="badge src">${esc(k)}</span>`).join('')}
          </div>
          <div class="stream-name" title="${esc(r.name)}">${esc(r.name)}</div>
          <div class="stream-meta">
            <span>💾 ${humanSize(r.sizeBytes)}</span>
            <span>👤 ${r.seeds != null ? r.seeds : '—'}</span>
            <span class="ghost">${esc(r.hash.slice(0, 10))}…</span>
          </div>
        </div>
        <div class="stream-actions">
          <a class="btn btn-sm btn-primary" href="${esc(buildMagnet(r))}"><svg class="ic" aria-hidden="true"><use href="#i-magnet"/></svg> Abrir</a>
          <button class="btn btn-sm" type="button" data-copy="${i}"><svg class="ic" aria-hidden="true"><use href="#i-copy"/></svg> Copiar magnet</button>
          <button class="btn btn-sm" type="button" data-hash="${i}" title="Copiar infohash">Infohash</button>
        </div>
      </div>`).join('');
    wrap.querySelectorAll('[data-copy]').forEach(btn => {
      btn.addEventListener('click', () => {
        const r = state.rows[Number(btn.dataset.copy)];
        copyText(buildMagnet(r), 'Magnet copiado: ' + r.name.slice(0, 60));
      });
    });
    wrap.querySelectorAll('[data-hash]').forEach(btn => {
      btn.addEventListener('click', () => {
        const r = state.rows[Number(btn.dataset.hash)];
        copyText(r.hash, 'Infohash copiado');
      });
    });
  }

  // Otros enlaces (MP4 directos, etc.)
  const block = $('others-block');
  if (state.others.length) {
    $('others').innerHTML = state.others.map(o => `
      <div class="other-row">
        <span>${esc(o.label)}</span>
        <a class="btn btn-sm" href="${esc(o.url)}" target="_blank" rel="noopener noreferrer">
          <svg class="ic" aria-hidden="true"><use href="#i-external"/></svg> Abrir
        </a>
      </div>`).join('');
    block.hidden = false;
  } else {
    block.hidden = true;
  }

  renderLoadStatus();
}

function setLoadStatus(html) {
  const el = $('load-status');
  el.hidden = !html;
  el.innerHTML = html || '';
}

function renderLoadStatus() {
  const parts = ADDONS.map(a => {
    const st = state.stats[a.key];
    if (!st) return '';
    if (st.err) return `<span class="bad">${esc(st.name)}: error</span>`;
    if (!st.ok) return `<span class="warn">${esc(st.name)}: sin resultados</span>`;
    return `<span class="ok">${esc(st.name)}: ${st.ok}</span>`;
  }).filter(Boolean);
  const total = state.rows.length;
  setLoadStatus((parts.join(' · ') || 'Sin datos') +
    ` — <strong>${total}</strong> enlace(s) en español/castellano` +
    (state.rawRows.length - total > 0 ? ` (${state.rawRows.length - total} ocultos por filtro)` : ''));
}

/* ===================== Eventos ===================== */
$('search-form').addEventListener('submit', (ev) => {
  ev.preventDefault();
  search($('q').value);
});

$('back-btn').addEventListener('click', () => {
  $('detail').hidden = true;
  $('results-section').hidden = false;
  window.scrollTo({ top: 0, behavior: 'smooth' });
});

for (const id of ['f-castellano', 'f-latino', 'f-espanol', 'f-vose']) {
  $(id).addEventListener('change', applyFilter);
}

$('copy-all').addEventListener('click', () => {
  if (!state.rows.length) { showToast('No hay magnetes que copiar'); return; }
  copyText(state.rows.map(buildMagnet).join('\n'), state.rows.length + ' magnetes copiados');
});

$('theme').addEventListener('click', () => {
  const root = document.documentElement;
  root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
  try { localStorage.setItem('apklens.theme', root.dataset.theme); } catch (_) {}
});
