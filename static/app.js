/* 车载日志问题定位控制台 - frontend (v0.6.2) */
const app = document.getElementById('app');
let pollTimer = null;
let toastTimer = null;
let me = null;
let providers = null;
let cat = { status_labels: {}, transitions: {}, manual_targets: [] };
let facets = { projects: [], modules: [] };
let usersCache = null;
let appVersion = '1.1.3';
const listState = { q: '', project: '', module: '', status: '', grade: '', mine: false, assigned: false, sort: 'updated_at', order: 'desc', page: 1, page_size: 20, trash: false };
const EVENT_LABELS = {
  create: '创建', update: '编辑', assign: '指派', delete: '删除', restore: '恢复',
  upload: '上传附件', delete_file: '删除附件', comment: '评论', status: '状态变更',
  preprocess_start: '开始预处理', preprocess_done: '预处理完成', preprocess_error: '预处理失败',
  analyze_start: '开始分析', analyze_done: '分析完成', analyze_error: '分析失败',
  analyze_timeout: '分析超时', analyze_cancel: '取消分析', analyze_interrupted: '分析中断',
  link_add: '关联BUG', link_remove: '取消关联', merge_in: '合并入本案',
  merged: '已合并', unmerge: '取消合并', unmerged: '取消合并',
  result_edit: '人工改稿', result_revert: '回退 AI 原稿',
};

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
function toast(msg, type, opts) {
  if (window.BUGUI) return window.BUGUI.toast(msg, type || 'info', opts);
  console.log(msg);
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
  const cls = { analyzing: 'brand', done: 'ok', closed: '', preprocessed: 'ok', error: 'err', cancelled: 'warn', dev_confirm: 'warn', fixed: 'brand', verified: 'ok' };
  return '<span class="tag ' + (cls[s] || '') + '">' + esc(cat.status_labels[s] || s) + '</span>';
}
function statusLabel(s) { return cat.status_labels[s] || s; }
function modeLabel(m) { return m === 'full' ? '完整报告' : '轻量分析'; }
const PROFILE_LABELS = { p2: '标准 · P2目标', p1: '增强 · P1', p0: '调查 · P0' };
function profileLabel(p) { return PROFILE_LABELS[p] || ''; }
function stopPoll() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }

/* ---------------- boot & login ---------------- */
window.addEventListener('hashchange', () => { if (me) route(); });
window.addEventListener('load', boot);

async function boot() {
  try {
    me = await api('/api/me');
    renderUserBox();
    await loadCatalog();
    bindGlobalSearch();
    BUGUI.setShellMode('app');
    api('/api/health').then(function (h) {
      if (h && h.version) { appVersion = h.version; BUGUI.setStatusbar({ version: appVersion, online: true }); }
    }).catch(function () {});
    BUGUI.setStatusbar({ version: appVersion, online: true });
    document.addEventListener('bugui:drawer-closed', function () {
      if (window._returnLegacySections) window._returnLegacySections();
    });
    document.addEventListener('bugui:drawer-opening', function () {
      if (window._returnLegacySections) window._returnLegacySections();
    });
    route();
    refreshNotifyBadge();
    setInterval(refreshNotifyBadge, 60000);
  } catch (e) { renderLogin(); }
}

function bindGlobalSearch() {
  const gq = document.getElementById('global-q');
  if (!gq) return;
  gq.onkeydown = (e) => {
    const q = gq.value.trim();
    if (e.key === 'Enter' && q) location.hash = '#/search/' + encodeURIComponent(q);
  };
}

async function refreshNotifyBadge() {
  if (!me) return;
  try {
    const d = await api('/api/notifications?unread=1&limit=1');
    const badge = document.getElementById('notify-badge');
    if (badge) {
      badge.style.display = d.unread ? 'inline-block' : 'none';
      badge.textContent = d.unread ? String(d.unread) : '';
    }
  } catch (e) { /* ignore */ }
}
async function loadCatalog() {
  try {
    const f = await api('/api/cases/facets');
    facets = f;
    cat = { status_labels: f.status_labels || {}, transitions: f.transitions || {}, manual_targets: f.manual_targets || [] };
  } catch (e) { /* ignore */ }
}

function renderUserBox() {
  const box = document.getElementById('userbox');
  const navAdmin = document.getElementById('nav-admin');
  if (!box) return;
  if (!me) {
    box.innerHTML = '';
    if (navAdmin) navAdmin.style.display = 'none';
    return;
  }
  box.innerHTML = esc(me.username) + ' <span class="tag brand">' + esc(me.role_label || '') + '</span>'
    + ' <a href="#" id="logout">退出</a>';
  if (navAdmin) navAdmin.style.display = me.is_admin ? '' : 'none';
  document.getElementById('logout').onclick = async (e) => {
    e.preventDefault();
    await api('/api/auth/logout', { method: 'POST' });
    me = null; renderUserBox(); renderLogin();
  };
}

