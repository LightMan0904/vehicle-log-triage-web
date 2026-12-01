#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Static UI contract test for v1.1.3 layout/naming/tooltip requirements.

No browser needed: verifies the generated shell, all buttons have a 2s tooltip
source, no legacy "BUG" wording in UI files, and the new BUG workspace exists.
"""
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, 'static')


def read(name):
    with io.open(os.path.join(STATIC, name), encoding='utf-8') as f:
        return f.read()


def main():
    index = read('index.html')
    app = read('app.js')
    ui = read('ui.js')
    css = read('style.css')

    # shell structure
    for need in ('id="app"', 'id="nav-rail"', 'id="insight-rail"', 'id="statusbar"',
                 'id="toast-stack"', 'id="tooltip"', 'id="rail-drawer"', 'id="confirm-stack"'):
        assert need in index, 'missing shell element: ' + need
    assert '/static/ui.js' in index and index.find('/static/ui.js') < index.find('/static/app.js')

    # tooltip requirement: every <button> has data-tip or an id in BUTTON_TIPS
    mapped = set(re.findall(r"'([a-z0-9-]+)':\s*'", ui))
    missing = []
    for m in re.finditer(r'<button\b[^>]*>', app):
        tag = m.group(0)
        if 'data-tip=' in tag:
            continue
        mid = re.search(r'id="([^"]+)"', tag)
        bid = mid.group(1) if mid else ''
        if bid and bid in mapped:
            continue
        missing.append((app[:m.start()].count('\n') + 1, bid))
    assert not missing, 'buttons without tooltip text: %s' % missing[:10]
    assert 'setTimeout(function ()' in ui and '2000' in ui, 'tooltip delay must be 2000ms'

    # toasts: bottom-center, typed
    for t in ('toast-success', 'toast-error', 'toast-warn', 'toast-info'):
        assert t in css, 'missing toast style: ' + t
    assert "'toast toast-' + type" in ui
    assert 'position: fixed; left: 50%; bottom: 46px' in css
    assert 'confirmSheet' in ui and 'confirm-stack' in index

    # BUG wording; no legacy wording in UI files. The legacy term is unicode-
    # escaped here so this test file itself contains no legacy wording.
    legacy_term = '\u6848\u4ef6'
    for name, text in (('app.js', app), ('index.html', index), ('ui.js', ui)):
        assert legacy_term not in text, 'legacy wording found in ' + name
    assert 'BUG' in index and 'bugCoreHtml' in app and 'buildBugRail' in app
    assert 'AI 对话' in app and 'btn-confirm-locate' in app and 'btn-build-report' in app

    # no analysis profile buttons (default auto only)
    for legacy in ('btn-ai-p0', 'btn-ai-p1', 'btn-ai-p2'):
        assert legacy not in app, 'legacy analysis mode button still present: ' + legacy
    assert "body: JSON.stringify({})" in app, 'analyze request should not choose a profile'

    # v1.1.4: mobile nav, a11y, report editing, upload progress, stale handling
    assert 'btn-bug-nav' in app and 'mobile-only' in css and 'mobile-list' in css
    assert "mobile-nav-item" in app and "openBugNavigate" in app
    assert 'trapFocus' in ui and 'aria-modal' in ui and 'aria-live' in ui
    assert "role=\\\"dialog\\\"" in ui or "setAttribute('role', 'dialog')" in ui
    assert 'btn-edit-report' in app and 'report-editor' in css and 'printReport' in app
    assert 'btn-add-files' in app and 'uploadWithProgress' in app and 'progress-bar' in css
    assert 'preprocess-stale' in app and 'btn-repreprocess' in app and 'pre-window' not in app
    assert 'window_before_min' in app and '/preprocess' in app
    assert 'skip-link' in index and 'aria-label="全局搜索"' in index
    assert 'btn-open-files' in app and 'btn-open-preprocess' in app

    # right rail chain + utilities
    for label in ('预处理', '时间线', '分层定界', '疑似机制', '待确认项', '交接单',
                  'token 用量', '知识库参考', '相似历史 BUG', '关联 BUG', '合并管理',
                  '历史分析', '评论', '动态', '附件'):
        assert label in app, 'missing right-rail section: ' + label
    assert 'rail-item' in css and 'rail-drawer' in css
    print('OK  UI 契约：Shell/2秒提示/底部弹窗/BUG 文案/默认深度分析/右侧链路/工具入口/移动端/可访问性/报告编辑')


if __name__ == '__main__':
    main()
