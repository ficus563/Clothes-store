'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  config: null,
  me: null,
  files: [],
  projects: [],
  poll: null,
  uploading: false,
  searchTimer: null,
};

const ICONS = {
  download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12"/><path d="m7 11 5 5 5-5"/><path d="M4 21h16"/></svg>',
  trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v5M14 11v5"/></svg>',
  eye: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg>',
  retry: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 4v5h5"/></svg>',
};

/* ───────────── утилиты ───────────── */
function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[ch]);
}

function plural(n, one, few, many) {
  const mod10 = n % 10;
  const mod100 = n % 100;
  if (mod10 === 1 && mod100 !== 11) return one;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 10 || mod100 >= 20)) return few;
  return many;
}

function fmtBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} Б`;
  const units = ['КБ', 'МБ', 'ГБ', 'ТБ'];
  let value = n / 1024;
  let i = 0;
  while (value >= 1024 && i < units.length - 1) { value /= 1024; i += 1; }
  return `${value >= 10 ? value.toFixed(0) : value.toFixed(1)} ${units[i]}`;
}

function fmtTokens(n) {
  const value = Number(n) || 0;
  if (value >= 1e9) return `${(value / 1e9).toFixed(2)}B`;
  if (value >= 1e6) return `${(value / 1e6).toFixed(2)}M`;
  if (value >= 1e4) return `${(value / 1e3).toFixed(1)}k`;
  return new Intl.NumberFormat('ru-RU').format(value);
}

function fmtDate(ts) {
  if (!ts) return '';
  return new Intl.DateTimeFormat('ru-RU', {
    day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
  }).format(new Date(ts * 1000));
}

function fmtLeft(seconds) {
  const s = Math.max(Number(seconds) || 0, 0);
  if (s <= 0) return 'истёк';
  if (s < 3600) return `${Math.ceil(s / 60)} мин`;
  const hours = Math.floor(s / 3600);
  const minutes = Math.floor((s % 3600) / 60);
  return minutes ? `${hours} ч ${minutes} мин` : `${hours} ч`;
}

function detailOf(data) {
  if (!data) return '';
  if (typeof data.detail === 'string') return data.detail;
  if (Array.isArray(data.detail)) return data.detail.map(item => item.msg).join('; ');
  return '';
}

async function api(path, options = {}) {
  const opts = { credentials: 'same-origin', ...options };
  if (typeof options.body === 'string') {
    opts.headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  }
  const response = await fetch(path, opts);
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }
  if (!response.ok) {
    if (response.status === 401) showLogin();
    const error = new Error(detailOf(data) || `Ошибка ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return data;
}

function toast(message, kind = '') {
  const box = document.createElement('div');
  box.className = `toast ${kind}`.trim();
  box.textContent = message;
  $('#toasts').append(box);
  setTimeout(() => box.remove(), 4200);
}

function setMeter(selector, ratio) {
  const bar = $(selector);
  if (!bar) return;
  const value = Math.max(0, Math.min(Number(ratio) || 0, 1));
  bar.style.width = `${value * 100}%`;
  bar.classList.toggle('hot', value >= 0.8 && value < 1);
  bar.classList.toggle('full', value >= 1);
}

/* ───────────── тема ───────────── */
function applyTheme(theme) {
  const chosen = theme || document.documentElement.dataset.theme || 'light';
  document.documentElement.dataset.theme = chosen;
  const button = $('#theme-toggle');
  if (button) button.textContent = chosen === 'dark' ? '☀' : '☾';
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  localStorage.setItem('cloud-theme', next);
  applyTheme(next);
}

/* ───────────── вход ───────────── */
function showLogin() {
  if (state.poll) { clearInterval(state.poll); state.poll = null; }
  state.me = null;
  $('#app').hidden = true;
  $('#login').hidden = false;
}

async function enterLogin() {
  showLogin();
  const config = state.config || {};
  $('#dev-login').hidden = !config.dev_auth;

  const slot = $('#telegram-slot');
  slot.replaceChildren();
  if (config.telegram_bot) {
    const script = document.createElement('script');
    script.async = true;
    script.src = 'https://telegram.org/js/telegram-widget.js?22';
    script.setAttribute('data-telegram-login', config.telegram_bot);
    script.setAttribute('data-size', 'large');
    script.setAttribute('data-radius', '8');
    script.setAttribute('data-onauth', 'onTelegramAuth(user)');
    script.setAttribute('data-request-access', 'write');
    slot.append(script);
  }
}