function renderLogin(register) {
  stopPoll();
  BUGUI.setShellMode('login');
  BUGUI.setInsightRail([], []);
  BUGUI.setStatusbar({ version: appVersion, online: true });
  app.innerHTML = `
  <div class="card login-card">
    <h2>${register ? '注册账号' : '登录'}</h2>
    <div class="muted" style="margin-bottom:12px">本地多账号：每个人的模型配置、API Key、技能目录互相独立。${register && '<br>第一个注册的账号会成为管理员。'}</div>
    <label class="field"><span>用户名</span><input id="l-user" placeholder="2~20 位"></label>
    <label class="field"><span>密码</span><input id="l-pass" type="password" placeholder="至少 6 位"></label>
    <div class="row">
      <button class="primary" id="l-go" data-tip="登录/注册并进入 BUG 控制台">${register ? '注册并登录' : '登录'}</button>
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
      await api('/api/auth/' + (register ? 'register' : 'login'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      });
      me = await api('/api/me');
      renderUserBox(); await loadCatalog();
      BUGUI.setShellMode('app');
      location.hash = '#/'; route();
    } catch (e2) { err.textContent = e2.message; err.style.display = 'block'; }
  };
  document.getElementById('l-go').onclick = go;
  document.getElementById('l-pass').onkeydown = (e) => { if (e.key === 'Enter') go(); };
  api('/api/auth/dingtalk/status').then(s => {
    if (!s.enabled) return;
    const card = app.querySelector('.login-card');
    const row = document.createElement('div');
    row.className = 'row';
    row.style.marginTop = '12px';
    row.innerHTML = '<button id="dd-login" data-tip="使用企业钉钉账号登录">钉钉扫码登录</button><span class="muted">使用企业钉钉账号登录（首次登录自动建号，角色 tester）</span>';
    card.appendChild(row);
    document.getElementById('dd-login').onclick = async () => {
      try { const r = await api('/api/auth/dingtalk/authorize'); location.href = r.url; }
      catch (e) { toast(e.message, 'error'); }
    };
  }).catch(() => {});
}

/* ---------------- router ---------------- */
function route() {
  stopPoll();
  refreshNotifyBadge();
  BUGUI.setShellMode('app');
  BUGUI.setActiveNav();
  const h = location.hash.replace(/^#\/?/, '');
  if (!h.startsWith('case/')) {
    BUGUI.setInsightRail([], []);
    BUGUI.setStatusbar({ version: appVersion, online: true });
  }
  if (h.startsWith('case/')) return renderCase(decodeURIComponent(h.slice(5)));
  if (h === 'new') return renderNew();
  if (h === 'settings') return renderSettings();
  if (h === 'admin') return renderAdmin();
  if (h === 'notifications') return renderNotifications();
  if (h === 'knowledge') return renderKnowledge();
  if (h === 'stats') return renderStats();
  if (h === 'projects') return renderProjects();
  if (h.startsWith('projects/')) return renderProjectDetail(decodeURIComponent(h.slice(9)));
  if (h.startsWith('search/')) return renderSearch(decodeURIComponent(h.slice(7)));
  return renderCases();
}

/* ---------------- notifications ---------------- */
let notifyFilter = '';
const NOTIFY_LABELS = {
  assign: '被指派', analysis: '分析完成', analysis_error: '分析失败/超时',
  status: '状态变更', comment: '新评论',
};

async function renderNotifications() {
  app.innerHTML = '<div class="card"><div class="spinner"></div>加载中…</div>';
  let d;
  try {
    const qs = new URLSearchParams({ limit: '100' });
    if (notifyFilter) qs.set('type', notifyFilter);
    d = await api('/api/notifications?' + qs.toString());
  } catch (e) { app.innerHTML = '<div class="notice err">加载失败：' + esc(e.message) + '</div>'; return; }
  const typeOpts = (d.types || []).map(t =>
    '<option value="' + t.id + '"' + (t.id === notifyFilter ? ' selected' : '') + '>' + esc(t.label) + '</option>').join('');
  const rows = d.items.map(n => `
    <div class="filerow" style="align-items:flex-start">
      <div style="min-width:150px" class="muted">${esc(n.created_at || '')}</div>
      <div class="grow" style="${n.read ? 'opacity:.6' : ''}">
        <span class="tag">${esc(NOTIFY_LABELS[n.type] || n.type)}</span>
        <b>${esc(n.title)}</b>${n.read ? '' : ' <span class="tag warn">未读</span>'}
        ${n.body ? '<div class="muted">' + esc(n.body) + '</div>' : ''}
      </div>
      <div>${n.read ? '' : '<button class="mini" data-read="' + n.id + '" data-tip="把这条通知标为已读">标为已读</button> '}${n.case_id ? '<button class="mini" data-open="' + esc(n.case_id) + '" data-tip="打开这条通知对应的 BUG">打开BUG</button>' : ''}</div>
    </div>`).join('') || '<div class="muted">暂无通知</div>';
  app.innerHTML = `
  <div class="card">
    <div class="row"><h2 style="margin:0">通知</h2><span class="muted">未读 ${d.unread} 条</span><span class="grow"></span>
      <select id="n-type"><option value="">全部类型</option>${typeOpts}</select>
      <button id="btn-read-all" ${d.unread ? '' : 'disabled'}>全部标为已读</button>
      <button onclick="location.hash='#/'" data-tip="返回 BUG 库">返回BUG</button></div>
    <div style="margin-top:12px">${rows}</div>
  </div>
  <div class="card muted">通知来源：BUG被指派、分析完成/失败/超时、状态变更、新评论。管理员可在「管理」页配置哪些事件发站内信、哪些同步钉钉群机器人。</div>`;
  document.getElementById('n-type').onchange = (e) => {
    notifyFilter = e.target.value;
    renderNotifications();
  };
  document.getElementById('btn-read-all').onclick = async () => {
    try { await api('/api/notifications/read', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }); toast('已全部标为已读'); refreshNotifyBadge(); renderNotifications(); }
    catch (e) { toast(e.message, 'error'); }
  };
  app.querySelectorAll('[data-read]').forEach(b => b.onclick = async () => {
    try { await api('/api/notifications/read', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids: [+b.dataset.read] }) }); refreshNotifyBadge(); renderNotifications(); }
    catch (e) { toast(e.message, 'error'); }
  });
  app.querySelectorAll('[data-open]').forEach(b => b.onclick = async () => {
    location.hash = '#/case/' + encodeURIComponent(b.dataset.open);
  });
}

/* ---------------- knowledge base ---------------- */
let knowledgeFilter = '';

async function renderKnowledge() {
  app.innerHTML = '<div class="card"><div class="spinner"></div>加载中…</div>';
  let data;
  try {
    data = await api('/api/knowledge' + (knowledgeFilter ? '?project=' + encodeURIComponent(knowledgeFilter) : ''));
  } catch (e) {
    app.innerHTML = '<div class="notice err">加载失败：' + esc(e.message) + '</div>';
    return;
  }
  const rows = data.items.map(d =>
    '<tr><td>' + esc(d.title) + (d.project ? '' : ' <span class="tag">通用</span>') + '</td>'
    + '<td>' + esc(d.project || '-') + '</td>'
    + '<td>' + esc(d.doc_type_label) + '</td>'
    + '<td class="muted">' + d.size + ' 字符 · ' + esc(d.updated_at || '') + '</td>'
    + '<td><button class="mini" data-view="' + d.id + '" data-tip="预览知识库文档">查看</button>'
    + (me.is_admin ? ' <button class="mini danger" data-del="' + d.id + '" data-tip="删除该知识库文档">删除</button>' : '') + '</td></tr>').join('')
    || '<tr><td colspan="5" class="muted">暂无文档</td></tr>';
  const typeOpts = data.doc_types.map(t => '<option value="' + t.id + '">' + esc(t.label) + '</option>').join('');
  const addForm = me.is_admin ? `
    <div class="card">
      <h2>添加文档（管理员）</h2>
      <div class="grid2">
        <label class="field"><span>标题</span><input id="k-title" maxlength="120"></label>
        <label class="field"><span>项目（留空=通用）</span><input id="k-project" placeholder="如：项目A"></label>
        <label class="field"><span>类型</span><select id="k-type">${typeOpts}</select></label>
        <label class="field"><span>从文件载入（.md / .txt）</span><input type="file" id="k-file" accept=".md,.txt,.markdown"></label>
      </div>
      <label class="field"><span>内容</span><textarea id="k-content" style="min-height:180px" placeholder="粘贴状态机/协议字段/项目档案…"></textarea></label>
      <div class="row"><button class="primary" id="btn-k-add">保存文档</button><span class="muted" id="k-msg"></span></div>
    </div>` : '';

  app.innerHTML = `
  <div class="card">
    <div class="row"><h2 style="margin:0">知识库</h2><span class="grow"></span>
      <input id="k-filter" placeholder="按项目筛选" value="${esc(knowledgeFilter)}" style="width:160px">
      <button id="btn-k-filter">筛选</button></div>
    <div class="muted" style="margin:8px 0">AI 分析时会按BUG的「项目 + 标题 + 现象 + 模块」自动检索相关文档片段，作为“依据”注入证据包。留空项目 = 通用文档。</div>
    <table><thead><tr><th>标题</th><th>项目</th><th>类型</th><th>更新</th><th></th></tr></thead><tbody>${rows}</tbody></table>
    <div id="k-view" style="margin-top:12px"></div>
  </div>
  <div class="card">
    <h2>检索预览</h2>
    <div class="row"><input id="k-q" placeholder="输入关键词，如 0x55 GBK 解析" style="flex:1"><button id="btn-k-search">检索</button></div>
    <div id="k-results" style="margin-top:10px"></div>
  </div>
  ${addForm}`;

  document.getElementById('btn-k-filter').onclick = () => {
    knowledgeFilter = document.getElementById('k-filter').value.trim();
    renderKnowledge();
  };
  app.querySelectorAll('[data-view]').forEach(b => b.onclick = async () => {
    try {
      const d = await api('/api/knowledge/' + b.dataset.view);
      document.getElementById('k-view').innerHTML =
        '<h3>' + esc(d.title) + '</h3><div class="muted">' + esc(d.project || '通用') + ' · '
        + esc(d.doc_type || '') + ' · ' + esc(d.updated_at || '') + '</div>'
        + '<pre class="evidence" style="white-space:pre-wrap">' + esc(d.content || '') + '</pre>';
    } catch (e) { toast(e.message, 'error'); }
  });
  app.querySelectorAll('[data-del]').forEach(b => b.onclick = async () => {
    if (!confirm('删除该文档？')) return;
    try { await api('/api/knowledge/' + b.dataset.del, { method: 'DELETE' }); toast('已删除'); renderKnowledge(); }
    catch (e) { toast(e.message, 'error'); }
  });
  document.getElementById('btn-k-search').onclick = async () => {
    const q = document.getElementById('k-q').value.trim();
    if (!q) return;
    const box = document.getElementById('k-results');
    box.innerHTML = '<div class="spinner"></div>检索中…';
    try {
      const r = await api('/api/knowledge/search', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ project: knowledgeFilter, q, limit: 5 }),
      });
      box.innerHTML = r.items.length ? r.items.map(x =>
        '<div class="comment"><b>' + esc(x.title) + '</b> <span class="muted">score ' + x.score + '</span>'
        + '<p class="muted">' + esc(x.snippet) + '</p></div>').join('') : '<span class="muted">没有匹配的文档</span>';
    } catch (e) { box.innerHTML = '<div class="notice err">' + esc(e.message) + '</div>'; }
  };
  const fileInput = document.getElementById('k-file');
  if (fileInput) {
    fileInput.onchange = () => {
      const f = fileInput.files[0];
      if (!f) return;
      const reader = new FileReader();
      reader.onload = () => {
        document.getElementById('k-content').value = reader.result;
        if (!document.getElementById('k-title').value) document.getElementById('k-title').value = f.name.replace(/\.(md|txt|markdown)$/i, '');
      };
      reader.readAsText(f);
    };
  }
  const addBtn = document.getElementById('btn-k-add');
  if (addBtn) addBtn.onclick = async () => {
    const title = document.getElementById('k-title').value.trim();
    const content = document.getElementById('k-content').value;
    const msg = document.getElementById('k-msg');
    if (!title || !content.trim()) { msg.textContent = '标题和内容不能为空'; return; }
    msg.textContent = '保存中…';
    try {
      await api('/api/knowledge', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title, content,
          project: document.getElementById('k-project').value.trim(),
          doc_type: document.getElementById('k-type').value,
        }),
      });
      toast('已保存');
      renderKnowledge();
    } catch (e) { msg.textContent = e.message; }
  };
}

/* ---------------- cases list ---------------- */
function listQuery() {
  const p = new URLSearchParams();
  for (const k of ['q', 'project', 'module', 'status', 'grade']) {
    const v = document.getElementById('f-' + k);
    if (v && v.value) p.set(k, v.value);
  }
  if (document.getElementById('f-mine') && document.getElementById('f-mine').checked) p.set('mine', '1');
  if (document.getElementById('f-assigned') && document.getElementById('f-assigned').checked) p.set('assigned', '1');
  p.set('sort', document.getElementById('f-sort') ? document.getElementById('f-sort').value : listState.sort);
  p.set('order', document.getElementById('f-order') ? document.getElementById('f-order').value : listState.order);
  return p;
}

/* ---------------- global search ---------------- */
async function renderSearch(q) {
  app.innerHTML = '<div class="card"><div class="spinner"></div>搜索中…</div>';
  let d;
  try { d = await api('/api/search?q=' + encodeURIComponent(q)); }
  catch (e) { app.innerHTML = '<div class="notice err">搜索失败：' + esc(e.message) + '</div>'; return; }
  const caseRows = d.cases.map(c => '<tr><td><a href="#/case/' + encodeURIComponent(c.id) + '">' + esc(c.title) + '</a></td>'
    + '<td>' + statusTag(c.status) + '</td><td>' + esc(c.project || '-') + '</td><td>' + esc(c.module || '-') + '</td></tr>').join('')
    || '<tr><td colspan="4" class="muted">无匹配BUG</td></tr>';
  const docRows = d.documents.map(x => '<tr><td>' + esc(x.title) + '</td><td>' + esc(x.project || '通用') + '</td>'
    + '<td class="muted">' + esc(x.snippet || '') + '</td></tr>').join('')
    || '<tr><td colspan="3" class="muted">无匹配文档</td></tr>';
  const fileRows = d.files.map(f => '<tr><td><a href="#/case/' + encodeURIComponent(f.case_id) + '">' + esc(f.case_title) + '</a></td>'
    + '<td>' + esc(f.name) + '</td><td class="muted">' + ((f.size || 0) / 1024).toFixed(1) + ' KB · ' + esc(f.uploaded_at || '') + '</td></tr>').join('')
    || '<tr><td colspan="3" class="muted">无匹配附件</td></tr>';
  app.innerHTML = `
  <div class="card">
    <div class="row"><h2 style="margin:0">搜索：${esc(d.q)}</h2><span class="grow"></span><a class="tag" href="#/">返回BUG</a></div>
    <div class="muted" style="margin-top:8px">BUG ${d.total.cases} · 知识库文档 ${d.total.documents} · 附件 ${d.total.files}（仅当前账号可见的内容）</div>
  </div>
  <div class="card"><h2>BUG</h2><table><thead><tr><th>标题</th><th>状态</th><th>项目</th><th>模块</th></tr></thead><tbody>${caseRows}</tbody></table></div>
  <div class="card"><h2>知识库文档</h2><table><thead><tr><th>标题</th><th>项目</th><th>命中片段</th></tr></thead><tbody>${docRows}</tbody></table></div>
  <div class="card"><h2>附件</h2><table><thead><tr><th>BUG</th><th>文件名</th><th>大小 / 上传时间</th></tr></thead><tbody>${fileRows}</tbody></table></div>`;
}

async function renderCases() {
  app.innerHTML = '<div class="card"><div class="spinner"></div>加载中…</div>';
  await getFacets();
  usersCache = await api('/api/users').catch(() => []);
  const opt = (arr, cur) => arr.map(x => `<option value="${esc(x)}" ${x === cur ? 'selected' : ''}>${esc(x)}</option>`).join('');
  const st = listState;
  app.innerHTML = `
  <div class="card">
    <div class="row">
      <h2 style="margin:0">${st.trash ? '回收站' : 'BUG库'}</h2><span class="grow"></span>
      <button id="btn-trash">${st.trash ? '返回BUG库' : '回收站'}</button>
      <button id="btn-export" ${st.trash ? 'style="display:none"' : ''}>导出 Excel</button>
      <button class="primary" onclick="location.hash='#/new'" data-tip="上传日志新建 BUG">新建BUG</button>
    </div>
    <div class="row" style="margin-top:12px">
      <input id="f-q" placeholder="搜索标题 / 现象 / 项目 / 模块 / 人员…" style="min-width:240px" value="${esc(st.q)}">
      <select id="f-project"><option value="">全部项目</option>${opt(facets.projects, st.project)}</select>
      <select id="f-module"><option value="">全部模块</option>${opt(facets.modules, st.module)}</select>
      <select id="f-status"><option value="">全部状态</option>${Object.entries(cat.status_labels).map(([k, v]) => `<option value="${k}" ${k === st.status ? 'selected' : ''}>${esc(v)}</option>`).join('')}</select>
      <select id="f-grade"><option value="">全部分级</option>${['P0', 'P1', 'P2'].map(g => `<option ${g === st.grade ? 'selected' : ''}>${g}</option>`).join('')}</select>
      <label class="muted"><input type="checkbox" id="f-mine" ${st.mine ? 'checked' : ''}> 我负责</label>
      <label class="muted"><input type="checkbox" id="f-assigned" ${st.assigned ? 'checked' : ''}> 指派给我</label>
      <select id="f-sort">
        <option value="updated_at" ${st.sort === 'updated_at' ? 'selected' : ''}>按更新时间</option>
        <option value="created_at" ${st.sort === 'created_at' ? 'selected' : ''}>按创建时间</option>
        <option value="event_time" ${st.sort === 'event_time' ? 'selected' : ''}>按问题时间</option>
        <option value="grade" ${st.sort === 'grade' ? 'selected' : ''}>按分级</option>
      </select>
      <select id="f-order"><option value="desc" ${st.order === 'desc' ? 'selected' : ''}>倒序</option><option value="asc" ${st.order === 'asc' ? 'selected' : ''}>正序</option></select>
      <button id="btn-search">搜索</button>
    </div>
  </div>
  <div class="card" id="list-box"><div class="spinner"></div>加载中…</div>`;

  const doSearch = () => { st.page = 1; syncState(); loadCases(); };
  document.getElementById('btn-search').onclick = doSearch;
  document.getElementById('f-q').onkeydown = (e) => { if (e.key === 'Enter') doSearch(); };
  for (const id of ['f-project', 'f-module', 'f-status', 'f-grade', 'f-mine', 'f-assigned', 'f-sort', 'f-order'])
    document.getElementById(id).onchange = doSearch;
  document.getElementById('btn-export').onclick = () => {
    const qs = listQuery();
    window.open('/api/cases/export.xlsx?' + qs.toString(), '_blank');
  };
  document.getElementById('btn-trash').onclick = () => { st.trash = !st.trash; st.page = 1; renderCases(); };
  buildListRail();
  loadCases();
}

function buildListRail() {
  BUGUI.setInsightRail([
    { id: 'list-stats', label: 'BUG 概览', state: 'ready' },
    { id: 'list-recent', label: '最近更新', state: 'ready' },
    { id: 'list-tips', label: '筛选与快捷操作', state: 'pending' },
  ], [], 'BUG 库概览');
  BUGUI.bindRailItems(function (key) {
    if (key === 'list-stats') {
      return {
        title: 'BUG 概览', html: '<div class="spinner"></div>加载中…',
        onOpen: function (body) {
          api('/api/stats?days=7').then(function (d) {
            const kv = [['BUG 总数', d.cases_total], ['分析次数', d.analyses_total],
              ['近 7 天新增', d.days && d.days[0] ? '' : '']];
            body.innerHTML = '<div class="kpi">' + kv.filter(x => x[1] !== undefined && x[1] !== '')
              .map(x => '<div><span class="muted">' + esc(x[0]) + '</span><b>' + esc(String(x[1])) + '</b></div>').join('')
              + '</div><div class="muted" style="margin-top:8px">统计 API：/api/stats?days=7</div>';
          }).catch(function (e) { body.innerHTML = '<div class="muted">加载失败：' + esc(e.message) + '</div>'; });
        },
      };
    }
    if (key === 'list-recent') {
      return {
        title: '最近更新', html: '<div class="spinner"></div>加载中…',
        onOpen: function (body) {
          api('/api/cases?sort=updated_at&order=desc&page=1&page_size=8').then(function (d) {
            body.innerHTML = (d.items || []).map(function (c) {
              return '<div class="filerow"><a href="#/case/' + encodeURIComponent(c.id) + '">' + esc(c.title) + '</a>'
                + '<span class="grow"></span><span class="muted">' + esc(statusLabel(c.status)) + ' · ' + esc(c.updated_at || '') + '</span></div>';
            }).join('') || '<div class="muted">暂无数据</div>';
          }).catch(function (e) { body.innerHTML = '<div class="muted">加载失败：' + esc(e.message) + '</div>'; });
        },
      };
    }
    return {
      title: '筛选与快捷操作',
      html: '<ul><li>顶部搜索支持标题/现象/项目/模块/人员。</li><li>“我负责 / 指派给我”可快速筛选。</li><li>勾选多个 BUG 后可批量指派、改状态、导出缺陷单/报告 ZIP。</li><li>右侧工具随页面变化：BUG 详情页提供分析链路与资料工具。</li></ul>',
    };
  });
}

function syncState() {
  const st = listState;
  for (const k of ['q', 'project', 'module', 'status', 'grade']) {
    const el = document.getElementById('f-' + k);
    if (el) st[k] = el.value;
  }
  st.mine = document.getElementById('f-mine') ? document.getElementById('f-mine').checked : st.mine;
  st.assigned = document.getElementById('f-assigned') ? document.getElementById('f-assigned').checked : st.assigned;
  st.sort = document.getElementById('f-sort') ? document.getElementById('f-sort').value : st.sort;
  st.order = document.getElementById('f-order') ? document.getElementById('f-order').value : st.order;
}

async function loadCases() {
  const box = document.getElementById('list-box');
  if (!box) return;
  const st = listState;
  box.innerHTML = '<div class="spinner"></div>加载中…';
  try {
    const qs = listQuery();
    qs.set('page', st.page); qs.set('page_size', st.page_size);
    const url = st.trash ? '/api/cases/trash?' : '/api/cases?';
    const data = await api(url + qs.toString());
    if (!data.items.length) {
      box.innerHTML = '<div class="muted">' + (st.trash ? '回收站是空的。' : '没有符合条件的BUG。') + '</div>';
      return;
    }
    const statusOpts = cat.manual_targets.map(t => '<option value="' + t + '">' + esc(cat.status_labels[t] || t) + '</option>').join('');
    const batchBar = st.trash ? '' : '<div class="row" id="batch-bar" style="margin-bottom:8px">'
      + '<span class="muted" id="sel-count">已选 0 个</span>'
      + '<select id="batch-assignee"><option value="">指派给…</option>'
      + (usersCache || []).map(u => '<option value="' + esc(u.username) + '">' + esc(u.username) + '</option>').join('') + '</select>'
      + '<button id="btn-batch-assign">批量指派</button>'
      + '<select id="batch-status"><option value="">目标状态…</option>' + statusOpts + '</select>'
      + '<button id="btn-batch-status">批量变更状态</button>'
      + '<button id="btn-batch-defect">批量导出缺陷单</button>'
      + '<button id="btn-batch-reports">批量导出报告 ZIP</button></div>';
    let rows = '';
    let cards = '';
    for (const c of data.items) {
      const open = '<a href="#/case/' + encodeURIComponent(c.id) + '">' + esc(c.title) + '</a>';
      const parts = String(c.event_time || '-').split(' ');
      const timeCell = esc(parts[0] || '-') + (parts[1] ? '<br>' + esc(parts[1]) : '');
      rows += '<tr>'
        + (st.trash ? '' : '<td><input type="checkbox" class="rowchk" value="' + esc(c.id) + '"></td>')
        + '<td class="nowrap">' + timeCell + '</td>'
        + '<td>' + open + '</td>'
        + '<td class="nowrap">' + esc(c.project || '-') + ' / ' + esc(c.module || '-') + '</td>'
        + '<td class="nowrap"><span class="tag">' + esc(c.grade || 'P1') + '</span></td>'
        + '<td class="nowrap">' + statusTag(c.status) + '</td>'
        + '<td class="nowrap">' + esc(c.assignee || c.owner || '-') + '</td>'
        + '<td class="nowrap">' + (st.trash
          ? '<button class="mini" data-restore="' + esc(c.id) + '" data-tip="从回收站恢复">恢复</button>'
            + (me.is_admin ? ' <button class="mini danger" data-hard="' + esc(c.id) + '" data-tip="彻底删除（不可恢复）">彻底删除</button>' : '')
          : '<a class="tag brand" href="#/case/' + encodeURIComponent(c.id) + '">打开</a>') + '</td>'
        + '</tr>';
      cards += '<div class="mobile-case-card" data-case-card="' + esc(c.id) + '">'
        + '<div class="row" style="gap:8px">'
        + (st.trash ? '' : '<input type="checkbox" class="rowchk" value="' + esc(c.id) + '">')
        + '<a class="mobile-case-title" href="#/case/' + encodeURIComponent(c.id) + '">' + esc(c.title) + '</a>'
        + '<span class="grow"></span>' + statusTag(c.status) + '</div>'
        + '<div class="muted" style="margin-top:4px">' + esc(c.project || '-') + ' / ' + esc(c.module || '-') + ' · '
        + esc(c.grade || 'P1') + ' · ' + esc(c.assignee || c.owner || '-') + '</div>'
        + '<div class="muted">' + esc(c.event_time || '-') + '</div>'
        + '<div class="row" style="margin-top:6px">'
        + (st.trash
          ? '<button class="mini" data-restore="' + esc(c.id) + '" data-tip="从回收站恢复">恢复</button>'
          : '<a class="mini" href="#/case/' + encodeURIComponent(c.id) + '">打开 BUG</a>')
        + '</div></div>';
    }
    const pages = Math.max(1, Math.ceil(data.total / (data.page_size || 20)));
    box.innerHTML = batchBar
      + '<div class="desktop-list"><table><thead><tr>'
      + (st.trash ? '' : '<th><input type="checkbox" id="chk-all"></th>')
      + '<th>问题时间</th><th>标题</th><th>项目 / 模块</th><th>分级</th><th>状态</th><th>指派</th><th>操作</th></tr></thead><tbody>'
      + rows + '</tbody></table></div>'
      + '<div class="mobile-list">' + cards + '</div>'
      + '<div class="row pager"><span class="muted">共 ' + data.total + ' 条 · 第 ' + data.page + '/' + pages + ' 页</span><span class="grow"></span>'
      + '<button id="pg-prev" data-tip="上一页" ' + (data.page <= 1 ? 'disabled' : '') + '>上一页</button>'
      + '<button id="pg-next" data-tip="下一页" ' + (data.page >= pages ? 'disabled' : '') + '>下一页</button></div>';
    const prev = document.getElementById('pg-prev'), next = document.getElementById('pg-next');
    prev.onclick = () => { if (st.page > 1) { st.page--; loadCases(); } };
    next.onclick = () => { if (st.page < pages) { st.page++; loadCases(); } };
    if (!st.trash) {
      const selIds = () => Array.from(new Set(Array.from(box.querySelectorAll('.rowchk:checked')).map(x => x.value)));
      const updateCount = () => {
        const el = document.getElementById('sel-count');
        if (el) el.textContent = '已选 ' + selIds().length + ' 个';
      };
      const chkAll = document.getElementById('chk-all');
      if (chkAll) chkAll.onchange = () => { box.querySelectorAll('.desktop-list .rowchk').forEach(x => x.checked = chkAll.checked); updateCount(); };
      box.querySelectorAll('.rowchk').forEach(x => x.onchange = updateCount);
      const batchResult = (r, label) => {
        const failed = r.results.filter(x => !x.ok);
        toast(label + '：成功 ' + r.ok + ' / ' + r.results.length
          + (failed.length ? '，失败 ' + failed.length + '（' + failed.map(f => f.error).slice(0, 2).join('；') + '）' : ''));
      };
      document.getElementById('btn-batch-assign').onclick = async () => {
        const ids = selIds(), assignee = document.getElementById('batch-assignee').value;
        if (!ids.length) { toast('先勾选BUG'); return; }
        if (!assignee) { toast('选择指派对象'); return; }
        try {
          const r = await api('/api/batch/assign', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids, assignee }) });
          batchResult(r, '批量指派'); loadCases();
        } catch (e) { toast(e.message, 'error'); }
      };
      document.getElementById('btn-batch-status').onclick = async () => {
        const ids = selIds(), status = document.getElementById('batch-status').value;
        if (!ids.length) { toast('先勾选BUG'); return; }
        if (!status) { toast('选择目标状态'); return; }
        try {
          const r = await api('/api/batch/status', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids, status }) });
          batchResult(r, '批量变更状态'); loadCases();
        } catch (e) { toast(e.message, 'error'); }
      };
      document.getElementById('btn-batch-defect').onclick = () => {
        const ids = selIds();
        if (!ids.length) { toast('先勾选BUG'); return; }
        window.open('/api/batch/defect.csv?ids=' + encodeURIComponent(ids.join(',')), '_blank');
      };
      document.getElementById('btn-batch-reports').onclick = () => {
        const ids = selIds();
        if (!ids.length) { toast('先勾选BUG'); return; }
        window.open('/api/batch/reports.zip?ids=' + encodeURIComponent(ids.join(',')), '_blank');
      };
    }
    box.querySelectorAll('[data-restore]').forEach(b => b.onclick = async () => {
      try { await api('/api/cases/' + encodeURIComponent(b.dataset.restore) + '/restore', { method: 'POST' }); toast('已恢复'); loadCases(); }
      catch (e) { toast(e.message, 'error'); }
    });
    box.querySelectorAll('[data-hard]').forEach(b => b.onclick = async () => {
      if (!confirm('彻底删除后无法恢复，确定？')) return;
      try { await api('/api/cases/' + encodeURIComponent(b.dataset.hard) + '?hard=1', { method: 'DELETE' }); toast('已彻底删除'); loadCases(); }
      catch (e) { toast(e.message, 'error'); }
    });
  } catch (e) { box.innerHTML = '<div class="notice err">加载失败：' + esc(e.message) + '</div>'; }
}

async function getFacets() {
  try {
    const f = await api('/api/cases/facets');
    facets = f;
    cat = { status_labels: f.status_labels || {}, transitions: f.transitions || {}, manual_targets: f.manual_targets || [] };
  } catch (e) { /* ignore */ }
}

/* ---------------- new case ---------------- */
function renderNew() {
  app.innerHTML = `
  <div class="card">
    <h2>新建BUG</h2>
    <div class="grid2">
      <label class="field"><span>标题 *</span><input id="f-title" placeholder="如：OTA 强制升级不下载"></label>
      <label class="field"><span>问题发生时间 *</span><input id="f-time" placeholder="2026-11-24 18:47:21"><small class="muted">支持 2026-11-24 18:47:21 / 2026年11月24日 18点47分；日志按此时分秒切窗</small></label>
      <label class="field"><span>时间口径</span>
        <select id="f-timetype"><option value="pc">PC 时间（日志行首）</option><option value="device">设备时间（RTC）</option></select></label>
      <label class="field"><span>分级</span>
        <select id="f-grade"><option value="P1" selected>P1（有特点，需要给开发证据）</option><option value="P0">P0（高频/跨方/需复盘）</option><option value="P2">P2（一眼可见）</option></select></label>
      <label class="field"><span>项目</span><input id="f-project" list="projects" placeholder="如：项目A / 车型B"></label>
      <label class="field"><span>模块</span><input id="f-module" list="modules" placeholder="如：OTA / AEB / 流媒体"></label>
      <label class="field"><span>设备版本</span><input id="f-version" placeholder="如：SOC-1.0.0_MCU-1.0.0"></label>
      <label class="field"><span>指派给</span><select id="f-assignee"><option value="">默认自己</option></select></label>
    </div>
    <datalist id="projects"></datalist><datalist id="modules"></datalist>
    <label class="field"><span>现象描述</span><textarea id="f-symptom" placeholder="做了什么 → 预期 → 实际；复现次数；有无成功对照"></textarea></label>
    <div class="row" style="margin:-4px 0 12px"><button class="mini" id="btn-simcheck">查重：找相似历史BUG</button><span class="muted" id="simhint"></span></div>
    <div id="simbox"></div>
    <div class="muted" style="margin-bottom:10px">分析统一使用深度分析（自动升级），无需选择档位；分析过程中可实时查看进度。</div>
    <div class="drop" id="drop">点击选择或拖入日志文件（.rtf / .log / .txt / .pcap，可多选）</div>
    <input type="file" id="file" multiple accept=".rtf,.log,.txt,.pcap,.cap,.pcapng" style="display:none">
    <div class="filelist" id="filelist"></div>
    <div class="row" style="margin-top:16px">
      <button class="primary" id="btn-submit">创建并预处理</button>
      <span class="muted" id="submit-hint"></span>
    </div>
  </div>`;

  getFacets().then(async () => {
    document.getElementById('projects').innerHTML = facets.projects.map(x => '<option value="' + esc(x) + '">').join('');
    document.getElementById('modules').innerHTML = facets.modules.map(x => '<option value="' + esc(x) + '">').join('');
    try {
      const users = await api('/api/users');
      document.getElementById('f-assignee').innerHTML = '<option value="">默认自己</option>'
        + users.map(u => '<option value="' + esc(u.username) + '">' + esc(u.username) + '</option>').join('');
    } catch (e) { /* ignore */ }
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

  const simcheck = async () => {
    const probe = {
      title: document.getElementById('f-title').value.trim(),
      symptom: document.getElementById('f-symptom').value.trim(),
      project: document.getElementById('f-project').value.trim(),
      module: document.getElementById('f-module').value.trim(),
    };
    const hint = document.getElementById('simhint');
    if (!probe.title && !probe.symptom) { hint.textContent = '先填标题或现象'; return; }
    hint.textContent = '查询中…';
    try {
      const r = await api('/api/similar', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(probe),
      });
      hint.textContent = r.items.length ? ('发现 ' + r.items.length + ' 个可能相似的历史BUG') : '没有找到相似历史BUG';
      document.getElementById('simbox').innerHTML = r.items.map(s =>
        '<div class="filerow"><span class="tag brand">' + s.similarity + '%</span> '
        + '<a href="#/case/' + encodeURIComponent(s.id) + '" target="_blank">' + esc(s.title) + '</a>'
        + ' <span class="muted">' + esc(statusLabel(s.status)) + ' · ' + esc(s.project || '') + '</span></div>').join('');
    } catch (e) { hint.textContent = ''; toast(e.message, 'error'); }
  };
  document.getElementById('btn-simcheck').onclick = simcheck;
  document.getElementById('f-symptom').onblur = () => {
    if (document.getElementById('f-title').value.trim() && document.getElementById('f-symptom').value.trim()) simcheck();
  };

  document.getElementById('btn-submit').onclick = async () => {
    const title = document.getElementById('f-title').value.trim();
    const time = document.getElementById('f-time').value.trim();
    if (!title || !time) { toast('请填写标题和问题时间'); return; }
    if (!files.length) { toast('请至少选一个日志文件'); return; }
    const btn = document.getElementById('btn-submit');
    btn.disabled = true;
    const hint = document.getElementById('submit-hint');
    try {
      hint.textContent = '创建BUG…';
      const c = await api('/api/cases', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title, event_time: time,
          time_type: document.getElementById('f-timetype').value,
          project: document.getElementById('f-project').value.trim(),
          module: document.getElementById('f-module').value.trim(),
          version_text: document.getElementById('f-version').value.trim(),
          symptom: document.getElementById('f-symptom').value.trim(),
          grade: document.getElementById('f-grade').value,
          assignee: document.getElementById('f-assignee').value || undefined,
        }),
      });
      for (let i = 0; i < files.length; i++) {
        hint.textContent = `上传文件 ${i + 1}/${files.length}：${files[i].name}`;
        await uploadWithProgress('/api/cases/' + encodeURIComponent(c.id) + '/upload?name=' + encodeURIComponent(files[i].name),
          files[i], function (frac) {
            hint.textContent = `上传文件 ${i + 1}/${files.length}：${files[i].name}（${Math.round(frac * 100)}%）`;
          });
      }
      hint.textContent = '预处理中（RTF 转换 / 切片）…';
      await api('/api/cases/' + encodeURIComponent(c.id) + '/preprocess', { method: 'POST' });
      location.hash = '#/case/' + encodeURIComponent(c.id);
    } catch (e) {
      toast('失败：' + e.message, 'error');
      btn.disabled = false;
      hint.textContent = '';
    }
  };
}

/* ---------------- case detail ---------------- */
async function renderCase(id) {
  let c, analyses = [], similar = { items: [] };
  try {
    c = await api('/api/cases/' + encodeURIComponent(id));
    analyses = await api('/api/cases/' + encodeURIComponent(id) + '/analyses').catch(() => []);
    similar = await api('/api/cases/' + encodeURIComponent(id) + '/similar?limit=5').catch(() => ({ items: [] }));
  } catch (e) {
    app.innerHTML = '<div class="notice err">BUG 不存在：' + esc(e.message) + '</div>';
    return;
  }
  await loadCatalog();
  getFacets();
  const analyzing = !!c.active_analysis || c.status === 'analyzing';
  const canEdit = !!(me.is_admin || c.owner === me.username);
  const result = c.result ? effectiveResult(c) : null;
  const p = c.preprocess || {};
  const u = c.usage || {};
  const analysisId = c.active_analysis || (c.analysis_ids || [])[(c.analysis_ids || []).length - 1] || null;
  if (window._chatFilesFor !== id) { window._chatFilesFor = id; window._chatFiles = new Set(); }
  const ctx = { id, c, analyses, similar, result, canEdit, p, u, analyzing };
  window._bugCtx = ctx;

  const evFiles = (p.files || []).map(f => {
    let s = f.name + '：';
    if (f.kind === 'rtf') s += '转换 ' + (f.convert || '-') + '，窗口内 ' + (f.lines_in_window == null ? '-' : f.lines_in_window) + ' / ' + (f.lines_total == null ? '-' : f.lines_total) + ' 行';
    else if (f.kind === 'log') s += '窗口内 ' + (f.lines_in_window == null ? '-' : f.lines_in_window) + ' / ' + (f.lines_total == null ? '-' : f.lines_total) + ' 行';
    else if (f.kind === 'pcap') s += '统计已生成';
    return '<div class="muted">' + esc(s) + '</div>';
  }).join('');
  const linkIds = c.links || [];
  const mergedFromIds = c.merged_from || [];
  const linkRows = linkIds.length
    ? linkIds.map(x => '<div class="filerow"><a href="#/case/' + encodeURIComponent(x) + '" data-case-title="' + esc(x) + '">' + esc(x) + '</a><span class="grow"></span>'
      + (canEdit ? '<button class="mini danger" data-unlink="' + esc(x) + '" data-tip="取消与这个 BUG 的关联">取消关联</button>' : '') + '</div>').join('')
    : '<span class="muted">暂无关联 BUG</span>';
  const mergedRows = mergedFromIds.length
    ? mergedFromIds.map(x => '<div class="filerow"><a href="#/case/' + encodeURIComponent(x) + '" data-case-title="' + esc(x) + '">' + esc(x) + '</a><span class="grow"></span>'
      + (canEdit ? '<button class="mini" data-unmerge-child="' + esc(x) + '" data-tip="取消合并，恢复为独立 BUG">取消合并</button>' : '') + '</div>').join('')
    : '<span class="muted">没有合并进来的 BUG</span>';
  const files = (c.files || []).map(f =>
    `<div class="filerow"><span>${esc(f.name)}</span><span class="muted">${(f.size / 1024).toFixed(1)} KB · ${esc(f.uploaded_by || '')} ${esc(f.uploaded_at || '')}</span><span class="grow"></span><button class="mini" data-preview="${esc(f.name)}" data-tip="预览转换后的日志">预览</button> <button class="mini" data-dl-file="${esc(f.name)}" data-tip="下载原始附件">下载</button>${canEdit ? ' <button class="mini danger" data-del-file="' + esc(f.name) + '" data-tip="删除该附件">删除</button>' : ''}</div>`).join('') || '<span class="muted">暂无附件</span>';
  const comments = (c.comments || []).slice().reverse().map(x =>
    `<div class="comment"><b>${esc(x.author)}</b> <span class="muted">${esc(x.at)}</span><p>${esc(x.content)}</p></div>`).join('') || '<span class="muted">暂无评论</span>';
  const events = (c.events || []).slice().reverse().slice(0, 60).map(x =>
    `<div class="event"><span class="muted">${esc(x.at)}</span> <b>${esc(x.actor)}</b> ${esc(EVENT_LABELS[x.type] || x.type)}${x.reason ? '：' + esc(x.reason) : ''}${x.file ? '：' + esc(x.file) : ''}${x.to ? ' → ' + esc(statusLabel(x.to)) : ''}</div>`).join('') || '<span class="muted">暂无动态</span>';
  const knDocs = (analyses[0] && analyses[0].knowledge_docs) || [];
  const knHtml = knDocs.length
    ? knDocs.map(d => '<span class="tag">' + esc(d.title) + '</span>').join(' ')
    : '<span class="muted">本次分析暂未引用知识库文档（分析时按项目/现象自动匹配；可在「知识库」添加项目文档）</span>';
  const similarHtml = (similar.items || []).length
    ? similar.items.map(s => '<div class="filerow"><span class="tag brand">' + s.similarity + '%</span> '
      + '<a href="#/case/' + encodeURIComponent(s.id) + '">' + esc(s.title) + '</a>'
      + ' <span class="muted">' + esc(statusLabel(s.status)) + ' · ' + esc(s.grade || '') + ' · ' + esc(s.project || '') + '</span>'
      + '<span class="grow"></span><span class="muted">' + esc((s.summary || '').slice(0, 70)) + '</span></div>').join('')
    : '<span class="muted">暂无相似历史 BUG</span>';
  const anaRows = analyses.map(a => {
    const status = a.status === 'done'
      ? '<span class="tag ok">完成</span>' + (a.usage && a.usage.repaired ? ' <span class="tag warn">已修复JSON</span>' : '')
      : a.status === 'running'
        ? '<span class="tag brand">进行中</span>'
        : '<span class="tag err">' + esc(a.error || a.status) + '</span>';
    const actions = '<button class="mini" data-ana="' + esc(a.id) + '" data-tip="查看这次分析摘要">查看</button>'
      + (a.status === 'error' ? ' <button class="mini" data-err="' + esc(a.id) + '" data-tip="查看错误与原始输出">错误</button>' : '')
      + ((a.status === 'done' && canEdit) ? ' <button class="mini" data-adopt="' + esc(a.id) + '" data-tip="采用这次分析结果作为当前结果">采用</button>' : '');
    return '<tr><td>' + esc(a.started_at || '-') + '</td><td>' + esc(a.profile_label || modeLabel(a.mode)) + '</td>'
      + '<td>' + esc((a.provider || '') + '/' + (a.model || '')) + '</td><td>' + status + '</td>'
      + '<td class="muted">' + esc((a.summary || '').slice(0, 60)) + '</td><td>' + actions + '</td></tr>';
  }).join('');

  app.innerHTML = `
  <div class="case-head">
    <div style="min-width:0">
      <h1>${esc(c.title)}</h1>
      <div class="case-meta">${statusTag(c.status)} · 时间 ${esc(c.event_time)}（${c.time_type === 'device' ? '设备时间' : 'PC 时间'}）
        · ${esc(c.project || '-')} / ${esc(c.module || '-')} · 版本 ${esc(c.version_text || '-')}
        · 分级 ${esc(c.grade || '-')} · 负责人 ${esc(c.owner || '-')} · 指派 ${esc(c.assignee || '-')} · v${c.version}
        ${c.deleted_at ? ' · <span class="tag err">已删除</span>' : ''}</div>
    </div>
    <div class="case-actions">
      <button id="btn-bug-nav" class="mobile-only" data-tip="打开分析链路与工具">分析导航</button>
      ${analyzing
        ? '<button id="btn-cancel" data-tip="停止当前分析">取消分析</button>'
        : (canEdit ? '<button class="primary" id="btn-ai" data-tip="开始深度分析（自动升级，耗时与 token 较多）">深度分析</button>' : '')}
      ${canEdit ? '<button id="btn-open-preprocess" ' + (analyzing ? 'disabled' : '') + ' data-tip="查看/调整时间窗并重新预处理">预处理</button>' : ''}
      <button id="btn-open-files" data-tip="查看附件、追加日志、预览下载">附件</button>
      ${canEdit ? '<button id="btn-edit" ' + (analyzing ? 'disabled' : '') + ' data-tip="编辑 BUG 基本信息">编辑</button>' : ''}
      ${canEdit ? '<button id="btn-more" data-tip="状态流转/指派/删除/人工定稿等更多操作">更多</button>' : ''}
    </div>
  </div>
  ${(p.stale && !analyzing) ? '<div class="notice warn stale-banner" id="preprocess-stale">附件或问题时间已变化，当前预处理证据可能已过期。<span class="grow"></span><button class="mini" id="btn-reprocess-stale" data-tip="按当前附件重新预处理">立即重新预处理</button></div>' : ''}
  ${c.error ? '<div class="notice err">' + esc(c.error) + '</div>' : ''}
  ${c.merged_into ? '<div class="notice warn">该 BUG 已合并到 <a href="#/case/' + encodeURIComponent(c.merged_into) + '" data-case-title="' + esc(c.merged_into) + '">主 BUG</a></div>' : ''}
  <div id="analysis-console-wrap"></div>
  <div id="bug-core">${bugCoreHtml(c, result, analyzing)}</div>
  ${analyzing ? '' : bugChatHtml(c, analyzing)}
  ${bugReportHtml(c, result)}
  <div id="edit-panel" style="display:none;margin-top:14px"></div>
  <div id="legacy-sections" hidden>
    <div class="card" id="legacy-preprocess"><h2>预处理</h2>
      <div class="muted">时间窗：${esc(p.window || '未生成')} · 证据 ${p.evidence_chars || 0} 字符</div>
      ${p.options ? '<div class="muted">自定义窗口：前 ' + esc(p.options.window_before_min) + ' 分钟 / 后 ' + esc(p.options.window_after_min) + ' 分钟（设备时间再自动各加 10 分钟）</div>' : '<div class="muted">默认窗口：前 2 分钟 / 后 6 分钟</div>'}
      ${canEdit ? '<div class="preprocess-options">'
        + '<label class="field"><span>问题时间前（分钟，1–30）</span><input id="pre-before" type="number" min="1" max="30" value="' + esc((p.options && p.options.window_before_min) || 2) + '"></label>'
        + '<label class="field"><span>问题时间后（分钟，1–120）</span><input id="pre-after" type="number" min="1" max="120" value="' + esc((p.options && p.options.window_after_min) || 6) + '"></label>'
        + '<button id="btn-repreprocess" data-tip="按设定时间窗重新切片并生成证据">重新预处理</button>'
        + '</div><div class="muted" id="pre-msg"></div>' : ''}
      ${p.evidence_manifest && p.evidence_manifest.version
        ? '<div class="muted">证据引擎 ' + esc(p.evidence_manifest.version) + ' · 选入 ' + ((p.evidence_manifest.files || []).reduce((s, f) => s + (f.selected || 0), 0)) + ' 行</div>'
        : ''}
      ${(p.warnings && p.warnings.length) ? '<div class="notice warn" style="margin-top:8px">' + p.warnings.map(esc).join('<br>') + '</div>' : ''}
      ${evFiles}
      <div style="margin-top:10px"><button id="btn-ev" class="mini" data-tip="查看发送给 AI 的证据全文">查看证据</button></div>
      <pre class="evidence" id="ev-box" style="display:none"></pre>
    </div>
    <div class="card" id="legacy-usage"><h2>token 用量</h2><div class="kpi">
      <div><span class="muted">输入 tokens</span><b>${u.prompt_tokens || 0}</b></div>
      <div><span class="muted">输出 tokens</span><b>${u.completion_tokens || 0}</b></div>
      <div><span class="muted">AI 调用</span><b>${u.calls || 0} 次</b></div>
      <div><span class="muted">分析次数</span><b>${analyses.length}</b></div>
    </div><div class="muted" style="margin-top:8px">当前分析：${analysisId ? esc(analysisId) : '暂无'} · 档位：深度分析（自动升级）</div></div>
    <div class="card" id="manual-box" style="display:none"></div>
    <div class="card" id="legacy-knowledge"><h2>知识库参考</h2>${knHtml}<div class="muted" style="margin-top:8px"><a href="#/knowledge">去知识库管理 →</a></div></div>
    <div class="card" id="legacy-similar"><h2>相似历史 BUG</h2>${similarHtml}</div>
    <div class="card" id="legacy-links"><h2>关联 BUG</h2>${linkRows}
      ${canEdit ? '<div class="row" style="margin-top:8px"><input id="link-target" placeholder="输入要关联的 BUG ID（从 URL 复制）" style="width:320px"><button id="btn-link-add" data-tip="把另一个 BUG 关联到当前 BUG">添加关联</button></div>' : ''}</div>
    <div class="card" id="legacy-merge"><h2>合并管理</h2>${mergedRows}
      ${canEdit && !c.merged_into ? '<div class="row" style="margin-top:8px"><input id="merge-target" placeholder="输入要合并到当前 BUG 的 ID" style="width:320px"><button id="btn-merge-add" data-tip="把目标 BUG 合并到当前 BUG">合并到当前</button></div><div class="muted">合并后目标 BUG 默认从列表隐藏，数据/附件保留。</div>' : ''}</div>
    <div class="card" id="legacy-history"><h2>历史分析</h2>${analyses.length ? '<table><thead><tr><th>时间</th><th>模式</th><th>模型</th><th>状态</th><th>结论</th><th></th></tr></thead><tbody>' + anaRows + '</tbody></table>' : '<span class="muted">暂无分析记录</span>'}<div id="err-box" style="margin-top:12px"></div></div>
    <div class="card" id="legacy-files"><h2>附件</h2>${files}
      ${canEdit ? '<div class="row" style="margin-top:10px"><button class="mini" id="btn-add-files" ' + (analyzing ? 'disabled' : '') + ' data-tip="给现有 BUG 追加日志附件">追加附件</button><input type="file" id="case-file-input" multiple accept=".rtf,.log,.txt,.pcap,.cap,.pcapng" style="display:none" data-tip="选择日志文件"><span class="muted" id="upload-state"></span></div><div id="upload-progress" class="upload-progress" hidden></div><div class="muted">追加或删除附件后需要重新预处理，旧证据会标记为过期。</div>' : ''}
      <pre class="evidence" id="preview-box" style="display:none"></pre></div>
    <div class="card" id="legacy-comments"><h2>评论</h2><div id="comments">${comments}</div>
      <div class="row" style="margin-top:10px"><input id="f-comment" placeholder="写评论…" style="flex:1"><button class="primary" id="btn-comment" data-tip="发表评论">发表</button></div></div>
    <div class="card" id="legacy-events"><h2>动态</h2>${events}</div>
  </div>`;

  registerLegacyReturn();
  bindCaseActions(ctx, similarHtml, anaRows);
  if (result) buildManualBox(ctx);
  buildBugRail(ctx);
  if (analyzing) {
    startPoll(id);
    BUGUI.setStatusbar({ version: appVersion, bug: c.title, phase: '分析中', tokens: (u.prompt_tokens || 0) + (u.completion_tokens || 0), online: true });
  } else {
    BUGUI.setStatusbar({ version: appVersion, bug: c.title, phase: statusLabel(c.status), tokens: (u.prompt_tokens || 0) + (u.completion_tokens || 0), online: true });
  }
}

function bugCoreHtml(c, result, analyzing) {
  if (!result && analyzing) return '';
  if (!result) {
    return '<div class="card"><div class="section-title"><h2>还没有分析结果</h2></div>'
      + '<div class="muted">上传日志并预处理后，点右上角「深度分析」。分析会先定向检索、再生成报告与结构字段，过程可在上方实时查看。</div></div>';
  }
  const b = result.boundary || {};
  const evidence = collectEvidence(result);
  const showAll = !!window._showAllEvidence;
  const evHtml = evidence.length
    ? evidence.slice(0, showAll ? evidence.length : 5).map(e =>
      '<div class="evidence-item"><span class="evidence-time">' + esc(e.time || '-') + '</span>'
      + (e.source ? '<span class="evidence-source">' + esc(e.source) + '</span>' : '')
      + '<div class="evidence-text">' + esc(e.text) + '</div></div>').join('')
    : '<div class="muted">当前结果没有可展示的证据条目。</div>';
  return `
  <div class="card hero-card">
    <div class="hero-label">一句话定位</div>
    <div class="hero-conclusion">${esc(b.conclusion || result.summary || '证据不足，暂无法给出定位结论')}</div>
    <div class="hero-tags">
      <span class="tag brand">${esc(b.layer || '层待确认')}</span>
      <span class="tag">${esc(b.side || '归属待确认')}</span>
      <span class="tag ${b.confidence === '高' ? 'ok' : b.confidence === '低' ? 'err' : 'warn'}">置信度 ${esc(b.confidence || '-')}</span>
      ${result._needs_more_evidence ? '<span class="tag warn">证据未完全覆盖</span>' : ''}
      ${c.manual_result ? '<span class="tag ok">人工定稿</span>' : ''}
    </div>
    ${result._needs_more_evidence ? '<div class="notice warn" style="margin-top:10px">以下证据已在日志中找到但当前结论未覆盖：' + esc((result._needs_more_evidence || []).join('、')) + '。可在下方对话补充方向或资料后重新分析。</div>' : ''}
  </div>
  <div class="card">
    <div class="section-title"><h2>证据清单</h2><span class="muted">共 ${evidence.length} 条，默认显示前 5 条</span>
      <span class="grow"></span>
      ${evidence.length > 5 ? '<button class="mini" id="btn-ev-all" data-tip="展开/收起全部证据">' + (showAll ? '收起' : '展开全部') + '</button>' : ''}
    </div>
    ${evHtml}
    <div class="muted" style="margin-top:8px">证据来自系统日志/串口 trace 的时间窗切片与定向检索；完整证据可在右侧「预处理」中查看。</div>
  </div>
  <div class="card mech-card">
    <div class="section-title"><h2>疑似机制</h2><span class="tag warn">待开发确认</span></div>
    <div style="white-space:pre-wrap">${esc(result.suspected_mechanism || '证据不足，暂无明确机制推断。')}</div>
  </div>`;
}

function collectEvidence(r) {
  const out = [];
  (r.timeline || []).forEach(x => out.push({ time: x.time, source: '时间线', text: (x.event ? x.event + '｜' : '') + (x.evidence || '') }));
  (r.layers || []).forEach(x => { if (x.evidence) out.push({ time: x.layer || '', source: '分层定界 · ' + (x.verdict || ''), text: x.evidence }); });
  (r.confirmed_by_test || []).forEach(x => out.push({ time: '', source: '测试已确认', text: x }));
  return out.filter(x => (x.text || '').trim());
}

function bugChatHtml(c, analyzing) {
  const msgs = (c.chat || []).slice(-30);
  const list = msgs.length ? msgs.map(m =>
    '<div class="chat-msg ' + (m.role === 'user' ? 'user' : 'assistant') + '">'
    + '<div class="chat-msg-meta">' + (m.role === 'user' ? '我' : 'AI') + ' · ' + esc(m.at || '') + '</div>'
    + esc(m.content || '') + '</div>').join('')
    : '<div class="muted">分析结论与实际不符？在这里补充现象、定位方向或资料，AI 会带着这些信息做下一轮分析。</div>';
  return `<div class="card" id="bug-chat-card">
    <div class="section-title"><h2>AI 对话 · 补充信息再分析</h2><span class="muted">用户方向会作为待验证假设，不会直接当证据</span></div>
    <div class="chat-list" id="chat-list">${list}</div>
    <div class="chat-chips">
      <button class="chat-chip" data-chip="重点查 0x55 / UI 提示链路" data-tip="把该方向填入补充框">重点查 0x55 / UI 链路</button>
      <button class="chat-chip" data-chip="请补充 pcap 传输层分析" data-tip="把该方向填入补充框">补 pcap 传输层</button>
      <button class="chat-chip" data-chip="用户方向：不是 TBox 问题，重点看状态机" data-tip="把该方向填入补充框">不是 TBox，重点看状态机</button>
      <button class="chat-chip" data-chip="请对照成功案例，找出失败与成功的差异" data-tip="把该方向填入补充框">成功/失败对照</button>
    </div>
    <div class="chat-files" id="chat-files-hint"></div>
    <div class="chat-input-row">
      <textarea id="chat-input" placeholder="补充现象、定位方向、已排除项，或说明要重点看的日志…"></textarea>
      <button id="btn-ai-chat-files" data-tip="选择已有附件作为补充资料">资料</button>
      <button class="primary" id="btn-ai-chat-send" data-tip="发送补充信息并开始下一轮分析">发送并分析</button>
    </div>
    <div class="muted" style="margin-top:6px">${analyzing ? '当前有分析正在进行，等结束后再补充。' : '发送后会启动一轮新分析，并保留本次对话。'}</div>
  </div>`;
}

function bugReportHtml(c, result) {
  if (!result) return '';
  const exports = '<button class="mini" id="btn-md" data-tip="下载 Markdown 分析报告">导出 .md</button>'
    + '<button class="mini" id="btn-xlsx" data-tip="下载六字段总结 Excel">导出 .xlsx</button>'
    + '<button class="mini" id="btn-defect" data-tip="下载缺陷单 CSV">导出缺陷单</button>';
  if (!c.located) {
    return `<div class="card" id="bug-report-card">
      <div class="section-title"><h2>分析报告</h2><span class="tag">未确认定位</span></div>
      <div class="muted">默认不生成/展示 .md 报告。请先确认当前定位方向是否与实际情况一致；确认后才可生成并导出正式报告。</div>
      <div class="report-actions">
        <button class="primary" id="btn-confirm-locate" data-tip="确认定位方向正确，之后可生成报告">定位方向正确，确认</button>
        <button id="btn-adjust-locate" data-tip="方向不对，在下方对话中补充信息再分析">方向不对，补充信息</button>
      </div></div>`;
  }
  if (!c.report) {
    return `<div class="card report-panel" id="bug-report-card">
      <div class="section-title"><h2>分析报告</h2><span class="tag ok">已确认定位</span></div>
      <div class="muted">已确认定位方向，可生成报告后导出。生成会保存当前结论与对话补充记录。</div>
      <div class="report-actions"><button class="primary" id="btn-build-report" data-tip="按当前定位生成分析报告">生成报告</button></div></div>`;
  }
  return `<div class="card report-panel" id="bug-report-card">
    <div class="section-title"><h2>分析报告</h2><span class="tag ok">已生成</span>${c.report.edited_at ? '<span class="tag warn">已人工编辑</span>' : ''}</div>
    <div class="muted">生成于 ${esc(c.report.generated_at || '')} · ${esc(c.report.generated_by || '')}
      ${c.report.edited_at ? ' · 编辑于 ' + esc(c.report.edited_at) + ' · ' + esc(c.report.edited_by || '') : ''}</div>
    <div class="report-actions">
      <button class="primary" id="btn-preview-report" data-tip="预览完整 Markdown 报告">预览报告</button>
      <button class="mini" id="btn-edit-report" data-tip="编辑报告正文（不改变定界字段）">编辑报告</button>
      <button class="mini" id="btn-print-report" data-tip="打印或用浏览器另存为 PDF">打印 / PDF</button>
      ${exports}
      <button class="mini" id="btn-rebuild-report" data-tip="重新生成报告（覆盖旧版本）">重新生成</button>
      <button class="mini" id="btn-undo-locate" data-tip="撤销定位确认，之后需重新确认">撤销确认</button>
    </div></div>`;
}

function registerLegacyReturn() {
  window._returnLegacySections = function () {
    const host = document.getElementById('legacy-sections');
    if (!host) return;
    ['legacy-preprocess', 'legacy-usage', 'manual-box', 'legacy-knowledge', 'legacy-similar',
      'legacy-links', 'legacy-merge', 'legacy-history', 'legacy-files', 'legacy-comments',
      'legacy-events'].forEach(function (nid) {
      const n = document.getElementById(nid);
      if (n && n.parentElement && n.parentElement.id === 'rail-drawer-body') host.appendChild(n);
    });
  };
}

function openMoreDrawer(ctx) {
  const { id, c, p } = ctx;
  window._returnLegacySections && window._returnLegacySections();
  const manualTargets = (cat.manual_targets || []).filter(t => ((cat.transitions || {})[c.status] || []).includes(t));
  const body = BUGUI.openDrawer('更多操作', `
    <h3>状态流转</h3>
    <div class="row">${manualTargets.length
      ? '<select id="f-newstatus">' + manualTargets.map(t => '<option value="' + t + '">' + esc(statusLabel(t)) + '</option>').join('') + '</select><button id="btn-status" data-tip="变更 BUG 处理状态">变更状态</button>'
      : '<span class="muted">当前状态无可手动变更项</span>'}</div>
    <h3 style="margin-top:16px">指派</h3>
    <div class="row"><select id="f-assignee2"></select><button id="btn-assign" data-tip="指派给其他成员">指派</button></div>
    <h3 style="margin-top:16px">人工定稿</h3>
    <div class="row"><button id="btn-open-manual" data-tip="打开人工定稿窗口">打开人工定稿</button></div>
    <h3 style="margin-top:16px">危险操作</h3>
    <div class="row">${c.deleted_at
      ? '<button id="btn-restore" data-tip="从回收站恢复该 BUG">恢复</button>'
      : '<button class="danger" id="btn-delete" data-tip="删除 BUG（进入回收站）">删除</button>'}</div>
  `);
  api('/api/users').then(users => {
    const sel = document.getElementById('f-assignee2');
    if (sel) sel.innerHTML = users.map(x => '<option value="' + esc(x.username) + '" ' + (x.username === c.assignee ? 'selected' : '') + '>' + esc(x.username) + '</option>').join('');
  }).catch(() => {});
  const st = document.getElementById('btn-status');
  if (st) st.onclick = async () => {
    try {
      await api('/api/cases/' + encodeURIComponent(id) + '/status', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: document.getElementById('f-newstatus').value }) });
      toast('状态已更新', 'success'); BUGUI.closeDrawer(); renderCase(id);
    } catch (e) { toast(e.message, 'error'); }
  };
  const as = document.getElementById('btn-assign');
  if (as) as.onclick = async () => {
    try {
      await api('/api/cases/' + encodeURIComponent(id) + '/assign', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ assignee: document.getElementById('f-assignee2').value }) });
      toast('已指派', 'success'); BUGUI.closeDrawer(); renderCase(id);
    } catch (e) { toast(e.message, 'error'); }
  };
  const openManual = document.getElementById('btn-open-manual');
  if (openManual) openManual.onclick = () => {
    const n = document.getElementById('manual-box');
    if (n) { const b = BUGUI.openDrawer('人工定稿', ''); n.style.display = 'block'; b.appendChild(n); }
  };
  const del = document.getElementById('btn-delete');
  if (del) del.onclick = async () => {
    if (!await confirmSheet({ title: '删除 BUG', message: '删除后进入回收站，确定？', okText: '删除', danger: true })) return;
    try { await api('/api/cases/' + encodeURIComponent(id), { method: 'DELETE' }); toast('已删除', 'success'); location.hash = '#/'; }
    catch (e) { toast(e.message, 'error'); }
  };
  const restore = document.getElementById('btn-restore');
  if (restore) restore.onclick = async () => {
    try { await api('/api/cases/' + encodeURIComponent(id) + '/restore', { method: 'POST' }); toast('已恢复', 'success'); BUGUI.closeDrawer(); renderCase(id); }
    catch (e) { toast(e.message, 'error'); }
  };
}

function buildManualBox(ctx) {
  const { id, c, result, canEdit } = ctx;
  const box = document.getElementById('manual-box');
  if (!box || !result || !canEdit) return;
  const b = result.boundary || {};
  const edited = c.manual_result;
  box.innerHTML = '<h2>人工定稿 ' + (edited ? '<span class="tag ok">已改稿</span>' : '<span class="tag">AI 草稿</span>') + '</h2>'
    + '<div class="muted" style="margin-bottom:8px">导出报告优先使用人工定稿；' + (edited ? '上次改稿：' + esc(edited.edited_by || '-') + ' @ ' + esc(edited.edited_at || '-') : '当前显示 AI 原稿') + '</div>'
    + '<label class="field"><span>定界结论</span><textarea id="m-conclusion" style="min-height:70px">' + esc(b.conclusion || '') + '</textarea></label>'
    + '<label class="field"><span>疑似机制（待开发确认）</span><textarea id="m-mech" style="min-height:60px">' + esc(result.suspected_mechanism || '') + '</textarea></label>'
    + '<label class="field"><span>交接单</span><textarea id="m-handoff" style="min-height:70px">' + esc(result.handoff || '') + '</textarea></label>'
    + '<label class="field"><span>下一步（每行一条）</span><textarea id="m-next" style="min-height:60px">' + esc((result.next_steps || []).join('\n')) + '</textarea></label>'
    + '<div class="row"><button class="primary" id="btn-m-save" data-tip="保存人工定稿">保存</button>'
    + (edited ? '<button id="btn-m-revert" data-tip="回退到 AI 原稿">回退</button>' : '')
    + '<span class="muted" id="m-msg"></span></div>';
  document.getElementById('btn-m-save').onclick = async () => {
    const msg = document.getElementById('m-msg');
    msg.textContent = '保存中…';
    try {
      await api('/api/cases/' + encodeURIComponent(id) + '/result', {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          conclusion: document.getElementById('m-conclusion').value,
          suspected_mechanism: document.getElementById('m-mech').value,
          handoff: document.getElementById('m-handoff').value,
          next_steps: document.getElementById('m-next').value,
        }),
      });
      toast('人工定稿已保存', 'success'); BUGUI.closeDrawer(); renderCase(id);
    } catch (e) { msg.textContent = e.message; }
  };
  const rev = document.getElementById('btn-m-revert');
  if (rev) rev.onclick = async () => {
    if (!await confirmSheet({ title: '回退 AI 原稿', message: '回退到 AI 原稿？', okText: '回退' })) return;
    try { await api('/api/cases/' + encodeURIComponent(id) + '/result/manual', { method: 'DELETE' }); toast('已回退 AI 原稿', 'success'); BUGUI.closeDrawer(); renderCase(id); }
    catch (e) { toast(e.message, 'error'); }
  };
}

function buildBugRail(ctx) {
  const spec = bugRailSpec(ctx);
  BUGUI.setInsightRail(spec.items, spec.tools, '分析链路');
  BUGUI.bindRailItems(function (key) { return bugRailContent(key, ctx); });
}

function bugRailContent(key, ctx) {
  const { c, result, analyses } = ctx;
  const nodeMap = {
    preprocess: ['预处理', 'legacy-preprocess'], usage: ['token 用量', 'legacy-usage'],
    knowledge: ['知识库参考', 'legacy-knowledge'], similar: ['相似历史 BUG', 'legacy-similar'],
    links: ['关联 BUG', 'legacy-links'], merge: ['合并管理', 'legacy-merge'],
    history: ['历史分析', 'legacy-history'], comments: ['评论', 'legacy-comments'],
    events: ['动态', 'legacy-events'], files: ['附件', 'legacy-files'],
  };
  if (nodeMap[key]) {
    return {
      title: nodeMap[key][0], html: '',
      onOpen: function (body) {
        window._returnLegacySections && window._returnLegacySections();
        const n = document.getElementById(nodeMap[key][1]);
        if (n) { body.appendChild(n); n.hidden = false; n.style.display = n.id === 'manual-box' ? 'block' : ''; }
      },
    };
  }
  if (key === 'timeline') {
    const tl = (result && result.timeline) || [];
    return { title: '时间线', html: tl.length ? tl.map(x =>
      '<div class="evidence-item"><span class="evidence-time">' + esc(x.time || '-') + '</span>'
      + '<div class="evidence-text">' + esc(x.event || '') + '<div class="muted">' + esc(x.evidence || '') + '</div></div></div>').join('')
      : '<div class="muted">暂无时间线（等待分析结果）</div>' };
  }
  if (key === 'layers') {
    const ls = (result && result.layers) || [];
    return { title: '分层定界', html: ls.length ? ls.map(x =>
      '<div class="evidence-item"><b>' + esc(x.layer || '-') + '</b> · ' + esc(x.verdict || '') +
      '<div class="muted" style="margin-top:4px">' + esc(x.evidence || '') + '</div></div>').join('')
      : '<div class="muted">暂无分层定界结果</div>' };
  }
  if (key === 'mechanism') {
    return { title: '疑似机制（待开发确认）', html: '<div class="mech-card" style="padding:12px;white-space:pre-wrap">' + esc((result && result.suspected_mechanism) || '暂无') + '</div>' };
  }
  if (key === 'pending') {
    const pend = (result && result.pending) || [];
    const next = (result && result.next_steps) || [];
    return { title: '待确认项', html: (pend.length ? '<h3>待确认</h3>' + pend.map(x => '<div class="evidence-item"><b>' + esc(x.item || '') + '</b>（' + esc(x.owner || '') + '）<div class="muted">' + esc(x.how || '') + '</div></div>').join('') : '')
      + (next.length ? '<h3 style="margin-top:12px">下一步</h3><ul>' + next.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul>' : '<div class="muted">暂无待确认项</div>') };
  }
  if (key === 'handoff') {
    return { title: '交接单', html: '<pre class="evidence" style="background:#f7f9fc;color:#1f2329;border:1px solid #e3e6ea">' + esc((result && result.handoff) || '暂无交接单') + '</pre><div class="row"><button id="btn-copy" data-tip="复制交接单内容">复制交接单</button></div>',
      onOpen: function (body) { const b = body.querySelector('#btn-copy'); if (b) b.onclick = () => { navigator.clipboard.writeText((result && result.handoff) || ''); toast('已复制', 'success'); }; } };
  }
  return { title: key, html: '' };
}

function bindCaseActions(ctx, similarHtml, anaRows) {
  const { id, c, result, canEdit } = ctx;
  const appEl = app;
  const btnAi = document.getElementById('btn-ai');
  if (btnAi) btnAi.onclick = () => analyzePrecheck(ctx);
  const btnNav = document.getElementById('btn-bug-nav');
  if (btnNav) btnNav.onclick = () => openBugNavigate(ctx);
  const openPre = document.getElementById('btn-open-preprocess');
  if (openPre) openPre.onclick = () => openPreprocessDrawer(ctx);
  const openFiles = document.getElementById('btn-open-files');
  if (openFiles) openFiles.onclick = () => {
    const item = bugRailContent('files', ctx);
    const body = BUGUI.openDrawer(item.title, item.html || '');
    if (item.onOpen) item.onOpen(body);
  };
  const btnCancel = document.getElementById('btn-cancel');
  if (btnCancel) btnCancel.onclick = async () => {
    try { await api('/api/cases/' + encodeURIComponent(id) + '/cancel', { method: 'POST' }); toast('已取消', 'warn'); renderCase(id); }
    catch (e) { toast(e.message, 'error'); }
  };
  const editBtn = document.getElementById('btn-edit');
  if (editBtn) editBtn.onclick = () => renderEditPanel(c, id);
  const moreBtn = document.getElementById('btn-more');
  if (moreBtn) moreBtn.onclick = () => openMoreDrawer(ctx);
  const staleBtn = document.getElementById('btn-reprocess-stale');
  if (staleBtn) staleBtn.onclick = () => openPreprocessDrawer(ctx);
  const reprocessBtn = document.getElementById('btn-repreprocess');
  if (reprocessBtn) reprocessBtn.onclick = () => runRepreprocess(ctx);
  const addFiles = document.getElementById('btn-add-files');
  const caseFileInput = document.getElementById('case-file-input');
  if (addFiles && caseFileInput) {
    addFiles.onclick = () => caseFileInput.click();
    caseFileInput.onchange = () => uploadCaseFiles(ctx, Array.from(caseFileInput.files || []));
  }

  const evAll = document.getElementById('btn-ev-all');
  if (evAll) evAll.onclick = () => {
    window._showAllEvidence = !window._showAllEvidence;
    document.getElementById('bug-core').innerHTML = bugCoreHtml(c, result, false);
    bindCoreButtons(ctx);
  };
  bindCoreButtons(ctx);
  bindChat(ctx);

  const confirmLocate = document.getElementById('btn-confirm-locate');
  if (confirmLocate) confirmLocate.onclick = () => locateBug(ctx, true);
  const adjustLocate = document.getElementById('btn-adjust-locate');
  if (adjustLocate) adjustLocate.onclick = () => { const t = document.getElementById('chat-input'); if (t) { t.focus(); t.scrollIntoView({ behavior: 'smooth', block: 'center' }); } };
  const buildBtn = document.getElementById('btn-build-report');
  if (buildBtn) buildBtn.onclick = () => buildReport(ctx);
  const rebuild = document.getElementById('btn-rebuild-report');
  if (rebuild) rebuild.onclick = () => buildReport(ctx);
  const undoLocate = document.getElementById('btn-undo-locate');
  if (undoLocate) undoLocate.onclick = () => locateBug(ctx, false);
  const preview = document.getElementById('btn-preview-report');
  if (preview) preview.onclick = () => {
    if (!(c.report && c.report.md)) return;
    const body = BUGUI.openDrawer('分析报告预览', '<div class="row" style="margin-bottom:10px"><button class="mini" id="btn-preview-edit" data-tip="编辑报告正文">编辑</button><button class="mini" id="btn-preview-print" data-tip="打印或另存 PDF">打印 / PDF</button></div><div class="md">' + md(c.report.md) + '</div>');
    const pe = body && body.querySelector('#btn-preview-edit');
    if (pe) pe.onclick = () => openReportEditor(ctx);
    const pp = body && body.querySelector('#btn-preview-print');
    if (pp) pp.onclick = () => printReport(c);
  };
  const editReport = document.getElementById('btn-edit-report');
  if (editReport) editReport.onclick = () => openReportEditor(ctx);
  const printReportBtn = document.getElementById('btn-print-report');
  if (printReportBtn) printReportBtn.onclick = () => printReport(c);
  ['btn-md', 'btn-xlsx', 'btn-defect'].forEach(function (bid) {
    const b = document.getElementById(bid);
    if (!b) return;
    b.onclick = () => {
      const url = bid === 'btn-md' ? '/api/cases/' + encodeURIComponent(id) + '/report'
        : bid === 'btn-xlsx' ? '/api/cases/' + encodeURIComponent(id) + '/report.xlsx'
        : '/api/cases/' + encodeURIComponent(id) + '/defect.csv';
      window.open(url, '_blank');
    };
  });

  // legacy card handlers (now inside right-rail drawer)
  const evBtn = document.getElementById('btn-ev');
  if (evBtn) evBtn.onclick = async () => {
    const box = document.getElementById('ev-box');
    if (box.style.display !== 'none') { box.style.display = 'none'; return; }
    try { box.textContent = await api('/api/cases/' + encodeURIComponent(id) + '/evidence'); box.style.display = 'block'; }
    catch (e) { toast('暂无证据，请先预处理', 'warn'); }
  };
  const commentBtn = document.getElementById('btn-comment');
  if (commentBtn) commentBtn.onclick = async () => {
    const input = document.getElementById('f-comment');
    if (!input.value.trim()) return;
    try { await api('/api/cases/' + encodeURIComponent(id) + '/comments', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ content: input.value }) }); toast('评论已发表', 'success'); renderCase(id); }
    catch (e) { toast(e.message, 'error'); }
  };
  app.querySelectorAll('[data-dl-file]').forEach(b => b.onclick = () => window.open('/api/cases/' + encodeURIComponent(id) + '/files/download?name=' + encodeURIComponent(b.dataset.dlFile), '_blank'));
  app.querySelectorAll('[data-preview]').forEach(b => b.onclick = async () => {
    const box = document.getElementById('preview-box');
    if (!box) return;
    box.style.display = 'block'; box.textContent = '加载中…';
    try {
      const d = await api('/api/cases/' + encodeURIComponent(id) + '/files/preview?name=' + encodeURIComponent(b.dataset.preview) + '&lines=500');
      box.textContent = '【' + d.name + '】显示 ' + d.shown + ' 行' + (d.truncated ? '（已截断）' : '') + '\n' + (d.lines || []).join('\n');
    } catch (e) { box.textContent = '预览失败：' + e.message; }
  });
  app.querySelectorAll('[data-del-file]').forEach(b => b.onclick = async () => {
    if (!await confirmSheet({ title: '删除附件', message: '删除附件 ' + b.dataset.delFile + '？', okText: '删除', danger: true })) return;
    try { await api('/api/cases/' + encodeURIComponent(id) + '/files?name=' + encodeURIComponent(b.dataset.delFile), { method: 'DELETE' }); toast('已删除附件', 'success'); renderCase(id); }
    catch (e) { toast(e.message, 'error'); }
  });
  app.querySelectorAll('[data-ana]').forEach(b => b.onclick = async () => {
    try {
      const rec = await api('/api/cases/' + encodeURIComponent(id) + '/analyses/' + encodeURIComponent(b.dataset.ana));
      const r = rec.result || {};
      const bd = r.boundary || {};
      BUGUI.openDrawer('历史分析 · ' + (rec.started_at || ''), '<div class="hero-label">结论</div><div style="font-weight:600">' + esc(bd.conclusion || r.summary || '-') + '</div>'
        + '<div class="muted" style="margin-top:8px">层 ' + esc(bd.layer || '-') + ' · ' + esc(bd.side || '-') + ' · 置信度 ' + esc(bd.confidence || '-') + '</div>'
        + (r.suspected_mechanism ? '<h3>疑似机制</h3><div>' + esc(r.suspected_mechanism) + '</div>' : '')
        + (r.handoff ? '<h3>交接单</h3><pre class="evidence">' + esc(r.handoff) + '</pre>' : ''));
    } catch (e) { toast(e.message, 'error'); }
  });
  app.querySelectorAll('[data-err]').forEach(b => b.onclick = async () => {
    try {
      const rec = await api('/api/cases/' + encodeURIComponent(id) + '/analyses/' + encodeURIComponent(b.dataset.err));
      const meta = rec.meta ? JSON.stringify(rec.meta, null, 2) : '';
      BUGUI.openDrawer('错误详情 · ' + (rec.started_at || ''), '<div class="notice err">' + esc(rec.error || '') + '</div>'
        + (rec.analysis_md ? '<h3>已生成的 Markdown 分析</h3><pre class="evidence">' + esc(rec.analysis_md) + '</pre>' : '')
        + (rec.raw_content ? '<h3>模型原始输出</h3><pre class="evidence">' + esc(rec.raw_content) + '</pre>' : '')
        + (meta ? '<h3>调用元数据</h3><pre class="evidence">' + esc(meta) + '</pre>' : ''));
    } catch (e) { toast(e.message, 'error'); }
  });
  app.querySelectorAll('[data-adopt]').forEach(b => b.onclick = async () => {
    if (!await confirmSheet({ title: '采用历史结果', message: '采用这次分析结果作为当前结果？人工定稿会被清除。', okText: '采用' })) return;
    try { await api('/api/cases/' + encodeURIComponent(id) + '/analyses/' + encodeURIComponent(b.dataset.adopt) + '/adopt', { method: 'POST' }); toast('已采用该次结果', 'success'); BUGUI.closeDrawer(); renderCase(id); }
    catch (e) { toast(e.message, 'error'); }
  });
  app.querySelectorAll('[data-unlink]').forEach(b => b.onclick = async () => {
    try { await api('/api/cases/' + encodeURIComponent(id) + '/links/' + encodeURIComponent(b.dataset.unlink), { method: 'DELETE' }); toast('已取消关联', 'success'); renderCase(id); }
    catch (e) { toast(e.message, 'error'); }
  });
  app.querySelectorAll('[data-unmerge-child]').forEach(b => b.onclick = async () => {
    try { await api('/api/cases/' + encodeURIComponent(b.dataset.unmergeChild) + '/unmerge', { method: 'POST' }); toast('已取消合并', 'success'); renderCase(id); }
    catch (e) { toast(e.message, 'error'); }
  });
  const linkAdd = document.getElementById('btn-link-add');
  if (linkAdd) linkAdd.onclick = async () => {
    const t = document.getElementById('link-target').value.trim();
    if (!t) return;
    try { await api('/api/cases/' + encodeURIComponent(id) + '/links', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ target: t }) }); toast('已关联', 'success'); renderCase(id); }
    catch (e) { toast(e.message, 'error'); }
  };
  const mergeAdd = document.getElementById('btn-merge-add');
  if (mergeAdd) mergeAdd.onclick = async () => {
    const t = document.getElementById('merge-target').value.trim();
    if (!t) return;
    if (!await confirmSheet({ title: '合并 BUG', message: '确定把该 BUG 合并到当前 BUG？合并后默认列表隐藏目标 BUG。', okText: '合并' })) return;
    try { await api('/api/cases/' + encodeURIComponent(id) + '/merge', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ target: t }) }); toast('已合并', 'success'); renderCase(id); }
    catch (e) { toast(e.message, 'error'); }
  };
  app.querySelectorAll('[data-case-title]').forEach(el => {
    api('/api/cases/' + encodeURIComponent(el.dataset.caseTitle)).then(x => { if (el) el.textContent = x.title || el.dataset.caseTitle; }).catch(() => {});
  });
}

function uploadWithProgress(url, file, onProgress) {
  return new Promise(function (resolve, reject) {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', url, true);
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.upload.onprogress = function (e) {
      if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total, e.loaded, e.total);
    };
    xhr.onload = function () {
      let data = null;
      try { data = JSON.parse(xhr.responseText || 'null'); } catch (e) {}
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new Error((data && (data.detail || data.error)) || ('上传失败 HTTP ' + xhr.status)));
    };
    xhr.onerror = function () { reject(new Error('网络错误，上传失败')); };
    xhr.send(file);
  });
}

async function uploadCaseFiles(ctx, files) {
  if (!files.length) return;
  if (ctx.analyzing) { toast('分析进行中，暂不能修改附件', 'warn'); return; }
  const panel = document.getElementById('upload-progress');
  const state = document.getElementById('upload-state');
  const input = document.getElementById('case-file-input');
  const btn = document.getElementById('btn-add-files');
  if (btn) btn.disabled = true;
  if (panel) panel.hidden = false;
  try {
    for (let i = 0; i < files.length; i++) {
      const f = files[i];
      if (state) state.textContent = '上传 ' + (i + 1) + '/' + files.length + '：' + f.name;
      if (panel) panel.innerHTML = '<span class="muted">' + esc(f.name) + '</span><div class="progress-bar"><i style="width:0%"></i></div><span class="muted">0%</span>';
      await uploadWithProgress('/api/cases/' + encodeURIComponent(ctx.id) + '/upload?name=' + encodeURIComponent(f.name), f,
        function (frac) {
          if (!panel) return;
          const bar = panel.querySelector('.progress-bar i');
          const pct = panel.querySelector('span.muted:last-child');
          if (bar) bar.style.width = Math.round(frac * 100) + '%';
          if (pct) pct.textContent = Math.round(frac * 100) + '%';
        });
    }
    toast('附件已上传，需要重新预处理后才进入分析', 'success');
    BUGUI.closeDrawer();
    renderCase(ctx.id);
  } catch (e) {
    toast(e.message, 'error');
    if (state) state.textContent = '上传失败：' + e.message;
    if (btn) btn.disabled = false;
  } finally {
    if (input) input.value = '';
  }
}

function openPreprocessDrawer(ctx) {
  const item = bugRailContent('preprocess', ctx);
  if (!item) return;
  const body = BUGUI.openDrawer(item.title, item.html || '');
  if (item.onOpen) item.onOpen(body);
}

async function runRepreprocess(ctx) {
  const before = document.getElementById('pre-before');
  const after = document.getElementById('pre-after');
  const msg = document.getElementById('pre-msg');
  const btn = document.getElementById('btn-repreprocess');
  const b = before ? parseInt(before.value, 10) : 2;
  const a = after ? parseInt(after.value, 10) : 6;
  if (!Number.isInteger(b) || b < 1 || b > 30 || !Number.isInteger(a) || a < 1 || a > 120) {
    toast('时间窗范围：前 1–30 分钟，后 1–120 分钟', 'warn');
    return;
  }
  if (btn) btn.disabled = true;
  if (msg) msg.textContent = '预处理中…';
  try {
    await api('/api/cases/' + encodeURIComponent(ctx.id) + '/preprocess', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ window_before_min: b, window_after_min: a }),
    });
    toast('预处理完成，证据已更新', 'success');
    BUGUI.closeDrawer();
    renderCase(ctx.id);
  } catch (e) {
    if (msg) msg.textContent = '失败：' + e.message;
    toast(e.message, 'error');
    if (btn) btn.disabled = false;
  }
}

function openReportEditor(ctx) {
  const c = ctx.c;
  if (!(c.report && c.report.md)) { toast('请先生成报告', 'warn'); return; }
  const body = BUGUI.openDrawer('编辑分析报告', `
    <div class="muted" style="margin-bottom:8px">只修改报告正文，不改变分层定界/六字段数据；保存后导出 .md 与批量 ZIP 都会使用此版本。</div>
    <textarea id="report-md" class="report-editor" spellcheck="false">${esc(c.report.md)}</textarea>
    <div class="row" style="margin-top:10px">
      <button class="primary" id="btn-report-save" data-tip="保存报告正文修改">保存</button>
      <button id="btn-report-print" data-tip="打印或另存为 PDF">打印 / PDF</button>
      <button id="btn-report-reset" data-tip="放弃当前修改并重新加载">重新载入</button>
      <span class="muted" id="report-msg"></span>
    </div>`);
  const ta = body.querySelector('#report-md');
  const msg = body.querySelector('#report-msg');
  body.querySelector('#btn-report-save').onclick = async () => {
    const mdText = (ta.value || '').trim();
    if (!mdText) { toast('报告内容不能为空', 'warn'); return; }
    const btn = body.querySelector('#btn-report-save');
    btn.disabled = true;
    try {
      await api('/api/cases/' + encodeURIComponent(ctx.id) + '/report', {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ md: mdText, base_generated_at: c.report.generated_at }),
      });
      toast('报告已保存', 'success');
      BUGUI.closeDrawer();
      renderCase(ctx.id);
    } catch (e) {
      msg.textContent = '保存失败：' + e.message;
      toast(e.message, 'error');
      btn.disabled = false;
    }
  };
  body.querySelector('#btn-report-print').onclick = () => printReport({ report: { md: ta.value } });
  body.querySelector('#btn-report-reset').onclick = () => { ta.value = c.report.md; if (msg) msg.textContent = ''; };
}

function printReport(c) {
  const text = (c.report && c.report.md) || '';
  if (!text) { toast('还没有可打印的报告', 'warn'); return; }
  const w = window.open('', '_blank');
  if (!w) { toast('浏览器拦截了打印窗口，请允许弹窗', 'warn'); return; }
  w.document.write('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>分析报告</title>'
    + '<style>body{font-family:"Microsoft YaHei",sans-serif;color:#1f2329;line-height:1.7;max-width:820px;margin:28px auto;padding:0 20px}'
    + 'h1{font-size:20px}h2{font-size:16px;border-bottom:1px solid #e3e6ea;padding-bottom:4px;margin-top:22px}'
    + 'pre{background:#f6f8fa;padding:10px;white-space:pre-wrap}table{border-collapse:collapse;width:100%}td,th{border:1px solid #e3e6ea;padding:6px 8px}</style>'
    + '</head><body>' + md(text) + '</body></html>');
  w.document.close();
  setTimeout(function () { try { w.focus(); w.print(); } catch (e) {} }, 350);
}

async function analyzePrecheck(ctx) {
  const p = ctx.p || {};
  if (!p.window) {
    if (await confirmSheet({ title: '还没有有效预处理', message: '请先预处理日志，再开始分析。', okText: '去预处理' })) openPreprocessDrawer(ctx);
    return;
  }
  if (p.stale) {
    if (await confirmSheet({ title: '预处理已过期', message: '附件或问题时间已变化，需要先重新预处理。', okText: '去重新预处理' })) openPreprocessDrawer(ctx);
    return;
  }
  let usage = null;
  try { usage = await api('/api/me/usage?days=7'); } catch (e) {}
  const total = usage ? usage.totals : null;
  const msg = [
    '证据：' + (p.evidence_chars || 0) + ' 字符，附件 ' + (ctx.c.files || []).length + ' 个',
    '时间窗：' + (p.window || '-'),
    '模型：' + (me.model || '当前配置'),
    '本 BUG 已用：' + ((ctx.u.prompt_tokens || 0) + (ctx.u.completion_tokens || 0)) + ' tokens',
    total ? ('近 7 天用量：' + total.analyses + ' 次分析 / ' + (total.prompt_tokens + total.completion_tokens) + ' tokens') : '',
    '分析为深度模式（最多 12 次模型调用、900 秒超时），会消耗较多 token。',
  ].filter(Boolean).join('\n');
  if (await confirmSheet({ title: '开始深度分析？', message: msg, okText: '开始分析' })) runAnalyze(ctx.id);
}

function openBugNavigate(ctx) {
  const spec = bugRailSpec(ctx);
  const chain = spec.items.map(function (it) {
    return '<button class="mobile-nav-item" data-nav-key="' + esc(it.id) + '" data-tip="打开：' + esc(it.label) + '"><span>' + esc(it.label) + '</span><span class="tag">' + esc(it.state || '') + '</span></button>';
  }).join('');
  const tools = spec.tools.map(function (t) {
    return '<button class="mobile-nav-item" data-nav-key="' + esc(t.id) + '" data-tip="打开：' + esc(t.label) + '"><span>' + esc(t.label) + '</span><span class="muted">' + esc(t.icon || '') + '</span></button>';
  }).join('');
  const body = BUGUI.openDrawer('分析导航', '<h3>分析链路</h3><div class="mobile-nav-list">' + chain + '</div>'
    + '<h3 style="margin-top:16px">工具与资料</h3><div class="mobile-nav-list">' + tools + '</div>');
  body.querySelectorAll('[data-nav-key]').forEach(function (b) {
    b.onclick = function () {
      const item = bugRailContent(b.dataset.navKey, ctx);
      if (!item) return;
      const b2 = BUGUI.openDrawer(item.title, item.html || '');
      if (item.onOpen) item.onOpen(b2);
    };
  });
}

function bugRailSpec(ctx) {
  const { c, result, p } = ctx;
  const has = {
    timeline: !!(result && (result.timeline || []).length),
    layers: !!(result && (result.layers || []).length),
    mechanism: !!(result && result.suspected_mechanism),
    pending: !!(result && ((result.pending || []).length || (result.next_steps || []).length)),
    handoff: !!(result && result.handoff),
    preprocess: !!p.window,
  };
  return {
    items: [
      { id: 'preprocess', label: '预处理', state: has.preprocess ? 'done' : 'pending' },
      { id: 'timeline', label: '时间线', state: has.timeline ? 'done' : 'pending' },
      { id: 'layers', label: '分层定界', state: has.layers ? 'done' : 'pending' },
      { id: 'mechanism', label: '疑似机制（待开发确认）', state: has.mechanism ? 'done' : 'pending' },
      { id: 'pending', label: '待确认项', state: has.pending ? 'done' : 'pending' },
      { id: 'handoff', label: '交接单', state: has.handoff ? 'done' : 'pending' },
    ],
    tools: [
      { id: 'usage', label: 'token 用量', icon: '∑' },
      { id: 'knowledge', label: '知识库参考', icon: '书' },
      { id: 'similar', label: '相似历史 BUG', icon: '似' },
      { id: 'links', label: '关联 BUG', icon: '链' },
      { id: 'merge', label: '合并管理', icon: '并' },
      { id: 'history', label: '历史分析', icon: '史' },
      { id: 'comments', label: '评论', icon: '评' },
      { id: 'events', label: '动态', icon: '动' },
      { id: 'files', label: '附件', icon: '附' },
    ],
  };
}

function bindCoreButtons(ctx) {
  const { id, c, result } = ctx;
  const evAll = document.getElementById('btn-ev-all');
  if (evAll) evAll.onclick = () => {
    window._showAllEvidence = !window._showAllEvidence;
    document.getElementById('bug-core').innerHTML = bugCoreHtml(c, result, false);
    bindCoreButtons(ctx);
  };
}

function bindChat(ctx) {
  const { id, c, analyzing } = ctx;
  const send = document.getElementById('btn-ai-chat-send');
  if (!send) return;
  const input = document.getElementById('chat-input');
  app.querySelectorAll('.chat-chip').forEach(ch => ch.onclick = () => { if (input) { input.value = ch.dataset.chip; input.focus(); } });
  const attach = document.getElementById('btn-ai-chat-files');
  if (attach) attach.onclick = () => {
    const files = c.files || [];
    if (!files.length) { toast('还没有附件，请先上传日志', 'warn'); return; }
    const body = BUGUI.openDrawer('选择补充资料', files.map(f =>
      '<label class="filerow"><input type="checkbox" data-chat-file="' + esc(f.name) + '" ' + (window._chatFiles.has(f.name) ? 'checked' : '') + '> ' + esc(f.name) + '</label>').join('')
      + '<div class="row" style="margin-top:12px"><button class="primary" id="btn-chat-files-ok" data-tip="保存选择，下次发送时附带这些文件">保存选择</button></div>');
    const ok = document.getElementById('btn-chat-files-ok');
    if (ok) ok.onclick = () => {
      window._chatFiles = new Set(Array.from(document.querySelectorAll('[data-chat-file]:checked')).map(x => x.dataset.chatFile));
      const hint = document.getElementById('chat-files-hint');
      if (hint) hint.innerHTML = window._chatFiles.size ? '已选补充文件：' + Array.from(window._chatFiles).map(f => '<span class="tag">' + esc(f) + '</span>').join(' ') : '';
      toast('已选择 ' + window._chatFiles.size + ' 个补充文件', 'success'); BUGUI.closeDrawer();
    };
  };
  send.onclick = async () => {
    const text = (input && input.value || '').trim();
    const files = Array.from(window._chatFiles || []);
    if (!text && !files.length) { toast('请输入补充信息或选择资料', 'warn'); return; }
    send.disabled = true;
    try {
      await api('/api/cases/' + encodeURIComponent(id) + '/chat', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: text || '请结合所选资料继续定位。', files: files }),
      });
      window._chatFiles = new Set();
      toast('已提交，开始下一轮分析…', 'success');
      renderCase(id);
    } catch (e) { send.disabled = false; toast(e.message, 'error'); }
  };
}

async function locateBug(ctx, confirmed) {
  try {
    await api('/api/cases/' + encodeURIComponent(ctx.id) + '/locate', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirmed: confirmed }),
    });
    toast(confirmed ? '已确认定位方向，可生成报告' : '已撤销定位确认', confirmed ? 'success' : 'warn');
    renderCase(ctx.id);
  } catch (e) { toast(e.message, 'error'); }
}

async function buildReport(ctx) {
  try {
    const r = await api('/api/cases/' + encodeURIComponent(ctx.id) + '/report/build', { method: 'POST' });
    toast('报告已生成', 'success');
    if (r.report) BUGUI.openDrawer('分析报告预览', '<div class="md">' + md(r.report.md || '') + '</div>');
    renderCase(ctx.id);
  } catch (e) { toast(e.message, 'error'); }
}

function startPoll(id) {
  stopPoll();
  const ctx = window._bugCtx || {};
  let last = ((ctx.c && ctx.c.active_analysis) || '') + '|' + ((ctx.c && ctx.c.status) || '');
  pollTimer = setInterval(async () => {
    try {
      const c = await api('/api/cases/' + encodeURIComponent(id));
      const key = (c.active_analysis || '') + '|' + c.status;
      if (key !== last) { last = key; renderCase(id); return; }
      if (c.active_analysis) {
        try {
          const rec = await api('/api/cases/' + encodeURIComponent(id) + '/analyses/' + encodeURIComponent(c.active_analysis));
          renderProgress(rec);
        } catch (e) { /* keep polling */ }
      }
      if (!c.active_analysis && c.status !== 'analyzing') stopPoll();
    } catch (e) { stopPoll(); }
  }, 1000);
}

function renderProgress(rec) {
  const wrap = document.getElementById('analysis-console-wrap');
  if (!wrap || !rec) return;
  const labels = {
    queued: '排队中', starting: '准备中', analysis: '生成分析报告', analysis_retry: '重试生成报告',
    analysis_escalate: '升级预算重试', json: '结构化 JSON', json_retry: '重试 JSON',
    json_repair: '修复 JSON', adaptive: '自适应补充证据', running: '进行中',
  };
  let phase = rec.phase || 'running';
  if (phase.indexOf('retrieval') === 0) phase = 'retrieval';
  if (phase.indexOf('json_adaptive') === 0) phase = 'adaptive';
  const label = phase === 'retrieval' ? '定向检索' : (labels[phase] || phase);
  const steps = [
    ['queued', '排队'], ['starting', '准备'], ['retrieval', '检索'], ['analysis', '分析'],
    ['json', '结构化'], ['done', '完成'],
  ];
  const cur = steps.findIndex(x => x[0] === phase);
  let elapsed = '';
  if (rec.started_at) {
    const t = new Date(String(rec.started_at).replace(' ', 'T')).getTime();
    if (t) elapsed = Math.max(0, Math.round((Date.now() - t) / 1000)) + ' 秒';
  }
  wrap.innerHTML = `<div class="card analysis-console">
    <div class="console-top">
      <span class="console-phase">${esc(label)}</span>
      <span class="muted">${elapsed ? '已用 ' + esc(elapsed) : ''} ${rec.progress_message ? '· ' + esc(rec.progress_message) : ''}</span>
      <span class="grow"></span>
      <button class="mini" id="btn-cancel-console" data-tip="停止当前分析">取消分析</button>
    </div>
    <div class="console-steps">${steps.map((s, i) => '<span class="console-step ' + (i < cur ? 'done' : i === cur ? 'active' : '') + '">' + s[1] + '</span>').join('')}</div>
    ${((rec.phase || '').indexOf('analysis') === 0 && rec.reasoning_text) ? '<details style="margin-top:8px"><summary class="muted">推理过程（尾部）</summary><pre class="evidence" style="max-height:200px;overflow:auto">' + esc(rec.reasoning_text) + '</pre></details>' : ''}
    ${((rec.phase || '').indexOf('analysis') === 0 && rec.progress_text) ? '<div class="muted" style="margin-top:8px">实时输出（尾部）</div><pre class="evidence" style="max-height:180px;overflow:auto">' + esc(rec.progress_text) + '</pre>' : ''}
  </div>`;
  const cb = document.getElementById('btn-cancel-console');
  if (cb) cb.onclick = async () => {
    try { await api('/api/cases/' + encodeURIComponent(window._bugCtx.id) + '/cancel', { method: 'POST' }); toast('已取消', 'warn'); renderCase(window._bugCtx.id); }
    catch (e) { toast(e.message, 'error'); }
  };
}

async function runAnalyze(id) {
  try {
    await api('/api/cases/' + encodeURIComponent(id) + '/analyze', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    toast('已开始深度分析…', 'success');
    renderCase(id);
  } catch (e) {
    toast(e.message, 'error');
    if (/预处理|时间窗|窗口内|窗口|附件|问题时间/.test(e.message)
        && await confirmSheet({ title: '预处理需要更新', message: '当前预处理结果无效或已过期，是否打开预处理设置？', okText: '去预处理' })) {
      const ctx = window._bugCtx;
      if (ctx) openPreprocessDrawer(ctx);
      else reprocessAndAnalyze(id);
    }
  }
}

async function reprocessAndAnalyze(id) {
  try {
    toast('正在重新预处理…', 'info');
    await api('/api/cases/' + encodeURIComponent(id) + '/preprocess', { method: 'POST' });
    toast('预处理完成，开始分析…', 'success');
    await runAnalyze(id);
  } catch (e) { toast(e.message, 'error'); }
}

function renderEditPanel(c, id) {
  const panel = document.getElementById('edit-panel');
  if (panel.style.display !== 'none') { panel.style.display = 'none'; return; }
  panel.style.display = 'block';
  panel.innerHTML = `
    <div class="notice">编辑会更新BUG内容（版本号会 +1）；分析中不可编辑。</div>
    <div class="grid2">
      <label class="field"><span>标题</span><input id="e-title" value="${esc(c.title)}"></label>
      <label class="field"><span>问题时间</span><input id="e-time" value="${esc(c.event_time)}"><small class="muted">支持 2026-11-24 18:47:21 / 2026年11月24日 18点47分</small></label>
      <label class="field"><span>时间口径</span><select id="e-timetype"><option value="pc" ${c.time_type === 'pc' ? 'selected' : ''}>PC 时间</option><option value="device" ${c.time_type === 'device' ? 'selected' : ''}>设备时间</option></select></label>
      <label class="field"><span>分级</span><select id="e-grade">${['P0', 'P1', 'P2'].map(g => `<option ${g === c.grade ? 'selected' : ''}>${g}</option>`).join('')}</select></label>
      <label class="field"><span>项目</span><input id="e-project" value="${esc(c.project || '')}"></label>
      <label class="field"><span>模块</span><input id="e-module" value="${esc(c.module || '')}"></label>
      <label class="field"><span>设备版本</span><input id="e-version" value="${esc(c.version_text || '')}"></label>
    </div>
    <label class="field"><span>现象描述</span><textarea id="e-symptom">${esc(c.symptom || '')}</textarea></label>
    <div class="row"><button class="primary" id="e-save" data-tip="保存 BUG 信息修改">保存</button><button id="e-cancel" data-tip="取消编辑，不保存">取消</button><span class="muted" id="e-msg"></span></div>`;
  document.getElementById('e-cancel').onclick = () => { panel.style.display = 'none'; };
  document.getElementById('e-save').onclick = async () => {
    const body = {
      version: c.version,
      title: document.getElementById('e-title').value.trim(),
      event_time: document.getElementById('e-time').value.trim(),
      time_type: document.getElementById('e-timetype').value,
      grade: document.getElementById('e-grade').value,
      project: document.getElementById('e-project').value.trim(),
      module: document.getElementById('e-module').value.trim(),
      version_text: document.getElementById('e-version').value.trim(),
      symptom: document.getElementById('e-symptom').value.trim(),
    };
    try { await api('/api/cases/' + encodeURIComponent(id), { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }); toast('已保存'); renderCase(id); }
    catch (e) {
      if (e.status === 409) { toast('BUG已被他人修改，正在刷新'); renderCase(id); }
      else { document.getElementById('e-msg').textContent = e.message; }
    }
  };
}

/* ---------------- result render ---------------- */
function effectiveResult(c) {
  const r = JSON.parse(JSON.stringify(c.result || {}));
  const m = c.manual_result;
  if (!m) return r;
  r.boundary = r.boundary || {};
  if (m.conclusion) r.boundary.conclusion = m.conclusion;
  if (m.suspected_mechanism != null) r.suspected_mechanism = m.suspected_mechanism;
  if (m.handoff != null) r.handoff = m.handoff;
  if (m.next_steps) r.next_steps = String(m.next_steps).split(/\r?\n/).map(x => x.trim()).filter(Boolean);
  r._manual = { edited_by: m.edited_by, edited_at: m.edited_at };
  return r;
}

function renderResult(r, title) {
  const box = document.getElementById('result');
  if (!box) return;
  const b = r.boundary || {};
  let html = '<h2>' + esc(title || '分析结果') + '</h2>'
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
  if (r.suspected_mechanism) html += '<h3 style="margin-top:18px">疑似机制（待开发确认）</h3><div class="boundary" style="border-left-color:#b45309;background:#fffaf0">' + esc(r.suspected_mechanism) + '</div>';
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
  box.innerHTML = html;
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
    · 单次分析统一使用深度分析（自动升级）：证据 80K 字符、Markdown 16K + JSON 12K tokens、定向检索最多 5 轮、自动补证最多 2 次、超时 900 秒；同时最多 2 个分析排队执行（TRIAGE_ANALYZE_CONCURRENCY）。<br>
    · BUG页支持编辑 / 删除（回收站）/ 状态流转 / 指派 / 评论；分析中不可编辑。
  </div>`;

  const provSelect = document.getElementById('c-provider');
  const note = document.getElementById('prov-note');
  const modelList = document.getElementById('model-list');
  function fillModels(list) { modelList.innerHTML = (list || []).map(m => '<option value="' + esc(m) + '">').join(''); }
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
      if (r.ok && r.usage && r.usage.json_mode_used === false) {
        out.textContent += '（提示：该模型不支持 JSON 模式，已自动降级；分析可能不稳定，可换模型）';
      }
    } catch (e) { out.textContent = '失败：' + e.message; }
  };
}

