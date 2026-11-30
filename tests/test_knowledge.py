#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Knowledge base test: docs CRUD/permissions/retrieval/analysis integration.

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_knowledge.py [base_url]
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
    assert health.get('version', '').startswith('0.5'), health

    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=120)
    b = httpx.Client(timeout=120)
    a.post(BASE + '/api/auth/register', json={'username': 'kb_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 'kb_user_' + suffix, 'password': '123456'}).raise_for_status()

    assert b.get(BASE + '/api/knowledge').status_code == 200
    assert b.post(BASE + '/api/knowledge', json={'title': 'x', 'content': 'y'}).status_code == 403
    print('OK  普通用户可查看、不可新增')

    doc1 = a.post(BASE + '/api/knowledge', json={
        'title': 'OTA 升级提示解析说明',
        'project': 'demo',
        'doc_type': 'state_machine',
        'content': 'uOtaState=23 表示等待用户确认升级。0x55 升级提示报文经 GBK 解析，'
                   'version_info 长度变化可能导致解析失败（gbk utf8 invalid nul）。',
    }).json()
    doc2 = a.post(BASE + '/api/knowledge', json={
        'title': '通用测试流程',
        'project': '',
        'doc_type': 'other',
        'content': '定界优先于定因；先排除 L1/L2，再看协议与状态机。',
    }).json()
    assert doc1.get('id') and doc2.get('id')
    items = a.get(BASE + '/api/knowledge').json()['items']
    assert len(items) == 2
    assert a.get(BASE + '/api/knowledge/%s' % doc1['id']).json()['title'] == 'OTA 升级提示解析说明'
    print('OK  新增/列表/详情')

    hit = a.post(BASE + '/api/knowledge/search', json={
        'project': 'demo', 'q': '0x55 GBK 解析 升级', 'limit': 3}).json()['items']
    assert hit and hit[0]['id'] == doc1['id'], hit
    print('OK  关键词检索命中（score=%s）' % hit[0]['score'])

    # case in the same project -> knowledge injected into analysis record
    case = a.post(BASE + '/api/cases', json={
        'title': '知识库联动测试 ' + suffix, 'event_time': '2026-01-01 10:00:05',
        'time_type': 'pc', 'project': 'demo', 'module': 'OTA', 'version_text': 'v0',
        'symptom': '平台下发 0x8108 后未下载；日志 payload parse fail msgId=0x55，疑似 GBK 解析失败',
        'grade': 'P1', 'output_mode': 'lite',
    }).json()
    cid = case['id']
    log = '\n'.join(['[10:00:01:000]2026-01-01 10:00:00 INFO boot',
                     '[10:00:02:000]2026-01-01 10:00:01 WARN gbk utf8 invalid nul=1',
                     '[10:00:03:000]2026-01-01 10:00:02 INFO payload parse fail msgId=0x55'])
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
    analyses = a.get(BASE + '/api/cases/%s/analyses' % cid).json()
    docs = analyses[0].get('knowledge_docs') or []
    assert any(d['id'] == doc1['id'] for d in docs), docs
    print('OK  分析记录引用了知识库文档：', [d['title'] for d in docs])

    # permissions on update/delete
    assert b.patch(BASE + '/api/knowledge/%s' % doc1['id'], json={'title': 'hack'}).status_code == 403
    a.patch(BASE + '/api/knowledge/%s' % doc1['id'], json={'title': 'OTA 升级提示解析说明 v2'}).raise_for_status()
    assert a.get(BASE + '/api/knowledge/%s' % doc1['id']).json()['title'].endswith('v2')
    a.delete(BASE + '/api/knowledge/%s' % doc2['id']).raise_for_status()
    assert len(a.get(BASE + '/api/knowledge').json()['items']) == 1
    print('OK  更新/删除权限与生效')

    logs = a.get(BASE + '/api/admin/audit', params={'limit': 200}).json()
    actions = {x['action'] for x in logs}
    for need in ('knowledge_create', 'knowledge_update', 'knowledge_delete', 'case_analyze'):
        assert need in actions, 'audit missing ' + need
    print('OK  知识库操作写入审计')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
