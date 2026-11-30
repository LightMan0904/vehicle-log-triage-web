/* 车载日志问题定位控制台 - frontend */
const app = document.getElementById('app');
let pollTimer = null;
let lastStatus = '';
let toastTimer = null;
let me = null;
let providers = null;
let facets = { projects: [], modules: [], statuses: [] };

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
function toast(msg) {
  const t = document.getElementById('toast');
  t.textContent = msg; t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), 2600);
}
async function api(path, opts) {
  const r = await fetch(path, opts || {});
  const ct = r.headers.get('content-type') || '';
  let data = ct.includes('application/json') ? await r.json() : await r.text();
  if (!r.ok) {
    const err = new Error((data && data.detail) ? data.detail : ('HTTP ' + r.status));
    err.status = r.status;
    throw err;
  }
  return data;
}
function statusTag(s) {
  const map = {
    created: ['待预处理', ''], preprocessing: ['预处理中', 'brand'], preprocessed: ['已预处理', 'ok'],
    analyzing: ['分析中', 'brand'], done: ['已完成', 'ok'], error: ['出错', 'err'], cancelled: ['已取消', 'warn'],
  };
  const m = map[s] || [s, ''];
  return '<span class="tag ' + m[1] + '">' + esc(m[0]) + '</span>';
}
function modeLabel(m) { return m === 'full' ? '完整报告' : '轻量分析'; }
function stopPoll() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }

/* ---------------- boot & login ---------------- */
window.addEventListener('hashchange', () => { if (me) route(); });
window.addEventListener('load', boot);

async function boot() {
  try { me = await api('/api/me'); renderUserBox(); route(); }
  catch (e) { renderLogin(); }
}

function renderUserBox() {
  const box = document.getElementById('userbox');
  if (!box) return;
  if (!me) { box.innerHTML = ''; return; }
  box.innerHTML = esc(me.username) + ' <a href="#" id="logout">退出</a>';
  document.getElementById('logout').onclick = async (e) => {
    e.preventDefault();
    await api('/api/auth/logout', { method: 'POST' });
    me = null; renderUserBox(); renderLogin();
  };
}

function renderLogin(register) {
  stopPoll();
  app.innerHTML = `
  <div class="card login-card">
    <h2>${register ? '注册账号' : '登录'}</h2>
    <div class="muted" style="margin-bottom:12px">本地多账号：每个人的模型配置、API Key、技能目录互相独立。</div>
    <label class="field"><span>用户名</span><input id="l-user" placeholder="2~20 位"></label>
    <label class="field"><span>密码</span><input id="l-pass" type="password" placeholder="至少 4 位"></label>
    <div class="row">
      <button class="primary" id="l-go">${register ? '注册并登录' : '登录'}</button>
      <a href="#" id="l-switch" class="muted">${register ? '已有账号，去登录' : '没有账号？注册'}</a>
    </div>
    <div class="notice err" id="l-err" style="display:none;margin-top:12px"></div>
  </div>`;
  document.getElementById('l-switch').onclick = (e) => { e.preventDefault(); renderLogin(!register); };
  const go = async () => {
    const username = document.getElementById('l-user').value.trim();
    const password = document.getElementById('l-pass').value;
    const err = document.getElementById('l-err');
    err.style.display = 'none';
    try {
      const r = await api('/api/auth/' + (register ? 'register' : 'login'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      });
      me = await api('/api/me');
      renderUserBox();
      location.hash = '#/';
      route();
    } catch (e2) { err.textContent = e2.message; err.style.display = 'block'; }
  };
  document.getElementById('l-go').onclick = go;
  document.getElementById('l-pass').onkeydown = (e) => { if (e.key === 'Enter') go(); };
}