/* ---------------- stats dashboard ---------------- */
let statsDays = 30;

async function renderStats() {
  app.innerHTML = '<div class="card"><div class="spinner"></div>加载中…</div>';
  let d;
  try { d = await api('/api/stats?days=' + statsDays); }
  catch (e) { app.innerHTML = '<div class="notice err">加载失败：' + esc(e.message) + '</div>'; return; }
  const maxDaily = Math.max(1, ...d.daily.map(x => Math.max(x.cases, x.analyses)));
  const bars = d.daily.map(x =>
    '<div class="statbar" title="' + x.date + ' BUG ' + x.cases + ' / 分析 ' + x.analyses + '">'
    + '<i style="height:' + (4 + Math.round(x.cases / maxDaily * 60)) + 'px"></i>'
    + '<i class="alt" style="height:' + (4 + Math.round(x.analyses / maxDaily * 60)) + 'px"></i>'
    + '<span>' + esc(x.date.slice(3)) + '</span></div>').join('');
  const rows = (arr, labelKey) => (arr.length
    ? arr.map(x => '<tr><td>' + esc(labelKey ? x[labelKey] : x.key) + '</td><td>' + x.count + '</td></tr>').join('')
    : '<tr><td colspan="2" class="muted">暂无</td></tr>');
  const spanLabel = d.days ? ('近 ' + d.days + ' 天') : '全部';
  app.innerHTML = `
  <div class="card">
    <div class="row"><h2 style="margin:0">统计看板（${spanLabel}）</h2><span class="grow"></span>
      <select id="s-days">
        <option value="7">近 7 天</option><option value="30">近 30 天</option>
        <option value="90">近 90 天</option><option value="0">全部</option>
      </select></div>
    <div class="kpi" style="margin-top:14px">
      <div><span class="muted">BUG数</span><b>${d.cases_total}</b></div>
      <div><span class="muted">分析次数</span><b>${d.analyses_total}</b></div>
      <div><span class="muted">AI 成功率</span><b>${d.ai_success_rate}%</b></div>
      <div><span class="muted">平均定位时长</span><b>${d.avg_localize_min} 分</b></div>
      <div><span class="muted">平均分析耗时</span><b>${d.avg_duration_sec} 秒</b></div>
      <div><span class="muted">tokens（入/出）</span><b>${d.tokens_in}/${d.tokens_out}</b></div>
      <div><span class="muted">知识库引用</span><b>${d.analyses_with_knowledge} 次</b></div>
      <div><span class="muted">知识库文档</span><b>${d.knowledge_docs}</b></div>
    </div>
  </div>
  <div class="card">
    <h2>趋势（深色=新建BUG，浅色=分析次数）</h2>
    <div class="statbars">${bars}</div>
  </div>
  <div class="grid2">
    <div class="card"><h2>状态分布</h2><table><tbody>${rows(d.cases_by_status, 'label')}</tbody></table></div>
    <div class="card"><h2>分级分布</h2><table><tbody>${rows(d.cases_by_grade)}</tbody></table></div>
    <div class="card"><h2>项目分布（Top10）</h2><table><tbody>${rows(d.cases_by_project)}</tbody></table></div>
    <div class="card"><h2>模块分布（Top10）</h2><table><tbody>${rows(d.cases_by_module)}</tbody></table></div>
  </div>`;
  document.getElementById('s-days').value = String(statsDays);
  document.getElementById('s-days').onchange = () => {
    statsDays = +document.getElementById('s-days').value;
    renderStats();
  };
}

