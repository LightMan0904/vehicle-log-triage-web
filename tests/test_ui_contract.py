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

    # right rail chain + utilities
    for label in ('预处理', '时间线', '分层定界', '疑似机制', '待确认项', '交接单',
                  'token 用量', '知识库参考', '相似历史 BUG', '关联 BUG', '合并管理',
                  '历史分析', '评论', '动态', '附件'):
        assert label in app, 'missing right-rail section: ' + label
    assert 'rail-item' in css and 'rail-drawer' in css
    print('OK  UI 契约：Shell/2秒提示/底部弹窗/BUG 文案/默认深度分析/右侧链路/工具入口')


if __name__ == '__main__':
    main()
