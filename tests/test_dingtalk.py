#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DingTalk login test (offline, mock mode).

The server MUST be started with TRIAGE_DINGTALK_MOCK=1 and an isolated data dir.
The mock accepts authCode = "mock:<unionid>:<nick>" instead of calling DingTalk.

Run:  python tests/test_dingtalk.py [base_url]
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
    assert health.get('version', '').startswith('0.4'), health
    suffix = uuid.uuid4().hex[:6]
    admin = httpx.Client(timeout=60)
    other = httpx.Client(timeout=60)
    admin.post(BASE + '/api/auth/register', json={'username': 'dd_admin_' + suffix, 'password': '123456'}).raise_for_status()
    other.post(BASE + '/api/auth/register', json={'username': 'dd_user_' + suffix, 'password': '123456'}).raise_for_status()

    st = admin.get(BASE + '/api/auth/dingtalk/status').json()
    assert st == {'configured': False, 'enabled': False}, st
    assert other.get(BASE + '/api/admin/dingtalk').status_code == 403
    print('OK  未配置时状态正确；非管理员不可访问配置接口')

    r = admin.post(BASE + '/api/admin/dingtalk', json={
        'corp_id': 'ding-corp-test', 'app_key': 'ding-app-key-test',
        'app_secret': 'fake-secret-for-test', 'agent_id': '123456',
        'enabled': True,
    })
    r.raise_for_status()
    cfg = r.json()
    assert cfg['enabled'] and cfg['configured'] and cfg['has_secret'], cfg
    assert 'secret' not in cfg.get('app_secret', ''), 'secret must not be returned'
    st = admin.get(BASE + '/api/auth/dingtalk/status').json()
    assert st['enabled'] and st['configured']
    print('OK  管理员可保存配置，密钥只回显 has_secret')

    auth = admin.get(BASE + '/api/auth/dingtalk/authorize').json()
    assert 'login.dingtalk.com' in auth['url'] and 'client_id=ding-app-key-test' in auth['url'], auth
    print('OK  授权 URL 生成正确')

    dd = httpx.Client(timeout=60, follow_redirects=True)
    r = dd.get(BASE + '/api/auth/dingtalk/callback', params={
        'authCode': 'mock:u-' + suffix + ':Alice', 'state': auth['state']})
    assert r.status_code == 200, (r.status_code, r.text[:200])
    me = dd.get(BASE + '/api/me').json()
    assert me['username'] == 'Alice' and me['auth_source'] == 'dingtalk', me
    assert me['role'] == 'tester'
    print('OK  钉钉回调 => 自动建号并登录：', me['username'], me['role'])

    # same unionid logs into the same account
    auth2 = admin.get(BASE + '/api/auth/dingtalk/authorize').json()
    dd2 = httpx.Client(timeout=60, follow_redirects=True)
    dd2.get(BASE + '/api/auth/dingtalk/callback', params={
        'authCode': 'mock:u-' + suffix + ':Alice2', 'state': auth2['state']})
    me2 = dd2.get(BASE + '/api/me').json()
    assert me2['username'] == me['username']
    users = admin.get(BASE + '/api/admin/users').json()
    assert sum(1 for u in users if u['username'] == 'Alice') == 1
    print('OK  同一 unionId 重复登录不重复建号')

    bad = httpx.get(BASE + '/api/auth/dingtalk/callback', params={
        'authCode': 'mock:x:y', 'state': 'bad-state'})
    assert bad.status_code == 400
    print('OK  非法 state 被拒绝（400）')

    logs = admin.get(BASE + '/api/admin/audit', params={'limit': 100}).json()
    assert any(x['action'] == 'login_dingtalk' for x in logs)
    assert any(x['action'] == 'admin_dingtalk_config' for x in logs)
    print('OK  钉钉登录/配置已写入审计')

    admin.post(BASE + '/api/admin/dingtalk', json={'enabled': False}).raise_for_status()
    assert admin.get(BASE + '/api/auth/dingtalk/status').json()['enabled'] is False
    assert admin.get(BASE + '/api/auth/dingtalk/authorize').status_code == 400
    print('OK  关闭后入口隐藏、授权接口 400')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