/* ---------------- projects ---------------- */
async function renderProjects() {
  app.innerHTML = '<div class="card"><div class="spinner"></div>加载中…</div>';
  let d;
  try { d = await api('/api/projects'); }
  catch (e) { app.innerHTML = '<div class="notice err">加载失败：' + esc(e.message) + '</div>'; return; }
  const rows = d.items.map(p => '<tr><td><a href="#/projects/' + encodeURIComponent(p.name) + '">' + esc(p.name) + '</a></td>'
    + '<td>' + p.case_count + '</td>'
    + '<td><a class="tag brand" href="#/projects/' + encodeURIComponent(p.name) + '">进入</a></td></tr>').join('')
    || '<tr><td colspan="3" class="muted">暂无项目BUG</td></tr>';
  app.innerHTML = `
  <div class="card">
    <div class="row"><h2 style="margin:0">项目</h2><span class="grow"></span><button onclick="location.hash='#/new'" data-tip="上传日志新建 BUG">新建BUG</button></div>
    <div class="muted" style="margin:8px 0">按项目聚合BUG、知识库文档与成员；只统计你有权限查看的BUG。</div>
    <table><thead><tr><th>项目</th><th style="width:100px">BUG数</th><th style="width:80px"></th></tr></thead><tbody>${rows}</tbody></table>
  </div>`;
}

