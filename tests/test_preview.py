#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Attachment preview test: line limit, truncation, GBK fallback, permissions.

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_preview.py [base_url]
"""
import sys
import time
import uuid

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8766').rstrip('/')


def wait_health():
    for _ in range(40):
        try:
            r = httpx.get(BASE + '/api/health', timeout=2)
            if r.status_code == 200 and r.json().get('ok'):
                return r.json()
        except Exception:
            pass
        time.sleep(0.5)
    raise SystemExit('服务未启动：' + BASE)


def main():
    health = wait_health()
    assert health.get('version'), health
    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=60)
    b = httpx.Client(timeout=60)
    a.post(BASE + '/api/auth/register', json={'username': 'pv_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 'pv_user_' + suffix, 'password': '123456'}).raise_for_status()

    case = a.post(BASE + '/api/cases', json={
        'title': '预览测试 ' + suffix, 'event_time': '2026-01-01 10:00:00', 'time_type': 'pc',
        'project': 'demo', 'module': 'OTA', 'symptom': 'preview', 'grade': 'P1',
        'output_mode': 'lite',
    }).json()
    cid = case['id']

    utf8_lines = ['[10:00:0%d:000]2026-01-01 10:00:0%d 第%d行 OTA 0x55 解析失败 msgId=%d'
                  % (i, i, i, i) for i in range(1, 7)]
    utf8 = ('\n'.join(utf8_lines) + '\n').encode('utf-8')
    a.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'utf8.log'}, content=utf8,
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    gbk = ('[10:00:01:000]2026-01-01 10:00:01 中文GBK日志第一行\n'
           '[10:00:02:000]2026-01-01 10:00:02 第二行 payload\n').encode('gbk')
    a.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'gbk.log'}, content=gbk,
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()

    r = a.get(BASE + '/api/cases/%s/files/preview' % cid, params={'name': 'utf8.log', 'lines': 3}).json()
    assert r['shown'] == 3 and len(r['lines']) == 3 and r['truncated'] is True, r
    assert '第1行' in r['lines'][0] and r['source'] == 'raw'
    r = a.get(BASE + '/api/cases/%s/files/preview' % cid, params={'name': 'utf8.log', 'lines': 100}).json()
    assert r['shown'] == 6 and r['truncated'] is False, r
    print('OK  UTF-8 日志预览：行数限制 / 截断标记正确')

    r = a.get(BASE + '/api/cases/%s/files/preview' % cid, params={'name': 'gbk.log'}).json()
    assert '中文GBK日志第一行' in r['lines'][0] and '第二行 payload' in r['lines'][1], r
    print('OK  GBK 编码回退解码正确')

    assert b.get(BASE + '/api/cases/%s/files/preview' % cid, params={'name': 'utf8.log'}).status_code == 403
    a.post(BASE + '/api/admin/projects/demo/members', json={'username': 'pv_user_' + suffix}).raise_for_status()
    assert b.get(BASE + '/api/cases/%s/files/preview' % cid, params={'name': 'utf8.log'}).status_code == 200
    print('OK  权限：非成员 403 / 项目成员 200')

    assert a.get(BASE + '/api/cases/%s/files/preview' % cid, params={'name': 'nope.log'}).status_code == 404
    assert a.get(BASE + '/api/cases/%s/files/preview' % cid, params={'name': '../x'}).status_code == 404
    print('OK  不存在/路径穿越文件 404')

    a.post(BASE + '/api/cases/%s/preprocess' % cid).raise_for_status()
    r = a.get(BASE + '/api/cases/%s/files/preview' % cid, params={'name': 'utf8.log', 'lines': 2}).json()
    assert r['shown'] == 2
    print('OK  预处理后预览仍可用')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
