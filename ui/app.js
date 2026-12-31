/* UniversalDL - frontend logic (vanilla JS, no build step) */
'use strict';

const $ = (id) => document.getElementById(id);

const ui = {
  statusPill: $('statusPill'),
  statusText: $('statusText'),
  warningBanner: $('warningBanner'),
  warningText: $('warningText'),
  statQueue: $('statQueue'),
  statActive: $('statActive'),
  statDone: $('statDone'),
  statErrors: $('statErrors'),
  badgeActive: $('badgeActive'),
  badgeQueue: $('badgeQueue'),
  activeList: $('activeList'),
  queueList: $('queueList'),
  historyList: $('historyList'),
  emptyActive: $('emptyActive'),
  emptyQueue: $('emptyQueue'),
  emptyHistory: $('emptyHistory'),
  terminal: $('terminal'),
  logFilter: $('logFilter'),
  chkAutoScroll: $('chkAutoScroll'),
  urlInput: $('urlInput'),
  btnAdd: $('btnAdd'),
  btnPause: $('btnPause'),
  btnCapture: $('btnCapture'),
  btnPaste: $('btnPaste'),
  btnOpenFolder: $('btnOpenFolder'),
  btnSettings: $('btnSettings'),
  btnCancelAll: $('btnCancelAll'),
  btnClearQueue: $('btnClearQueue'),
  btnClearHistory: $('btnClearHistory'),
  btnCopyLogs: $('btnCopyLogs'),
  btnClearLogs: $('btnClearLogs'),
  btnRefresh: $('btnRefresh'),
  btnClearInput: $('btnClearInput'),
  inputWrap: document.querySelector('.input-wrap'),
  hotkeyLabel: $('hotkeyLabel'),
  settingsModal: $('settingsModal'),
  settingsState: $('settingsState'),
  settingsWarnings: $('settingsWarnings'),
  btnSaveSettings: $('btnSaveSettings'),
  btnBrowseFolder: $('btnBrowseFolder'),
  toasts: $('toasts'),
};

const fields = {
  outputDir: $('settingOutputDir'),
  quality: $('settingQuality'),
  maxConcurrent: $('settingMaxConcurrent'),
  segments: $('settingSegments'),
  speedLimit: $('settingSpeedLimit'),
  browser: $('settingBrowser'),
  cookiesFile: $('settingCookiesFile'),
  hotkey: $('settingHotkey'),
  enableAdult: $('settingEnableAdult'),
  queuePersistence: $('settingQueuePersistence'),
  preferH264: $('settingPreferH264'),
  keepOriginal: $('settingKeepOriginal'),
  autoplay: $('settingAutoplay'),
};

const state = {
  settings: null,
  warnings: [],
  warningsDismissed: sessionStorage.getItem('warningsDismissed') === '1',
  lastLogId: 0,
  logs: [],
  activeById: new Map(),
  cards: new Map(),
  queueRows: new Map(),
  historyRows: new Map(),
  autoplayBaseline: null,
  autoplayed: new Set(),
  offline: false,
  polling: false,
  logsPolling: false,
};

/* ----------------------------------------------------------------------- utils */
function icon(name, cls = '') {
  return `<svg class="icon ${cls}"><use href="#i-${name}"></use></svg>`;
}

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