async function renderProjectDetail(name) {
  app.innerHTML = '<div class="card"><div class="spinner"></div>加载中…</div>';
  let d;
  try { d = await api('/api/projects/' + encodeURIComponent(name) + '/overview'); }
  catch (e) { app.innerHTML = '<div class="notice err">项目不存在或无权访问：' + esc(e.message) + '</div>'; return; }
  const rows = (arr, labelKey) => (arr.length
    ? arr.map(x => '<tr><td>' + esc(labelKey ? x[labelKey] : x.key) + '</td><td>' + x.count + '</td></tr>').join('')
    : '<tr><td colspan="2" class="muted">暂无</td></tr>');
  const recent = d.recent_cases.map(c => '<tr><td><a href="#/case/' + encodeURIComponent(c.id) + '">' + esc(c.title) + '</a></td>'
    + '<td>' + statusTag(c.status) + '</td><td>' + esc(c.grade || '') + '</td><td>' + esc(c.module || '-') + '</td>'
    + '<td class="muted">' + esc(c.updated_at || '') + '</td></tr>').join('')
    || '<tr><td colspan="5" class="muted">暂无BUG</td></tr>';
  const docs = d.documents.map(x => '<span class="tag">' + esc(x.title) + '</span>').join(' ')
    || '<span class="muted">暂无项目文档</span>';
  const universal = d.universal_documents.map(x => '<span class="tag">' + esc(x.title) + '</span>').join(' ');
  const members = d.members.map(m => '<span class="tag">' + esc(m) + '</span>').join(' ')
    || '<span class="muted">暂无成员</span>';
  app.innerHTML = `
  <div class="card">
    <div class="row"><h2 style="margin:0">项目：${esc(d.name)}</h2><span class="grow"></span>
      <a class="tag brand" href="#/projects">返回项目列表</a></div>
    <div class="kpi" style="margin-top:12px">
      <div><span class="muted">BUG数</span><b>${d.case_count}</b></div>
      <div><span class="muted">未关闭</span><b>${d.open_count}</b></div>
      <div><span class="muted">分析次数</span><b>${d.analyses_total}</b></div>
      <div><span class="muted">tokens（入/出）</span><b>${d.tokens_in}/${d.tokens_out}</b></div>
      <div><span class="muted">项目文档</span><b>${d.knowledge_docs}</b></div>
      <div><span class="muted">成员</span><b>${d.members.length}</b></div>
    </div>
  </div>
  <div class="grid2">
    <div class="card"><h2>状态分布</h2><table><tbody>${rows(d.cases_by_status, 'label')}</tbody></table></div>
    <div class="card"><h2>分级分布</h2><table><tbody>${rows(d.cases_by_grade)}</tbody></table></div>
  </div>
  <div class="grid2">
    <div class="card"><h2>模块分布</h2><table><tbody>${rows(d.cases_by_module)}</tbody></table></div>
    <div class="card"><h2>成员</h2>${members}</div>
  </div>
  <div class="card"><h2>最近BUG</h2>
    <table><thead><tr><th>标题</th><th>状态</th><th>分级</th><th>模块</th><th>更新</th></tr></thead><tbody>${recent}</tbody></table>
  </div>
  <div class="card"><h2>知识库文档</h2>${docs}${universal ? '<div class="muted" style="margin-top:8px">通用文档：' + universal + '</div>' : ''}</div>`;
}