/* ---------------- router ---------------- */
function route() {
  stopPoll();
  const h = location.hash.replace(/^#\/?/, '');
  if (h.startsWith('case/')) return renderCase(decodeURIComponent(h.slice(5)));
  if (h === 'new') return renderNew();
  if (h === 'settings') return renderSettings();
  return renderCases();
}

/* ---------------- cases list ---------------- */
async function getFacets() {
  try { facets = await api('/api/cases/facets'); } catch (e) { /* ignore */ }
}
function filterQuery() {
  const p = new URLSearchParams();
  const q = document.getElementById('f-q');
  if (q && q.value.trim()) p.set('q', q.value.trim());
  for (const id of ['f-project', 'f-module', 'f-status', 'f-grade']) {
    const el = document.getElementById(id);
    if (el && el.value) p.set(id.slice(2), el.value);
  }
  const mine = document.getElementById('f-mine');
  if (mine && mine.checked) p.set('mine', '1');
  return p.toString();
}
async function renderCases() {
  app.innerHTML = '<div class="card"><div class="spinner"></div>加载中…</div>';
  await getFacets();
  const opt = (arr) => arr.map(x => '<option value="' + esc(x) + '">' + esc(x) + '</option>').join('');
  app.innerHTML = `
  <div class="card">
    <div class="row">
      <h2 style="margin:0">案件库</h2><span class="grow"></span>
      <button id="btn-export">导出 Excel</button>
      <button class="primary" onclick="location.hash='#/new'">新建案件</button>
    </div>
    <div class="row" style="margin-top:12px">
      <input id="f-q" placeholder="搜索标题 / 现象 / 项目 / 模块…" style="min-width:260px">
      <select id="f-project"><option value="">全部项目</option>${opt(facets.projects)}</select>
      <select id="f-module"><option value="">全部模块</option>${opt(facets.modules)}</select>
      <select id="f-status"><option value="">全部状态</option>
        <option value="done">已完成</option><option value="analyzing">分析中</option>
        <option value="preprocessed">已预处理</option><option value="error">出错</option></select>
      <select id="f-grade"><option value="">全部分级</option><option>P0</option><option>P1</option><option>P2</option></select>
      <label class="muted"><input type="checkbox" id="f-mine"> 只看我的</label>
      <button id="btn-search">搜索</button>
    </div>
  </div>
  <div class="card" id="list-box"><div class="spinner"></div>加载中…</div>`;

  const doSearch = () => loadCases();
  document.getElementById('btn-search').onclick = doSearch;
  document.getElementById('f-q').onkeydown = (e) => { if (e.key === 'Enter') doSearch(); };
  for (const id of ['f-project', 'f-module', 'f-status', 'f-grade', 'f-mine'])
    document.getElementById(id).onchange = doSearch;
  document.getElementById('btn-export').onclick = () => {
    const qs = filterQuery();
    window.open('/api/cases/export.xlsx' + (qs ? '?' + qs : ''), '_blank');
  };
  loadCases();
}

async function loadCases() {
  const box = document.getElementById('list-box');
  if (!box) return;
  box.innerHTML = '<div class="spinner"></div>加载中…';
  try {
    const qs = filterQuery();
    const cases = await api('/api/cases' + (qs ? '?' + qs : ''));
    if (!cases.length) { box.innerHTML = '<div class="muted">没有符合条件的案件。点右上角「新建案件」开始。</div>'; return; }
    let rows = '';
    for (const c of cases) {
      rows += '<tr>'
        + '<td>' + esc(c.event_time || '-') + '</td>'
        + '<td><a href="#/case/' + encodeURIComponent(c.id) + '">' + esc(c.title) + '</a></td>'
        + '<td>' + esc(c.project || '-') + '</td>'
        + '<td>' + esc(c.module || '-') + '</td>'
        + '<td><span class="tag">' + esc(c.grade || 'P1') + '</span></td>'
        + '<td>' + statusTag(c.status) + '</td>'
        + '<td>' + esc(c.owner || '-') + '</td>'
        + '<td class="muted">' + ((c.tokens_in || 0) + (c.tokens_out || 0)) + '</td>'
        + '<td><a class="tag brand" href="#/case/' + encodeURIComponent(c.id) + '">打开</a></td></tr>';
    }
    box.innerHTML = '<table><thead><tr><th>时间</th><th>标题</th><th>项目</th><th>模块</th><th>分级</th><th>状态</th><th>负责人</th><th>tokens</th><th></th></tr></thead><tbody>'
      + rows + '</tbody></table>';
  } catch (e) { box.innerHTML = '<div class="notice err">加载失败：' + esc(e.message) + '</div>'; }
}

/* ---------------- new case ---------------- */
function renderNew() {
  app.innerHTML = `
  <div class="card">
    <h2>新建案件</h2>
    <div class="grid2">
      <label class="field"><span>标题 *</span><input id="f-title" placeholder="如：OTA 强制升级不下载"></label>
      <label class="field"><span>问题发生时间 *</span><input id="f-time" placeholder="2026-11-24 18:47:21"></label>
      <label class="field"><span>时间口径</span>
        <select id="f-timetype"><option value="pc">PC 时间（日志行首）</option><option value="device">设备时间（RTC）</option></select></label>
      <label class="field"><span>分级</span>
        <select id="f-grade"><option value="P1" selected>P1（有特点，需要给开发证据）</option><option value="P0">P0（高频/跨方/需复盘）</option><option value="P2">P2（一眼可见）</option></select></label>
      <label class="field"><span>项目</span><input id="f-project" list="projects" placeholder="如：项目A / 车型B"></label>
      <label class="field"><span>模块</span><input id="f-module" list="modules" placeholder="如：OTA / AEB / 流媒体"></label>
      <label class="field"><span>版本</span><input id="f-version" placeholder="如：SOC-1.1.5_MCU-1.1.1"></label>
    </div>
    <datalist id="projects"></datalist><datalist id="modules"></datalist>
    <label class="field"><span>现象描述</span><textarea id="f-symptom" placeholder="做了什么 → 预期 → 实际；复现次数；有无成功对照"></textarea></label>
    <label class="field"><span>输出模式（影响 token 消耗）</span></label>
    <div class="row" style="margin:-6px 0 14px">
      <label><input type="radio" name="mode" value="lite" checked> 轻量分析（结论 + 交接单，约 2~4K tokens）</label>
      <label><input type="radio" name="mode" value="full"> 完整报告（额外生成 md 报告与六字段，约 6~10K tokens）</label>
    </div>
    <div class="drop" id="drop">点击选择或拖入日志文件（.rtf / .log / .txt / .pcap，可多选）</div>
    <input type="file" id="file" multiple accept=".rtf,.log,.txt,.pcap,.cap,.pcapng" style="display:none">
    <div class="filelist" id="filelist"></div>
    <div class="row" style="margin-top:16px">
      <button class="primary" id="btn-submit">创建并预处理</button>
      <span class="muted" id="submit-hint"></span>
    </div>
  </div>`;

  getFacets().then(() => {
    const pj = facets.projects.map(x => '<option value="' + esc(x) + '">').join('');
    const md = facets.modules.map(x => '<option value="' + esc(x) + '">').join('');
    document.getElementById('projects').innerHTML = pj;
    document.getElementById('modules').innerHTML = md;
  });

  const drop = document.getElementById('drop');
  const fileInput = document.getElementById('file');
  let files = [];
  const list = document.getElementById('filelist');
  function refresh() {
    list.innerHTML = files.map((f, i) =>
      `<div><span>${esc(f.name)}</span><span class="muted">${(f.size / 1024).toFixed(1)} KB</span>
       <span class="grow"></span><a href="#" data-i="${i}" class="rm muted">移除</a></div>`).join('');
    list.querySelectorAll('.rm').forEach(a => a.onclick = ev => { ev.preventDefault(); files.splice(+a.dataset.i, 1); refresh(); });
  }
  drop.onclick = () => fileInput.click();
  fileInput.onchange = () => { files = files.concat(Array.from(fileInput.files)); fileInput.value = ''; refresh(); };
  drop.ondragover = e => { e.preventDefault(); drop.classList.add('over'); };
  drop.ondragleave = () => drop.classList.remove('over');
  drop.ondrop = e => { e.preventDefault(); drop.classList.remove('over'); files = files.concat(Array.from(e.dataTransfer.files)); refresh(); };

  document.getElementById('btn-submit').onclick = async () => {
    const title = document.getElementById('f-title').value.trim();
    const time = document.getElementById('f-time').value.trim();
    if (!title || !time) { toast('请填写标题和问题时间'); return; }
    if (!files.length) { toast('请至少选一个日志文件'); return; }
    const btn = document.getElementById('btn-submit');
    btn.disabled = true;
    const hint = document.getElementById('submit-hint');
    try {
      hint.textContent = '创建案件…';
      const c = await api('/api/cases', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title, event_time: time,
          time_type: document.getElementById('f-timetype').value,
          project: document.getElementById('f-project').value.trim(),
          module: document.getElementById('f-module').value.trim(),
          version: document.getElementById('f-version').value.trim(),
          symptom: document.getElementById('f-symptom').value.trim(),
          grade: document.getElementById('f-grade').value,
          output_mode: document.querySelector('input[name=mode]:checked').value,
        }),
      });
      for (let i = 0; i < files.length; i++) {
        hint.textContent = `上传文件 ${i + 1}/${files.length}：${files[i].name}`;
        const r = await fetch('/api/cases/' + encodeURIComponent(c.id) + '/upload?name=' + encodeURIComponent(files[i].name),
          { method: 'POST', body: files[i], headers: { 'Content-Type': 'application/octet-stream' } });
        if (!r.ok) throw new Error('上传失败 ' + files[i].name);
      }
      hint.textContent = '预处理中（RTF 转换 / 切片）…';
      await api('/api/cases/' + encodeURIComponent(c.id) + '/preprocess', { method: 'POST' });
      location.hash = '#/case/' + encodeURIComponent(c.id);
    } catch (e) {
      toast('失败：' + e.message);
      btn.disabled = false;
      hint.textContent = '';
    }
  };
}

