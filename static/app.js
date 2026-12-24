'use strict';
var currentUser = null;
var currentDetail = null;
var pollTimer = null;
var currentBatch = null;
var batchTimer = null;
function scheduleBatchOff() {}
var currentSiblings = null;
var currentPage = 0;
var listExpanded = {};

function $(id) { return document.getElementById(id); }
function esc(s) { return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;'); }
var TASK_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
function validTaskId(id) {
  return TASK_ID_RE.test(String(id || ''));
}
function loginUrl() {
  var p = location.pathname || '/';
  if (/^\/t\/[A-Za-z0-9._-]+$/.test(p)) return '/login?next=' + encodeURIComponent(p);
  return '/login';
}
function taskIdFromLocation() {
  var m = (location.pathname || '').match(/^\/t\/([^\/?#]+)$/);
  var raw = '';
  if (m) raw = m[1];
  else {
    try { raw = new URLSearchParams(location.search || '').get('t') || ''; } catch (e) { raw = ''; }
  }
  try { raw = decodeURIComponent(raw); } catch (e) {}
  raw = String(raw || '').trim();
  return validTaskId(raw) ? raw : '';
}
function syncTaskUrl(id, mode) {
  id = String(id || '').trim();
  if (id && !validTaskId(id)) id = '';
  var path = id ? '/t/' + encodeURIComponent(id) : '/';
  var search = '';
  if (!id) {
    try {
      var sp = new URLSearchParams(location.search || '');
      sp.delete('t');
      var s = sp.toString();
      if (s) search = '?' + s;
    } catch (e2) {}
  }
  var next = path + search;
  var cur = (location.pathname || '/') + (location.search || '');
  if (cur === next) return;
  var state = { taskId: id };
  if (mode === 'replace') history.replaceState(state, '', next);
  else history.pushState(state, '', next);
}
function escAttr(s) { return esc(s).replace(/"/g, '&quot;'); }
function apiMsg(res, fallback) {
  if (!res) return fallback || '请求失败';
  if (res.error) return String(res.error);
  var d = res.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d) && d[0]) return d[0].msg || d[0].message || JSON.stringify(d[0]);
  if (d) return JSON.stringify(d);
  return fallback || '请求失败';
}
function readJson(r) {
  return r.json().then(function (res) {
    if (!r.ok) throw new Error(apiMsg(res, 'HTTP ' + r.status));
    return res;
  });
}
function ensurePoll() {
  if (!currentDetail) return;
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(pollDetail, 1500);
}
function retryTask(id, btn) {
  if (!id) return Promise.reject(new Error("任务不存在"));
  if (btn) btn.disabled = true;
  return fetch("/api/tasks/" + id + "/retry", { method: "POST" }).then(readJson).then(function () {
    if (String(currentDetail) === String(id)) {
      resetPlanView();
      ensurePoll();
      pollDetail();
    }
    refreshList();
  }).finally(function () {
    if (btn) btn.disabled = false;
  });
}

/* ---------- model config ---------- */
var currentCfg = null;
var cfgDraft = { grok: {}, gemini: {}, doubao: {}, classifyModel: '' };
var cfgEditId = '';
var OP_EMPTY = '（该模型未给出对应修改）';
var OP_LEGACY = '（该任务生成时尚未做多模型对照）';
function modelList(cfg) {
  var e = cfg && cfg.edit;
  if (e && e.gemini) return [e.gemini];
  var rows = (cfg && cfg.models) || (cfg && cfg.engines) || [];
  return rows.filter(function (m) { return modelFamily(m.id || m.label) === 'gemini'; });
}
function modelFamily(id) {
  var s = String(id || '');
  if (/gemini/i.test(s)) return 'gemini';
  if (/doubao|volc|arkcn|seed-2-0/i.test(s)) return 'doubao';
  return 'grok';
}
function modelLabel(m) {
  if (!m || !(m.label || m.id)) return '请选择模型';
  var name = m.label || m.id;
  if (m.ready === false) return name + '（未配置）';
  return name;
}
function setCfgMsg(ok, text) {
  var el = $('cfgMsg');
  if (!el) return;
  el.className = ok ? 'err ok' : 'err';
  el.textContent = text || '';
}
function closeAllMenus() {
  ['engineMenu', 'defaultMenu'].forEach(function (id) {
    var el = $(id);
    if (el) el.hidden = true;
  });
}
function updateLive() {
  var live = $('liveStatus');
  if (live) live.textContent = '服务运行中';
}
function cfgField(id, label, value, extra) {
  extra = extra || {};
  var cls = 'cfg-field' + (extra.span2 ? ' span2' : '');
  if (extra.type === 'select') {
    var opts = (extra.options || []).map(function (o) {
      return '<option value="' + escAttr(o[0]) + '"' + (String(value) === String(o[0]) ? ' selected' : '') + '>' + esc(o[1]) + '</option>';
    }).join('');
    return '<div class="' + cls + '"><label>' + esc(label) + '</label><select id="' + id + '">' + opts + '</select></div>';
  }
  if (extra.type === 'checkbox') {
    return '<label class="cfg-check"><input type="checkbox" id="' + id + '"' + (value ? ' checked' : '') + '> ' + esc(label) + '</label>';
  }
  var ph = extra.placeholder ? ' placeholder="' + escAttr(extra.placeholder) + '"' : '';
  return '<div class="' + cls + '"><label>' + esc(label) + '</label><input id="' + id + '" type="' + (extra.type || 'text') + '" autocomplete="off" spellcheck="false"' + ph + ' value="' + escAttr(value == null ? '' : value) + '"></div>';
}
function hydrateDraft(cfg) {
  var e = (cfg && cfg.edit) || {};
  cfgDraft.gemini = Object.assign({
    id: 'gemini-3.7-flash',
    label: 'Gemini',
    timeoutSec: 300,
    stream: true,
    reasoningEffort: 'medium',
    temperature: 0.1,
    apiFormat: 'openai',
    enableSearch: false
  }, e.gemini || {});
  cfgDraft.classifyModel = e.classifyModel || cfgDraft.gemini.id || 'gemini-3.7-flash';
  if (!cfgEditId) cfgEditId = cfgDraft.gemini.id;
}
function readFormIntoDraft() {
  if (!$('cfgId')) return;
  var fam = 'gemini';
  var d = Object.assign({}, cfgDraft.gemini || {});
  d.id = ($('cfgId').value || '').trim();
  d.baseUrl = ($('cfgBase').value || '').trim();
  var key = ($('cfgKey') && $('cfgKey').value || '').trim();
  if (key) d.apiKey = key;
  else delete d.apiKey;
  d.timeoutSec = Number($('cfgTimeout') && $('cfgTimeout').value) || d.timeoutSec || 0;
  d.stream = !!( $('cfgStream') && $('cfgStream').checked );
  d.enableSearch = !!( $('cfgSearch') && $('cfgSearch').checked );
  if ($('cfgFormat')) d.apiFormat = $('cfgFormat').value || 'openai';
  if ($('cfgEffort')) d.reasoningEffort = $('cfgEffort').value;
  if ($('cfgTemp')) d.temperature = Number($('cfgTemp').value);
  cfgDraft[fam] = d;
  cfgEditId = d.id || cfgEditId;
}
function renderCfgForm() {
  var form = $('cfgForm');
  if (!form) return;
  var d = cfgDraft.gemini || {};
  var title = d.label || 'Gemini';
  var html = '<div class="cfg-block' + (d.ready ? '' : ' warn') + '"><h3>' + esc(title) + ' 接入参数</h3><div class="cfg-grid">';
  html += cfgField('cfgId', '模型 id', d.id || '');
  html += cfgField('cfgEffort', '思考强度', d.reasoningEffort || 'medium', {
    type: 'select',
    options: [['low', '短（low）'], ['medium', '中（medium）'], ['high', '长（high）']]
  });
  html += cfgField('cfgTimeout', '超时（秒）', d.timeoutSec || 300, { type: 'number' });
  html += cfgField('cfgFormat', 'API 请求格式', d.apiFormat === 'genai' ? 'genai' : 'openai', {
    type: 'select',
    options: [['openai', 'OpenAI 兼容（/chat/completions）'], ['genai', 'Google GenAI（generateContent）']]
  });
  html += cfgField('cfgBase', '请求地址', d.baseUrl || '', { span2: true });
  html += cfgField('cfgKey', '密钥', '', {
    span2: true,
    type: 'password',
    placeholder: d.hasKey ? '已配置，留空则保持不变' : '未配置，请填写密钥'
  });
  html += cfgField('cfgTemp', '温度', d.temperature == null ? 0.1 : d.temperature, { type: 'number' });
  html += cfgField('cfgStream', '流式', !!d.stream, { type: 'checkbox' });
  html += cfgField('cfgSearch', '打开检索', !!d.enableSearch, { type: 'checkbox' });
  html += '</div><div class="cfg-status ' + (d.ready ? 'ok' : 'bad') + '">' +
    (d.ready ? '已就绪' : '未配置：保存前请填写请求地址和密钥') + '</div></div>';
  form.innerHTML = html;
}
function bindDropdown(rowId, wrapId, btnId, menuId, hidId, pickId, onPick) {
  var row = $(rowId);
  if (!row) return;
  var models = modelList(currentCfg);
  var cur = models.filter(function (m) { return m.id === pickId; })[0] || models[0] || {};
  var html = '<div class="model-dd" id="' + wrapId + '">';
  html += '<button type="button" class="model-dd-btn" id="' + btnId + '">' + esc(modelLabel(cur)) + '</button>';
  html += '<input type="hidden" id="' + hidId + '" value="' + escAttr(cur.id || '') + '">';
  html += '<div class="model-dd-menu" id="' + menuId + '" hidden>';
  if (!models.length) html += '<div class="model-dd-empty">暂无模型，请检查 config.json</div>';
  else models.forEach(function (m) {
    html += '<button type="button" class="model-dd-item' + (m.id === (cur.id || '') ? ' active' : '') + '" data-id="' + escAttr(m.id) + '">' + esc(modelLabel(m)) + '</button>';
  });
  html += '</div></div>';
  row.innerHTML = html;
  var btn = $(btnId), menu = $(menuId), hid = $(hidId);
  if (btn && menu) {
    btn.onclick = function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      var open = menu.hidden;
      closeAllMenus();
      menu.hidden = !open;
    };
    menu.onclick = function (ev) {
      ev.stopPropagation();
      var it = ev.target && ev.target.closest ? ev.target.closest('.model-dd-item') : null;
      if (!it) return;
      hid.value = it.getAttribute('data-id') || '';
      btn.textContent = it.textContent;
      var items = menu.querySelectorAll('.model-dd-item');
      for (var i = 0; i < items.length; i++) items[i].classList.toggle('active', items[i] === it);
      menu.hidden = true;
      onPick(hid.value);
    };
  }
}
function renderConfigUi(cfg) {
  currentCfg = cfg;
  hydrateDraft(cfg);
  bindDropdown('engineRow', 'engineWrap', 'engineBtn', 'engineMenu', 'cfgTarget', cfgEditId, function (id) {
    readFormIntoDraft();
    cfgEditId = id;
    renderCfgForm();
    updateLive();
  });
  bindDropdown('defaultRow', 'defaultWrap', 'defaultBtn', 'defaultMenu', 'engine', cfgDraft.classifyModel, function (id) {
    cfgDraft.classifyModel = id;
    persistClassify(id);
    updateLive();
  });
  renderCfgForm();
  updateLive();
  if (cfg && cfg.configError) setCfgMsg(false, cfg.configError);
}
function persistClassify(id) {
  fetch('/api/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ classifyModel: id })
  }).then(readJson).then(function (cfg) {
    currentCfg = cfg;
    if (cfg && cfg.edit) cfgDraft.classifyModel = cfg.edit.classifyModel || id;
    setCfgMsg(true, '已保存默认采用模型');
    updateLive();
  }).catch(function (err) {
    setCfgMsg(false, '保存默认失败：' + (err && err.message || err));
  });
}
function collectSaveBody() {
  readFormIntoDraft();
  var fam = modelFamily(cfgEditId);
  var body = { classifyModel: cfgDraft.classifyModel || ($('engine') && $('engine').value) || '' };
  var row = Object.assign({}, cfgDraft[fam]);
  delete row.hasKey;
  if (!row.apiKey) delete row.apiKey;
  body[fam] = row;
  return body;
}
function postCfg(url, body) {
  return fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : '{}'
  }).then(readJson);
}
function saveCfg(asDefault) {
  setCfgMsg(false, '');
  var body = collectSaveBody();
  var keepEdit = cfgEditId;
  body.saveAsDefault = !!asDefault;
  postCfg('/api/config', body).then(function (cfg) {
    cfgEditId = keepEdit;
    renderConfigUi(cfg);
    setCfgMsg(true, asDefault ? '已保存，并更新默认配置' : '已保存当前模型配置');
  }).catch(function (err) {
    setCfgMsg(false, '保存失败：' + (err && err.message || err));
  });
}
function restoreCfg() {
  if (!confirm('用默认配置覆盖当前 config.json？')) return;
  setCfgMsg(false, '');
  postCfg('/api/config/restore-default').then(function (cfg) {
    cfgEditId = '';
    renderConfigUi(cfg);
    setCfgMsg(true, '已恢复默认配置');
  }).catch(function (err) {
    setCfgMsg(false, '恢复失败：' + (err && err.message || err));
  });
}
function renderProbe(res) {
  var box = $('probeBox');
  if (!box) return;
  var rows = ((res && res.results) || []).filter(function (r) {
    return /gemini/i.test(String(r.id || r.label || ''));
  });
  if (!rows.length) {
    box.hidden = false;
    box.innerHTML = '<div class="p-row p-bad">' + esc((res && res.error) || '没有可检测的模型') + '</div>';
    return;
  }
  box.hidden = false;
  box.innerHTML = rows.map(function (r) {
    var ms = r.ms ? (' · ' + (r.ms / 1000).toFixed(1) + 's') : '';
    if (r.ok) return '<div class="p-row p-ok">● ' + esc(r.label || r.id) + ' 已连通' + ms + (r.detail ? '（' + esc(r.detail) + '）' : '') + '</div>';
    return '<div class="p-row p-bad">● ' + esc(r.label || r.id) + ' 失败' + ms + '：' + esc(r.error || '未知错误') + '</div>';
  }).join('');
}
function probeModels() {
  var btn = $('cfgProbeBtn');
  var box = $('probeBox');
  if (box) { box.hidden = false; box.innerHTML = '<div class="p-row">正在检测 Gemini…</div>'; }
  if (btn) btn.disabled = true;
  setCfgMsg(false, '');
  fetch('/api/config/probe', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}'
  }).then(readJson).then(function (res) {
    renderProbe(res);
    var n = ((res && res.results) || []).filter(function (r) { return r.ok; }).length;
    var tot = ((res && res.results) || []).length;
    setCfgMsg(!!(res && res.ok), n + '/' + tot + ' 个模型连通' + (res && res.ok ? '' : '（未通的模型提交任务会失败）'));
  }).catch(function (err) {
    if (box) { box.hidden = false; box.innerHTML = '<div class="p-row p-bad">' + esc(err && err.message || err) + '</div>'; }
    setCfgMsg(false, '检测失败：' + (err && err.message || err));
  }).then(function () { if (btn) btn.disabled = false; });
}
function bindCfgButtons() {
  if (window._cfgBound) return;
  window._cfgBound = true;
  var s = $('cfgSaveBtn'), d = $('cfgDefaultBtn'), r = $('cfgRestoreBtn'), p = $('cfgProbeBtn');
  if (s) s.onclick = function () { saveCfg(false); };
  if (d) d.onclick = function () { saveCfg(true); };
  if (r) r.onclick = function () { restoreCfg(); };
  if (p) p.onclick = function () { probeModels(); };
}
if (!window._engineMenuBound) {
  window._engineMenuBound = true;
  document.addEventListener('click', function (ev) {
    var wraps = ['engineWrap', 'defaultWrap'];
    var hit = wraps.some(function (id) {
      var el = $(id);
      return el && el.contains(ev.target);
    });
    if (!hit) closeAllMenus();
  });
}
function loadConfig() {
  bindCfgButtons();
  fetch('/api/config').then(function (r) { return r.json(); }).then(function (cfg) {
    renderConfigUi(cfg);
  }).catch(function (err) {
    var form = $('cfgForm');
    if (form) form.innerHTML = '<div class="cfg-block warn">读取配置失败：' + esc(err && err.message || err) + '</div>';
  });
}