/* ---------------- admin ---------------- */
async function renderAdmin() {
  if (!me || !me.is_admin) {
    app.innerHTML = '<div class="card"><h2>管理</h2><div class="notice err">需要管理员权限。</div></div>';
    return;
  }
  app.innerHTML = '<div class="card"><div class="spinner"></div>加载中…</div>';
  let users, projects, audit, dd, ng, nr;
  try {
    [users, projects, audit, dd, ng, nr] = await Promise.all([
      api('/api/admin/users'), api('/api/admin/projects'), api('/api/admin/audit?limit=100'),
      api('/api/admin/dingtalk'), api('/api/admin/notify'), api('/api/admin/notify/rules'),
    ]);
  } catch (e) {
    app.innerHTML = '<div class="notice err">加载失败：' + esc(e.message) + '</div>';
    return;
  }
  const roleLabel = { admin: '管理员', tester: '测试', developer: '开发', viewer: '只读' };
  const userRows = users.map(u => `
    <tr>
      <td>${esc(u.username)}${u.username === me.username ? ' <span class="tag brand">我</span>' : ''}</td>
      <td><select id="role-${esc(u.username)}">${Object.keys(roleLabel).map(r =>
        `<option value="${r}" ${r === u.role ? 'selected' : ''}>${roleLabel[r]}</option>`).join('')}</select></td>
      <td><label><input type="checkbox" id="dis-${esc(u.username)}" ${u.disabled ? 'checked' : ''}> 禁用</label></td>
      <td class="muted">${esc(u.created_at || '-')}</td>
      <td><button class="mini" data-save="${esc(u.username)}" data-tip="保存该用户角色" ${u.username === me.username ? 'disabled' : ''}>保存</button></td>
    </tr>`).join('');
  const projectRows = projects.map(p => `
    <div class="filerow" style="align-items:flex-start">
      <div style="min-width:160px"><b>${esc(p.name)}</b><div class="muted">${p.case_count} 个BUG</div></div>
      <div class="grow">
        ${p.members.map(m => `<span class="tag">${esc(m)} <a href="#" data-rm-user="${esc(m)}" data-rm-proj="${esc(p.name)}" class="rm">×</a></span>`).join(' ') || '<span class="muted">暂无成员</span>'}
      </div>
      <div><input id="add-${esc(p.name)}" list="all-users" placeholder="加成员" style="width:110px"><button class="mini" data-add-proj="${esc(p.name)}" data-tip="把成员加入该项目">添加</button></div>
    </div>`).join('') || '<span class="muted">暂无项目BUG</span>';
  const auditRows = audit.map(a => `
    <tr><td class="muted">${esc(a.created_at)}</td><td>${esc(a.actor)}</td><td>${esc(a.action)}</td>
      <td class="muted">${esc(a.target_type || '')}${a.target_id ? ' / ' + esc(String(a.target_id).slice(0, 24)) : ''}</td>
      <td class="muted">${esc((a.detail || '').slice(0, 90))}</td></tr>`).join('');

  app.innerHTML = `
  <div class="card">
    <h2>钉钉登录（可选）</h2>
    <div class="notice ${dd.enabled ? 'ok' : ''}">${dd.enabled ? '已启用' : '未启用'}；${dd.configured ? '应用参数已配置' : '应用参数未配置'}。未配置时不影响本地账号登录。</div>
    <div class="grid2">
      <label class="field"><span>CorpId</span><input id="dd-corp" value="${esc(dd.corp_id || '')}"></label>
      <label class="field"><span>AppKey</span><input id="dd-key" value="${esc(dd.app_key || '')}"></label>
      <label class="field"><span>AppSecret（留空表示不修改）</span><input id="dd-secret" type="password" placeholder="${dd.has_secret ? '已保存' : '粘贴 AppSecret'}"></label>
      <label class="field"><span>AgentId</span><input id="dd-agent" value="${esc(dd.agent_id || '')}"></label>
      <label class="field"><span>回调地址（留空自动使用当前域名）</span><input id="dd-redirect" value="${esc(dd.redirect_uri || '')}"></label>
      <label class="field"><span>启用</span><label><input type="checkbox" id="dd-enabled" ${dd.enabled ? 'checked' : ''}> 启用钉钉扫码登录</label></label>
    </div>
    <div class="row"><button class="primary" id="btn-dd-save">保存钉钉配置</button><span class="muted" id="dd-msg"></span></div>
    <div class="muted" style="margin-top:8px">说明：在钉钉开放平台创建「企业内部应用」，把回调地址登记到应用里（默认 <code>/api/auth/dingtalk/callback</code>）；首次钉钉登录会自动建号（tester）。</div>
  </div>
  <div class="card">
    <h2>钉钉群机器人通知（可选）</h2>
    <div class="notice ${ng.enabled ? 'ok' : ''}">${ng.enabled ? '已启用' : '未启用'}；${ng.has_url ? 'Webhook 已配置（' + esc(ng.url_masked) + '）' : '未配置 Webhook'}。未配置时仅站内通知。</div>
    <div class="grid2">
      <label class="field"><span>Webhook 地址（留空表示不修改）</span><input id="ng-url" placeholder="${ng.has_url ? '已保存，留空不修改' : 'https://oapi.dingtalk.com/robot/send?access_token=...'}"></label>
      <label class="field"><span>加签 Secret（机器人用加签时填，留空不修改）</span><input id="ng-secret" type="password" placeholder="${ng.has_secret ? '已保存' : 'SEC...'}"></label>
      <label class="field"><span>启用</span><label><input type="checkbox" id="ng-enabled" ${ng.enabled ? 'checked' : ''}> 分析完成/失败、BUG被指派时推送</label></label>
    </div>
    <div class="row"><button class="primary" id="btn-ng-save">保存</button><button id="btn-ng-test">发送测试消息</button><span class="muted" id="ng-msg"></span></div>
  </div>
  <div class="card">
    <h2>通知规则</h2>
    <div class="muted" style="margin-bottom:8px">选择哪些事件发站内通知、哪些同步钉钉群机器人（未配置 Webhook 时不会外发）；同一BUG同类事件 5 分钟内去重。</div>
    <table><thead><tr><th>事件</th><th style="width:120px">站内通知</th><th style="width:140px">钉钉 Webhook</th></tr></thead><tbody>
      ${(nr.events || []).map(e => '<tr><td>' + esc(e.label) + '</td>'
        + '<td><input type="checkbox" data-rule="inapp:' + e.id + '" ' + (nr.rules.inapp[e.id] ? 'checked' : '') + '></td>'
        + '<td><input type="checkbox" data-rule="webhook:' + e.id + '" ' + (nr.rules.webhook[e.id] ? 'checked' : '') + '></td></tr>').join('')}
    </tbody></table>
    <div class="row"><button class="primary" id="btn-rules-save">保存通知规则</button><span class="muted" id="rules-msg"></span></div>
  </div>
  <div class="card">
    <h2>备份与恢复</h2>
    <div class="muted" style="margin-bottom:8px">备份包含 SQLite 元数据库（用户/BUG/分析/知识库/审计），<b>不含原始日志附件</b>（<code>data/cases</code> 请单独备份）。恢复会用备份覆盖当前数据库，覆盖前自动保留旧库 <code>.bak</code>。</div>
    <div class="row">
      <button class="primary" id="btn-backup">下载备份 .zip</button>
      <span style="width:12px"></span>
      <input type="file" id="restore-file" accept=".zip">
      <button class="danger" id="btn-restore">恢复备份</button>
      <span class="muted" id="restore-msg"></span>
    </div>
  </div>
  <div class="card">
    <h2>用户与角色</h2>
    <div class="muted" style="margin-bottom:8px">角色：管理员（全部权限）· 测试（自己BUG可编辑）· 开发（可见项目BUG，只读+评论）· 只读（仅查看）。管理员不能修改自己。</div>
    <table><thead><tr><th>用户名</th><th style="width:130px">角色</th><th style="width:80px">状态</th><th>创建时间</th><th></th></tr></thead><tbody>${userRows}</tbody></table>
  </div>
  <div class="card">
    <h2>项目成员</h2>
    <div class="muted" style="margin-bottom:8px">非管理员只能看到「自己负责/被指派」或「所在项目」的BUG。项目名来自BUG里的「项目」字段。</div>
    <datalist id="all-users">${users.map(u => '<option value="' + esc(u.username) + '">').join('')}</datalist>
    ${projectRows}
  </div>
  <div class="card">
    <h2>审计日志（最近 100 条）</h2>
    <div class="row" style="margin-bottom:8px">
      <input id="a-actor" placeholder="按操作人过滤" style="width:140px">
      <input id="a-action" placeholder="按动作过滤，如 login / case_update" style="width:260px">
      <button id="btn-audit">查询</button>
    </div>
    <table><thead><tr><th style="width:150px">时间</th><th style="width:110px">操作人</th><th style="width:170px">动作</th><th style="width:180px">对象</th><th>详情</th></tr></thead><tbody>${auditRows || '<tr><td colspan="5" class="muted">暂无记录</td></tr>'}</tbody></table>
  </div>`;

  app.querySelectorAll('[data-save]').forEach(b => b.onclick = async () => {
    const u = b.dataset.save;
    const role = document.getElementById('role-' + u).value;
    const disabled = document.getElementById('dis-' + u).checked;
    try {
      await api('/api/admin/users/' + encodeURIComponent(u), {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ role, disabled }),
      });
      toast('已保存'); renderAdmin();
    } catch (e) { toast(e.message, 'error'); }
  });
  app.querySelectorAll('[data-add-proj]').forEach(b => b.onclick = async () => {
    const proj = b.dataset.addProj;
    const input = document.getElementById('add-' + proj);
    const username = input.value.trim();
    if (!username) return;
    try {
      await api('/api/admin/projects/' + encodeURIComponent(proj) + '/members', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username }),
      });
      toast('已添加'); renderAdmin();
    } catch (e) { toast(e.message, 'error'); }
  });
  app.querySelectorAll('[data-rm-user]').forEach(a => a.onclick = async (ev) => {
    ev.preventDefault();
    try {
      await api('/api/admin/projects/' + encodeURIComponent(a.dataset.rmProj) + '/members/' + encodeURIComponent(a.dataset.rmUser), { method: 'DELETE' });
      toast('已移除'); renderAdmin();
    } catch (e) { toast(e.message, 'error'); }
  });
  document.getElementById('btn-dd-save').onclick = async () => {
    const body = {
      corp_id: document.getElementById('dd-corp').value.trim(),
      app_key: document.getElementById('dd-key').value.trim(),
      agent_id: document.getElementById('dd-agent').value.trim(),
      redirect_uri: document.getElementById('dd-redirect').value.trim(),
      enabled: document.getElementById('dd-enabled').checked,
    };
    const secret = document.getElementById('dd-secret').value.trim();
    if (secret) body.app_secret = secret;
    try {
      await api('/api/admin/dingtalk', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      });
      toast('钉钉配置已保存');
      renderAdmin();
    } catch (e) { toast('保存失败：' + e.message); }
  };
  document.getElementById('btn-ng-save').onclick = async () => {
    const body = { enabled: document.getElementById('ng-enabled').checked };
    const url = document.getElementById('ng-url').value.trim();
    const secret = document.getElementById('ng-secret').value.trim();
    if (url) body.webhook_url = url;
    if (secret) body.secret = secret;
    try {
      await api('/api/admin/notify', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      });
      toast('通知配置已保存');
      renderAdmin();
    } catch (e) { toast('保存失败：' + e.message); }
  };
  document.getElementById('btn-ng-test').onclick = async () => {
    const msg = document.getElementById('ng-msg');
    msg.textContent = '发送中…';
    try {
      const r = await api('/api/admin/notify/test', { method: 'POST' });
      msg.textContent = r.ok ? '已发送：' + (r.detail || 'ok') : ('失败：' + (r.detail || ''));
    } catch (e) { msg.textContent = '失败：' + e.message; }
  };
  document.getElementById('btn-rules-save').onclick = async () => {
    const body = { inapp: {}, webhook: {} };
    document.querySelectorAll('[data-rule]').forEach(cb => {
      const parts = cb.dataset.rule.split(':');
      body[parts[0]][parts[1]] = cb.checked;
    });
    try {
      await api('/api/admin/notify/rules', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      });
      toast('通知规则已保存');
      renderAdmin();
    } catch (e) { document.getElementById('rules-msg').textContent = e.message; }
  };
  document.getElementById('btn-backup').onclick = () => window.open('/api/admin/backup', '_blank');
  document.getElementById('btn-restore').onclick = async () => {
    const f = document.getElementById('restore-file').files[0];
    const msg = document.getElementById('restore-msg');
    if (!f) { msg.textContent = '先选择备份 zip'; return; }
    if (!confirm('恢复会用备份覆盖当前数据库（原始日志不受影响），确定？')) return;
    const typed = prompt('输入 RESTORE 确认恢复：');
    if (typed !== 'RESTORE') { msg.textContent = '已取消'; return; }
    msg.textContent = '恢复中…';
    try {
      const r = await fetch('/api/admin/restore?confirm=RESTORE', {
        method: 'POST', body: f, headers: { 'Content-Type': 'application/octet-stream' },
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.detail || ('HTTP ' + r.status));
      alert('恢复成功。数据计数：' + JSON.stringify(data.restored_counts)
        + '\n旧库备份：' + (data.safety_backup || '-'));
      location.hash = '#/';
      location.reload();
    } catch (e) { msg.textContent = '失败：' + e.message; }
  };
  document.getElementById('btn-audit').onclick = async () => {
    const actor = document.getElementById('a-actor').value.trim();
    const action = document.getElementById('a-action').value.trim();
    const qs = new URLSearchParams({ limit: 100 });
    if (actor) qs.set('actor', actor);
    if (action) qs.set('action', action);
    try {
      const rows = await api('/api/admin/audit?' + qs.toString());
      const tbody = document.querySelectorAll('table')[2].querySelector('tbody');
      tbody.innerHTML = rows.map(x => `<tr><td class="muted">${esc(x.created_at)}</td><td>${esc(x.actor)}</td><td>${esc(x.action)}</td><td class="muted">${esc(x.target_type || '')}${x.target_id ? ' / ' + esc(String(x.target_id).slice(0, 24)) : ''}</td><td class="muted">${esc((x.detail || '').slice(0, 90))}</td></tr>`).join('') || '<tr><td colspan="5" class="muted">暂无记录</td></tr>';
    } catch (e) { toast(e.message, 'error'); }
  };
}

boot();