/* ---------------- case detail ---------------- */
async function renderCase(id) {
  let c;
  try { c = await api('/api/cases/' + encodeURIComponent(id)); }
  catch (e) { app.innerHTML = '<div class="notice err">案件不存在：' + esc(e.message) + '</div>'; return; }
  lastStatus = c.status;
  const p = c.preprocess || {};
  const evFiles = (p.files || []).map(f => {
    let s = f.name + '：';
    if (f.kind === 'rtf') s += '转换 ' + (f.convert || '-') + '，窗口内 ' + (f.lines_in_window == null ? '-' : f.lines_in_window) + ' / ' + (f.lines_total == null ? '-' : f.lines_total) + ' 行';
    else if (f.kind === 'log') s += '窗口内 ' + (f.lines_in_window == null ? '-' : f.lines_in_window) + ' / ' + (f.lines_total == null ? '-' : f.lines_total) + ' 行';
    else if (f.kind === 'pcap') s += '统计已生成';
    return '<div class="muted">' + esc(s) + '</div>';
  }).join('');
  const u = c.usage || {};
  const tokenKpi = `<div class="kpi">
      <div><span class="muted">输入 tokens</span><b>${u.prompt_tokens || 0}</b></div>
      <div><span class="muted">输出 tokens</span><b>${u.completion_tokens || 0}</b></div>
      <div><span class="muted">AI 调用</span><b>${u.calls || 0} 次</b></div>
    </div>`;
  const logs = (c.logs || []).slice(-8).map(x => '<div>' + esc(x) + '</div>').join('');
  const analyzing = c.status === 'analyzing';

  app.innerHTML = `
  <div class="card">
    <div class="row">
      <h2 style="margin:0">${esc(c.title)}</h2>
      ${statusTag(c.status)}
      <span class="grow"></span>
      <button id="btn-pre">重新预处理</button>
      <button class="primary" id="btn-ai-lite" ${analyzing ? 'disabled' : ''}>AI 分析（轻量·省 token）</button>
      <button id="btn-ai-full" ${analyzing ? 'disabled' : ''}>AI 分析（完整报告）</button>
      <button id="btn-cancel" ${analyzing ? '' : 'style="display:none"'}>取消分析</button>
      <button id="btn-md">导出报告 .md</button>
      <button id="btn-xlsx">导出六字段 .xlsx</button>
    </div>
    <div class="muted" style="margin:8px 0">
      时间 ${esc(c.event_time)}（${c.time_type === 'device' ? '设备时间' : 'PC 时间'}） ·
      项目/模块 ${esc(c.project || '-')} / ${esc(c.module || '-')} ·
      版本 ${esc(c.version || '-')} · 分级 ${esc(c.grade)} · ${modeLabel(c.output_mode)} ·
      负责人 ${esc(c.owner || '-')} · 创建于 ${esc(c.created_at)}
    </div>
    ${c.symptom ? '<div style="white-space:pre-wrap">' + esc(c.symptom) + '</div>' : ''}
    ${c.error ? '<div class="notice err" style="margin-top:10px">' + esc(c.error) + '</div>' : ''}
  </div>
  <div class="card">
    <h2>预处理</h2>
    <div class="muted">时间窗：${esc(p.window || '未生成')} · 证据 ${p.evidence_chars || 0} 字符（硬上限 16000）</div>
    ${evFiles}
    <div style="margin-top:10px"><button id="btn-ev">查看发送给 AI 的证据</button></div>
    <pre class="evidence" id="ev-box" style="display:none"></pre>
  </div>
  <div class="card"><h2>用量</h2>${tokenKpi}</div>
  <div class="card"><h2>日志</h2><div class="logs" id="logs">${logs || '<span class="muted">暂无</span>'}</div></div>
  <div id="result"></div>`;

  document.getElementById('btn-pre').onclick = async () => {
    try { toast('预处理中…'); await api('/api/cases/' + encodeURIComponent(id) + '/preprocess', { method: 'POST' }); renderCase(id); }
    catch (e) { toast('预处理失败：' + e.message); }
  };
  document.getElementById('btn-ai-lite').onclick = () => runAnalyze(id, 'lite');
  document.getElementById('btn-ai-full').onclick = () => runAnalyze(id, 'full');
  const btnCancel = document.getElementById('btn-cancel');
  if (btnCancel) btnCancel.onclick = async () => {
    try { await api('/api/cases/' + encodeURIComponent(id) + '/cancel', { method: 'POST' }); toast('已取消'); renderCase(id); }
    catch (e) { toast(e.message); }
  };
  document.getElementById('btn-md').onclick = () => window.open('/api/cases/' + encodeURIComponent(id) + '/report', '_blank');
  document.getElementById('btn-xlsx').onclick = () => window.open('/api/cases/' + encodeURIComponent(id) + '/report.xlsx', '_blank');
  document.getElementById('btn-ev').onclick = async () => {
    const box = document.getElementById('ev-box');
    if (box.style.display !== 'none') { box.style.display = 'none'; return; }
    try { box.textContent = await api('/api/cases/' + encodeURIComponent(id) + '/evidence'); box.style.display = 'block'; }
    catch (e) { toast('暂无证据，请先预处理'); }
  };

  if (c.result) renderResult(c.result);
  if (analyzing) startPoll(id);
}