/* ---------- upload ---------- */
function fileToB64(file) {
  return new Promise(function (resolve, reject) {
    var r = new FileReader();
    r.onload = function () { resolve(r.result.slice(r.result.indexOf(',') + 1)); };
    r.onerror = reject;
    r.readAsDataURL(file);
  });
}
function chip(name, bad, hint, kind, idx) {
    var cls = 'chip' + (bad ? ' bad' : '');
    var x = (kind != null && idx != null)
      ? '<button type="button" class="chip-x" data-kind="' + kind + '" data-i="' + idx + '" aria-label="移除" title="移除">×</button>'
      : '';
    return '<span class="' + cls + '" title="' + escAttr(name) + '"><span class="chip-n">' + (bad ? '! ' : '') + esc(name) + (hint ? '<em> ' + hint + '</em>' : '') + '</span>' + x + '</span>';
  }
function isDocx(name) { return /\.docx$/i.test(String(name || '')); }
function isPdf(name) { return /\.pdf$/i.test(String(name || '')); }
function isAppFile(name) { return /\.(docx|docm|wps|xlsx|xlsm|xls|pdf)$/i.test(String(name || '')); }
function isEditedOut(name) { return /_修改后\.(docx|docm|wps|xlsx|xlsm|xls)$/i.test(String(name || '')); }
function opExtKind(name) {
  var n = String(name || '');
  if (/\.(jpe?g|png|webp|gif|tiff?|bmp)$/i.test(n)) return 'image';
  if (/\.(xlsx|xlsm|xls|csv)$/i.test(n)) return 'excel';
  if (/\.(docx|docm|wps)$/i.test(n)) return 'word';
  if (/\.(txt|md)$/i.test(n)) return 'text';
  if (/\.(m4a|mp3|wav|aac|ogg|flac|amr|wma|webm)$/i.test(n)) return 'audio';
  if (/\.pdf$/i.test(n)) return 'pdf';
  return '';
}
function isOpFile(name) { return !!opExtKind(name); }
function auditAppFiles(fileList) {
  var good = [], badNames = [];
  fileList.forEach(function (f) {
    if (isAppFile(f.name)) {
      good.push(f);
    } else {
      badNames.push(f.name + '（非 Word / Excel / PDF）');
    }
  });
  return { good: good, badNames: badNames };
}

var pickedApps = [];
var pickedOps = [];
function fileKey(f) {
  return [f.name, f.size, f.lastModified].join('\t');
}
function mergeFiles(store, incoming) {
  var seen = {};
  store.forEach(function (f) { seen[fileKey(f)] = true; });
  incoming.forEach(function (f) {
    var k = fileKey(f);
    if (!seen[k]) { seen[k] = true; store.push(f); }
  });
  return store;
}
function renderAppChips() {
  var el = $('appName');
  if (!el) return;
  el.innerHTML = pickedApps.map(function (f, i) {
    var bad = !isAppFile(f.name);
    var hint = bad ? '非 Word/Excel/PDF' : (isPdf(f.name) ? 'PDF·扫描件OCR后套模板' : '');
    return chip(f.name, bad, hint, 'app', i);
  }).join('');
}
function renderOpChips() {
  var el = $('opNames');
  if (!el) return;
  el.innerHTML = pickedOps.map(function (f, i) {
    var k = opExtKind(f.name);
    var hint = !k ? '不支持' : (k === 'image' ? '图片·Gemini识字' : (k === 'audio' ? '录音·Gemini转写' : (k === 'excel' ? 'Excel' : (k === 'pdf' ? 'PDF·有文字层抽文本/扫描件OCR' : ''))));
    return chip(f.name, !k, hint, 'op', i);
  }).join('');
}
function clearPicked() {
  pickedApps = [];
  pickedOps = [];
  if ($('appFile')) $('appFile').value = '';
  if ($('opFiles')) $('opFiles').value = '';
  renderAppChips();
  renderOpChips();
}

/* ---------- list ---------- */