window.onTelegramAuth = async (user) => {
  try {
    await api('/api/auth/telegram', { method: 'POST', body: JSON.stringify(user) });
    state.me = await api('/api/me');
    await enterApp();
  } catch (error) {
    toast(error.message, 'error');
  }
};

async function devLogin(event) {
  event.preventDefault();
  const input = $('#dev-name');
  const name = input.value.trim();
  if (!name) return;
  try {
    await api('/api/auth/dev', { method: 'POST', body: JSON.stringify({ name }) });
    state.me = await api('/api/me');
    await enterApp();
  } catch (error) {
    toast(error.message, 'error');
  }
}

/* ───────────── приложение ───────────── */
async function enterApp() {
  $('#login').hidden = true;
  $('#app').hidden = false;
  renderUser();
  renderStats();
  renderSettings();
  await Promise.all([loadFiles(), loadProjects()]);
  ensurePolling();
}

function renderUser() {
  const user = state.me?.user;
  if (!user) return;
  $('#user-name').textContent = user.name;
  const photo = $('#user-photo');
  if (user.photo_url) {
    photo.src = user.photo_url;
    photo.hidden = false;
  } else {
    photo.hidden = true;
  }

  const source = state.me.ai.key_source;
  const labels = {
    user: 'ключ: ваш',
    shared: 'ключ: общий',
    mock: 'ключ: демо',
    none: 'ключ: нет',
  };
  const badge = $('#key-badge');
  badge.textContent = labels[source] || 'ключ';
  badge.className = `badge ${source === 'user' ? 'user' : source === 'none' ? 'none' : ''}`.trim();
}

function renderStats() {
  const me = state.me;
  if (!me) return;
  const { storage, ai } = me;

  $('#storage-value').textContent = `${fmtBytes(storage.used)} / ${fmtBytes(storage.quota)}`;
  setMeter('#storage-bar', storage.quota ? storage.used / storage.quota : 0);
  $('#storage-sub').textContent =
    `${storage.files} ${plural(storage.files, 'файл', 'файла', 'файлов')} · ` +
    `${fmtBytes(Math.max(storage.quota - storage.used, 0))} свободно`;

  $('#ai-total').textContent = fmtTokens(ai.spent_total);
  $('#ai-cost').textContent = ai.cost_usd > 0 ? `$${ai.cost_usd.toFixed(4)}` : 'без списаний';
  $('#ai-today').textContent = fmtTokens(ai.spent_today);
  $('#ai-left').textContent = ai.remaining === null ? '∞' : fmtTokens(ai.remaining);
  setMeter('#ai-bar', ai.limit ? ai.spent_total / ai.limit : 0);
  $('#ai-limit').textContent = ai.limit ? `лимит ${fmtTokens(ai.limit)}` : 'без лимита';

  const hint = $('#gen-hint');
  if (hint) {
    if (ai.key_source === 'none') hint.textContent = 'нужен API-ключ';
    else if (ai.key_source === 'mock') hint.textContent = 'демо-режим';
    else if (ai.key_source === 'shared') hint.textContent = 'общий ключ';
    else hint.textContent = 'ваш ключ';
  }
}

function renderSettings() {
  const me = state.me;
  if (!me) return;
  const { ai, storage } = me;
  $('#fact-quota').textContent = fmtBytes(storage.quota);
  $('#fact-tokens').textContent = ai.limit ? fmtTokens(ai.limit) : 'без лимита';

  const labels = {
    user: `Сохранён свой ключ ${ai.key_hint || ''}`.trim(),
    shared: 'Свой ключ не сохранён. Используется общий ключ сервера.',
    mock: 'Демо-режим: запросы не уходят в DeepSeek.',
    none: 'Ключ не задан. Генерация недоступна.',
  };
  $('#key-status').textContent = labels[ai.key_source] || '—';
  $('#key-delete').hidden = ai.key_source !== 'user';
}

/* ───────────── файлы ───────────── */
function extLabel(name) {
  const dot = name.lastIndexOf('.');
  const ext = dot > 0 ? name.slice(dot + 1).toLowerCase() : '';
  return (ext || 'file').slice(0, 4);
}

async function loadFiles() {
  const query = $('#file-search').value.trim();
  const url = query ? `/api/files?q=${encodeURIComponent(query)}` : '/api/files';
  try {
    const data = await api(url);
    state.files = data.items;
    renderFiles();
  } catch (error) {
    if (error.status !== 401) toast(error.message, 'error');
  }
}