async function runAnalyze(id, mode) {
  try {
    await api('/api/cases/' + encodeURIComponent(id) + '/analyze', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ output_mode: mode }),
    });
    toast('已开始' + (mode === 'full' ? '完整报告' : '轻量') + '分析…');
    lastStatus = '';
    renderCase(id);
  } catch (e) { toast(e.message); }
}

function startPoll(id) {
  stopPoll();
  pollTimer = setInterval(async () => {
    try {
      const c = await api('/api/cases/' + encodeURIComponent(id));
      if (c.status !== lastStatus) { lastStatus = c.status; renderCase(id); }
      if (c.status !== 'analyzing') stopPoll();
    } catch (e) { stopPoll(); }
  }, 2000);
}

/* ---------------- result ---------------- */
function renderResult(r) {
  const b = r.boundary || {};
  let html = '<div class="card"><h2>分析结果</h2>'
    + '<div class="boundary"><div class="big">' + esc(b.conclusion || r.summary || '') + '</div>'
    + '<div class="muted">定界层：' + esc(b.layer || '-') + ' · 归属：' + esc(b.side || '-') + (b.confidence ? ' · 置信度 ' + esc(b.confidence) : '') + '</div></div>';
  const tl = r.timeline || [];
  if (tl.length) {
    html += '<h3>时间线</h3><table><thead><tr><th style="width:110px">时间</th><th>事件</th><th>证据</th></tr></thead><tbody>'
      + tl.map(x => `<tr><td>${esc(x.time)}</td><td>${esc(x.event)}</td><td class="muted">${esc(x.evidence)}</td></tr>`).join('') + '</tbody></table>';
  }
  const layers = r.layers || [];
  if (layers.length) {
    html += '<h3 style="margin-top:18px">分层定界</h3><table><thead><tr><th style="width:70px">层</th><th style="width:90px">判定</th><th>证据</th></tr></thead><tbody>'
      + layers.map(x => `<tr><td>${esc(x.layer)}</td><td>${esc(x.verdict)}</td><td class="muted">${esc(x.evidence)}</td></tr>`).join('') + '</tbody></table>';
  }
  const conf = r.confirmed_by_test || [];
  if (conf.length) html += '<h3 style="margin-top:18px">测试已确认</h3><ul>' + conf.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul>';
  if (r.suspected_mechanism) {
    html += '<h3 style="margin-top:18px">疑似机制（待开发确认）</h3><div class="boundary" style="border-left-color:#b45309;background:#fffaf0">' + esc(r.suspected_mechanism) + '</div>';
  }
  const pending = r.pending || [];
  if (pending.length) {
    html += '<h3 style="margin-top:18px">待确认项</h3><table><thead><tr><th>待确认</th><th style="width:90px">找谁</th><th>怎么验证</th></tr></thead><tbody>'
      + pending.map(x => `<tr><td>${esc(x.item)}</td><td>${esc(x.owner)}</td><td class="muted">${esc(x.how)}</td></tr>`).join('') + '</tbody></table>';
  }
  const next = r.next_steps || [];
  if (next.length) html += '<h3 style="margin-top:18px">下一步</h3><ul>' + next.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul>';
  if (r.handoff) {
    html += '<h3 style="margin-top:18px">交接单</h3><pre class="evidence" style="background:#f7f9fc;color:#1f2329;border:1px solid #e3e6ea">' + esc(r.handoff) + '</pre>'
      + '<button id="btn-copy">复制交接单</button>';
  }
  if (r.report_md) html += '<h3 style="margin-top:18px">完整报告（markdown）</h3><div class="md">' + md(r.report_md) + '</div>';
  html += '</div>';
  document.getElementById('result').innerHTML = html;
  const cp = document.getElementById('btn-copy');
  if (cp) cp.onclick = () => { navigator.clipboard.writeText(r.handoff || ''); toast('已复制'); };
}