/* ---------- 极简 Markdown 渲染（标题/表格/引用/列表/加粗/代码/hr） ---------- */
function escHtml(s) { return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
function inlineMd(s) {
  return escHtml(s)
    .replace(/\`([^\`]+)\`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
}
function isMdTableLine(s) {
  return /^\s*\|/.test(s) || /^\s*:?-{2,}[\s:|]*\|[\s:|-]*$/.test(s);
}
function isMdBreak(s) {
  return isMdTableLine(s) || /^(#{1,4})\s+/.test(s) || /^\s*---+\s*$/.test(s) ||
    /^\s*&gt;|^\s*>/.test(s) || /^\s*[-*]\s+/.test(s) || /^\s*\d+\.\s+/.test(s);
}
function renderMarkdown(md) {
  var lines = String(md || '').split('\n');
  var html = '', i = 0, inTable = false, tableRows = [];
  function flushTable() {
    if (!inTable) return;
    // 第一行为表头；分隔行(---)剔除
    var body = tableRows.filter(function (r) { return !/^\s*\|?\s*:?-{2,}[\s:\-|]*$/.test(r); });
    if (body.length) {
      var cellsOf = function (r) { return r.replace(/^\s*\|/, '').replace(/\|\s*$/, '').split('|'); };
      var head = cellsOf(body[0]);
      html += '<table><thead><tr>';
      head.forEach(function (c) { html += '<th>' + inlineMd(c.trim()) + '</th>'; });
      html += '</tr></thead><tbody>';
      for (var k = 1; k < body.length; k++) {
        var cs = cellsOf(body[k]);
        html += '<tr>';
        head.forEach(function (_, ci) { html += '<td>' + inlineMd((cs[ci] || '').trim()) + '</td>'; });
        html += '</tr>';
      }
      html += '</tbody></table>';
    }
    tableRows = []; inTable = false;
  }
  while (i < lines.length) {
    var line = lines[i];
    var start = i;
    if (isMdTableLine(line)) { inTable = true; tableRows.push(line); i++; continue; }
    flushTable();
    var mH = line.match(/^(#{1,4})\s+(.*)$/);
    if (mH) { var lv = mH[1].length; html += '<h' + lv + '>' + inlineMd(mH[2]) + '</h' + lv + '>'; i++; continue; }
    if (/^\s*---+\s*$/.test(line)) { html += '<hr>'; i++; continue; }
    if (/^\s*&gt;|^\s*>/.test(line)) {
      var qs = [];
      while (i < lines.length && /^\s*&gt;|^\s*>/.test(lines[i])) { qs.push(lines[i].replace(/^\s*&gt;?\s?/, '')); i++; }
      html += '<blockquote><p>' + qs.map(inlineMd).join('<br>') + '</p></blockquote>';
      continue;
    }
    if (/^\s*[-*]\s+/.test(line)) {
      html += '<ul>';
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        html += '<li>' + inlineMd(lines[i].replace(/^\s*[-*]\s+/, '')) + '</li>'; i++;
      }
      html += '</ul>';
      continue;
    }
    if (/^\s*\d+\.\s+/.test(line)) {
      html += '<ol>';
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        html += '<li>' + inlineMd(lines[i].replace(/^\s*\d+\.\s+/, '')) + '</li>'; i++;
      }
      html += '</ol>';
      continue;
    }
    if (line.trim() === '') { i++; continue; }
    var para = [];
    while (i < lines.length && lines[i].trim() !== '' && !isMdBreak(lines[i])) {
      para.push(inlineMd(lines[i])); i++;
    }
    if (para.length) html += '<p>' + para.join('<br>') + '</p>';
    else if (i === start) { html += '<p>' + inlineMd(line) + '</p>'; i++; }
  }
  flushTable();
  return html;
}

function statusText(s) {
  return {
    queued: '排队中', preparing: '预处理', running: 'Agent 执行中', planned: '待人工确认',
    done: '已完成', failed: '失败', extracting: '提取中', matching: '配对中',
    arbitrating: '仲裁中', ready: '待确认配对', started: '执行中'
  }[s] || s;
}
function parseStamp(s) {
  var m = String(s || '').match(/(\d{4})\D(\d{1,2})\D(\d{1,2})\D(\d{1,2})\D(\d{1,2})\D(\d{1,2})/);
  if (!m) return 0;
  return new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]).getTime();
}
function formatElapsed(ms) {
  if (!(ms >= 0)) ms = 0;
  var sec = Math.floor(ms / 1000);
  var h = Math.floor(sec / 3600);
  var m = Math.floor((sec % 3600) / 60);
  var s = sec % 60;
  function z(n) { return (n < 10 ? '0' : '') + n; }
  if (h > 0) return h + ':' + z(m) + ':' + z(s);
  return z(m) + ':' + z(s);
}
function runElapsed(since) {
  var t0 = parseStamp(since);
  if (!t0) return '';
  return formatElapsed(Date.now() - t0);
}
function runSinceOf(t) {
  if (!t) return '';
  return t.runningSince || t.startedAt || '';
}
function statusLabel(s, since) {
  var base = statusText(s);
  if (s !== 'running') return base;
  var el = runElapsed(since);
  return el ? (base + ' ' + el) : base;
}
function createdKey(s) {
  var m = String(s || '').match(/(\d+)\D+(\d+)\D+(\d+)(?:\D+(\d+)\D+(\d+)\D+(\d+))?/);
  if (!m) return '';
  function p(x, n) { x = String(x || '0'); while (x.length < n) x = '0' + x; return x; }
  return p(m[1], 4) + p(m[2], 2) + p(m[3], 2) + p(m[4], 2) + p(m[5], 2) + p(m[6], 2);
}
function aggregateStatus(list) {
  var st = (list || []).map(function (t) { return t.status; });
  if (st.some(function (s) { return s === 'running' || s === 'queued' || s === 'preparing'; })) return 'running';
  if (st.some(function (s) { return s === 'planned'; })) return 'planned';
  if (st.length && st.every(function (s) { return s === 'done'; })) return 'done';
  if (st.length && st.every(function (s) { return s === 'failed'; })) return 'failed';
  if (st.some(function (s) { return s === 'failed'; })) return 'failed';
  return st[0] || 'queued';
}
function asSib(t) {
  return {
    id: t.id,
    status: t.status,
    appName: (typeof t.app === 'string' ? t.app : (t.app && t.app.name) || t.appName || ''),
    mode: formModeOf(t),
    runningSince: runSinceOf(t)
  };
}
function formModeOf(t) {
  if (!t) return '';
  var m = String(t.mode || (t.app && t.app.mode) || '').toUpperCase();
  return (m === 'QM' || m === 'HJ') ? m : '';
}
function modeBadge(mode) {
  var m = String(mode || '').toUpperCase();
  if (m !== 'QM' && m !== 'HJ') return '';
  return '<span class="mode-tag mode-' + m + '">' + m + '</span>';
}
function modeBadges(modes) {
  var seen = {}, html = '';
  (modes || []).forEach(function (m) {
    m = String(m || '').toUpperCase();
    if ((m === 'QM' || m === 'HJ') && !seen[m]) {
      seen[m] = true;
      html += modeBadge(m);
    }
  });
  return html;
}
function rowKey(row) {
  if (row.batchId) return 'b:' + row.batchId;
  return 't:' + (row.id || '');
}
function booksOf(row) {
  if (row && row.books && row.books.length) return row.books;
  if (row && row.sibs && row.sibs.length) return row.sibs.map(asSib);
  if (row && row.kind === 'task') return [{ id: row.id, appName: row.name, status: row.status, mode: row.mode || '' }];
  return [];
}
function paintNameCell(tr, row) {
  var td = tr.querySelector('.col-name');
  if (!td) return;
  var open = !!(row.count > 1 && listExpanded[rowKey(row)]);
  var books = booksOf(row);
  var extra = '';
  if (row.count > 1) {
    extra = '<button type="button" class="tcount tcount-btn" title="展开查看全部申报书">' + row.count + ' 本 ' + (open ? '▴' : '▾') + '</button>';
  }
  var lis = '';
  if (row.count > 1) {
    lis = '<ul class="tbooks' + (open ? '' : ' hidden') + '">';
    books.forEach(function (b, i) {
      lis += '<li data-i="' + i + '">' + modeBadge(b.mode) + '<span class="tbook-name" title="' + escAttr(b.appName || '') + '">' + esc(b.appName || '未命名') + '</span>';
      if (b.status) lis += statusBadgeHtml(b.status, b.status === 'running' ? (b.runningSince || '') : '');
      lis += '</li>';
    });
    lis += '</ul>';
  }
  var rowModes = (row.modes && row.modes.length) ? row.modes : (books.map(function (b) { return b.mode; }).concat([row.mode]));
  td.innerHTML = '<div class="namecell' + (open ? ' open' : '') + '">' + modeBadges(rowModes) + '<span class="tname" title="' + escAttr(row.title || row.name || '') + '">' + esc(row.name || '') + '</span>' + extra + lis + '</div>';
  var btn = td.querySelector('.tcount-btn');
  var tname = td.querySelector('.tname');
  function toggle(ev) {
    if (ev) ev.stopPropagation();
    if (!row || row.count < 2) return;
    var k = rowKey(row);
    listExpanded[k] = !listExpanded[k];
    paintNameCell(tr, tr._row || row);
  }
  if (btn) btn.onclick = toggle;
  if (tname && row.count > 1) {
    tname.style.cursor = 'pointer';
    tname.onclick = toggle;
  }
  var ul = td.querySelector('.tbooks');
  if (ul) {
    ul.onclick = function (ev) {
      ev.stopPropagation();
      var li = ev.target.closest ? ev.target.closest('li') : null;
      if (!li) return;
      openBookFromRow(tr._row || row, parseInt(li.getAttribute('data-i'), 10));
    };
  }
}
function openBookFromRow(row, i) {
  if (!row) return;
  if (row.kind === 'batch-pending') {
    currentSiblings = null; currentPage = 0;
    $('detailCard').classList.add('hidden');
    pollBatch(row.batchId);
    return;
  }
  var books = booksOf(row);
  var idx = isFinite(i) ? i : 0;
  if (idx < 0 || idx >= books.length) idx = 0;
  if (row.kind === 'batch' && books.length) {
    currentSiblings = books.map(asSib);
    currentPage = idx;
    var hit = books[idx] || books[0];
    if (hit && hit.id) showDetail(hit.id);
    return;
  }
  currentSiblings = null; currentPage = 0;
  updatePager();
  if (row.id) showDetail(row.id);
}
function failedIdsOf(row) {
  if (!row) return [];
  if (row.kind === 'task' && row.status === 'failed' && row.id) return [row.id];
  var sibs = row.sibs || row.books || [];
  return sibs.filter(function (t) { return t && t.id && t.status === 'failed'; }).map(function (t) { return t.id; });
}
function actHtml(row) {
  var h = '<button type="button" class="mini" data-act="view">查看</button>';
  var n = failedIdsOf(row).length;
  if (n) h += '<button type="button" class="mini" data-act="retry">' + (n > 1 ? '重试失败 ' + n + ' 本' : '重试') + '</button>';
  return h;
}
function bindRowAct(tr) {
  var cell = tr.querySelector('.col-act');
  if (!cell) return;
  cell.onclick = function (ev) {
    var btn = ev.target.closest ? ev.target.closest('button') : null;
    if (!btn) return;
    ev.preventDefault();
    ev.stopPropagation();
    var row = tr._row;
    if (btn.getAttribute('data-act') === 'retry') {
      var ids = failedIdsOf(row);
      if (!ids.length) return;
      if (!confirm(ids.length > 1 ? ('将重试 ' + ids.length + ' 本失败的申报书，确定？') : '将重新跑一遍该任务，确定？')) return;
      btn.disabled = true;
      Promise.all(ids.map(function (id) { return retryTask(id); }))
        .catch(function (e) { alert(e.message || String(e)); })
        .finally(function () { btn.disabled = false; refreshList(); });
      return;
    }
    openListRow(row);
  };
}
function taskOrigin(t) {
  if (!t) return '人工提交';
  var wecom = t.wecom && typeof t.wecom === 'object' ? t.wecom : {};
  var name = String(t.wecomSession || wecom.sessionName || '').trim();
  if (name) return name;
  var src = String(t.source || '');
  if (src === 'wecom' || src === 'wecom-watch') return '会话';
  var apiName = String(t.apiKeyName || '').trim();
  if (!apiName) {
    var actor = String(t.apiActor || '');
    if (/^API:/i.test(actor)) apiName = actor.replace(/^API:/i, '').trim();
  }
  if (src === 'openapi' || t.apiKeyId || apiName) return apiName || '开放API';
  return '人工提交';
}
function taskOriginDetail(t) {
  var origin = taskOrigin(t);
  if (origin !== '人工提交') return origin;
  var who = String((t && t.ownerName) || '').trim();
  return who ? (origin + ' · ' + who) : origin;
}
function rowOrigin(row) {
  var tasks = (row && row.sibs) || [];
  if (!tasks.length) return taskOrigin(row && row.task);
  var labels = [];
  tasks.forEach(function (t) {
    var lab = taskOrigin(t);
    if (labels.indexOf(lab) < 0) labels.push(lab);
  });
  return labels.join('、') || '人工提交';
}
function rowRunSince(row) {
  if (!row || row.status !== 'running') return '';
  var best = '';
  (row.sibs || []).forEach(function (t) {
    if (!t || t.status !== 'running') return;
    var s = runSinceOf(t);
    if (s && (!best || s < best)) best = s;
  });
  if (best) return best;
  return runSinceOf(row.task);
}
function statusBadgeHtml(status, since) {
  var label = statusLabel(status, since);
  if (status === 'running' && since) {
    return '<span class="badge st-running" data-run-since="' + escAttr(since) + '" data-run-base="' + escAttr(statusText(status)) + '">' + esc(label) + '</span>';
  }
  return '<span class="badge st-' + escAttr(status) + '">' + esc(label) + '</span>';
}
function syncRunBadge(el, status, since) {
  if (!el) return;
  var label = statusLabel(status, since);
  var cls = 'badge st-' + (status || '');
  if (el.className !== cls) el.className = cls;
  if (status === 'running' && since) {
    el.setAttribute('data-run-since', since);
    el.setAttribute('data-run-base', statusText(status));
  } else {
    el.removeAttribute('data-run-since');
    el.removeAttribute('data-run-base');
  }
  if (el.textContent !== label) el.textContent = label;
}
function renderRow(row, tb) {
  var tr = document.createElement('tr');
  tr.setAttribute('data-key', rowKey(row));
  tr._row = row;
  var origin = rowOrigin(row);
  tr.innerHTML =
    '<td class="col-time">' + esc(row.createdAt) + '</td>' +
    '<td class="col-name"></td>' +
    '<td class="col-src" title="' + escAttr(origin) + '">' + esc(origin) + '</td>' +
    '<td class="col-st">' + statusBadgeHtml(row.status, rowRunSince(row)) + '</td>' +
    '<td class="col-act">' + actHtml(row) + '</td>';
  paintNameCell(tr, row);
  bindRowAct(tr);
  if (tb) tb.appendChild(tr);
  return tr;
}
function updateRow(tr, row) {
  tr._row = row;
  tr.setAttribute('data-key', rowKey(row));
  var timeTd = tr.querySelector('.col-time');
  var at = String(row.createdAt || '');
  if (timeTd && timeTd.textContent !== at) timeTd.textContent = at;
  paintNameCell(tr, row);
  var srcTd = tr.querySelector('.col-src');
  if (srcTd) {
    var origin = rowOrigin(row);
    if (srcTd.textContent !== origin) srcTd.textContent = origin;
    srcTd.title = origin;
  }
  syncRunBadge(tr.querySelector('.col-st .badge'), row.status, rowRunSince(row));
  var act = tr.querySelector('.col-act');
  var html = actHtml(row);
  if (act && act.innerHTML !== html) {
    act.innerHTML = html;
    bindRowAct(tr);
  }
}
function patchList(tb, rows) {
  var existing = {};
  Array.prototype.forEach.call(tb.querySelectorAll('tr'), function (tr) {
    existing[tr.getAttribute('data-key') || ''] = tr;
  });
  var used = {};
  var ordered = [];
  rows.forEach(function (row) {
    var key = rowKey(row);
    used[key] = true;
    var tr = existing[key];
    if (tr) updateRow(tr, row);
    else tr = renderRow(row, null);
    ordered.push(tr);
  });
  Object.keys(existing).forEach(function (k) {
    if (!used[k] && existing[k] && existing[k].parentNode) existing[k].parentNode.removeChild(existing[k]);
  });
  ordered.forEach(function (tr, i) {
    if (tb.children[i] !== tr) tb.insertBefore(tr, tb.children[i] || null);
  });
}
function openListRow(row) {
  if (row.kind === 'batch-pending') {
    currentSiblings = null; currentPage = 0;
    $('detailCard').classList.add('hidden');
    pollBatch(row.batchId);
    return;
  }
  if (row.kind === 'batch' && row.sibs && row.sibs.length) {
    currentSiblings = row.sibs.map(asSib);
    currentPage = 0;
    showDetail(currentSiblings[0].id);
    return;
  }
  currentSiblings = null; currentPage = 0;
  updatePager();
  showDetail(row.id);
}
function buildListRows(tasks, batches) {
  var rows = [];
  var grouped = {};
  var usedTask = {};
  (tasks || []).forEach(function (t) {
    if (t.batchId) {
      if (!grouped[t.batchId]) grouped[t.batchId] = [];
      grouped[t.batchId].push(t);
    }
  });
  (batches || []).forEach(function (b) {
    var ids = b.taskIds || [];
    if (b.status === 'started' && ids.length && !(grouped[b.id] && grouped[b.id].length)) {
      grouped[b.id] = ids.map(function (id) {
        return (tasks || []).filter(function (t) { return t.id === id; })[0];
      }).filter(Boolean);
    }
  });
  (batches || []).forEach(function (b) {
    if (grouped[b.id] && grouped[b.id].length) return;
    var apps = b.apps || [];
    var kinds = b.appKinds || {};
    rows.push({
      kind: 'batch-pending',
      createdAt: b.createdAt,
      status: b.status,
      name: apps[0] || '批次',
      title: apps.join('、'),
      count: apps.length,
      books: apps.map(function (n) { return { id: '', appName: n, status: b.status, mode: kinds[n] || '' }; }),
      modes: apps.map(function (n) { return kinds[n] || ''; }),
      batchId: b.id,
      task: null
    });
  });
  Object.keys(grouped).forEach(function (bid) {
    var sibs = grouped[bid].slice().sort(function (a, b) {
      return createdKey(a.createdAt) < createdKey(b.createdAt) ? -1 : 1;
    });
    if (!sibs.length) return;
    sibs.forEach(function (t) { usedTask[t.id] = true; });
    var newest = sibs[0].createdAt;
    sibs.forEach(function (t) { if (createdKey(t.createdAt) > createdKey(newest)) newest = t.createdAt; });
    var first = sibs[0];
    rows.push({
      kind: 'batch',
      createdAt: newest,
      status: aggregateStatus(sibs),
      name: (first.app && first.app.name) || '',
      title: sibs.map(function (x) { return x.app && x.app.name; }).join('、'),
      count: sibs.length,
      books: sibs.map(asSib),
      modes: sibs.map(formModeOf),
      sibs: sibs,
      batchId: bid,
      id: first.id
    });
  });
  (tasks || []).forEach(function (t) {
    if (usedTask[t.id]) return;
    rows.push({
      kind: 'task',
      createdAt: t.createdAt,
      status: t.status,
      name: t.app && t.app.name,
      title: t.app && t.app.name,
      count: 1,
      mode: formModeOf(t),
      modes: [formModeOf(t)],
      id: t.id,
      task: t
    });
  });
  rows.sort(function (a, b) { return createdKey(a.createdAt) > createdKey(b.createdAt) ? -1 : 1; });
  return rows;
}
var LIST_PAGE_SIZE = 17;
var listPage = 1;
var listRowsCache = [];
function renderListPage() {
  var n = listRowsCache.length;
  var pages = Math.max(1, Math.ceil(n / LIST_PAGE_SIZE) || 1);
  if (listPage > pages) listPage = pages;
  if (listPage < 1) listPage = 1;
  var start = (listPage - 1) * LIST_PAGE_SIZE;
  var slice = listRowsCache.slice(start, start + LIST_PAGE_SIZE);
  var tb = $('taskTable').querySelector('tbody');
  $('emptyHint').style.display = n ? 'none' : 'block';
  patchList(tb, slice);
  syncSiblingsFromList();
  var pager = $('listPager');
  var info = $('listPageInfo');
  var prev = $('listPagePrev');
  var next = $('listPageNext');
  if (pager) pager.classList.toggle('hidden', n <= LIST_PAGE_SIZE);
  if (info) info.textContent = '第 ' + listPage + ' / ' + pages + ' 页 · 共 ' + n + ' 条';
  if (prev) prev.disabled = listPage <= 1;
  if (next) next.disabled = listPage >= pages;
  var pill = $('listCount');
  if (pill) {
    if (n) { pill.textContent = n + ' 条'; pill.classList.remove('hidden'); }
    else { pill.textContent = ''; pill.classList.add('hidden'); }
  }
}
function refreshList() {
  Promise.all([
    fetch('/api/tasks').then(function (r) { return r.json(); }),
    fetch('/api/batches').then(function (r) { return r.json(); }).catch(function () { return { batches: [] }; })
  ]).then(function (pair) {
    listRowsCache = buildListRows((pair[0] && pair[0].tasks) || [], (pair[1] && pair[1].batches) || []);
    renderListPage();
  });
}

/* ---------- detail ---------- */
var STEPS = [
  { key: 'queued',    label: '排队' },
  { key: 'preparing', label: '预处理' },
  { key: 'running',   label: '生成计划' },
  { key: 'planned',   label: '人工确认' },
  { key: 'apply',     label: '写入文件' },
];
function renderStepper(status) {
  var idxMap = { queued: 0, preparing: 1, running: 2, planned: 3, done: 4 };
  var idx = idxMap[status];
  var html = '';
  for (var i = 0; i < STEPS.length; i++) {
    var cls = 'step';
    if (status === 'failed') {
      if (i <= 2) cls += ' done';
      else if (i === 3) cls += ' failed';
    } else if (status === 'done') {
      cls += ' done';
    } else if (i < idx) {
      cls += ' done';
    } else if (i === idx) {
      cls += (status === 'planned' ? ' active warn' : ' active');
    }
    html += '<div class="' + cls + '"><span class="ball">' + (cls.indexOf('done') >= 0 ? '✓' : i + 1) + '</span>' + STEPS[i].label + '</div>';
    if (i < STEPS.length - 1) html += '<div class="step-line"></div>';
  }
  $('stepper').innerHTML = html;
}
function lnClass(msg) {
  msg = String(msg || '');
  if (/(失败|跳过|警告|未命中|丢弃|超长|未达标|未检出|中断|不可用)/.test(msg)) return 'ln-warn';
  if (/(完成|就绪|已改|已生成|返回 \d+|确认写入|确认人)/.test(msg)) return 'ln-ok';
  if (/(同时提交|直连模式|开始按章)/.test(msg)) return 'ln-go';
  if (/(检索|提取|分类|仲裁)/.test(msg)) return 'ln-tool';
  return '';
}
function renderDetail(t) {
  if (currentSiblings) {
    currentSiblings.forEach(function (s) { if (s.id === t.id) { s.status = t.status; if (t.app && t.app.name) s.appName = t.app.name; if (formModeOf(t)) s.mode = formModeOf(t); } });
    var idx = -1;
    currentSiblings.forEach(function (s, i) { if (s.id === t.id) idx = i; });
    if (idx >= 0) currentPage = idx;
    updatePager();
  }
  renderStepper(t.status);
  $('detailId').textContent = t.id;
  var warnLine = t.applyWarning ? '<br>警告：<span style="color:#b26a00">' + esc(t.applyWarning) + '</span>' : '';
  var errLine = t.error ? '<br>错误：<span style="color:#c5221f">' + esc(t.error) + '</span>' : '';
  var retryLine = t.status === 'failed'
    ? '　<button type="button" class="mini" id="retryTaskBtn">重试</button><span id="retryErr" class="err"></span>'
    : '';
  var runSince = (t.status === 'running') ? runSinceOf(t) : '';
  var stHtml = runSince
    ? '<b data-run-since="' + escAttr(runSince) + '" data-run-base="' + escAttr(statusText('running')) + '">' + esc(statusLabel('running', runSince)) + '</b>'
    : '<b>' + esc(statusText(t.status)) + '</b>';
  $('detailMeta').innerHTML =
    '状态：' + stHtml + '　·　创建：' + t.createdAt +
    (t.model ? '　·　模型：' + esc(t.modelLabel || t.model) : '') +
    (taskOrigin(t) === '人工提交' && t.ownerName ? '　·　来源：' + esc(taskOriginDetail(t)) : '') +
    (t.appliedBy ? '　·　修改人：' + esc(t.appliedBy) : '') +
    (t.appliedAt ? '　·　确认写入：' + esc(t.appliedAt) : '') +
    (t.finishedAt ? '　·　结束：' + t.finishedAt : '') + warnLine + errLine + retryLine;
  var retryBtn = $('retryTaskBtn');
  if (retryBtn) {
    retryBtn.onclick = function () {
      var errEl = $('retryErr');
      if (errEl) errEl.textContent = '';
      retryTask(t.id, retryBtn).catch(function (e) {
        if (errEl) errEl.textContent = e.message || String(e);
      });
    };
  }

  renderPlanSection(t);
  var box = $('logBox');
  var atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 40;
  var html = '';
  (t.log || []).forEach(function (l) {
    html += '<div class="ln ' + lnClass(l.msg) + '"><span class="ln-time">[' + l.t + ']</span>' + esc(l.msg) + '</div>';
  });
  box.innerHTML = html || '<div class="ln">等待事件…</div>';
  if (atBottom) box.scrollTop = box.scrollHeight;

  var shown = (t.deliverables && t.deliverables.length) ? t.deliverables : (t.outputs || []);
  var ul = $('outList');
  ul.innerHTML = '';
  renderDoneAttachments(t);
  shown.forEach(function (o) {
    var ic = '';
    var li = document.createElement('li');
    li.innerHTML =
      '<span class="fic">' + ic + '</span>' +
      '<span class="fi"><span class="fn" title="' + escAttr(o.name) + '">' + esc(o.name) + '</span>' +
      '<span class="fs">' + Math.round(o.size / 1024) + ' KB' + (o.verify ? ' · ' + esc(o.verify) : '') + '</span></span>' +
      '<a class="dl" href="/api/tasks/' + t.id + '/files?dir=output&name=' + encodeURIComponent(o.name) + '">下载</a>';
    ul.appendChild(li);
  });
  if (!shown.length) ul.innerHTML = '<li style="border:none;background:none;padding-left:0;color:#98a1b3;font-size:13px">暂无产出</li>';
  var tf = t.talentAppFile || {};
  if (tf.id && tf.version) {
    var liTf = document.createElement('li');
    liTf.style.border = 'none';
    liTf.style.background = 'none';
    liTf.style.paddingLeft = '0';
    liTf.innerHTML = '<span class="fs">人才库字段 JSON ' + esc(tf.attachId || '') + ' · ' + esc(tf.version) +
      '</span> <a class="dl" href="/api/talent-files/' + encodeURIComponent(tf.id) + '/file">下载 JSON</a>';
    ul.appendChild(liTf);
  }

  var reportMd = shown.find(function (o) { return o.name === '修改对照表.md' || (o.name.indexOf('对照表') >= 0 && /\.md$/i.test(o.name)); });
  var reportDocx = shown.find(function (o) { return /对照表\.docx$/i.test(o.name) && o.name.indexOf('_修改后') < 0; });
  var docxLink = $('reportDocx');
  if ((reportMd || reportDocx) && (t.status === 'done' || t.status === 'failed')) {
    $('reportHead').classList.remove('hidden');
    if (docxLink) {
      if (reportDocx) {
        docxLink.classList.remove('hidden');
        docxLink.href = '/api/tasks/' + t.id + '/files?dir=output&name=' + encodeURIComponent(reportDocx.name);
      } else {
        docxLink.classList.add('hidden');
        docxLink.removeAttribute('href');
      }
    }
    if (reportMd) {
      $('reportBox').classList.remove('hidden');
      fetch('/api/tasks/' + t.id + '/files?dir=output&name=' + encodeURIComponent(reportMd.name))
        .then(function (r) { return r.text(); })
        .then(function (txt) {
          var key = 'md:' + txt.length + ':' + (t.status || '');
          if ($('reportBox').getAttribute('data-key') !== key) {
            $('reportBox').setAttribute('data-key', key);
            $('reportBox').innerHTML = renderMarkdown(txt);
          }
        });
    } else {
      $('reportBox').classList.add('hidden');
    }
  } else {
    $('reportHead').classList.add('hidden');
    $('reportBox').classList.add('hidden');
    if (docxLink) docxLink.classList.add('hidden');
  }
  if (t.status === 'done' || t.status === 'failed') {
    refreshList();
    var keep = currentSiblings && currentSiblings.some(function (s) { return s.status !== 'done' && s.status !== 'failed'; });
    if (!keep) { clearInterval(pollTimer); pollTimer = null; }
  }
}
function resetPlanView() {
  var pe = document.getElementById('planEditor');
  if (pe) { pe.setAttribute('data-tid', ''); pe.innerHTML = ''; pe.classList.add('hidden'); }
  curPlanTaskId = null;
  planFetchInFlight = null;
  var rb = $('reportBox');
  if (rb) rb.setAttribute('data-key', '');
}
function updatePager() {
  var el = $('bookPager');
  if (!el) return;
  if (!currentSiblings || currentSiblings.length < 2) {
    el.classList.add('hidden');
    return;
  }
  el.classList.remove('hidden');
  var i = currentPage;
  var s = currentSiblings[i] || {};
  var titleEl = $('pageTitle');
  titleEl.innerHTML = modeBadge(s.mode) + '<span>' + esc(s.appName || s.id || '') + '</span>';
  $('pageInfo').textContent = '第 ' + (i + 1) + ' / ' + currentSiblings.length + ' 本　' + statusText(s.status);
  $('pagePrev').disabled = i <= 0;
  $('pageNext').disabled = i >= currentSiblings.length - 1;
}
function switchBook(i) {
  if (!currentSiblings || i < 0 || i >= currentSiblings.length) return;
  if (currentSiblings[i].id === currentDetail) { currentPage = i; updatePager(); return; }
  currentPage = i;
  resetPlanView();
  showDetail(currentSiblings[i].id, false);
}
function syncSiblingsFromList() {
  if (!currentDetail) return;
  if (currentSiblings && currentSiblings.some(function (s) { return String(s.id) === String(currentDetail); })) {
    updatePager();
    return;
  }
  (listRowsCache || []).forEach(function (row) {
    if (!row || row.kind !== 'batch' || !row.sibs) return;
    var idx = -1;
    row.sibs.forEach(function (s, i) { if (s && String(s.id) === String(currentDetail)) idx = i; });
    if (idx < 0) return;
    currentSiblings = row.sibs.map(asSib);
    currentPage = idx;
    updatePager();
  });
}
function showDetail(id, scroll, fromUrl) {
  if (!id || !validTaskId(id)) return;
  currentDetail = id;
  syncTaskUrl(id, fromUrl ? 'replace' : 'push');
  $('matchCard').classList.add('hidden');
  $('detailCard').classList.remove('hidden');
  updatePager();
  if (pollTimer) clearInterval(pollTimer);
  pollDetail();
  pollTimer = setInterval(pollDetail, 1500);
  if (scroll !== false) $('detailCard').scrollIntoView({ behavior: 'smooth', block: 'start' });
}
function hideDetail(fromUrl) {
  $('detailCard').classList.add('hidden');
  currentDetail = null;
  currentSiblings = null;
  currentPage = 0;
  updatePager();
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  if (!fromUrl) syncTaskUrl('', 'push');
}
var failStreak = 0;
function pollDetail() {
  if (!currentDetail) return;
  fetch('/api/tasks/' + currentDetail).then(readJson).then(function (t) {
    failStreak = 0;
    try { renderDetail(t); } catch (err) { console.error(err); }
  }).catch(function () {
    failStreak++;
    if (failStreak === 6) {
      var m = document.getElementById('detailMeta');
      if (m) m.innerHTML = '<span style="color:#c5221f;font-weight:700">服务无响应</span> —— 请确认 start.cmd 窗口是否还开着（关闭窗口＝停止服务）；恢复后本页会自动继续。';
    }
  });
}

/* ---------- events ---------- */
$('submitBtn').onclick = function () {
  var errEl = $('formErr'); errEl.textContent = '';
  var rawApps = pickedApps.slice();
  var audit = auditAppFiles(rawApps);
  if (audit.badNames.length) { errEl.textContent = '申报书栏存在无效选择：' + audit.badNames.join('；'); return; }
  var appFs = audit.good;
  var opFs = pickedOps.slice();
  if (!appFs.length) { errEl.textContent = '请选择申报书 Word / Excel 或 PDF'; return; }
  var badOps = opFs.filter(function (f) { return !isOpFile(f.name); }).map(function (f) { return f.name; });
  if (badOps.length) { errEl.textContent = '意见栏存在不支持的类型：' + badOps.join('；'); return; }
  var multi = appFs.length > 1;
  $('submitBtn').disabled = true; $('submitBtn').textContent = '上传中…';
  var reads = appFs.map(fileToB64).concat(opFs.map(fileToB64));
  Promise.all(reads).then(function (all) {
    var apps = appFs.map(function (f, i) { return { name: f.name, dataB64: all[i] }; });
    var opinions = opFs.map(function (f, i) { return { name: f.name, dataB64: all[appFs.length + i] }; });
    var body = { engine: 'api', model: ($('engine') && $('engine').value) || '' };
    if (!multi) {
      body.app = apps[0]; body.opinions = opinions;
      return fetch('/api/tasks', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    }
    body.apps = apps; body.opinions = opinions;
    return fetch('/api/batches', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  }).then(readJson).then(function (res) {
    clearPicked();
    refreshList();
    if (multi) {
      currentSiblings = null; currentPage = 0;
      pollBatch(res.id);
      $('matchCard').scrollIntoView({ behavior: 'smooth', block: 'start' });
    } else {
      currentSiblings = null; currentPage = 0;
      showDetail(res.id);
    }
  }).catch(function (e) {
    errEl.textContent = '提交失败: ' + e;
  }).finally(function () {
    $('submitBtn').disabled = false; $('submitBtn').textContent = '提交任务';
  });
};
function resetForm() {
  clearPicked();
}
function hideSharedMatch() {
  var h = $('sharedHead'); if (h) h.classList.add('hidden');
  var l = $('sharedList'); if (l) l.innerHTML = '';
}
function pollBatch(id) {
  currentBatch = id;
  $('matchCard').classList.remove('hidden');
  if (currentDetail) hideDetail();
  else $('detailCard').classList.add('hidden');
  $('batchId').textContent = id;
  $('matchErr').textContent = '';
  fetch('/api/batches/' + id).then(readJson).then(renderMatch).catch(function(){});
}
var batchTimer = null;
function scheduleBatch() { if (batchTimer) clearTimeout(batchTimer); batchTimer = setTimeout(function () { batchTimer = null; if (currentBatch && !$('matchCard').classList.contains('hidden')) pollBatch(currentBatch); }, 1800); }

function renderMatch(b) {
  $('matchStats').innerHTML = '状态：<b>' + (b.status === 'started' ? '执行中/已完成' : b.status) + '</b>　·　创建：' + b.createdAt +
    (b.error ? '<br><span style="color:#c5221f">' + esc(b.error) + '</span>' : '');
  if (b.status === 'failed') { hideSharedMatch(); scheduleBatchOff(); return; }
  if (b.status === 'started') {
    hideSharedMatch();
    scheduleBatchOff();
    var sum = b.taskSummaries || [];
    var h = '<div class="mbook"><div class="mbook-h"><span>批次成果（每本书一份修改稿）</span><span class="cnt">' + sum.length + ' 本</span></div><div class="mlist">';
    sum.forEach(function (ts) {
      var badge = '<span class="badge st-' + ts.status + '">' + statusText(ts.status) + '</span>';
      h += '<div class="mrow" style="border-top:none"><span class="mtxt"><b>' + esc(ts.app) + '</b>　' + badge;
      (ts.deliverables || []).forEach(function (o) {
        if (isEditedOut(o.name) || o.name.indexOf('对照表') >= 0 || o.name.indexOf('遗留') >= 0 || o.name.indexOf('任务清单') >= 0) {
          h += ' <a href="/api/tasks/' + ts.id + '/files?dir=output&name=' + encodeURIComponent(o.name) + '" style="color:#1462ae">' + esc(o.name) + '</a>';
        }
      });
      h += '</span></div>';
    });
    h += '</div></div>';
    $('matchBooks').innerHTML = h;
    var busy = sum.some(function (s3) { return s3.status !== 'done' && s3.status !== 'failed'; });
    if (busy) scheduleBatch();
    return;
  }
  if (b.status !== 'ready') { $('matchBooks').innerHTML = '<div class="empty">正在提取与匹配…</div>'; hideSharedMatch(); scheduleBatch(); return; }
  scheduleBatchOff();
  var books = (b.match && b.match.books) || [];
  var html = '';
  var totalBlocks = 0;
  var unmatchedBooks = 0;
  books.forEach(function (bk) {
    if (!bk.matched.length) {
      unmatchedBooks++;
      html += '<div class="mbook"><div class="mbook-h"><span>' + esc(bk.file) + '</span><span class="cnt">跳过</span></div><div class="mlist">';
      html += '<div class="mrow" style="border-top:none"><span class="mtxt"><span class="msrc">未匹配到修改意见，将跳过，不使用通用条款、不创建任务</span></span></div></div></div>';
      return;
    }
    totalBlocks += bk.matched.length;
    html += '<div class="mbook"><div class="mbook-h"><span>' + esc(bk.file) + '</span><span class="cnt">' + bk.matched.length + ' 块</span></div><div class="mlist">';
    bk.matched.forEach(function (mm) {
      html += '<label class="mrow"><input type="checkbox" checked data-kind="match" data-file="' + escAttr(bk.file) + '" data-op="' + escAttr(mm.opName) + '" data-idx="' + mm.blockIdx + '">' +
        '<span class="mtxt">' + esc(mm.head) + '<br><span class="msrc">' + esc(mm.opName) + '#' + mm.blockIdx + ' · 证据: ' + esc(mm.evidence) + ' · ' + mm.score + '分</span></span></label>';
    });
    html += '</div></div>';
  });
  if (!totalBlocks && !unmatchedBooks) html = '<div class="empty">没有任何自动配对结果</div>';
  $('matchBooks').innerHTML = html;
  var shared = (b.match && b.match.shared) || [];
  var sh = '';
  shared.forEach(function (sm) {
    sh += '<div class="mbook"><div class="mbook-h"><span>' + esc(sm.head) + '</span><span class="cnt">命中 ' + (sm.books || []).length + ' 本</span></div><div class="mlist">';
    sh += '<div class="mrow" style="border-top:none"><span class="mtxt"><span class="msrc">' + esc(sm.opName) + '#' + sm.blockIdx + ' · ' + esc(sm.excerpt || '') + '</span></span></div>';
    (sm.books || []).forEach(function (fn) {
      sh += '<label class="mrow"><input type="checkbox" checked data-kind="shared" data-file="' + escAttr(fn) + '" data-op="' + escAttr(sm.opName) + '" data-idx="' + sm.blockIdx + '">' +
        '<span class="mtxt">写入　<b>' + esc(fn) + '</b></span></label>';
    });
    sh += '</div></div>';
  });
  $('sharedList').innerHTML = sh;
  if (shared.length) $('sharedHead').classList.remove('hidden');
  else $('sharedHead').classList.add('hidden');
  var unl = $('unmatchedList'); unl.innerHTML = '';
  ((b.match && b.match.unmatched) || []).forEach(function (u) {
    var li = document.createElement('li');
    li.textContent = u.head + '　[' + u.opName + '#' + u.blockIdx + ']';
    unl.appendChild(li);
  });
  $('startBatchBtn').textContent = '开始执行';
  $('startBatchBtn').disabled = false;
}
function scheduleBatchOff() { if (batchTimer) { clearTimeout(batchTimer); batchTimer = null; } }

$('startBatchBtn').onclick = function () {
  var errEl = $('matchErr'); errEl.textContent = '';
  if (!currentBatch) return;
  var picks = [];
  Array.prototype.slice.call(document.querySelectorAll('#matchBooks input[data-kind=match]:checked')).forEach(function (cb) {
    picks.push({ bookFile: cb.getAttribute('data-file'), opName: cb.getAttribute('data-op'), blockIdx: parseInt(cb.getAttribute('data-idx'), 10) });
  });
  var sharedMap = {};
  Array.prototype.slice.call(document.querySelectorAll('#sharedList input[data-kind=shared]:checked')).forEach(function (cb) {
    var k = cb.getAttribute('data-op') + '\t' + cb.getAttribute('data-idx');
    if (!sharedMap[k]) sharedMap[k] = { opName: cb.getAttribute('data-op'), blockIdx: parseInt(cb.getAttribute('data-idx'), 10), books: [] };
    sharedMap[k].books.push(cb.getAttribute('data-file'));
  });
  var shared = Object.keys(sharedMap).map(function (k) { return sharedMap[k]; });
  $('startBatchBtn').disabled = true; $('startBatchBtn').textContent = '创建中…';
  fetch('/api/batches/' + currentBatch + '/start', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ includeGeneric: $('genericToggle').checked, picks: picks, shared: shared }) })
    .then(readJson)
    .then(function (res) {
      refreshList();
      var ids = res.taskIds || [];
      if (!ids.length) { errEl.textContent = '没有可执行的配对任务'; return; }
      fetch('/api/batches/' + currentBatch).then(readJson).then(function (b) {
        var sum = b.taskSummaries || [];
        currentSiblings = (sum.length ? sum : ids.map(function (id) { return { id: id, app: '', status: 'queued' }; })).map(asSib);
        currentPage = 0;
        $('matchCard').classList.add('hidden');
        showDetail(currentSiblings[0].id);
      }).catch(function () {
        currentSiblings = ids.map(function (id) { return { id: id, status: 'queued', appName: '' }; });
        currentPage = 0;
        $('matchCard').classList.add('hidden');
        showDetail(ids[0]);
      });
    })
    .catch(function (e) { errEl.textContent = e.message || String(e); })
    .finally(function () { $('startBatchBtn').disabled = false; $('startBatchBtn').textContent = '开始执行'; });
};

$('appFile').addEventListener('change', function () {
  try {
    mergeFiles(pickedApps, Array.from(this.files || []));
    this.value = '';
    renderAppChips();
  } catch (err) { console.error(err); }
});
$('opFiles').addEventListener('change', function () {
  try {
    mergeFiles(pickedOps, Array.from(this.files || []));
    this.value = '';
    renderOpChips();
  } catch (err) { console.error(err); }
});
function onChipRemove(ev) {
  var btn = ev.target.closest ? ev.target.closest('.chip-x') : null;
  if (!btn) return;
  ev.preventDefault();
  ev.stopPropagation();
  var kind = btn.getAttribute('data-kind');
  var i = parseInt(btn.getAttribute('data-i'), 10);
  if (isNaN(i) || i < 0) return;
  if (kind === 'app') {
    pickedApps.splice(i, 1);
    renderAppChips();
  } else if (kind === 'op') {
    pickedOps.splice(i, 1);
    renderOpChips();
  }
}
$('appName').addEventListener('click', onChipRemove);
$('opNames').addEventListener('click', onChipRemove);
$('closeDetail').onclick = function () { hideDetail(); };
window.addEventListener('popstate', function () {
  var id = taskIdFromLocation();
  if (id) {
    if (String(currentDetail) !== String(id)) resetPlanView();
    if (currentSiblings && !currentSiblings.some(function (s) { return String(s.id) === String(id); })) {
      currentSiblings = null;
      currentPage = 0;
    }
    showDetail(id, false, true);
    return;
  }
  hideDetail(true);
});
$('pagePrev').onclick = function () { switchBook(currentPage - 1); };
$('pageNext').onclick = function () { switchBook(currentPage + 1); };

// 会话过期时全局跳转登录页
(function () {
  var _fetch = window.fetch;
  window.fetch = function () {
    return _fetch.apply(this, arguments).then(function (res) {
      if (res.status === 401 && location.pathname !== '/login' && location.pathname !== '/portal' && location.pathname !== '/register') {
        location.href = loginUrl();
      }
      return res;
    });
  };
})();

function openCredModal(u) {
  var mask = $('credMask');
  if (!mask) return;
  mask.hidden = false;
  var needUser = !u.username || String(u.username).indexOf('_p') === 0;
  var title = $('credTitle');
  if (title) title.textContent = needUser ? '设置本系统账号' : '重新设置密码';
  var hint = $('credHint');
  if (hint) {
    hint.textContent = needUser
      ? '已用协同中心的真实姓名和部门为你开通账号。请设置用户名和密码，以后也可在本系统登录页直接登录。'
      : '管理员已重置你的密码。请设置新密码后再继续使用，不能与临时密码相同。';
  }
  var userRow = $('credUserRow');
  if (userRow) userRow.hidden = !needUser;
  var who = $('credWho');
  if (who) who.textContent = '当前身份：' + (u.realName || '') + (u.department ? ' · ' + u.department : '');
  var msg = $('credMsg');
  if (msg) { msg.className = 'err'; msg.textContent = ''; }
  var save = $('credSaveBtn');
  if (save) save.onclick = function () {
    var username = ($('credUser') && $('credUser').value || '').trim();
    var password = $('credPass') && $('credPass').value || '';
    var confirmPassword = $('credPass2') && $('credPass2').value || '';
    if (msg) msg.textContent = '';
    var body = { password: password, confirmPassword: confirmPassword };
    if (needUser) body.username = username;
    fetch('/api/auth/complete-credentials', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (x) {
        if (!x.ok) {
          if (msg) msg.textContent = (x.j && x.j.detail) || '保存失败';
          return;
        }
        mask.hidden = true;
        if (x.j.user && $('userName')) {
          $('userName').textContent = x.j.user.realName + (x.j.user.department ? ' · ' + x.j.user.department : '');
        }
      }).catch(function (e) {
        if (msg) msg.textContent = e && e.message ? e.message : '网络错误';
      });
  };
}

function initUserBox() {
  var box = $('userBox');
  if (!box) return;
  fetch('/api/auth/me').then(function (r) { return r.ok ? r.json() : null; }).then(function (j) {
    var u = j && j.user;
    if (!u) { location.href = loginUrl(); return; }
    currentUser = u;
    $('userName').textContent = u.realName + (u.department ? ' · ' + u.department : '');
    if (u.role === 'admin') {
      var al = $('adminLink');
      if (al) al.style.display = '';
      var cl = $('chatinsightLink');
      if (cl) cl.style.display = '';
    }
    box.style.display = '';
    bindUserMenu();
    var lb = $('logoutBtn');
    if (lb) lb.onclick = function () {
      closeUserMenu();
      fetch('/api/auth/logout', { method: 'POST' }).then(function () {
        if (window.sbClearSession) sbClearSession();
        location.href = '/login';
      });
    };
    if (u.mustSetCredentials) openCredModal(u);
    bindPsUploadModal();
    if (window.initWecomBoard) window.initWecomBoard();
  });
}

function closeUserMenu() {
  var menu = $('userMenu');
  var drop = $('userMenuDrop');
  var btn = $('userMenuBtn');
  if (menu) menu.classList.remove('open');
  if (drop) drop.hidden = true;
  if (btn) btn.setAttribute('aria-expanded', 'false');
}

function bindUserMenu() {
  var btn = $('userMenuBtn');
  var drop = $('userMenuDrop');
  var menu = $('userMenu');
  if (!btn || !drop || btn.getAttribute('data-bound')) return;
  btn.setAttribute('data-bound', '1');
  btn.onclick = function (e) {
    e.stopPropagation();
    if (drop.hidden) {
      drop.hidden = false;
      if (menu) menu.classList.add('open');
      btn.setAttribute('aria-expanded', 'true');
    } else closeUserMenu();
  };
  document.addEventListener('click', function (e) {
    if (menu && menu.contains(e.target)) return;
    closeUserMenu();
  });
  var applyBtn = $('apiApplyBtn');
  if (applyBtn) applyBtn.onclick = function () {
    closeUserMenu();
    openApiApplyModal();
  };
  var doc = $('apiDocDl');
  if (doc) doc.onclick = function (e) {
    e.preventDefault();
    closeUserMenu();
    downloadApiGuide();
  };
}

function downloadApiGuide() {
  fetch('/api/openapi/guide').then(function (r) {
    if (!r.ok) throw new Error('下载失败');
    var dis = r.headers.get('content-disposition') || '';
    var name = '申报书开放API文档.md';
    var m = /filename\*=UTF-8''([^;]+)/i.exec(dis);
    if (m) {
      try { name = decodeURIComponent(m[1]); } catch (err) {}
    }
    return r.blob().then(function (b) { return { blob: b, name: name }; });
  }).then(function (x) {
    var url = URL.createObjectURL(x.blob);
    var a = document.createElement('a');
    a.href = url;
    a.download = x.name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1500);
  }).catch(function () {
    location.href = '/api/openapi/guide';
  });
}

function setApiApplyMsg(ok, text) {
  var el = $('apiApplyMsg');
  if (!el) return;
  el.className = ok ? 'err ok' : 'err';
  el.textContent = text || '';
}

function apiReqStatus(it) {
  var st = typeof it === 'string' ? it : (it && it.status) || '';
  var ks = (it && it.keyStatus) || '';
  if (st === 'revoked' || ks === 'revoked' || ks === 'disabled') return { cls: 'new', t: '密钥已被停用' };
  if (st === 'approved') return { cls: 'done', t: '已通过' };
  if (st === 'rejected') return { cls: 'new', t: '已拒绝' };
  return { cls: 'read', t: '待审核' };
}

function renderApiApplyMine(data) {
  var list = $('apiApplyList');
  var keysEl = $('apiKeyMine');
  var reqs = (data && data.requests) || [];
  var keys = (data && data.keys) || [];
  if (list) {
    if (!reqs.length) list.innerHTML = '<div class="fb-item"><div class="fb-body" style="color:#98a2b6">还没有申请</div></div>';
    else list.innerHTML = reqs.map(function (it) {
      var st = apiReqStatus(it);
      var extra = '';
      if (it.status === 'rejected' && it.rejectReason) extra += '<div class="fb-reply"><span class="fb-rp-meta">拒绝原因</span><span class="fb-rp-text">' + esc(it.rejectReason) + '</span></div>';
      if (st.t === '密钥已被停用') extra += '<div class="fb-reply"><span class="fb-rp-meta">密钥已被停用</span><span class="fb-rp-text">管理员已删除或停用该 API Key，无法继续调用。如需使用请重新申请。</span></div>';
      if (it.secret && st.t !== '密钥已被停用') {
        extra += '<div class="api-secret-row"><code id="apiSecret' + it.id + '">' + esc(it.secret) + '</code>' +
          '<button type="button" class="ghost mini" data-copy-secret="' + it.id + '">复制</button>' +
          '<button type="button" class="primary mini" data-ack-secret="' + it.id + '">我已保存</button></div>' +
          '<p class="fb-hint" style="margin:8px 0 0">请立即保存，关闭或点「我已保存」后将无法再查看明文。</p>';
      }
      return '<div class="fb-item"><div class="fb-meta"><span class="fb-st ' + st.cls + '">' + st.t + '</span><span>' +
        esc(it.createdAt) + '</span></div><div class="fb-body">' + esc(it.purpose) + '</div>' + extra + '</div>';
    }).join('');
  }
  if (keysEl) {
    var cards = (keys || []).map(function (k) {
      var on = k.status === 'active';
      return '<div class="fb-item"><div class="fb-meta"><span class="fb-st ' + (on ? 'done' : 'new') + '">' +
        (on ? '启用' : '密钥已被停用') + '</span><span class="mono">' + esc(k.display) + '</span><span>调用 ' +
        (k.callCount || 0) + ' 次</span></div><div class="fb-body">' + esc(k.name) + (k.note ? ' · ' + esc(k.note) : '') +
        (on ? '' : '<div class="fb-hint" style="margin:6px 0 0">管理员已停用该密钥，无法继续调用。</div>') + '</div></div>';
    });
    (reqs || []).forEach(function (it) {
      if (it.status !== 'revoked' && it.keyStatus !== 'revoked') return;
      cards.push(
        '<div class="fb-item"><div class="fb-meta"><span class="fb-st new">密钥已被停用</span></div>' +
        '<div class="fb-body">管理员已删除该 API Key，无法继续调用。如需使用请重新申请。</div></div>'
      );
    });
    if (!cards.length) keysEl.innerHTML = '<div class="fb-item"><div class="fb-body" style="color:#98a2b6">暂无已发放密钥</div></div>';
    else keysEl.innerHTML = cards.join('');
  }
}

function loadApiApplyMine() {
  fetch('/api/openapi/mine').then(function (r) { return r.json(); }).then(function (j) {
    if (!j || !j.ok) {
      if ($('apiApplyList')) $('apiApplyList').textContent = (j && j.detail) || '加载失败';
      return;
    }
    renderApiApplyMine(j);
  }).catch(function (e) {
    if ($('apiApplyList')) $('apiApplyList').textContent = e.message || '加载失败';
  });
}

function openApiApplyModal() {
  var mask = $('apiApplyMask');
  if (!mask) return;
  mask.hidden = false;
  setApiApplyMsg(false, '');
  loadApiApplyMine();
}

function closeApiApplyModal() {
  var mask = $('apiApplyMask');
  if (mask) mask.hidden = true;
}

function bindApiApplyModal() {
  var mask = $('apiApplyMask');
  if (!mask || mask.getAttribute('data-bound')) return;
  mask.setAttribute('data-bound', '1');
  var close = $('apiApplyClose');
  if (close) close.onclick = closeApiApplyModal;
  mask.addEventListener('click', function (e) { if (e.target === mask) closeApiApplyModal(); });
  var sub = $('apiApplySubmit');
  if (sub) sub.onclick = function () {
    var purpose = ($('apiApplyPurpose') && $('apiApplyPurpose').value || '').trim();
    if (purpose.length < 4) { setApiApplyMsg(false, '请填写申请用途（至少 4 字）'); return; }
    sub.disabled = true;
    fetch('/api/openapi/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ purpose: purpose })
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (x) {
        if (!x.ok) { setApiApplyMsg(false, (x.j && x.j.detail) || '提交失败'); return; }
        if ($('apiApplyPurpose')) $('apiApplyPurpose').value = '';
        setApiApplyMsg(true, '已提交，请等待管理员审核');
        loadApiApplyMine();
      }).catch(function (e) { setApiApplyMsg(false, e.message || '网络错误'); })
      .finally(function () { sub.disabled = false; });
  };
  var list = $('apiApplyList');
  if (list) list.addEventListener('click', function (e) {
    var ack = e.target.closest ? e.target.closest('[data-ack-secret]') : null;
    var copy = e.target.closest ? e.target.closest('[data-copy-secret]') : null;
    if (copy) {
      var cid = copy.getAttribute('data-copy-secret');
      var code = $('apiSecret' + cid);
      var t = code ? code.textContent : '';
      if (t && navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(t).then(function () { setApiApplyMsg(true, '已复制密钥'); });
      }
      return;
    }
    if (!ack) return;
    var id = ack.getAttribute('data-ack-secret');
    fetch('/api/openapi/requests/' + id + '/ack', { method: 'POST' })
      .then(function (r) { return r.json(); })
      .then(function () { setApiApplyMsg(true, '已确认保存'); loadApiApplyMine(); });
  });
}

bindApiApplyModal();

/* ---------- 意见反馈 ---------- */
var fbFiles = [];
var fbMineItems = [];
var fbMinePage = 1;
var FB_MINE_PAGE_SIZE = 12;
function fbStatusLabel(st) {
  if (st === 'done') return '已处理';
  if (st === 'read') return '已读';
  return '待处理';
}
function setFbMsg(ok, text) {
  var el = $('fbMsg');
  if (!el) return;
  el.className = ok ? 'err ok' : 'err';
  el.textContent = text || '';
}
function revokeFbUrls() {
  fbFiles.forEach(function (x) { if (x.url) URL.revokeObjectURL(x.url); });
}
function fbImageExt(file) {
  var t = String((file && file.type) || '').toLowerCase();
  if (t === 'image/jpeg') return '.jpg';
  if (t === 'image/png') return '.png';
  if (t === 'image/gif') return '.gif';
  if (t === 'image/webp') return '.webp';
  var n = String((file && file.name) || '');
  var m = n.match(/\.(jpe?g|png|gif|webp)$/i);
  if (!m) return '.png';
  return m[0].toLowerCase() === '.jpeg' ? '.jpg' : m[0].toLowerCase();
}
function fbIsImageFile(file) {
  if (!file) return false;
  return /^image\//i.test(file.type || '') || /\.(jpe?g|png|gif|webp)$/i.test(file.name || '');
}
function addFbImageFiles(list) {
  var added = 0;
  Array.prototype.forEach.call(list || [], function (f) {
    if (!fbIsImageFile(f)) return;
    if (f.size > 8 * 1024 * 1024) { setFbMsg(false, '超过 8MB：' + (f.name || '粘贴图片')); return; }
    var name = (f.name && !/^image\.(png|jpe?g|gif|webp)$/i.test(f.name)) ? f.name : ('粘贴图片-' + Date.now() + '-' + (fbFiles.length + 1) + fbImageExt(f));
    var key = String(f.name || name) + ':' + f.size + ':' + (f.lastModified || 0);
    if (fbFiles.some(function (x) { return x.key === key; })) return;
    if (fbFiles.length >= 8) { setFbMsg(false, '最多 8 张图片'); return; }
    var file = f;
    if (!f.name) {
      try { file = new File([f], name, { type: f.type || 'image/png' }); } catch (e) { file = f; }
    }
    fbFiles.push({ file: file, key: key, url: URL.createObjectURL(file) });
    added++;
  });
  if (added) renderFbThumbs();
  return added;
}
function fbFilesFromClipboard(dt) {
  var out = [];
  if (!dt) return out;
  var items = dt.items || [];
  var i, it, f;
  for (i = 0; i < items.length; i++) {
    it = items[i];
    if (it && it.kind === 'file' && /^image\//i.test(it.type || '')) {
      f = it.getAsFile && it.getAsFile();
      if (f) out.push(f);
    }
  }
  if (out.length) return out;
  if (dt.files && dt.files.length) {
    for (i = 0; i < dt.files.length; i++) {
      if (fbIsImageFile(dt.files[i])) out.push(dt.files[i]);
    }
  }
  return out;
}
function fbPasteDataImage(dt, done) {
  var html = '';
  try { html = (dt && dt.getData) ? (dt.getData('text/html') || '') : ''; } catch (e) { html = ''; }
  var m = String(html).match(/src=["'](data:image\/(?:png|jpe?g|gif|webp);base64,[^"']+)["']/i);
  if (!m) return false;
  fetch(m[1]).then(function (r) { return r.blob(); }).then(function (blob) {
    var type = blob.type || 'image/png';
    var ext = type.indexOf('jpeg') >= 0 ? '.jpg' : ('.' + (type.split('/')[1] || 'png'));
    var file;
    try { file = new File([blob], '粘贴图片' + ext, { type: type }); }
    catch (e) { file = blob; }
    addFbImageFiles([file]);
    if (done) done(true);
  }).catch(function () { if (done) done(false); });
  return true;
}
function onFbPaste(ev) {
  var dt = ev.clipboardData;
  var files = fbFilesFromClipboard(dt);
  if (files.length) {
    ev.preventDefault();
    addFbImageFiles(files);
    return;
  }
  if (fbPasteDataImage(dt)) ev.preventDefault();
}
function renderFbThumbs() {
  var box = $('fbThumbs');
  if (!box) return;
  box.innerHTML = fbFiles.map(function (f, i) {
    return '<div class="fb-thumb"><img src="' + escAttr(f.url) + '" alt=""><button type="button" class="chip-x" data-i="' + i + '" title="移除">×</button></div>';
  }).join('');
}
function openFb() {
  var mask = $('fbMask');
  if (!mask) return;
  mask.hidden = false;
  setFbMsg(false, '');
  loadMyFeedback();
}
function closeFb() {
  var mask = $('fbMask');
  if (mask) mask.hidden = true;
}
function renderFbMinePager(total, page, pages) {
  var pager = $('fbMinePager');
  var info = $('fbMinePageInfo');
  var prev = $('fbMinePrev');
  var next = $('fbMineNext');
  if (!pager) return;
  if (pages <= 1) {
    pager.classList.add('hidden');
    if (info) info.textContent = total ? ('共 ' + total + ' 条') : '';
    return;
  }
  pager.classList.remove('hidden');
  if (info) info.textContent = '第 ' + page + ' / ' + pages + ' 页 · 共 ' + total + ' 条';
  if (prev) prev.disabled = page <= 1;
  if (next) next.disabled = page >= pages;
}
var fbAuthBlobs = [];
function revokeFbAuthBlobs() {
  fbAuthBlobs.forEach(function (u) { try { URL.revokeObjectURL(u); } catch (e) {} });
  fbAuthBlobs = [];
}
function renderMyFeedback() {
  var box = $('fbMine');
  if (!box) return;
  var total = fbMineItems.length;
  if (!total) {
    revokeFbAuthBlobs();
    box.textContent = '暂无反馈';
    renderFbMinePager(0, 1, 1);
    return;
  }
  var pages = Math.max(1, Math.ceil(total / FB_MINE_PAGE_SIZE));
  if (fbMinePage > pages) fbMinePage = pages;
  if (fbMinePage < 1) fbMinePage = 1;
  var start = (fbMinePage - 1) * FB_MINE_PAGE_SIZE;
  var pageItems = fbMineItems.slice(start, start + FB_MINE_PAGE_SIZE);
  revokeFbAuthBlobs();
  box.innerHTML = pageItems.map(function (it) {
    var imgs = (it.files || []).map(function (f) {
      return '<a href="' + escAttr(f.url) + '" data-auth-src="' + escAttr(f.url) + '" target="_blank" rel="noopener"><img data-auth-src="' + escAttr(f.url) + '" alt="' + escAttr(f.name) + '"></a>';
    }).join('');
    return '<div class="fb-item"><div class="fb-meta"><span class="fb-st ' + escAttr(it.status || 'new') + '">' + esc(fbStatusLabel(it.status)) + '</span><span>' + esc(it.createdAt) + '</span></div>' +
      (it.content ? '<div class="fb-body">' + esc(it.content) + '</div>' : '') +
      (imgs ? '<div class="fb-imgs">' + imgs + '</div>' : '') +
      (it.reply
        ? '<div class="fb-reply"><span class="fb-rp-meta">管理员回复' + (it.replyAt ? ' · ' + esc(it.replyAt) : '') + '</span><span class="fb-rp-text">' + esc(it.reply) + '</span></div>'
        : '') +
      '</div>';
  }).join('');
  if (window.sbBindAuthImages) fbAuthBlobs = window.sbBindAuthImages(box, []);
  renderFbMinePager(total, fbMinePage, pages);
}
function loadMyFeedback() {
  var box = $('fbMine');
  if (!box) return;
  fetch('/api/feedback').then(readJson).then(function (res) {
    fbMineItems = (res && res.items) || [];
    renderMyFeedback();
  }).catch(function (err) {
    box.textContent = '加载失败：' + (err && err.message || err);
    var pager = $('fbMinePager');
    if (pager) pager.classList.add('hidden');
  });
}
function submitFeedback() {
  var btn = $('fbSubmitBtn');
  var text = ($('fbContent') && $('fbContent').value || '').trim();
  if (!text && !fbFiles.length) { setFbMsg(false, '请填写内容或上传截图'); return; }
  if (btn) btn.disabled = true;
  setFbMsg(false, '提交中…');
  var fd = new FormData();
  fd.append('content', text);
  fbFiles.forEach(function (x) { fd.append('files', x.file, x.file.name); });
  fetch('/api/feedback', { method: 'POST', body: fd }).then(readJson).then(function () {
    if ($('fbContent')) $('fbContent').value = '';
    revokeFbUrls();
    fbFiles = [];
    renderFbThumbs();
    if ($('fbFiles')) $('fbFiles').value = '';
    setFbMsg(true, '已提交，管理员可在后台查看');
    fbMinePage = 1;
    loadMyFeedback();
  }).catch(function (err) {
    setFbMsg(false, '提交失败：' + (err && err.message || err));
  }).then(function () { if (btn) btn.disabled = false; });
}
function initFeedback() {
  var open = $('fbOpenBtn'), mask = $('fbMask'), close = $('fbCloseBtn');
  var input = $('fbFiles'), thumbs = $('fbThumbs'), sub = $('fbSubmitBtn');
  var minePrev = $('fbMinePrev'), mineNext = $('fbMineNext');
  if (!open || !mask) return;
  if (minePrev) minePrev.onclick = function () {
    if (fbMinePage <= 1) return;
    fbMinePage--;
    renderMyFeedback();
  };
  if (mineNext) mineNext.onclick = function () {
    var pages = Math.max(1, Math.ceil(fbMineItems.length / FB_MINE_PAGE_SIZE));
    if (fbMinePage >= pages) return;
    fbMinePage++;
    renderMyFeedback();
  };
  open.onclick = function () { openFb(); };
  if (close) close.onclick = closeFb;
  mask.addEventListener('click', function (ev) { if (ev.target === mask) closeFb(); });
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape' && mask && !mask.hidden) closeFb();
  });
  if (input) input.addEventListener('change', function () {
    addFbImageFiles(this.files || []);
    this.value = '';
  });
  var ta = $('fbContent');
  if (ta) ta.addEventListener('paste', onFbPaste);
  var drop = document.querySelector('#fbMask .fb-drop');
  if (drop) drop.addEventListener('paste', onFbPaste);
  if (mask) mask.addEventListener('paste', function (ev) {
    if (mask.hidden) return;
    var t = ev.target;
    if (t && (t.id === 'fbContent' || (t.closest && t.closest('.fb-drop')))) return;
    onFbPaste(ev);
  });
  if (thumbs) thumbs.addEventListener('click', function (ev) {
    var btn = ev.target.closest ? ev.target.closest('.chip-x') : null;
    if (!btn) return;
    var i = parseInt(btn.getAttribute('data-i'), 10);
    if (isNaN(i) || !fbFiles[i]) return;
    if (fbFiles[i].url) URL.revokeObjectURL(fbFiles[i].url);
    fbFiles.splice(i, 1);
    renderFbThumbs();
  });
  if (sub) sub.onclick = submitFeedback;
}

loadConfig();
initUserBox();
initFeedback();
var listPrev = $('listPagePrev');
var listNext = $('listPageNext');
if (listPrev) listPrev.onclick = function () { if (listPage > 1) { listPage -= 1; renderListPage(); } };
if (listNext) listNext.onclick = function () {
  var pages = Math.max(1, Math.ceil(listRowsCache.length / LIST_PAGE_SIZE) || 1);
  if (listPage < pages) { listPage += 1; renderListPage(); }
};
refreshList();
setInterval(refreshList, 3000);
setInterval(function () {
  var nodes = document.querySelectorAll('[data-run-since]');
  for (var i = 0; i < nodes.length; i++) {
    var el = nodes[i];
    var base = el.getAttribute('data-run-base') || 'Agent 执行中';
    var elap = runElapsed(el.getAttribute('data-run-since'));
    var tx = elap ? (base + ' ' + elap) : base;
    if (el.textContent !== tx) el.textContent = tx;
  }
}, 1000);
(function bootFromUrl() {
  var id = taskIdFromLocation();
  if (!id) return;
  showDetail(id, true, true);
})();
/* ---------- 计划编辑器（模型出计划 → 人工修订 → 确认写入） ---------- */
var curPlanTaskId = null;
var curPlanData = [];
var planFetchInFlight = null;

function renderPlanSection(t) {
  var el = document.getElementById('planEditor');
  if (!el) {
    el = document.createElement('div');
    el.id = 'planEditor';
    var meta = document.getElementById('detailMeta');
    meta.parentNode.insertBefore(el, meta.nextSibling);
  }
  if (t.status !== 'planned' && t.status !== 'failed') {
    el.setAttribute('data-tid', '');
    el.classList.add('hidden'); el.innerHTML = ''; curPlanTaskId = null;
    planFetchInFlight = null;
    return;
  }
  el.classList.remove('hidden');
  if (el.getAttribute('data-tid') === String(t.id) && el.querySelector('#planRows')) return; // 保留人工输入
  if (planFetchInFlight === String(t.id)) return;
  curPlanTaskId = t.id;
  planFetchInFlight = String(t.id);
  el.innerHTML = '<div class="empty">正在载入编辑计划…</div>';
  fetch('/api/tasks/' + t.id + '/plan').then(function (r) {
    if (!r.ok) throw new Error(r.status === 404 ? '尚未生成' : 'HTTP ' + r.status);
    return r.json();
  }).then(function (plan) {
    if (curPlanTaskId !== String(t.id)) return;
    buildPlanEditor(el, t, plan);
    el.setAttribute('data-tid', String(t.id));
  }).catch(function (e) {
    if (curPlanTaskId !== String(t.id)) return;
    el.setAttribute('data-tid', '');
    if (t.status === 'failed' && String(e.message || '').indexOf('尚未生成') >= 0) {
      el.classList.remove('hidden');
      el.setAttribute('data-tid', 'fail:' + t.id);
      el.innerHTML = '<div class="pnote">计划尚未生成' + (t.error ? '：' + esc(t.error) : '。') +
        ' 可重试，将从预处理开始重新跑一遍。</div>' +
        '<div class="actions"><button type="button" class="primary" id="failRetryBtn">重试此任务</button><span id="planErr" class="err"></span></div>';
      el.querySelector('#failRetryBtn').onclick = function () {
        var btn = this;
        var errEl = el.querySelector('#planErr');
        if (errEl) errEl.textContent = '';
        retryTask(t.id, btn).catch(function (e2) {
          if (errEl) errEl.textContent = e2.message || String(e2);
        });
      };
      return;
    }
    el.innerHTML = '<div class="empty">计划载入失败：' + esc(e.message) + '</div>';
  }).finally(function () {
    if (planFetchInFlight === String(t.id)) planFetchInFlight = null;
  });
}

function appNoOf(name) {
  var nums = [], m, re = /\d{4,6}/g;
  name = String(name || '');
  while ((m = re.exec(name))) {
    if (/^2[56]\d{4}$/.test(m[0])) continue;
    nums.push(m[0]);
  }
  return nums.join('/');
}

function bindPsUploadBtn(root, t, plan) {
  var psBtn = root && root.querySelector('#psUploadBtn');
  if (!psBtn) return;
  psBtn.onclick = function () {
    openPsUploadModal(t, root._psPlan || plan, function (ticket) {
      if (root._psPlan) root._psPlan.psTicket = ticket;
      if (t) t.psTicket = ticket;
      var box = root.querySelector('.ps-box');
      var wrap = document.createElement('div');
      wrap.innerHTML = psTicketHtml(ticket, { showUpload: true });
      if (box && wrap.firstChild) box.parentNode.replaceChild(wrap.firstChild, box);
      else if (wrap.firstChild) {
        var taskBox = root.querySelector('.task-box');
        if (taskBox) taskBox.parentNode.insertBefore(wrap.firstChild, taskBox);
      }
      bindPsUploadBtn(root, t, plan);
    });
  };
}

function psTicketHtml(ticket, opts) {
  ticket = ticket || {};
  opts = opts || {};
  var draft = opts.draft || {};
  var draftNote = slimPsNote((ticket.note && !ticket.ok ? ticket.note : '') || draft.note || opts.draftNote || '');
  var draftFiles = (ticket.ok && ticket.id ? (ticket.assets || []) : (draft.files || opts.files || []));
  var uploaded = !!(ticket.ok && ticket.id);
  if (!uploaded && !opts.showUpload && !ticket.error && !draftNote && !draftFiles.length) return '';
  var st = ticket.statusLabel || ticket.status || (uploaded ? '已上传' : '未上传');
  var cls = uploaded ? 'ps-box' : 'ps-box warn';
  var h = '<div class="' + cls + '"><div class="task-h">PS 修图工单';
  if (opts.showUpload) h += '<button type="button" class="mini" id="psUploadBtn">上传</button>';
  h += '</div>';
  if (uploaded) {
    h += '<p class="task-lead">任务清单里改不了的扫描件已上传到 p 图工单。未点确认前不会上传。</p>';
    h += '<div class="ps-row"><span class="ps-k">工单</span>';
    if (ticket.url && ticket.id) {
      h += '<a class="dl" href="' + escAttr(ticket.url) + '" target="_blank" rel="noopener">#' + esc(ticket.id) + '</a>';
    } else {
      h += '<b>#' + esc(ticket.id || '') + '</b>';
    }
    h += ' <em>' + esc(st) + '</em></div>';
    if (ticket.actorName) h += '<div class="ps-row"><span class="ps-k">提交人</span>' + esc(ticket.actorName) + '</div>';
    if (ticket.talentId || ticket.talentName) {
      h += '<div class="ps-row"><span class="ps-k">人才</span>' + esc((ticket.talentId || '') + (ticket.talentName ? '　' + ticket.talentName : '')) + '</div>';
    }
    h += '<div class="ps-row"><span class="ps-k">原件</span>已传 ' + esc(ticket.uploaded || 0) + ' 个</div>';
    (ticket.assets || []).forEach(function (a) {
      if (!a) return;
      h += '<div class="ps-file">' + esc(a.filename || a.name || '文件') + (a.kind ? ' <em>' + esc(a.kind) + '</em>' : '') + '</div>';
    });
    (ticket.skipped || []).forEach(function (s) {
      h += '<div class="ps-skip">' + esc(s) + '</div>';
    });
    if (ticket.note) h += '<div class="task-snip">' + esc(ticket.note).replace(/\n/g, '<br>') + '</div>';
  } else {
    h += '<p class="task-lead">下面是扫描件上需要修改的内容。点标题旁「上传」，核对备注和任务提交人后再确认。</p>';
    if (ticket.error) h += '<div class="ps-err">' + esc(ticket.error) + '</div>';
    (draftFiles || []).forEach(function (a) {
      if (!a) return;
      h += '<div class="ps-file">' + esc(a.filename || a.name || a.title || '文件') + (a.title && a.title !== a.filename ? ' <em>' + esc(a.title) + '</em>' : '') + '</div>';
    });
    if (draftNote) h += '<div class="task-snip">' + esc(draftNote).replace(/\n/g, '<br>') + '</div>';
  }
  h += '</div>';
  return h;
}

var psUploadCtx = null;
function bindPsUploadModal() {
  var mask = $('psUploadMask');
  if (!mask || mask.getAttribute('data-bound')) return;
  mask.setAttribute('data-bound', '1');
  var close = $('psUploadClose');
  var btn = $('psUploadConfirm');
  var ta = $('psNoteTa');
  var inp = $('psActorIn');
  function sync() {
    var ok = !!(ta && ta.value.trim() && inp && inp.value.trim());
    if (btn) btn.disabled = !ok;
  }
  if (close) close.onclick = closePsUploadModal;
  mask.addEventListener('click', function (e) { if (e.target === mask) closePsUploadModal(); });
  if (ta) ta.addEventListener('input', sync);
  if (inp) inp.addEventListener('input', sync);
  if (btn) btn.onclick = submitPsUpload;
}

function closePsUploadModal() {
  var mask = $('psUploadMask');
  if (mask) mask.hidden = true;
  psUploadCtx = null;
}

function slimPsNote(s) {
  var keep = [], seen = {};
  String(s || '').replace(/^任务提交人：.*\n*/, '').split(/\r?\n/).forEach(function (raw) {
    var t = String(raw || '').replace(/^[\s\-•·]+/, '').trim();
    if (!t) return;
    if (/^申报书\s/.test(t) || /^需要修改的位置/.test(t) || /^（无具体/.test(t)) return;
    if (/无法通过系统|无法写入申报书|请按意见|另行上传|另行准备|请下载核对|已在本机|本地「附件」|需申报人自行|未检索到可下载|需要补充材料|【缺附件|下载链接|ext-files/.test(t)) return;
    if (/^(请)?(补充|补传|缺少|缺失|需补充)/.test(t) && !/翻译|标亮|改为|不清晰|清晰|时间|日期|职位|姓名|国籍|出生|证件号码|护照号码|有效期/.test(t)) return;
    if (/^\d+\.\s/.test(t) && (/[（(][^）)]+\.[A-Za-z0-9]{2,4}[）)]/.test(t) || (t.length < 24 && !/改|换|补|职位|时间|职务|不清晰/.test(t)))) return;
    if (seen[t]) return;
    seen[t] = 1;
    keep.push(t);
  });
  return keep.join('\n');
}
function openPsUploadModal(t, plan, after) {
  bindPsUploadModal();
  var mask = $('psUploadMask');
  var ta = $('psNoteTa');
  var inp = $('psActorIn');
  var err = $('psUploadErr');
  var btn = $('psUploadConfirm');
  if (!mask || !ta || !inp) return;
  var draft = (plan && plan.psDraft) || {};
  var ticket = (plan && plan.psTicket) || (t && t.psTicket) || {};
  var rawNote = ticket.note && !ticket.ok ? ticket.note : (draft.note || '');
  ta.value = slimPsNote(rawNote);
  inp.value = ticket.actorName || draft.actorName || (t && t.ownerName) || (currentUser && currentUser.realName) || '';
  if (err) err.textContent = '';
  if (btn) {
    btn.disabled = !(ta.value.trim() && inp.value.trim());
    btn.textContent = '确认上传';
  }
  psUploadCtx = { t: t, plan: plan, after: after || null };
  mask.hidden = false;
  inp.focus();
  inp.select();
}

function submitPsUpload() {
  var ctx = psUploadCtx;
  var ta = $('psNoteTa');
  var inp = $('psActorIn');
  var err = $('psUploadErr');
  var btn = $('psUploadConfirm');
  if (!ctx || !ctx.t || !ta || !inp) return;
  var note = ta.value.trim();
  var actor = inp.value.trim();
  if (err) err.textContent = '';
  if (!note) { if (err) err.textContent = '请填写需要修改的备注'; return; }
  if (!actor) { if (err) err.textContent = '请填写任务提交人姓名'; return; }
  if (btn) { btn.disabled = true; btn.textContent = '上传中…'; }
  fetch('/api/tasks/' + ctx.t.id + '/ps-upload', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ note: note, actorName: actor })
  }).then(readJson).then(function (j) {
    var ticket = (j && j.psTicket) || {};
    if (ctx.t) ctx.t.psTicket = ticket;
    if (ctx.plan) ctx.plan.psTicket = ticket;
    if (currentDetail && String(currentDetail.id) === String(ctx.t.id)) currentDetail.psTicket = ticket;
    var after = ctx.after;
    closePsUploadModal();
    if (typeof after === 'function') after(ticket);
    else pollDetail();
  }).catch(function (e2) {
    if (err) err.textContent = e2.message || String(e2);
    if (btn) { btn.disabled = false; btn.textContent = '确认上传'; }
  });
}

function taskListHtml(list, tid, ticket, opts) {
  list = list || [];
  opts = opts || {};
  var ticketHtml = psTicketHtml(ticket, opts);
  if (!list.length && !ticketHtml) return '';
    var srcMap = {local:'本地附件', pool:'人才库', papers:'论文系统', codebuddy:'联网检索', generate:'生成接口', wecom:'聊天记录'};
  var h = ticketHtml;
  if (!list.length) return h;
  h += '<div class="task-box"><div class="task-h">任务清单（系统改不了的附件）</div>';
    h += '<p class="task-lead">护照、学历证明、工作经历证明等扫描件无法写入申报书正文。检索顺序：本机「附件」目录 → 人才库 → 聊天记录；项目证明额外走联网检索和生成接口。确认后生成 <b>任务清单.docx</b>。在「PS 修图工单」标题旁点「上传」填写备注和提交人后才会传到 PS 工单。</p>';
  if (tid) {
    h += '<p class="task-lead"><a class="dl" href="/api/tasks/' + encodeURIComponent(tid) + '/files?dir=output&name=' + encodeURIComponent('任务清单.docx') + '">下载任务清单.docx</a></p>';
  }
  h += '<ol class="task-ol">';
  list.forEach(function (it) {
    var st = it.statusLabel || (it.status === 'found' ? '已检索到参考文件' : '需另行提供');
    var seenDl = {};
    h += '<li><div class="task-ttl">' + esc(it.title || '附件') + ' <em>' + esc(st) + '</em></div>';
    var locs = (it.locations || []).filter(function (x) {
      var s = String(x || '').trim();
      if (!s) return false;
      if (/未检索到可下载|需要补充材料|【缺附件|下载链接|ext-files/.test(s)) return false;
      return true;
    });
    if (locs.length) {
      h += '<div class="task-snip">需要修改：</div><ul class="task-loc">';
      locs.forEach(function (loc) { h += '<li>' + esc(loc) + '</li>'; });
      h += '</ul>';
    } else if (it.snippet && !/未检索到可下载|需要补充材料|【缺附件/.test(String(it.snippet))) {
      h += '<div class="task-snip">意见：' + esc(it.snippet) + '</div>';
    }
    if (it.action) h += '<div class="task-act">' + esc(it.action) + '</div>';
    (it.downloads || []).forEach(function (d) {
      if (!d || !d.download) return;
      var dk = String(d.source || '') + '|' + String(d.filename || d.title || '').toLowerCase();
      if (seenDl[dk]) return;
      seenDl[dk] = 1;
      var tag = srcMap[d.source] || '';
      var label = (tag ? '[' + tag + '] ' : '') + (d.filename || d.title || '下载');
      h += '<div><a class="dl" href="' + escAttr(d.download) + '">' + esc(label) + '</a></div>';
    });
    h += '</li>';
  });
  h += '</ol></div>';
  return h;
}

function missingAttHtml(att) {
  att = att || {};
  var needed = att.needed || [];
  var items = att.items || [];
  var h = '<div class="att-box"><div class="att-h">缺失附件下载</div>';
  if (!needed.length) {
    h += '<div class="att-empty">修改意见未提到缺失附件</div></div>';
    return h;
  }
  var by = {};
  items.forEach(function (it) {
    var k = it.kind || '附件';
    (by[k] || (by[k] = [])).push(it);
  });
  h += '<ul class="att-ul">';
  var seenLab = {};
  var shown = {};
  needed.forEach(function (lab) {
    if (seenLab[lab]) return;
    seenLab[lab] = 1;
    var hits = by[lab] || [];
    if (lab === '论文全文') {
      Object.keys(by).forEach(function (k) {
        if (k !== lab && String(k).indexOf('论文') >= 0) hits = hits.concat(by[k]);
      });
    }
    if (hits.length) {
      var nShow = 0;
      hits.forEach(function (it) {
        var dk = String(it.source || '') + '|' + String(it.kind || lab) + '|' + String(it.filename || it.title || '').toLowerCase();
        if (shown[dk]) return;
        shown[dk] = 1;
        nShow += 1;
        var srcMap = {papers:'论文系统', wecom:'聊天记录', local:'本地附件', codebuddy:'联网检索', generate:'生成接口', pool:'人才库'};
        var src = srcMap[it.source] || (it.source ? String(it.source) : '人才库');
        h += '<li><span class="att-k">' + esc(it.kind || lab) + '</span> <a class="dl" href="' + escAttr(it.download || '') + '">' + esc(it.filename || it.title || '下载') + '</a> <em>' + esc(src) + '</em></li>';
      });
      if (!nShow) {
        h += '<li class="att-miss"><span class="att-k">' + esc(lab) + '</span> 人才库未检索到可下载文件</li>';
      }
    } else {
      h += '<li class="att-miss"><span class="att-k">' + esc(lab) + '</span> 人才库未检索到可下载文件</li>';
    }
  });
  h += '</ul>';
  var notes = att.notes || [];
  if (notes.length) {
    h += '<p class="task-lead">' + notes.map(function (n) { return esc(n); }).join('；') + '</p>';
  }
  h += '</div>';
  return h;
}

function renderDoneAttachments(t) {
  var box = $('doneAttBox');
  if (!box) return;
  if (t.status !== 'done') {
    box.classList.add('hidden');
    box.innerHTML = '';
    box.removeAttribute('data-tid');
    return;
  }
  var att = t.attachHit || {};
  var list = t.taskList || [];
  var ticket = t.psTicket || {};
  box.classList.remove('hidden');
  box.innerHTML = taskListHtml(list, t.id, ticket, { showUpload: false, draft: t.psDraft || {} }) + missingAttHtml(att);
  if ((att.items && att.items.length) || (list && list.length) || ticket.id || box.getAttribute('data-tid') === String(t.id)) return;
  box.setAttribute('data-tid', String(t.id));
  fetch('/api/tasks/' + t.id + '/plan').then(function (r) { return r.ok ? r.json() : null; }).then(function (plan) {
    if (!plan || !currentDetail || String(currentDetail.id) !== String(t.id)) return;
    box.innerHTML = taskListHtml(plan.taskList || list, t.id, plan.psTicket || ticket, { showUpload: false, draft: plan.psDraft || {} }) + missingAttHtml(plan.attachments || att);
  }).catch(function () {});
}

function buildPlanEditor(el, t, plan) {
  curPlanData = [];
  var appNo = (plan && plan.appNo) || (t.app && t.app.no) || appNoOf(t.app && t.app.name) || '';
  (plan.edits || []).forEach(function (e) {
    var hasCompare = Object.prototype.hasOwnProperty.call(e, 'opinionGrok') || Object.prototype.hasOwnProperty.call(e, 'opinionGemini') || Object.prototype.hasOwnProperty.call(e, 'opinionDoubao');
    curPlanData.push({
      find: e.find || '', replace: e.replace || '', clause: e.clause || '',
      opinion: e.opinion || e.clause || '',
      opinionGrok: e.opinionGrok || '',
      opinionGemini: e.opinionGemini || '',
      opinionDoubao: e.opinionDoubao || '',
      hasCompare: hasCompare,
      hasDoubao: Object.prototype.hasOwnProperty.call(e, 'opinionDoubao'),
      opName: e.opName || '', clauseId: e.clauseId || '',
      section: e._sec || e.section || '其他', appNo: e.appNo || appNo,
      findOk: e.findOk !== false,
      manualFill: !!e.manualFill,
      conflict: !!e.conflict,
      conflictWith: e.conflictWith || '',
      locationHint: e.locationHint || '',
      unknownReason: e.unknownReason || ''
    });
  });
  var preMiss = (plan.edits || []).filter(function (e) { return e && e.findOk === false && !e.manualFill; }).length;
  var manualN = curPlanData.filter(function (e) { return e.manualFill; }).length;
  var loLines = (plan.leftovers || []).join('\n');

  var poolSum = (plan && plan.pool && plan.pool.summary) || (t.poolHit && (t.poolHit.talent || t.poolHit.enterprise) && ('人才 ' + (t.poolHit.talent || '无') + '；企业 ' + (t.poolHit.enterprise || '无'))) || '';
  var att = (plan && plan.attachments) || t.attachHit || {};
  var attSum = att.summary || (t.attachHit && t.attachHit.summary) || '';
  var conflictN = curPlanData.filter(function (e) { return e && e.conflict; }).length;
  var pnoteCls = (preMiss || manualN || conflictN) ? 'pnote warn' : 'pnote';
  var h = '<div class="' + pnoteCls + '">源文件申报书编号 <b class="pno">' + esc(appNo || '未识别') + '</b>　' + modeBadge(formModeOf(t)) + esc(t.app && t.app.name || '') +
    '<br>来源：' + esc(taskOriginDetail(t)) +
    (poolSum ? '<br>库内检索：' + esc(poolSum) : '') +
    (attSum ? '<br>缺附件检索：' + esc(attSum) : '') +
    '<br>Gemini 已生成修改意见，共 <b>' + curPlanData.length + '</b> 条。请逐条核对：<b>意见条款</b>对应原修改意见序号与原文；<b>修改前</b>为定位锚点（只读），<b>修改后</b>为实际写入内容（可点「采用」或直接改写）。取消勾选＝放弃该条。全部确认后才会写入文件。' +
    (manualN ? '<br><b>人工补充：</b>有 <b>' + manualN + '</b> 条因库内无对应数据已定位原文（黄底行），「修改后」已预填原文，请直接改写。' : '') +
    (preMiss ? '<br><b>预检拦截：</b>有 <b>' + preMiss + '</b> 条改前摘录在申报书中未找到（橙底行），须修正锚点或取消勾选后才能写入。' : '') +
    (conflictN ? '<br><b>职务冲突：</b>有 <b>' + conflictN + '</b> 条指向同一原文但职务不同（红底行，默认不勾选），请人工勾选要保留的一条。' : '') +
    (loLines && /须人工精简|须压缩/.test(loLines) ? '<br><b>限字拦截：</b>有条目超过印刷上限且未能压下，须精简「修改后」后再确认。' : '') +
    '</div>';
  h += '<div class="ptable-wrap"><table class="ptable"><thead><tr><th style="width:34px">用</th><th style="width:88px">编号</th><th style="width:70px">章节</th><th>意见条款</th><th style="width:18%">修改前（定位用，勿改）</th><th style="width:22%">Gemini修改意见</th><th style="width:22%">修改后（可编辑）</th><th style="width:36px"></th></tr></thead><tbody id="planRows"></tbody></table></div>';
  h += '<button class="mini addrow" id="addRowBtn">新增一行</button>';
  h += missingAttHtml(att);
  h += taskListHtml((plan && plan.taskList) || t.taskList || [], t && t.id, (plan && plan.psTicket) || (t && t.psTicket), { showUpload: true, draft: (plan && plan.psDraft) || {} });
  h += '<h3>遗留事项（每行一条，可编辑）</h3><textarea id="loTa" class="lo-ta"></textarea>';
  h += '<div class="actions"><button id="applyBtn" class="primary">确认无误，写入文件</button><button id="replanBtn" class="ghost">重新生成计划</button><span id="planErr" class="err"></span></div>';
  el.innerHTML = h;
  el._psPlan = plan;
  bindPsUploadBtn(el, t, plan);

  var tb = el.querySelector('#planRows');
  curPlanData.forEach(function (e, i) { tb.appendChild(buildRow(e, i)); });
  el.querySelector('#loTa').value = loLines;
  el.oninput = function (ev) {
    if (ev.target && ev.target.matches && ev.target.matches('.ta-find,.ta-rep,.ta-op,.ta-op-grok,.ta-op-gemini,.ta-op-doubao,.ta-clause')) fitTa(ev.target);
  };
  requestAnimationFrame(function () { fitPlanFields(tb); });

  el.querySelector('#addRowBtn').onclick = function () {
    var ne = { find: '', replace: '', clause: '（人工新增）', opinion: '', opinionGemini: '', opName: '', clauseId: '', section: '其他', appNo: appNo, findOk: true };
    var i2 = curPlanData.push(ne) - 1;
    tb.appendChild(buildRow(ne, i2, { editableFind: true }));
    requestAnimationFrame(function () { fitPlanFields(tb.lastChild); });
  };

  el.querySelector('#replanBtn').onclick = function () {
    if (!confirm(t.status === 'failed' ? '将重新跑一遍该任务，确定？' : '重新生成将丢弃当前所有人工修改，确定？')) return;
    var btn = this;
    retryTask(t.id, btn).catch(function (e2) { el.querySelector('#planErr').textContent = e2.message || String(e2); });
  };

  el.querySelector('#applyBtn').onclick = function () {
    var errEl = el.querySelector('#planErr'); errEl.textContent = '';
    var rows = Array.prototype.slice.call(tb.querySelectorAll('tr'));
    var out = [], missName = [];
    rows.forEach(function (tr) {
      var oi = parseInt(tr.getAttribute('data-oi'), 10);
      var cb = tr.querySelector('input[type=checkbox]');
      var taF = tr.querySelector('.ta-find'), taR = tr.querySelector('.ta-rep');
      var taC = tr.querySelector('.ta-clause');
      var taM = tr.querySelector('.ta-op-gemini');
      if (!cb.checked) return;
      var fv = taF.value.trim();
      if (!fv) { missName.push('#' + (oi + 1)); return; }
      var src = curPlanData[oi] || {};
      out.push({
        find: taF.value, replace: taR.value,
        clause: (taC && taC.value) || src.clause || '',
        opinion: src.opinion || '',
        opinionGemini: realOp(taM),
        opName: src.opName || '',
        clauseId: src.clauseId || '',
        _sec: src.section || '其他',
        appNo: src.appNo || appNo
      });
    });
    if (missName.length) { errEl.textContent = '以下行缺少锚点：' + missName.join('、'); return; }
    var preBad = [];
    rows.forEach(function (tr) {
      var cb = tr.querySelector('input[type=checkbox]');
      if (!cb || !cb.checked) return;
      var oi = parseInt(tr.getAttribute('data-oi'), 10);
      var src = curPlanData[oi] || {};
      if (src.findOk === false) preBad.push('#' + (oi + 1));
    });
    if (preBad.length) {
      errEl.textContent = '有 ' + preBad.length + ' 行改前摘录未在申报书中匹配（' + preBad.join('、') + '），请先修正锚点或取消勾选后再写入';
      return;
    }
    var lo = $('loTa').value.split('\n').map(function (s) { return s.trim(); }).filter(Boolean);
    if (!out.length && !lo.length) { errEl.textContent = '没有任何要应用的编辑或遗留事项'; return; }
    var btn = this;
    btn.disabled = true; btn.textContent = '写入中…';
    fetch('/api/tasks/' + t.id + '/apply', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ edits: out, leftovers: lo }) })
      .then(readJson)
      .then(function () { ensurePoll(); pollDetail(); })
      .catch(function (e2) { if (errEl) errEl.textContent = e2.message || String(e2); })
      .finally(function () {
        if (!btn || !document.body.contains(btn)) return;
        btn.disabled = false;
        btn.textContent = '确认无误，写入文件';
      });
  };
}

function fitTa(el) {
  if (!el) return;
  el.style.height = '0';
  el.style.height = Math.max(el.scrollHeight, 42) + 'px';
}

function fitPlanFields(root) {
  if (!root) return;
  var list = root.querySelectorAll ? root.querySelectorAll('.ta-find,.ta-rep,.ta-op,.ta-op-grok,.ta-op-gemini,.ta-op-doubao,.ta-clause') : [];
  for (var i = 0; i < list.length; i++) fitTa(list[i]);
}

function realOp(ta) {
  if (!ta) return '';
  var v = String(ta.value || '');
  if (!v || v === OP_EMPTY || v === OP_LEGACY) return '';
  return v;
}
function buildRow(e, oi, opts) {
  var tr = document.createElement('tr');
  tr.setAttribute('data-oi', oi);
  if (e.conflict) tr.className = 'conflict';
  else if (e.manualFill) tr.className = 'manual-fill';
  else if (e.findOk === false) tr.className = 'find-miss';
  var geminiOp = e.opinionGemini || '';
  var emptyHint = (e.hasCompare === false) ? OP_LEGACY : OP_EMPTY;
  var geminiEmpty = geminiOp ? '' : emptyHint;
  var clauseTip = e.opinion ? ' title="' + escAttr(e.opinion) + '"' : (e.opName ? ' title="' + escAttr(e.opName) + '"' : '');
  var findRo = (opts && opts.editableFind) ? '' : ' readonly';
  var locHint = (e.manualFill && e.locationHint)
    ? '<div class="loc-hint" title="' + escAttr(e.unknownReason || '') + '">📍 ' + esc(e.locationHint) + '</div>'
    : '';
  var secTag = esc(e.section) + (e.manualFill ? ' <em class="mf-tag">人工</em>' : '') + (e.conflict ? ' <em class="cf-tag">冲突</em>' : '');
  tr.innerHTML =
    '<td><input type="checkbox"' + (e.conflict ? '' : ' checked') + '></td>' +
    '<td><span class="pno">' + esc(e.appNo || '—') + '</span></td>' +
    '<td><span class="tag">' + secTag + '</span></td>' +
    '<td><textarea class="ta-clause" rows="1"' + clauseTip + '>' + escHtml(e.clause) + '</textarea></td>' +
    '<td><div class="find-cell"><textarea class="ta-find" rows="1"' + findRo + '>' + escHtml(e.find) + '</textarea>' + locHint + '</div></td>' +
    '<td><div class="op-cell">' +
      '<textarea class="ta-op ta-op-gemini" rows="1" readonly>' + escHtml(geminiOp || geminiEmpty) + '</textarea>' +
      '<button type="button" class="use-op" data-src="gemini"' + (geminiOp ? '' : ' disabled') + '>采用</button>' +
    '</div></td>' +
    '<td><textarea class="ta-rep" rows="1">' + escHtml(e.replace) + '</textarea></td>' +
    '<td><button class="delbtn">✕</button></td>';
  tr.querySelector('.delbtn').onclick = function () { tr.parentNode.removeChild(tr); };
  var opSel = { gemini: '.ta-op-gemini' };
  Array.prototype.slice.call(tr.querySelectorAll('.use-op')).forEach(function (btn) {
    btn.onclick = function () {
      var src = btn.getAttribute('data-src');
      var ta = tr.querySelector(opSel[src] || '.ta-op-grok');
      var rep = tr.querySelector('.ta-rep');
      if (!ta || !rep || btn.disabled) return;
      var val = realOp(ta);
      if (!val) return;
      rep.value = val;
      fitTa(rep);
    };
  });
  return tr;
}
