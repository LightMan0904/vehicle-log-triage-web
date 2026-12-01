#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Server test for AI chat follow-up + locate/report gating (mock model, no tokens)."""
import time
import uuid

import httpx

BASE = (__import__('sys').argv[1] if len(__import__('sys').argv) > 1
        else 'http://127.0.0.1:8788').rstrip('/')


def wait_health():
    for _ in range(40):
        try:
            if httpx.get(BASE + '/api/health', timeout=2).status_code == 200:
                return httpx.get(BASE + '/api/health', timeout=2).json()
        except Exception:
            pass
        time.sleep(0.3)
    raise SystemExit('服务未启动：' + BASE)


def wait_idle(c, cid, timeout=30):
    for _ in range(int(timeout * 10)):
        cc = c.get(BASE + '/api/cases/%s' % cid).json()
        if not cc.get('active_analysis') and cc.get('status') not in ('analyzing', 'preprocessing'):
            return cc
        time.sleep(0.1)
    raise AssertionError('BUG not idle')


def main():
    health = wait_health()
    suffix = uuid.uuid4().hex[:6]
    c = httpx.Client(timeout=120)
    c.post(BASE + '/api/auth/register', json={'username': 'chat_' + suffix, 'password': '123456'}).raise_for_status()
    c.post(BASE + '/api/me/settings', json={'mock': True}).raise_for_status()
    case = c.post(BASE + '/api/cases', json={
        'title': 'AI 对话测试 BUG ' + suffix, 'event_time': '2026-11-24 18:47:21',
        'time_type': 'pc', 'project': 'demo', 'module': 'OTA', 'symptom': '0x8108 未下载',
        'grade': 'P1',
    }).json()
    cid = case['id']
    c.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'x.log'},
           content=b'[18:47:24:000]2026-11-24 18:47:21 WARN payload parse fail msgId=0x55\n',
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    c.post(BASE + '/api/cases/%s/preprocess' % cid).raise_for_status()
    assert c.get(BASE + '/api/cases/%s/chat' % cid).json()['messages'] == []

    # report before locate -> 409
    assert c.post(BASE + '/api/cases/%s/report/build' % cid).status_code == 409

    r = c.post(BASE + '/api/cases/%s/analyze' % cid, json={})
    assert r.status_code == 200 and r.json().get('profile') == 'auto', r.text
    cc = wait_idle(c, cid)
    assert cc['status'] == 'done', cc.get('error')
    print('OK  默认深度分析（profile=auto，无档位选择）完成')

    r = c.post(BASE + '/api/cases/%s/chat' % cid,
               json={'message': '重点看 0x55 的 UI 转发链路'})
    assert r.status_code == 200 and r.json().get('analysis_id'), r.text
    cc = wait_idle(c, cid)
    msgs = c.get(BASE + '/api/cases/%s/chat' % cid).json()['messages']
    roles = [m['role'] for m in msgs]
    assert roles[-2:] == ['user', 'assistant'], roles
    assert '定位方向' in msgs[-2]['content'] or '0x55' in msgs[-2]['content']
    print('OK  AI 对话补充后触发新一轮分析，对话已持久化（%d 条）' % len(msgs))

    # locate -> build report -> contains chat supplement
    r = c.post(BASE + '/api/cases/%s/locate' % cid, json={'confirmed': True})
    assert r.status_code == 200 and r.json()['located'] is True
    r = c.post(BASE + '/api/cases/%s/report/build' % cid)
    assert r.status_code == 200 and r.json().get('report', {}).get('md'), r.text
    md = r.json()['report']['md']
    assert '分析过程补充' in md and '0x55' in md, md[:300]
    assert c.get(BASE + '/api/cases/%s' % cid).json()['located'] is True
    print('OK  定位确认 -> 生成报告（含对话补充，%d 字符）' % len(md))

    # new analysis resets located/report
    r = c.post(BASE + '/api/cases/%s/analyze' % cid, json={})
    assert r.status_code == 200
    cc = wait_idle(c, cid)
    assert cc.get('located') is False and not cc.get('report'), cc
    print('OK  新一轮分析重置定位状态与已生成报告')

    # permission: other user cannot chat / locate
    b = httpx.Client(timeout=60)
    b.post(BASE + '/api/auth/register', json={'username': 'chat_b_' + suffix, 'password': '123456'}).raise_for_status()
    assert b.post(BASE + '/api/cases/%s/chat' % cid, json={'message': 'x'}).status_code == 403
    assert b.post(BASE + '/api/cases/%s/locate' % cid, json={'confirmed': True}).status_code == 403
    print('OK  无权限用户不能补充对话/确认定位')
    print('\nALL PASSED')


if __name__ == '__main__':
    main()