function md(src) {
  const lines = esc(src).split('\n');
  let out = [], list = false, table = false;
  const flush = () => { if (list) { out.push('</ul>'); list = false; } if (table) { out.push('</tbody></table>'); table = false; } };
  const inline = s => s.replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>').replace(/`([^`]+)`/g, '<code>$1</code>');
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (/^\|.*\|$/.test(line.trim())) {
      if (!table) { flush(); table = true; out.push('<table><thead>'); }
      const cells = line.trim().replace(/^\||\|$/g, '').split('|');
      if (i + 1 < lines.length && /^\|[\s:-]+\|/.test(lines[i + 1].trim())) {
        out.push('<tr>' + cells.map(x => '<th>' + inline(x.trim()) + '</th>').join('') + '</tr></thead><tbody>');
        i++;
      } else out.push('<tr>' + cells.map(x => '<td>' + inline(x.trim()) + '</td>').join('') + '</tr>');
      continue;
    }
    if (/^\s*[-*]\s+/.test(line)) {
      if (!list) { flush(); list = true; out.push('<ul>'); }
      out.push('<li>' + inline(line.replace(/^\s*[-*]\s+/, '')) + '</li>');
      continue;
    }
    const h = line.match(/^(#{1,3})\s+(.*)$/);
    if (h) { flush(); out.push('<h' + h[1].length + '>' + inline(h[2]) + '</h' + h[1].length + '>'); continue; }
    if (!line.trim()) { flush(); continue; }
    flush(); out.push('<p>' + inline(line) + '</p>');
  }
  flush();
  return out.join('');
}

/* ---------------- settings ---------------- */
async function loadProviders() {
  if (!providers) providers = await api('/api/providers');
  return providers;
}

async function renderSettings() {
  const [mine, provs] = await Promise.all([api('/api/me'), loadProviders()]);
  const cur = provs.find(p => p.id === mine.provider) || provs[0];
  app.innerHTML = `
  <div class="card">
    <h2>模型设置（仅对当前账号 ${esc(mine.username)} 生效）</h2>
    <div class="notice ${mine.has_key ? 'ok' : ''}">${mine.has_key ? '已配置 Key：' + esc(mine.api_key_masked || '') : '尚未配置 Key，AI 分析不可用。'}</div>
    <div class="grid2">
      <label class="field"><span>厂商</span>
        <select id="c-provider">
          ${provs.map(p => `<option value="${p.id}" ${p.id === mine.provider ? 'selected' : ''}>${esc(p.label)}</option>`).join('')}
        </select></label>
      <label class="field"><span>API Key（只保存在本机，仅当前账号可见）</span>
        <input id="c-key" type="password" placeholder="${mine.has_key ? '已保存，留空表示不修改' : '粘贴厂商控制台的 Key'}"></label>
      <label class="field"><span>Base URL</span><input id="c-base" value="${esc(mine.base_url || cur.base_url)}"></label>
      <label class="field"><span>模型</span>
        <input id="c-model" list="model-list" value="${esc(mine.model || '')}" placeholder="选择或手填模型名">
        <datalist id="model-list"></datalist></label>
      <label class="field"><span>技能目录（你自己的 skill，需含 scripts/）</span>
        <input id="c-skill" value="${esc(mine.skill_dir)}"></label>
    </div>
    <div class="muted" id="prov-note" style="margin:-4px 0 10px"></div>
    <label class="field"><span>演示模式（不调用 AI、0 token，用于熟悉界面）</span>
      <label><input type="checkbox" id="c-mock" ${mine.mock ? 'checked' : ''}> 开启演示模式</label></label>
    <div class="row">
      <button class="primary" id="btn-save">保存</button>
      <button id="btn-models">从厂商获取模型列表</button>
      <button id="btn-test">测试连接</button>
      <span class="muted" id="test-out"></span>
    </div>
  </div>
  <div class="card muted">
    <b>说明</b><br>
    · 每个账号有独立的 Key、模型、技能目录；同事的配置互不影响。<br>
    · 模型下拉框默认是各厂商参考列表；点「从厂商获取模型列表」会调用厂商 <code>/models</code> 接口拿真实列表（需要 Key 可用）。<br>
    · 单次分析有硬限制：证据 16000 字符、max_tokens 1300/2600、超时 240 秒自动停止，不需要手动配。<br>
    · 案件页「取消分析」可随时中止；超时后状态会标为出错。
  </div>`;

  const provSelect = document.getElementById('c-provider');
  const note = document.getElementById('prov-note');
  const modelList = document.getElementById('model-list');

  function fillModels(list) {
    modelList.innerHTML = (list || []).map(m => '<option value="' + esc(m) + '">').join('');
  }
  function showNote(p) {
    note.innerHTML = esc(p.note || '') + (p.key_hint ? ' · Key 格式：' + esc(p.key_hint) : '')
      + (p.docs ? ' · <a href="' + esc(p.docs) + '" target="_blank">文档</a>' : '');
  }
  function onProviderChange(resetBase) {
    const p = provs.find(x => x.id === provSelect.value) || provs[0];
    showNote(p);
    if (resetBase) document.getElementById('c-base').value = p.base_url || '';
    fillModels(p.models || []);
    const curModel = document.getElementById('c-model').value;
    if (!curModel && (p.models || []).length) document.getElementById('c-model').value = p.models[0];
  }
  provSelect.onchange = () => onProviderChange(true);
  onProviderChange(false);

  document.getElementById('btn-models').onclick = async () => {
    const out = document.getElementById('test-out');
    out.textContent = '获取中…';
    try {
      const r = await api('/api/me/models', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: provSelect.value,
          base_url: document.getElementById('c-base').value.trim(),
          api_key: document.getElementById('c-key').value.trim() || undefined,
        }),
      });
      fillModels(r.models);
      out.textContent = r.source === 'api' ? `已获取 ${r.models.length} 个真实模型，点模型输入框选择` : '厂商接口不可用，已显示参考列表（可手填模型名）';
    } catch (e) { out.textContent = '获取失败：' + e.message; }
  };

  document.getElementById('btn-save').onclick = async () => {
    try {
      await api('/api/me/settings', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: provSelect.value,
          model: document.getElementById('c-model').value.trim(),
          base_url: document.getElementById('c-base').value.trim(),
          skill_dir: document.getElementById('c-skill').value.trim(),
          api_key: document.getElementById('c-key').value.trim() || undefined,
          mock: document.getElementById('c-mock').checked,
        }),
      });
      toast('已保存');
      me = await api('/api/me');
      renderSettings();
    } catch (e) { toast('保存失败：' + e.message); }
  };

  document.getElementById('btn-test').onclick = async () => {
    const out = document.getElementById('test-out');
    out.textContent = '测试中…';
    try {
      const r = await api('/api/me/test', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: provSelect.value,
          model: document.getElementById('c-model').value.trim(),
          base_url: document.getElementById('c-base').value.trim(),
          api_key: document.getElementById('c-key').value.trim() || undefined,
        }),
      });
      out.textContent = r.ok ? ('连接正常：' + (r.reply || '')) : ('失败：' + (r.error || ''));
    } catch (e) { out.textContent = '失败：' + e.message; }
  };
}

boot();
