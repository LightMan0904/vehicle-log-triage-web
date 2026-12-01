/* Global UI primitives for the BUG triage console (v1.1.3).
 * Vanilla only: shell layout, 2s tooltips, bottom toasts, confirm sheet,
 * right rail + left-expanding drawer, status bar.
 */
(function () {
  'use strict';

  /* ---------------- button tooltips ---------------- */
  var BUTTON_TIPS = {
    'btn-ai': '开始深度分析（自动升级，消耗较多 token）',
    'btn-cancel': '停止当前分析',
    'btn-edit': '编辑 BUG 基本信息',
    'btn-retry-ai': '用相同设置再次分析',
    'btn-retry-prep': '重新预处理日志后分析',
    'btn-trash': '查看/返回回收站',
    'btn-restore': '从回收站恢复该 BUG',
    'btn-delete': '删除 BUG（进入回收站）',
    'btn-status': '变更 BUG 处理状态',
    'btn-assign': '把 BUG 指派给其他成员',
    'btn-comment': '发表评论',
    'btn-ev': '查看发送给 AI 的证据全文',
    'btn-copy': '复制交接单内容',
    'btn-md': '下载 Markdown 分析报告',
    'btn-xlsx': '下载六字段总结 Excel',
    'btn-defect': '下载缺陷单 CSV',
    'btn-ai-md': '下载 AI 原稿 Markdown',
    'btn-ai-csv': '下载 AI 原稿 CSV',
    'btn-m-save': '保存人工定稿',
    'btn-m-revert': '回退到 AI 原稿',
    'btn-m-compare': '对照 AI 原稿与人工定稿',
    'btn-simcheck': '查找相似历史 BUG',
    'btn-save': '保存设置',
    'btn-models': '从模型厂商获取可用模型列表',
    'btn-test': '测试模型连接与 JSON 模式',
    'btn-search': '按关键词搜索',
    'btn-read-all': '把全部通知标为已读',
    'btn-k-add': '添加知识库文档',
    'btn-k-search': '搜索知识库',
    'btn-k-filter': '按项目筛选知识库',
    'btn-batch-assign': '批量指派选中的 BUG',
    'btn-batch-status': '批量变更选中 BUG 的状态',
    'btn-batch-defect': '批量导出缺陷单',
    'btn-batch-reports': '批量导出报告 ZIP',
    'btn-export': '导出当前列表',
    'btn-audit': '查看审计日志',
    'btn-backup': '创建/下载/恢复备份',
    'btn-dd-save': '保存钉钉登录配置',
    'btn-rules-save': '保存通知规则',
    'btn-ng-save': '保存通知渠道配置',
    'btn-ng-test': '发送测试通知',
    'btn-link-add': '把另一个 BUG 关联到当前 BUG',
    'btn-unmerge-self': '取消合并，恢复为独立 BUG',
    'btn-merge-add': '把目标 BUG 合并到当前 BUG',
    'btn-submit': '提交新建 BUG',
    'btn-confirm-locate': '确认当前定位方向，之后再生成报告',
    'btn-build-report': '按当前定位生成分析报告',
    'btn-ai-chat-send': '把补充信息发给 AI，开始下一轮分析',
    'btn-ai-chat-attach': '选择已有附件作为补充资料',
    'btn-ai-chat-files': '选择要补充/重新分析的文件',
    'btn-chat-locate': '定位方向正确，确认结论',
    'btn-chat-adjust': '方向不对，补充信息再分析',
    'btn-bug-nav': '打开分析链路与工具（手机端）',
    'btn-open-preprocess': '查看/调整时间窗并重新预处理',
    'btn-open-files': '查看附件、追加日志、预览下载',
    'btn-reprocess-stale': '附件或时间变化后重新预处理',
    'btn-repreprocess': '按自定义时间窗重新预处理',
    'btn-add-files': '给现有 BUG 追加日志附件',
    'btn-edit-report': '编辑报告正文（不改变定界字段）',
    'btn-print-report': '打印或另存为 PDF',
    'btn-report-save': '保存报告正文修改',
    'btn-report-print': '打印或另存为 PDF',
    'btn-report-reset': '重新载入已保存的报告',
    'btn-preview-edit': '编辑报告正文',
    'btn-preview-print': '打印或另存为 PDF',
  };

  var tooltipEl = null;
  var tooltipTimer = null;
  var tooltipTarget = null;

  function ensureTooltip() {
    if (!tooltipEl) {
      tooltipEl = document.getElementById('tooltip');
      if (!tooltipEl) {
        tooltipEl = document.createElement('div');
        tooltipEl.id = 'tooltip';
        tooltipEl.className = 'tooltip';
        tooltipEl.setAttribute('role', 'tooltip');
        document.body.appendChild(tooltipEl);
      }
    }
    return tooltipEl;
  }

  function tipFor(el) {
    var tip = el.getAttribute('data-tip');
    if (!tip && el.id && BUTTON_TIPS[el.id]) tip = BUTTON_TIPS[el.id];
    if (!tip) {
      var t = (el.textContent || '').trim().replace(/\s+/g, ' ');
      if (t) tip = t.slice(0, 18);
    }
    return tip || '';
  }

  function showTip(el) {
    var tip = tipFor(el);
    if (!tip) return;
    var t = ensureTooltip();
    t.textContent = tip;
    t.classList.add('show');
    var r = el.getBoundingClientRect();
    var tw = Math.min(320, t.getBoundingClientRect().width || 200);
    var left = r.left + r.width / 2 - tw / 2;
    left = Math.max(10, Math.min(window.innerWidth - tw - 10, left));
    var top = r.bottom + 8;
    if (top + 60 > window.innerHeight) top = Math.max(8, r.top - 42);
    t.style.left = left + 'px';
    t.style.top = top + 'px';
  }

  function hideTip() {
    clearTimeout(tooltipTimer);
    tooltipTimer = null;
    tooltipTarget = null;
    if (tooltipEl) tooltipEl.classList.remove('show');
  }

  function onEnter(e) {
    var el = e.target.closest ? e.target.closest('button') : null;
    if (!el) return;
    hideTip();
    tooltipTarget = el;
    tooltipTimer = setTimeout(function () {
      if (tooltipTarget === el && el.isConnected) showTip(el);
    }, 2000);
  }

  function hideIfLeaving(e) {
    var el = e.target.closest ? e.target.closest('button') : null;
    if (el) hideTip();
  }

  function bindTooltips() {
    document.addEventListener('mouseover', onEnter, true);
    document.addEventListener('mouseout', hideIfLeaving, true);
    document.addEventListener('focusin', function (e) {
      var el = e.target.closest ? e.target.closest('button') : null;
      if (el) showTip(el);
    }, true);
    document.addEventListener('focusout', function (e) {
      var el = e.target.closest ? e.target.closest('button') : null;
      if (el) hideTip();
    }, true);
    document.addEventListener('click', hideTip, true);
    document.addEventListener('scroll', hideTip, true);
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape') hideTip(); });
  }

  /* ---------------- focus management (dialogs/drawers) ---------------- */
  var focusStack = [];

  function focusables(root) {
    if (!root) return [];
    var nodes = root.querySelectorAll(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), ' +
      'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])');
    return Array.prototype.filter.call(nodes, function (el) {
      return el.offsetParent !== null || el === document.activeElement;
    });
  }

  function trapFocus(root, onClose) {
    var previous = document.activeElement;
    var layer = {
      root: root,
      onClose: onClose,
      previous: previous,
      keydown: function (e) {
        if (focusStack[focusStack.length - 1] !== layer) return;
        if (e.key === 'Escape') {
          if (onClose) onClose();
          return;
        }
        if (e.key !== 'Tab') return;
        var list = focusables(root);
        if (!list.length) return;
        var first = list[0], last = list[list.length - 1];
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      },
    };
    document.addEventListener('keydown', layer.keydown, true);
    focusStack.push(layer);
    setTimeout(function () {
      var list = focusables(root);
      if (list.length) list[0].focus();
    }, 30);
    return function release() {
      document.removeEventListener('keydown', layer.keydown, true);
      var idx = focusStack.indexOf(layer);
      if (idx >= 0) focusStack.splice(idx, 1);
      if (previous && previous.isConnected && typeof previous.focus === 'function') {
        try { previous.focus(); } catch (e) {}
      }
    };
  }

  /* ---------------- bottom-center toasts ---------------- */
  var TOAST_ICONS = { success: '✓', error: '✕', warn: '!', info: 'i' };
  var TOAST_MAX = 4;

  function toast(message, type, opts) {
    type = type || 'info';
    opts = opts || {};
    var stack = document.getElementById('toast-stack');
    if (!stack) {
      stack = document.createElement('div');
      stack.id = 'toast-stack';
      stack.className = 'toast-stack';
      document.body.appendChild(stack);
    }
    while (stack.children.length >= TOAST_MAX) stack.removeChild(stack.firstChild);
    var el = document.createElement('div');
    el.className = 'toast toast-' + type;
    el.setAttribute('role', type === 'error' ? 'alert' : 'status');
    el.setAttribute('aria-live', type === 'error' ? 'assertive' : 'polite');
    var icon = document.createElement('span');
    icon.className = 'toast-icon';
    icon.textContent = TOAST_ICONS[type] || TOAST_ICONS.info;
    var text = document.createElement('span');
    text.className = 'toast-text';
    text.textContent = String(message == null ? '' : message);
    el.appendChild(icon);
    el.appendChild(text);
    var close = document.createElement('button');
    close.className = 'toast-close';
    close.setAttribute('data-tip', '关闭此提示');
    close.setAttribute('aria-label', '关闭此提示');
    close.textContent = '×';
    close.onclick = function () { el.remove(); };
    el.appendChild(close);
    stack.appendChild(el);
    var ms = opts.duration || (type === 'error' ? 5000 : type === 'warn' ? 4000 : 2600);
    var timer = setTimeout(function () {
      el.classList.add('toast-hide');
      setTimeout(function () { el.remove(); }, 220);
    }, ms);
    el._timer = timer;
    return el;
  }

  /* ---------------- bottom confirm sheet ---------------- */
  function confirmSheet(opts) {
    return new Promise(function (resolve) {
      var stack = document.getElementById('confirm-stack');
      if (!stack) {
        stack = document.createElement('div');
        stack.id = 'confirm-stack';
        stack.className = 'confirm-stack';
        document.body.appendChild(stack);
      }
      var el = document.createElement('div');
      el.className = 'confirm-sheet' + (opts.danger ? ' danger' : '');
      el.setAttribute('role', 'dialog');
      el.setAttribute('aria-modal', 'true');
      var title = document.createElement('div');
      title.className = 'confirm-title';
      title.textContent = opts.title || '请确认';
      var msg = document.createElement('div');
      msg.className = 'confirm-message';
      msg.textContent = opts.message || '';
      var row = document.createElement('div');
      row.className = 'confirm-actions';
      var cancel = document.createElement('button');
      cancel.textContent = opts.cancelText || '取消';
      cancel.setAttribute('data-tip', '关闭此确认，不做修改');
      var ok = document.createElement('button');
      ok.className = opts.danger ? 'danger primary' : 'primary';
      ok.textContent = opts.okText || '确定';
      ok.setAttribute('data-tip', opts.okTip || '确认并执行该操作');
      row.appendChild(cancel);
      row.appendChild(ok);
      el.appendChild(title);
      el.appendChild(msg);
      el.appendChild(row);
      stack.appendChild(el);
      setTimeout(function () { el.classList.add('show'); }, 10);
      var releaseFocus = trapFocus(el, function () { finish(false); });
      function finish(v) {
        releaseFocus();
        el.classList.remove('show');
        setTimeout(function () { el.remove(); }, 180);
        resolve(v);
      }
      cancel.onclick = function () { finish(false); };
      ok.onclick = function () { finish(true); };
      el.onclick = function (e) { if (e.target === el) finish(false); };
    });
  }

  /* ---------------- right rail + drawer ---------------- */
  var drawerEl = null;
  var drawerTitle = null;
  var drawerBody = null;
  var backdrop = null;
  var drawerRelease = null;

  function ensureDrawer() {
    if (drawerEl) return;
    drawerEl = document.getElementById('rail-drawer');
    backdrop = document.getElementById('drawer-backdrop');
    drawerTitle = document.getElementById('rail-drawer-title');
    drawerBody = document.getElementById('rail-drawer-body');
    var close = document.getElementById('rail-drawer-close');
    if (close) close.onclick = closeDrawer;
    if (backdrop) backdrop.onclick = closeDrawer;
  }

  function openDrawer(title, html) {
    ensureDrawer();
    if (!drawerEl) return null;
    document.dispatchEvent(new CustomEvent('bugui:drawer-opening'));
    if (drawerTitle) drawerTitle.textContent = title || '';
    if (drawerBody) drawerBody.innerHTML = html || '';
    drawerEl.hidden = false;
    drawerEl.setAttribute('role', 'dialog');
    drawerEl.setAttribute('aria-modal', 'true');
    if (backdrop && window.innerWidth < 900) backdrop.hidden = false;
    if (drawerRelease) drawerRelease();
    drawerRelease = trapFocus(drawerEl, closeDrawer);
    requestAnimationFrame(function () { drawerEl.classList.add('show'); });
    return drawerBody;
  }

  function closeDrawer() {
    ensureDrawer();
    if (!drawerEl) return;
    drawerEl.classList.remove('show');
    if (backdrop) backdrop.hidden = true;
    if (drawerRelease) { drawerRelease(); drawerRelease = null; }
    setTimeout(function () {
      drawerEl.hidden = true;
      document.dispatchEvent(new CustomEvent('bugui:drawer-closed'));
    }, 220);
  }

  function setInsightRail(items, tools, title) {
    var rail = document.getElementById('insight-rail');
    var shell = document.getElementById('shell');
    if (!rail) return;
    if (!items || !items.length) {
      rail.hidden = true;
      rail.innerHTML = '';
      if (shell) shell.classList.remove('has-rail');
      return;
    }
    rail.hidden = false;
    if (shell) shell.classList.add('has-rail');
    var chain = items.map(function (it, idx) {
      return '<button class="rail-item" data-tip="展开：' + escapeAttr(it.label) + '" '
        + 'data-rail-id="' + escapeAttr(it.id || String(idx)) + '">'
        + '<span class="rail-index">' + (idx + 1) + '</span>'
        + '<span class="rail-label">' + escapeHtml(it.label) + '</span>'
        + '<span class="rail-dot ' + escapeAttr(it.state || 'pending') + '"></span>'
        + '</button>';
    }).join('');
    var chainTitle = '<div class="rail-title">' + escapeHtml(title || '分析链路') + '</div>';
    var toolsHtml = '';
    if (tools && tools.length) {
      toolsHtml = '<div class="rail-tools-title">工具与资料</div>'
        + tools.map(function (t) {
          return '<button class="rail-tool" data-tip="展开：' + escapeAttr(t.label) + '" '
            + 'data-tool-id="' + escapeAttr(t.id) + '">'
            + '<span class="rail-tool-icon">' + escapeHtml(t.icon || '·') + '</span>'
            + '<span class="rail-tool-label">' + escapeHtml(t.label) + '</span>'
            + '</button>';
        }).join('');
    }
    rail.innerHTML = chainTitle + '<div class="rail-chain">' + chain + '</div>'
      + (toolsHtml ? '<div class="rail-tools">' + toolsHtml + '</div>' : '');
  }

  function bindRailItems(getter) {
    var rail = document.getElementById('insight-rail');
    if (!rail) return;
    rail.onclick = function (e) {
      var b = e.target.closest ? e.target.closest('[data-rail-id],[data-tool-id]') : null;
      if (!b) return;
      var key = b.getAttribute('data-rail-id') || b.getAttribute('data-tool-id');
      var item = getter(key);
      if (item) {
        var body = openDrawer(item.title, item.html || '');
        if (item.onOpen) item.onOpen(body);
      }
    };
  }

  /* ---------------- status bar / shell mode / nav ---------------- */
  function setStatusbar(info) {
    var bar = document.getElementById('statusbar');
    if (!bar) return;
    info = info || {};
    bar.innerHTML = '<span>v' + escapeHtml(info.version || '-') + '</span>'
      + (info.bug ? '<span class="sep">·</span><span>' + escapeHtml(info.bug) + '</span>' : '')
      + (info.phase ? '<span class="sep">·</span><span class="status-phase">' + escapeHtml(info.phase) + '</span>' : '')
      + '<span class="grow"></span>'
      + (info.tokens ? '<span>tokens ' + escapeHtml(String(info.tokens)) + '</span>' : '')
      + '<span class="sep">·</span><span class="' + (info.online === false ? 'offline' : 'online') + '">'
      + (info.online === false ? '未连接' : '已连接') + '</span>';
  }

  function setShellMode(mode) {
    document.body.classList.toggle('is-login', mode === 'login');
    document.body.classList.toggle('is-app', mode !== 'login');
    var rail = document.getElementById('insight-rail');
    if (mode === 'login' && rail) rail.hidden = true;
  }

  function setActiveNav() {
    var hash = (location.hash || '#/').slice(1);
    var first = hash.split('/')[1] || '';
    document.querySelectorAll('#nav-rail a[data-nav]').forEach(function (a) {
      var target = a.getAttribute('data-nav');
      var active = target === '/'
        ? (first === '' || first === 'case')
        : ('/' + first).indexOf(target) === 0;
      a.classList.toggle('active', active);
    });
  }

  function setRailEnabled(enabled) {
    var shell = document.getElementById('shell');
    if (shell) shell.classList.toggle('rail-on', !!enabled);
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c];
    });
  }
  function escapeAttr(s) { return escapeHtml(s); }

  window.BUGUI = {
    toast: toast,
    confirmSheet: confirmSheet,
    openDrawer: openDrawer,
    closeDrawer: closeDrawer,
    setInsightRail: setInsightRail,
    bindRailItems: bindRailItems,
    setStatusbar: setStatusbar,
    setShellMode: setShellMode,
    setActiveNav: setActiveNav,
    setRailEnabled: setRailEnabled,
    trapFocus: trapFocus,
    BUTTON_TIPS: BUTTON_TIPS,
    bindTooltips: bindTooltips,
  };
  window.toast = toast;
  window.confirmSheet = confirmSheet;

  document.addEventListener('DOMContentLoaded', function () {
    bindTooltips();
    setShellMode('app');
  });
})();