async function copyText(text) {
  // The native backend owns the real OS clipboard, so this always works in the
  // desktop window (the browser clipboard API needs a user gesture there).
  try {
    const res = await fetch('/api/copy', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
    const data = await res.json();
    if (data && data.ok) return true;
  } catch (err) {
    // fall through to the browser clipboard
  }
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (err) {
    // QtWebEngine sometimes blocks the async clipboard API on http origins.
  }
  try {
    const area = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', '');
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand('copy');
    area.remove();
    return ok;
  } catch (err) {
    return false;
  }
}

function toast(message, type = 'info', timeout = 3600) {
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.innerHTML = `${icon(type === 'success' ? 'check' : type === 'error' ? 'alert' : type === 'warn' ? 'alert' : 'download')}<span></span>`;
  el.querySelector('span').textContent = message;
  ui.toasts.appendChild(el);
  while (ui.toasts.children.length > 4) ui.toasts.firstElementChild.remove();
  setTimeout(() => {
    el.classList.add('hiding');
    setTimeout(() => el.remove(), 240);
  }, timeout);
}

async function api(path, method = 'GET', body = null) {
  try {
    const options = { method, headers: { 'Content-Type': 'application/json' } };
    if (body !== null && method !== 'GET') options.body = JSON.stringify(body);
    const response = await fetch(path, options);
    const data = await response.json();
    return data;
  } catch (err) {
    console.error(`API ${path} failed`, err);
    return { ok: false, msg: 'Backend is not reachable' };
  }
}

function setStatus(text, mode = '') {
  ui.statusText.textContent = text || 'Ready';
  ui.statusPill.className = `status-pill ${mode}`.trim();
}

function showEmpty(element, show) {
  element.hidden = !show;
}

/* Update DOM only when the value really changed.  Re-writing text/styles on
   every poll makes QtWebEngine repaint the whole card, which looks like the
   download row is blinking. */
function setText(el, text) {
  const value = text == null ? '' : String(text);
  if (el.textContent !== value) el.textContent = value;
}

function setClass(el, className) {
  if (el.className !== className) el.className = className;
}

function setWidth(el, percent) {
  const value = `${percent}%`;
  if (el.style.width !== value) el.style.width = value;
}

/* Put nodes in `order` without touching nodes that are already in place.
   appendChild() on every poll moves every node and causes visible flicker. */
function syncOrder(container, nodes) {
  nodes.forEach((node, index) => {
    if (!node) return;
    const current = container.children[index];
    if (current !== node) container.insertBefore(node, current || null);
  });
}

/* ----------------------------------------------------------------------- tabs */
function bindTabs() {
  document.querySelectorAll('.tab').forEach((button) => {
    button.addEventListener('click', () => {
      document.querySelectorAll('.tab').forEach((b) => b.classList.toggle('active', b === button));
      document.querySelectorAll('.pane').forEach((pane) => {
        pane.classList.toggle('active', pane.id === `pane-${button.dataset.tab}`);
      });
      if (button.dataset.tab === 'logs') scrollTerminal(true);
    });
  });
}

/* ---------------------------------------------------------------------- state */
async function pollState() {
  if (state.polling) return;
  state.polling = true;
  try {
    const data = await api('/api/state');
    if (!data || !data.ok) {
      markOffline();
      return;
    }
    state.offline = false;
    renderState(data);
  } finally {
    state.polling = false;
  }
}

function markOffline() {
  if (!state.offline) {
    state.offline = true;
    toast('Cannot reach the local backend. Is UniversalDL still running?', 'error');
  }
  setStatus('Backend unreachable', 'error');
}

function renderState(data) {
  const stats = data.stats || {};
  ui.statQueue.textContent = stats.queue ?? 0;
  ui.statActive.textContent = stats.active ?? 0;
  ui.statDone.textContent = stats.done ?? 0;
  ui.statErrors.textContent = stats.errors ?? 0;
  ui.badgeActive.textContent = stats.active ?? 0;
  ui.badgeQueue.textContent = stats.queue ?? 0;

  let mode = '';
  if (data.is_paused) mode = 'paused';
  else if ((stats.active ?? 0) > 0) mode = 'busy';
  else if ((stats.errors ?? 0) > 0 && (stats.active ?? 0) === 0) mode = '';
  setStatus(data.status_text || 'Ready', mode);

  if (data.is_paused) {
    ui.btnPause.innerHTML = `${icon('play')} Resume all`;
    ui.btnPause.className = 'btn btn-primary';
  } else {
    ui.btnPause.innerHTML = `${icon('pause')} Pause all`;
    ui.btnPause.className = 'btn btn-warning';
  }

  state.warnings = data.warnings || [];
  renderWarnings();

  renderActive(data.active_downloads || []);
  renderQueue(data.queue || []);
  renderHistory(data.history || [], data);
  maybeAutoplay(data.history || []);
}

function renderWarnings() {
  const visible = state.warnings.filter(Boolean);
  if (!visible.length || state.warningsDismissed) {
    ui.warningBanner.hidden = true;
    return;
  }
  ui.warningBanner.hidden = false;
  ui.warningText.replaceChildren(...visible.map((text) => {
    const line = document.createElement('div');
    line.textContent = text;
    return line;
  }));
}

/* ---------------------------------------------------------------- active cards */
function createCard(download) {
  const card = document.createElement('article');
  card.className = 'dl-card';
  card.dataset.id = download.id;
  card.innerHTML = `
    <div class="dl-thumb" data-ref="thumb">${icon('film')}</div>
    <div class="dl-main">
      <div class="dl-top">
        <span class="pill" data-ref="platform"></span>
        <span class="dl-title" data-ref="title"></span>
        <span class="dl-percent" data-ref="percent">0%</span>
      </div>
      <div class="progress"><span class="progress-fill" data-ref="bar"></span></div>
      <div class="dl-meta">
        <span class="status-text" data-ref="status">Starting…</span>
        <span class="sep" data-ref="sepSpeed"></span><span data-ref="speed"></span>
        <span class="sep" data-ref="sepEta"></span><span data-ref="eta"></span>
        <span class="right" data-ref="size"></span>
      </div>
      <div class="dl-error" data-ref="error" hidden></div>
      <div class="dl-warning" data-ref="warning" hidden></div>
    </div>
    <div class="dl-actions">
      <button class="icon-btn" data-action="open" title="Open video" disabled>${icon('play')}</button>
      <button class="icon-btn danger" data-action="cancel" title="Cancel download">${icon('x')}</button>
    </div>`;
  card._refs = {
    thumb: card.querySelector('[data-ref="thumb"]'),
    platform: card.querySelector('[data-ref="platform"]'),
    title: card.querySelector('[data-ref="title"]'),
    percent: card.querySelector('[data-ref="percent"]'),
    bar: card.querySelector('[data-ref="bar"]'),
    status: card.querySelector('[data-ref="status"]'),
    speed: card.querySelector('[data-ref="speed"]'),
    sepSpeed: card.querySelector('[data-ref="sepSpeed"]'),
    eta: card.querySelector('[data-ref="eta"]'),
    sepEta: card.querySelector('[data-ref="sepEta"]'),
    size: card.querySelector('[data-ref="size"]'),
    error: card.querySelector('[data-ref="error"]'),
    warning: card.querySelector('[data-ref="warning"]'),
    open: card.querySelector('[data-action="open"]'),
    cancel: card.querySelector('[data-action="cancel"]'),
  };
  return card;
}

function updateCard(card, download) {
  const refs = card._refs;
  const status = (download.status || '').toLowerCase();
  const complete = status.startsWith('complete');
  const failed = status.startsWith('failed');
  const cancelled = status.startsWith('cancel');
  const percent = complete ? 100 : Math.max(0, Math.min(100, Number(download.percent) || 0));

  setClass(card, `dl-card ${complete ? 'status-complete' : failed ? 'status-failed' : cancelled ? 'status-cancelled' : 'status-active'}`);

  setText(refs.platform, download.platform_label || download.platform || 'web');
  setClass(refs.platform, `pill platform-${download.platform || 'web'}`);
  setText(refs.title, download.title || download.display_url || download.url);
  const titleTip = `${download.title || ''}\n${download.url || ''}`.trim();
  if (refs.title.title !== titleTip) refs.title.title = titleTip;
  setText(refs.percent, complete ? '100%' : failed ? 'Failed' : cancelled ? 'Stopped' : `${percent.toFixed(1)}%`);
  setWidth(refs.bar, percent);
  refs.bar.classList.toggle('indeterminate', !complete && !failed && !cancelled && percent <= 0);
  setText(refs.status, download.stage && download.stage !== 'Complete' ? download.stage : (download.status || 'Working'));

  setText(refs.speed, download.speed || '');
  refs.sepSpeed.hidden = !download.speed;
  setText(refs.eta, download.eta ? `left ${download.eta}` : '');
  refs.sepEta.hidden = !download.eta;
  setText(refs.size, download.size || '');

  refs.error.hidden = !download.error;
  if (download.error) setText(refs.error, download.error);
  refs.warning.hidden = !download.warning;
  if (download.warning) setText(refs.warning, download.warning);

  refs.open.disabled = !download.can_open;
  refs.open.dataset.path = download.file_path || '';
  refs.cancel.disabled = complete || failed || cancelled;

  const thumb = refs.thumb;
  const thumbUrl = download.thumbnail || '';
  if (thumbUrl && thumb.dataset.src !== thumbUrl) {
    thumb.dataset.src = thumbUrl;
    thumb.innerHTML = `<img alt="" referrerpolicy="no-referrer" src="${escapeHtml(thumbUrl)}">`;
    const img = thumb.querySelector('img');
    img.addEventListener('error', () => {
      thumb.innerHTML = icon('film');
      if (card.dataset.thumbFailed !== '1') card.dataset.thumbFailed = '1';
    });
  }
}

function renderActive(downloads) {
  const list = ui.activeList;
  const seen = new Set();
  state.activeById.clear();

  downloads.forEach((download) => {
    seen.add(download.id);
    state.activeById.set(download.id, download);
    let card = state.cards.get(download.id);
    if (!card) {
      card = createCard(download);
      state.cards.set(download.id, card);
    }
    updateCard(card, download);
  });

  state.cards.forEach((card, id) => {
    if (!seen.has(id)) {
      card.remove();
      state.cards.delete(id);
    }
  });

  syncOrder(list, downloads.map((download) => state.cards.get(download.id)));
  showEmpty(ui.emptyActive, downloads.length === 0);
}

/* ----------------------------------------------------------------- queue rows */
function queueLabel(item) {
  return item.title || item.display_url || item.url;
}

function renderQueue(items) {
  const seen = new Set();
  items.forEach((item, index) => {
    seen.add(item.id);
    let row = state.queueRows.get(item.id);
    if (!row) {
      row = document.createElement('div');
      row.className = 'row queue-row';
      row.dataset.id = item.id;
      row.innerHTML = `
        <span class="row-index"></span>
        <div class="row-body">
          <span class="pill"></span>
          <span class="row-title"></span>
        </div>
        <div class="row-actions">
          <button class="icon-btn danger" data-action="remove" title="Remove from queue">${icon('trash')}</button>
        </div>`;
      row._refs = {
        index: row.querySelector('.row-index'),
        pill: row.querySelector('.pill'),
        title: row.querySelector('.row-title'),
      };
      state.queueRows.set(item.id, row);
    }
    row._refs.index.textContent = index + 1;
    setText(row._refs.pill, item.platform_label || item.platform || 'web');
    setClass(row._refs.pill, `pill platform-${item.platform || 'web'}`);
    setText(row._refs.title, queueLabel(item));
    if (row._refs.title.title !== item.url) row._refs.title.title = item.url;
  });

  state.queueRows.forEach((row, id) => {
    if (!seen.has(id)) {
      row.remove();
      state.queueRows.delete(id);
    }
  });

  syncOrder(ui.queueList, items.map((item) => state.queueRows.get(item.id)));
  showEmpty(ui.emptyQueue, items.length === 0);
}

/* --------------------------------------------------------------- history rows */
function historyKey(item) {
  return `${item.date || ''}${item.time || ''}|${item.url}|${item.title}`;
}

function renderHistory(items) {
  const seen = new Set();
  items.forEach((item) => {
    const key = historyKey(item);
    seen.add(key);
    let row = state.historyRows.get(key);
    if (!row) {
      row = document.createElement('div');
      row.className = 'row history-row';
      row.innerHTML = `
        <span class="history-state"></span>
        <div class="row-body">
          <div class="row-title">
            <span class="history-title"></span>
            <span class="history-sub"></span>
          </div>
        </div>
        <div class="row-actions">
          <button class="icon-btn" data-action="open" title="Open video" hidden>${icon('play')}</button>
          <button class="icon-btn" data-action="reveal" title="Show in folder" hidden>${icon('folder')}</button>
        </div>`;
      row._refs = {
        status: row.querySelector('.history-state'),
        title: row.querySelector('.history-title'),
        sub: row.querySelector('.history-sub'),
        open: row.querySelector('[data-action="open"]'),
        reveal: row.querySelector('[data-action="reveal"]'),
      };
      state.historyRows.set(key, row);
    }
    const refs = row._refs;
    const failed = !item.ok;
    const stateName = item.cancelled ? 'cancel' : failed ? 'fail' : 'ok';
    if (refs.status.dataset.state !== stateName) {
      refs.status.dataset.state = stateName;
      refs.status.className = `history-state ${stateName}`;
      refs.status.innerHTML = icon(item.cancelled ? 'x' : failed ? 'alert' : 'check');
    }
    setText(refs.title, item.title || item.url);
    if (refs.title.title !== (item.url || '')) refs.title.title = item.url || '';
    const details = [];
    if (item.time) details.push(item.time);
    if (item.platform_label) details.push(item.platform_label);
    if (item.cancelled) details.push('Stopped');
    if (item.files && item.files.length) details.push(item.files[0]);
    if (failed && item.error) details.push(item.error);
    else if (failed && !item.cancelled) details.push('Failed');
    const subText = details.join('  ·  ');
    setText(refs.sub, subText);
    if (refs.sub.title !== subText) refs.sub.title = subText;

    const canOpen = Boolean(item.file_path);
    refs.open.hidden = !canOpen;
    refs.reveal.hidden = !canOpen;
    refs.open.dataset.path = item.file_path || '';
    refs.reveal.dataset.path = item.file_path || '';
  });

  state.historyRows.forEach((row, key) => {
    if (!seen.has(key)) {
      row.remove();
      state.historyRows.delete(key);
    }
  });

  syncOrder(ui.historyList, items.map((item) => state.historyRows.get(historyKey(item))));
  showEmpty(ui.emptyHistory, items.length === 0);
}

function maybeAutoplay(history) {
  const newest = history[0];
  if (!newest) return;
  const key = historyKey(newest);
  if (state.autoplayBaseline === null) {
    state.autoplayBaseline = key;
    return;
  }
  if (key === state.autoplayBaseline) return;
  state.autoplayBaseline = key;
  if (!fields.autoplay.checked || !newest.ok || !newest.file_path) return;
  if (state.autoplayed.has(key)) return;
  state.autoplayed.add(key);
  api('/api/open-file', 'POST', { path: newest.file_path });
}

/* ---------------------------------------------------------------------- logs */
async function pollLogs() {
  if (state.logsPolling) return;
  state.logsPolling = true;
  try {
    const data = await api(`/api/logs?since=${state.lastLogId}`);
    if (!data || !data.ok) return;
    state.lastLogId = data.next || state.lastLogId;
    if (data.entries && data.entries.length) {
      state.logs.push(...data.entries);
      if (state.logs.length > 3000) state.logs.splice(0, state.logs.length - 3000);
      const filter = ui.logFilter.value;
      data.entries.forEach((entry) => {
        if (filter === 'ALL' || entry.level === filter) appendLogLine(entry, false);
      });
      trimTerminal();
      if (ui.chkAutoScroll.checked) scrollTerminal(false);
    }
  } finally {
    state.logsPolling = false;
  }
}

function appendLogLine(entry, replaceAll = false) {
  const line = document.createElement('div');
  line.className = `log-line ${(entry.level || 'info').toLowerCase()}`;
  const time = document.createElement('span');
  time.className = 'log-time';
  time.textContent = entry.time || '';
  const level = document.createElement('span');
  level.className = 'log-level';
  level.textContent = entry.level || 'INFO';
  const message = document.createElement('span');
  message.className = 'log-msg';
  message.textContent = entry.msg || '';
  line.append(time, level, message);
  if (replaceAll) ui.terminal.replaceChildren(line);
  else ui.terminal.appendChild(line);
}

function renderAllLogs() {
  const filter = ui.logFilter.value;
  ui.terminal.replaceChildren();
  const entries = state.logs.filter((entry) => filter === 'ALL' || entry.level === filter);
  entries.forEach((entry) => appendLogLine(entry, false));
  trimTerminal();
  scrollTerminal(true);
}

function trimTerminal() {
  while (ui.terminal.children.length > 2500) {
    ui.terminal.firstElementChild.remove();
  }
}

function scrollTerminal(force) {
  if (force || ui.chkAutoScroll.checked) {
    ui.terminal.scrollTop = ui.terminal.scrollHeight;
  }
}

/* ------------------------------------------------------------------- actions */
async function addUrl() {
  const url = ui.urlInput.value.trim();
  if (!url) {
    toast('Paste a link first', 'warn');
    ui.urlInput.focus();
    return;
  }
  ui.btnAdd.disabled = true;
  const result = await api('/api/add', 'POST', { url });
  ui.btnAdd.disabled = false;
  if (result.ok) {
    ui.urlInput.value = '';
    ui.inputWrap.classList.remove('has-text');
    toast(result.msg || 'Added to queue', 'success');
    pollState();
  } else {
    toast(result.msg || 'Could not add this link', 'error');
  }
}

async function cancelDownload(id) {
  const result = await api('/api/cancel', 'POST', { id });
  if (result.ok) {
    toast('Cancelling download…', 'info');
  } else {
    toast(result.msg || 'Could not cancel', 'error');
  }
  pollState();
}

async function openFile(path) {
  if (!path) {
    toast('File is not available anymore', 'warn');
    return;
  }
  const result = await api('/api/open-file', 'POST', { path });
  if (!result.ok) toast(result.msg || 'Could not open the file', 'error');
}

async function revealFile(path) {
  if (!path) return;
  const result = await api('/api/reveal-file', 'POST', { path });
  if (!result.ok) toast(result.msg || 'Could not reveal the file', 'error');
}

async function captureBrowser() {
  if (ui.btnCapture.disabled) return;
  const original = ui.btnCapture.innerHTML;
  ui.btnCapture.disabled = true;
  ui.btnCapture.innerHTML = `${icon('capture')} Capturing…`;
  try {
    const result = await api('/api/capture', 'POST');
    if (result.ok) {
      toast(result.msg || 'URL captured', result.added ? 'success' : 'warn', 5000);
      pollState();
    } else {
      toast(result.msg || 'Could not capture the browser URL', 'error', 6000);
    }
  } finally {
    ui.btnCapture.disabled = false;
    ui.btnCapture.innerHTML = original;
  }
}

async function pasteFromClipboard() {
  let text = '';
  try {
    text = await navigator.clipboard.readText();
  } catch (err) {
    const result = await api('/api/clipboard');
    text = result.text || '';
  }
  text = (text || '').trim();
  if (!text) {
    toast('Clipboard is empty', 'warn');
    return;
  }
  ui.urlInput.value = text;
  ui.inputWrap.classList.add('has-text');
  ui.urlInput.focus();
  toast('Pasted from clipboard', 'info');
}

/* ------------------------------------------------------------------ settings */
function fillSettings(settings) {
  state.settings = settings;
  fields.outputDir.value = settings.output_dir || '';
  fields.quality.value = String(settings.default_quality || 1080);
  fields.maxConcurrent.value = settings.max_concurrent || 2;
  fields.segments.value = settings.segments_concurrent || 4;
  fields.speedLimit.value = settings.speed_limit || '';
  fields.browser.value = settings.browser_for_cookies || '';
  fields.cookiesFile.value = settings.cookies_file || '';
  fields.hotkey.value = settings.hotkey || '';
  fields.enableAdult.checked = !!settings.enable_adult;
  fields.queuePersistence.checked = !!settings.queue_persistence;
  fields.preferH264.checked = settings.prefer_h264 !== false;
  fields.keepOriginal.checked = !!settings.keep_original_format;
  fields.autoplay.checked = !!settings.autoplay;
  ui.hotkeyLabel.textContent = (settings.hotkey || 'ctrl+alt+d').toUpperCase();
  syncCustomSelects();
}

async function openSettings() {
  const data = await api('/api/settings');
  if (!data || !data.ok) {
    toast('Could not load settings', 'error');
    return;
  }
  fillSettings(data.settings);
  ui.settingsState.textContent = '';
  ui.settingsWarnings.hidden = true;
  ui.settingsWarnings.textContent = '';
  ui.settingsModal.hidden = false;
}

async function saveSettings() {
  let enableAdult = fields.enableAdult.checked;
  let adultConfirmed = !!(state.settings && state.settings.adult_confirmed);
  if (enableAdult && !adultConfirmed) {
    const accepted = window.confirm(
      'Adult sources are only for users who are 18 or older.\n\n'
      + 'Do you confirm that you are at least 18 years old?'
    );
    if (accepted) {
      adultConfirmed = true;
    } else {
      fields.enableAdult.checked = false;
      enableAdult = false;
    }
  }
  const payload = {
    output_dir: fields.outputDir.value.trim(),
    default_quality: parseInt(fields.quality.value, 10) || 1080,
    max_concurrent: parseInt(fields.maxConcurrent.value, 10) || 2,
    segments_concurrent: parseInt(fields.segments.value, 10) || 4,
    speed_limit: fields.speedLimit.value.trim(),
    browser_for_cookies: fields.browser.value,
    cookies_file: fields.cookiesFile.value.trim(),
    hotkey: fields.hotkey.value.trim(),
    enable_adult: enableAdult,
    adult_confirmed: adultConfirmed,
    queue_persistence: fields.queuePersistence.checked,
    prefer_h264: fields.preferH264.checked,
    keep_original_format: fields.keepOriginal.checked,
    autoplay: fields.autoplay.checked,
  };
  ui.btnSaveSettings.disabled = true;
  ui.settingsState.textContent = 'Saving…';
  const result = await api('/api/settings', 'POST', payload);
  ui.btnSaveSettings.disabled = false;
  if (result.ok) {
    const warnings = result.warnings || [];
    fillSettings(result.settings);
    pollState();
    if (warnings.length) {
      ui.settingsState.textContent = 'Saved with warnings';
      ui.settingsWarnings.hidden = false;
      ui.settingsWarnings.textContent = warnings.join(' ');
      toast(warnings[0], 'warn', 6000);
      return;
    }
    ui.settingsWarnings.hidden = true;
    ui.settingsState.textContent = 'Saved';
    toast('Settings saved', 'success');
    setTimeout(() => { ui.settingsModal.hidden = true; }, 350);
  } else {
    ui.settingsState.textContent = 'Failed';
    toast(result.msg || 'Could not save settings', 'error');
  }
}

async function browseFolder() {
  ui.btnBrowseFolder.disabled = true;
  const result = await api('/api/browse-folder', 'POST', { initial: fields.outputDir.value });
  ui.btnBrowseFolder.disabled = false;
  if (result.ok && result.path) fields.outputDir.value = result.path;
  else if (result.msg && result.msg !== 'Cancelled') toast(result.msg, 'warn');
}

async function browseCookiesFile() {
  const button = $('btnBrowseCookies');
  button.disabled = true;
  const result = await api('/api/browse-file', 'POST', {
    initial: fields.cookiesFile.value,
  });
  button.disabled = false;
  if (result.ok && result.path) fields.cookiesFile.value = result.path;
  else if (result.msg && result.msg !== 'Cancelled') toast(result.msg, 'warn');
}

/* -------------------------------------------------------------------- binding */
/* Native <select> popups are rendered by Chromium and can paint a white box
   over the Qt window.  Convert every select into a small HTML dropdown so the
   settings dialog looks the same in the desktop window and in a browser. */
function initCustomSelects() {
  document.querySelectorAll('select').forEach((select) => {
    if (select.dataset.udlCustom) return;
    select.dataset.udlCustom = '1';
    select.classList.add('udl-native-select');

    const wrap = document.createElement('div');
    wrap.className = 'cselect';
    wrap.tabIndex = 0;
    wrap.setAttribute('role', 'combobox');
    wrap.setAttribute('aria-expanded', 'false');

    const label = document.createElement('span');
    label.className = 'cselect-label';
    const caret = document.createElement('span');
    caret.className = 'cselect-caret';
    caret.innerHTML = '<svg width="10" height="6" viewBox="0 0 10 6" aria-hidden="true"><path d="M1 1l4 4 4-4" stroke="currentColor" stroke-width="1.6" fill="none" stroke-linecap="round"/></svg>';

    const menu = document.createElement('div');
    menu.className = 'cselect-menu';
    menu.hidden = true;

    const sync = () => {
      const option = select.options[select.selectedIndex] || select.options[0];
      label.textContent = option ? option.textContent : '';
      menu.querySelectorAll('.cselect-option').forEach((item) => {
        item.classList.toggle('active', item.dataset.value === select.value);
      });
    };
    const close = () => {
      wrap.classList.remove('open');
      wrap.setAttribute('aria-expanded', 'false');
      menu.hidden = true;
    };
    const open = () => {
      closeAllCustomSelects(wrap);
      wrap.classList.add('open');
      wrap.setAttribute('aria-expanded', 'true');
      menu.hidden = false;
    };
    const choose = (value) => {
      select.value = value;
      sync();
      select.dispatchEvent(new Event('change', { bubbles: true }));
      close();
      wrap.focus();
    };

    Array.from(select.options).forEach((option) => {
      const item = document.createElement('button');
      item.type = 'button';
      item.className = 'cselect-option';
      item.dataset.value = option.value;
      item.textContent = option.textContent;
      item.addEventListener('click', (event) => {
        event.preventDefault();
        event.stopPropagation();
        choose(option.value);
      });
      item.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') {
          event.preventDefault();
          close();
          wrap.focus();
        }
      });
      menu.append(item);
    });

    wrap.append(label, caret, menu);
    select.after(wrap);
    select._udlSync = sync;

    wrap.addEventListener('click', (event) => {
      // The log filter lives inside a <label>; stop the label from
      // forwarding the click to the hidden native <select>.
      event.preventDefault();
      event.stopPropagation();
      if (menu.hidden) open();
      else close();
    });
    wrap.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        close();
        return;
      }
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        if (menu.hidden) open();
        else close();
        return;
      }
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        if (menu.hidden) open();
        const items = Array.from(menu.querySelectorAll('.cselect-option'));
        let index = items.findIndex((item) => item === document.activeElement);
        if (index < 0) index = items.findIndex((item) => item.dataset.value === select.value);
        index = event.key === 'ArrowDown'
          ? Math.min(items.length - 1, index + 1)
          : Math.max(0, index - 1);
        if (items[index]) items[index].focus();
      }
    });
    select.addEventListener('change', sync);
    sync();
  });
  document.addEventListener('click', () => closeAllCustomSelects());
}

