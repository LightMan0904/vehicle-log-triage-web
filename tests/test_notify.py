#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Notification test: in-app notifications + optional webhook (local mock server).

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_notify.py [base_url]
"""
import http.server
import json
import sys
import threading
import time
import uuid

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8766').rstrip('/')
WEBHOOK_PORT = 8799
RECEIVED = []


class Hook(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get('Content-Length', 0) or 0)
        body = self.rfile.read(n).decode('utf-8', 'replace')
        RECEIVED.append(body)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(b'{"errcode":0,"errmsg":"ok"}')

    def log_message(self, *a):
        pass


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


def wait_content(substr, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        for body in RECEIVED:
            try:
                if substr in json.loads(body).get('text', {}).get('content', ''):
                    return True
            except Exception:
                continue
        time.sleep(0.2)
    return False


def main():
    health = wait_health()
    assert health.get('version', '').startswith('0.4'), health

    srv = http.server.ThreadingHTTPServer(('127.0.0.1', WEBHOOK_PORT), Hook)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=120)
    b = httpx.Client(timeout=120)
    a.post(BASE + '/api/auth/register', json={'username': 'ng_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 'ng_user_' + suffix, 'password': '123456'}).raise_for_status()

    cfg = a.get(BASE + '/api/admin/notify').json()
    assert cfg['enabled'] is False and not cfg['has_url'], cfg
    assert b.get(BASE + '/api/admin/notify').status_code == 403
    print('OK  默认未启用；非管理员不可访问')

    hook = 'http://127.0.0.1:%d/hook' % WEBHOOK_PORT
    a.post(BASE + '/api/admin/notify', json={'enabled': True, 'webhook_url': hook}).raise_for_status()
    r = a.post(BASE + '/api/admin/notify/test').json()
    assert r['ok'] is True, r
    assert wait_content('测试消息'), RECEIVED
    print('OK  测试消息已发送到 Webhook')

    # assign -> in-app notification + webhook
    case = a.post(BASE + '/api/cases', json={
        'title': 'notify case ' + suffix, 'event_time': '2026-01-01 10:00:00',
        'time_type': 'pc', 'project': 'demo', 'module': 'm', 'symptom': 'assign notify',
        'grade': 'P1', 'output_mode': 'lite',
    }).json()
    cid = case['id']
    a.post(BASE + '/api/cases/%s/assign' % cid, json={'assignee': 'ng_user_' + suffix}).raise_for_status()
    nd = b.get(BASE + '/api/notifications').json()
    assert any(x['type'] == 'assign' for x in nd['items']), nd
    assert nd['unread'] >= 1
    assert wait_content('指派'), RECEIVED[-3:]
    print('OK  指派 => 站内通知 + Webhook')

    # analysis done -> notification for owner
    log = '\n'.join(['[10:00:01:000]2026-01-01 10:00:00 INFO boot',
                     '[10:00:02:000]2026-01-01 10:00:01 WARN payload parse fail msgid=0x55'])
    a.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'x.log'},
           content=log.encode(), headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    a.post(BASE + '/api/cases/%s/preprocess' % cid).raise_for_status()
    a.post(BASE + '/api/me/settings', json={'mock': True}).raise_for_status()
    a.post(BASE + '/api/cases/%s/analyze' % cid, json={'output_mode': 'lite'}).raise_for_status()
    for _ in range(40):
        time.sleep(0.5)
        c = a.get(BASE + '/api/cases/%s' % cid).json()
        if c['status'] in ('done', 'error'):
            break
    assert c['status'] == 'done', c.get('error')
    nd = a.get(BASE + '/api/notifications').json()
    assert any(x['type'] == 'analysis' for x in nd['items']), nd
    assert wait_content('分析完成'), RECEIVED[-3:]
    print('OK  分析完成 => 站内通知 + Webhook')

    # read all
    r = a.post(BASE + '/api/notifications/read', json={}).json()
    assert r['unread'] == 0
    assert a.get(BASE + '/api/notifications?unread=1').json()['items'] == []
    print('OK  标记已读')

    # disable -> no more webhook
    a.post(BASE + '/api/admin/notify', json={'enabled': False}).raise_for_status()
    before = len(RECEIVED)
    case2 = a.post(BASE + '/api/cases', json={
        'title': 'notify case2 ' + suffix, 'event_time': '2026-01-01 11:00:00',
        'time_type': 'pc', 'project': 'demo', 'module': 'm', 'symptom': 'x', 'grade': 'P1',
    }).json()
    a.post(BASE + '/api/cases/%s/assign' % case2['id'], json={'assignee': 'ng_user_' + suffix}).raise_for_status()
    time.sleep(1.0)
    assert len(RECEIVED) == before, ('webhook should be disabled', len(RECEIVED), before)
    assert any(x['type'] == 'assign' for x in b.get(BASE + '/api/notifications').json()['items'])
    print('OK  关闭 Webhook 后仅站内通知')

    logs = a.get(BASE + '/api/admin/audit', params={'limit': 200}).json()
    assert any(x['action'] == 'admin_notify_config' for x in logs)
    print('OK  配置变更写入审计')

    srv.shutdown()
    print('\nALL PASSED')


if __name__ == '__main__':
    main()