function renderFiles() {
  const list = $('#file-list');
  const empty = $('#files-empty');
  if (!state.files.length) {
    list.replaceChildren();
    empty.hidden = false;
    return;
  }
  empty.hidden = true;

  list.innerHTML = state.files.map(file => {
    const preview = file.previewable
      ? `<button class="icon-action" data-action="preview" title="Просмотр">${ICONS.eye}</button>`
      : '';
    return `
      <li class="file-row" data-id="${escapeHtml(file.id)}">
        <div class="file-icon">${escapeHtml(extLabel(file.name))}</div>
        <div class="file-main">
          <div class="file-name" title="${escapeHtml(file.name)}">${escapeHtml(file.name)}</div>
          <div class="file-meta">${fmtBytes(file.size)} · ${fmtDate(file.created_at)}</div>
        </div>
        <div class="file-actions">
          ${preview}
          <a class="icon-action" href="/api/files/${encodeURIComponent(file.id)}/download" title="Скачать">${ICONS.download}</a>
          <button class="icon-action danger" data-action="delete" title="Удалить">${ICONS.trash}</button>
        </div>
      </li>`;
  }).join('');
}

async function deleteFile(id, name) {
  if (!window.confirm(`Удалить «${name}»?`)) return;
  try {
    await api(`/api/files/${encodeURIComponent(id)}`, { method: 'DELETE' });
    toast('Файл удалён');
    await Promise.all([loadFiles(), loadMe()]);
  } catch (error) {
    toast(error.message, 'error');
  }
}

function openPreview(id, name) {
  const file = state.files.find(item => item.id === id);
  const body = $('#preview-body');
  $('#preview-title').textContent = name;
  $('#preview-download').href = `/api/files/${encodeURIComponent(id)}/download`;
  body.replaceChildren();

  if (file && file.kind === 'image') {
    const img = document.createElement('img');
    img.src = `/api/files/${encodeURIComponent(id)}/preview`;
    img.alt = name;
    body.append(img);
    $('#preview-dialog').showModal();
    return;
  }

  body.innerHTML = '<p class="hint">загрузка…</p>';
  $('#preview-dialog').showModal();
  fetch(`/api/files/${encodeURIComponent(id)}/preview`, { credentials: 'same-origin' })
    .then(response => {
      if (!response.ok) throw new Error('Не удалось открыть файл');
      return response.text();
    })
    .then(text => {
      const pre = document.createElement('pre');
      pre.textContent = text;
      body.replaceChildren(pre);
    })
    .catch(error => {
      body.textContent = error.message;
    });
}

/* ───────────── загрузка ───────────── */
function uploadOne(file, index, total) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/files');
    xhr.withCredentials = true;

    xhr.upload.onprogress = event => {
      if (!event.lengthComputable) return;
      const percent = Math.round((event.loaded / event.total) * 100);
      $('#upload-label').textContent =
        `${index + 1}/${total} · ${file.name}`;
      $('#upload-pct').textContent = `${percent}%`;
      $('#upload-bar').style.width = `${percent}%`;
    };

    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve();
        return;
      }
      let message = `Ошибка ${xhr.status}`;
      try {
        const data = JSON.parse(xhr.responseText);
        message = detailOf(data) || message;
      } catch { /* ignore */ }
      reject(new Error(message));
    };
    xhr.onerror = () => reject(new Error('Сетевая ошибка'));
    xhr.onabort = () => reject(new Error('Загрузка отменена'));

    const form = new FormData();
    form.append('file', file);
    xhr.send(form);
  });
}

async function uploadFiles(files) {
  if (!files.length) return;
  if (state.uploading) {
    toast('Дождитесь окончания текущей загрузки', 'warn');
    return;
  }

  const limit = state.config?.max_upload_bytes || 400 * 1024 * 1024;
  const accepted = [];
  for (const file of files) {
    if (file.size > limit) {
      toast(`«${file.name}» больше ${fmtBytes(limit)}`, 'error');
    } else if (file.size === 0) {
      toast(`«${file.name}» пустой`, 'warn');
    } else {
      accepted.push(file);
    }
  }
  if (!accepted.length) return;

  state.uploading = true;
  const box = $('#upload-progress');
  box.hidden = false;
  $('#upload-bar').style.width = '0%';
  $('#upload-label').textContent = 'подготовка…';
  $('#upload-pct').textContent = '0%';

  let done = 0;
  let failed = 0;
  for (let i = 0; i < accepted.length; i += 1) {
    try {
      await uploadOne(accepted[i], i, accepted.length);
      done += 1;
      await Promise.all([loadFiles(), loadMe()]);
    } catch (error) {
      failed += 1;
      toast(`«${accepted[i].name}»: ${error.message}`, 'error');
    }
  }

  state.uploading = false;
  setTimeout(() => { box.hidden = true; }, 700);
  if (done) toast(done === 1 ? 'Файл загружен' : `Загружено файлов: ${done}`);
  if (failed && !done) $('#upload-label').textContent = 'не удалось';
}