function closeAllCustomSelects(except) {
  document.querySelectorAll('.cselect.open').forEach((wrap) => {
    if (wrap === except) return;
    wrap.classList.remove('open');
    wrap.setAttribute('aria-expanded', 'false');
    const menu = wrap.querySelector('.cselect-menu');
    if (menu) menu.hidden = true;
  });
}

function syncCustomSelects() {
  document.querySelectorAll('select[data-udl-custom]').forEach((select) => {
    if (typeof select._udlSync === 'function') select._udlSync();
  });
}

function bindEvents() {
  initCustomSelects();
  bindTabs();

  ui.urlInput.addEventListener('input', () => {
    ui.inputWrap.classList.toggle('has-text', ui.urlInput.value.length > 0);
  });
  ui.urlInput.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      addUrl();
    }
  });
  ui.btnAdd.addEventListener('click', addUrl);
  ui.btnClearInput.addEventListener('click', () => {
    ui.urlInput.value = '';
    ui.inputWrap.classList.remove('has-text');
    ui.urlInput.focus();
  });

  ui.btnPause.addEventListener('click', async () => {
    const result = await api('/api/toggle-pause', 'POST');
    if (result.ok) {
      toast(result.is_paused ? 'Queue paused' : 'Downloads resumed', 'info');
      pollState();
    }
  });

  ui.btnCapture.addEventListener('click', captureBrowser);
  ui.btnPaste.addEventListener('click', pasteFromClipboard);
  ui.btnOpenFolder.addEventListener('click', async () => {
    const result = await api('/api/open-folder', 'POST');
    if (!result.ok) toast(result.msg || 'Could not open the folder', 'error');
  });
  ui.btnRefresh.addEventListener('click', () => {
    pollState();
    pollLogs();
  });

  ui.btnCancelAll.addEventListener('click', async () => {
    if (!ui.activeList.children.length) {
      toast('Nothing is downloading', 'info');
      return;
    }
    if (!confirm('Cancel all running downloads?')) return;
    const result = await api('/api/cancel-all', 'POST');
    if (result.ok) toast('Cancelling all downloads…', 'info');
    pollState();
  });

  ui.btnClearQueue.addEventListener('click', async () => {
    if (!state.queueRows.size) {
      toast('The queue is already empty', 'info');
      return;
    }
    if (!confirm('Remove every link from the queue?')) return;
    await api('/api/clear-queue', 'POST');
    toast('Queue cleared', 'success');
    pollState();
  });

  ui.btnClearHistory.addEventListener('click', async () => {
    if (!state.historyRows.size) return;
    if (!confirm('Clear the download history?')) return;
    await api('/api/clear-history', 'POST');
    toast('History cleared', 'info');
    pollState();
  });

  ui.btnCopyLogs.addEventListener('click', async () => {
    const filter = ui.logFilter.value;
    const text = state.logs
      .filter((entry) => filter === 'ALL' || entry.level === filter)
      .map((entry) => `[${entry.time}] [${entry.level}] ${entry.msg}`)
      .join('\n');
    if (!text) {
      toast('Nothing to copy', 'info');
      return;
    }
    const copied = await copyText(text);
    toast(copied ? 'Logs copied' : 'Could not copy logs', copied ? 'success' : 'error');
  });

  ui.btnClearLogs.addEventListener('click', async () => {
    const result = await api('/api/clear-logs', 'POST');
    if (result.ok) {
      state.logs = [];
      state.lastLogId = result.next || 0;
      ui.terminal.replaceChildren();
    }
  });

  ui.logFilter.addEventListener('change', renderAllLogs);
  ui.chkAutoScroll.addEventListener('change', () => scrollTerminal(false));

  ui.activeList.addEventListener('click', (event) => {
    const button = event.target.closest('button[data-action]');
    if (!button) return;
    const card = button.closest('.dl-card');
    const download = card ? state.activeById.get(card.dataset.id) : null;
    if (!download) return;
    if (button.dataset.action === 'cancel') cancelDownload(download.id);
    if (button.dataset.action === 'open') openFile(download.file_path);
  });

  ui.queueList.addEventListener('click', async (event) => {
    const button = event.target.closest('button[data-action="remove"]');
    if (!button) return;
    const row = button.closest('.row');
    const result = await api('/api/remove-queue', 'POST', { id: row.dataset.id });
    if (result.ok) {
      row.remove();
      state.queueRows.delete(row.dataset.id);
      toast('Removed from queue', 'info');
      pollState();
    }
  });

  ui.historyList.addEventListener('click', (event) => {
    const button = event.target.closest('button[data-action]');
    if (!button) return;
    if (button.dataset.action === 'open') openFile(button.dataset.path);
    if (button.dataset.action === 'reveal') revealFile(button.dataset.path);
  });

  ui.btnSettings.addEventListener('click', openSettings);
  $('btnCloseSettings').addEventListener('click', () => { ui.settingsModal.hidden = true; });
  $('btnCancelSettings').addEventListener('click', () => { ui.settingsModal.hidden = true; });
  ui.btnSaveSettings.addEventListener('click', saveSettings);
  ui.btnBrowseFolder.addEventListener('click', browseFolder);
  $('btnBrowseCookies').addEventListener('click', browseCookiesFile);
  ui.settingsModal.addEventListener('click', (event) => {
    if (event.target === ui.settingsModal) ui.settingsModal.hidden = true;
  });

  $('btnDismissWarnings').addEventListener('click', () => {
    state.warningsDismissed = true;
    sessionStorage.setItem('warningsDismissed', '1');
    ui.warningBanner.hidden = true;
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      if (!ui.settingsModal.hidden) ui.settingsModal.hidden = true;
    }
    if (event.ctrlKey && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      ui.urlInput.focus();
    }
  });
}

/* ----------------------------------------------------------------------- boot */
async function boot() {
  bindEvents();
  const settings = await api('/api/settings');
  if (settings && settings.ok) fillSettings(settings.settings);
  await pollState();
  await pollLogs();
  setInterval(pollState, 700);
  setInterval(pollLogs, 1200);
  ui.urlInput.focus();
}

window.addEventListener('DOMContentLoaded', boot);