/* ───────────── генератор ───────────── */
const STATUS_LABELS = {
  pending: 'в очереди',
  generating: 'генерируется',
  ready: 'готов',
  failed: 'ошибка',
  expired: 'истёк',
};

function isActive(project) {
  return project.status === 'pending' || project.status === 'generating';
}

async function loadProjects() {
  try {
    const data = await api('/api/projects');
    state.projects = data.items;
    renderProjects();
    ensurePolling();
  } catch (error) {
    if (error.status !== 401) toast(error.message, 'error');
  }
}

function renderProjects() {
  const list = $('#projects');
  const empty = $('#projects-empty');
  if (!state.projects.length) {
    list.replaceChildren();
    empty.hidden = false;
    return;
  }
  empty.hidden = true;

  list.innerHTML = state.projects.map(project => {
    const status = project.status;
    const label = STATUS_LABELS[status] || status;
    const parts = [];

    if (status === 'ready') {
      parts.push(`${project.file_count || 0} ${plural(project.file_count || 0, 'файл', 'файла', 'файлов')}`);
      parts.push(fmtBytes(project.zip_size || 0));
      parts.push(`осталось ${fmtLeft(project.seconds_left)}`);
    } else if (status === 'failed') {
      parts.push('архив не создан');
    } else {
      parts.push(`создан ${fmtDate(project.created_at)}`);
    }

    const actions = [];
    if (status === 'ready') {
      actions.push(`<a class="icon-action" href="/api/projects/${encodeURIComponent(project.id)}/download" title="Скачать zip">${ICONS.download}</a>`);
    }
    if (status === 'failed' || status === 'expired') {
      actions.push(`<button class="icon-action" data-action="retry" title="Повторить">${ICONS.retry}</button>`);
    }
    actions.push(`<button class="icon-action danger" data-action="delete" title="Удалить">${ICONS.trash}</button>`);

    const error = status === 'failed' && project.error
      ? `<div class="project-error">${escapeHtml(project.error)}</div>`
      : '';

    return `
      <li class="project-item" data-id="${escapeHtml(project.id)}">
        <div class="project-top">
          <span class="status ${escapeHtml(status)}">${escapeHtml(label)}</span>
          <span class="project-title" title="${escapeHtml(project.prompt)}">${escapeHtml(project.title || 'Без названия')}</span>
          <div class="project-actions">${actions.join('')}</div>
        </div>
        <div class="project-meta">${parts.map(escapeHtml).join('<span>·</span>')}</div>
        ${error}
      </li>`;
  }).join('');
}

function ensurePolling() {
  const active = state.projects.some(isActive);
  if (active && !state.poll) {
    state.poll = setInterval(async () => {
      await loadProjects();
      if (!state.projects.some(isActive)) {
        clearInterval(state.poll);
        state.poll = null;
        await loadMe();
      }
    }, 2000);
  }
  if (!active && state.poll) {
    clearInterval(state.poll);
    state.poll = null;
  }
}

async function loadMe() {
  try {
    state.me = await api('/api/me');
    renderUser();
    renderStats();
    renderSettings();
  } catch (error) {
    if (error.status !== 401) toast(error.message, 'error');
  }
}

async function submitPrompt(event) {
  event.preventDefault();
  const input = $('#prompt');
  const prompt = input.value.trim();
  if (prompt.length < 10) {
    toast('Опишите задачу подробнее', 'warn');
    return;
  }

  const button = $('#gen-btn');
  button.disabled = true;
  button.textContent = 'Создаём…';
  try {
    await api('/api/projects', { method: 'POST', body: JSON.stringify({ prompt }) });
    input.value = '';
    toast('Задача принята');
    await loadProjects();
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    button.disabled = false;
    button.textContent = 'Создать проект';
  }
}

async function projectAction(action, id) {
  if (action === 'delete') {
    if (!window.confirm('Удалить проект и архив?')) return;
    try {
      await api(`/api/projects/${encodeURIComponent(id)}`, { method: 'DELETE' });
      toast('Проект удалён');
      await loadProjects();
    } catch (error) {
      toast(error.message, 'error');
    }
    return;
  }

  if (action === 'retry') {
    try {
      await api(`/api/projects/${encodeURIComponent(id)}/retry`, { method: 'POST' });
      toast('Задача создана заново');
      await loadProjects();
    } catch (error) {
      toast(error.message, 'error');
    }
  }
}

/* ───────────── настройки ───────────── */
async function saveKey() {
  const input = $('#key-input');
  const key = input.value.trim();
  if (!key) {
    toast('Вставьте ключ', 'warn');
    return;
  }
  const button = $('#key-save');
  button.disabled = true;
  try {
    await api('/api/me/api-key', { method: 'PUT', body: JSON.stringify({ key }) });
    input.value = '';
    toast('Ключ сохранён');
    await loadMe();
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    button.disabled = false;
  }
}

async function deleteKey() {
  if (!window.confirm('Удалить сохранённый ключ?')) return;
  try {
    await api('/api/me/api-key', { method: 'DELETE' });
    toast('Ключ удалён');
    await loadMe();
  } catch (error) {
    toast(error.message, 'error');
  }
}

/* ───────────── события ───────────── */
function bindEvents() {
  $('#theme-toggle').addEventListener('click', toggleTheme);
  $('#settings-btn').addEventListener('click', () => {
    renderSettings();
    $('#key-input').value = '';
    $('#settings-dialog').showModal();
  });
  $('#key-badge').addEventListener('click', () => {
    renderSettings();
    $('#settings-dialog').showModal();
  });
  $('#key-save').addEventListener('click', saveKey);
  $('#key-delete').addEventListener('click', deleteKey);

  $('#logout').addEventListener('click', async () => {
    try { await api('/api/auth/logout', { method: 'POST' }); } catch { /* ignore */ }
    window.location.reload();
  });

  $('#dev-form').addEventListener('submit', devLogin);

  $('#upload-btn').addEventListener('click', () => $('#file-input').click());
  $('#file-input').addEventListener('change', event => {
    const files = Array.from(event.target.files || []);
    event.target.value = '';
    uploadFiles(files);
  });

  const dropzone = $('#dropzone');
  ['dragenter', 'dragover'].forEach(name => {
    dropzone.addEventListener(name, event => {
      event.preventDefault();
      dropzone.classList.add('over');
    });
  });
  ['dragleave', 'drop'].forEach(name => {
    dropzone.addEventListener(name, event => {
      event.preventDefault();
      dropzone.classList.remove('over');
    });
  });
  dropzone.addEventListener('drop', event => {
    const files = Array.from(event.dataTransfer?.files || []);
    uploadFiles(files);
  });
  window.addEventListener('dragover', event => event.preventDefault());
  window.addEventListener('drop', event => event.preventDefault());

  $('#file-search').addEventListener('input', () => {
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(loadFiles, 250);
  });

  $('#file-list').addEventListener('click', event => {
    const button = event.target.closest('[data-action]');
    if (!button) return;
    const row = button.closest('[data-id]');
    if (!row) return;
    const id = row.dataset.id;
    if (button.dataset.action === 'preview') {
      const file = state.files.find(item => item.id === id);
      if (file) openPreview(id, file.name);
    }
    if (button.dataset.action === 'delete') {
      const file = state.files.find(item => item.id === id);
      if (file) deleteFile(id, file.name);
    }
  });

  $('#gen-form').addEventListener('submit', submitPrompt);
  $('#prompt').addEventListener('keydown', event => {
    if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
      event.preventDefault();
      $('#gen-form').requestSubmit();
    }
  });

  $('#examples').addEventListener('click', event => {
    const chip = event.target.closest('.chip');
    if (!chip) return;
    $('#prompt').value = chip.textContent.trim();
    $('#prompt').focus();
  });

  $('#projects').addEventListener('click', event => {
    const button = event.target.closest('[data-action]');
    if (!button) return;
    const row = button.closest('[data-id]');
    if (!row) return;
    projectAction(button.dataset.action, row.dataset.id);
  });

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && state.me) {
      loadMe();
      loadProjects();
    }
  });
}

/* ───────────── запуск ───────────── */
async function boot() {
  applyTheme(localStorage.getItem('cloud-theme') || document.documentElement.dataset.theme);
  bindEvents();

  try {
    state.config = await api('/api/config');
  } catch {
    state.config = {};
  }

  try {
    const session = await api('/api/session');
    if (session.authenticated) {
      state.me = await api('/api/me');
      await enterApp();
    } else {
      await enterLogin();
    }
  } catch {
    await enterLogin();
  }

  // Лёгкое обновление раз в 30 секунд, пока вкладка активна.
  setInterval(() => {
    if (!document.hidden && state.me) {
      loadMe();
      if (!state.poll) loadProjects();
    }
  }, 30000);
}

document.addEventListener('DOMContentLoaded', boot);
