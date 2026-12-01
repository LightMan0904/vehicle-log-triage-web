#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Server test: stored report editing, export consistency and report reset."""
import io
import sys
import time
import uuid
import zipfile

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8788').rstrip('/')


def wait_health():
    for _ in range(40):
        try:
            if httpx.get(BASE + '/api/health', timeout=2).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.3)
    raise SystemExit('server not ready: ' + BASE)


def wait_idle(c, cid, timeout=30):
    for _ in range(int(timeout * 10)):
        cc = c.get(BASE + '/api/cases/%s' % cid).json()
        if not cc.get('active_analysis') and cc.get('status') not in ('analyzing', 'preprocessing'):
            return cc
        time.sleep(0.1)
    raise AssertionError('case not idle')


def main():
    wait_health()
    suffix = uuid.uuid4().hex[:6]
    c = httpx.Client(timeout=120)
    c.post(BASE + '/api/auth/register',
           json={'username': 'rep_' + suffix, 'password': '123456'}).raise_for_status()
    c.post(BASE + '/api/me/settings', json={'mock': True}).raise_for_status()
    case = c.post(BASE + '/api/cases', json={
        'title': '报告编辑测试 BUG ' + suffix, 'event_time': '2026-11-24 18:47:21',
        'time_type': 'pc', 'project': 'demo', 'module': 'OTA', 'symptom': '0x8108', 'grade': 'P1',
    }).json()
    cid = case['id']
    c.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'x.log'},
           content=b'[18:47:24:000]2026-11-24 18:47:21 WARN msgId=0x55\n',
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    c.post(BASE + '/api/cases/%s/preprocess' % cid).raise_for_status()
    assert c.post(BASE + '/api/cases/%s/analyze' % cid, json={}).status_code == 200
    wait_idle(c, cid)
    r = c.post(BASE + '/api/cases/%s/chat' % cid,
               json={'message': '补充：重点看 0x55 的转发链路'})
    assert r.status_code == 200, r.text
    wait_idle(c, cid)
    assert c.post(BASE + '/api/cases/%s/locate' % cid, json={'confirmed': True}).status_code == 200
    r = c.post(BASE + '/api/cases/%s/report/build' % cid)
    assert r.status_code == 200, r.text
    report = r.json()['report']
    assert '分析过程补充' in report['md'] and '0x55' in report['md']
    assert report.get('source_analysis_id'), report
    print('OK  生成报告包含 AI 对话补充')

    # GET report must return the stored content (not a fresh render that drops chat supplements)
    text = c.get(BASE + '/api/cases/%s/report' % cid).text
    assert '分析过程补充' in text and '补充：重点看 0x55' in text, text[:300]
    print('OK  下载 .md 与生成内容一致（含对话补充）')

    # edit report
    edited = report['md'] + '\n\n## 人工补充\n编辑标记-XYZ'
    r = c.patch(BASE + '/api/cases/%s/report' % cid,
                json={'md': edited, 'base_generated_at': report['generated_at']})
    assert r.status_code == 200, r.text
    edited_report = r.json()['report']
    assert edited_report.get('edited_by') and edited_report['md'].endswith('编辑标记-XYZ')
    text = c.get(BASE + '/api/cases/%s/report' % cid).text
    assert '编辑标记-XYZ' in text and '分析过程补充' in text
    print('OK  报告可编辑，导出保留编辑与对话补充')

    # batch ZIP uses the stored/edit report too
    z = c.get(BASE + '/api/batch/reports.zip', params={'ids': cid})
    assert z.status_code == 200, z.text
    with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
        md = zf.read('reports/%s-report.md' % cid).decode('utf-8')
    assert '编辑标记-XYZ' in md, md[:200]
    print('OK  批量 ZIP 使用已编辑报告')

    # optimistic conflict
    r = c.patch(BASE + '/api/cases/%s/report' % cid,
                json={'md': edited + '2', 'base_generated_at': 'stale-token'})
    assert r.status_code == 409, (r.status_code, r.text)
    print('OK  旧版本编辑返回 409')

    # another user cannot edit
    b = httpx.Client(timeout=60)
    b.post(BASE + '/api/auth/register',
           json={'username': 'rep_b_' + suffix, 'password': '123456'}).raise_for_status()
    assert b.patch(BASE + '/api/cases/%s/report' % cid, json={'md': 'x'}).status_code == 403
    print('OK  无权限用户不能编辑报告')

    # a new analysis resets locate/report
    assert c.post(BASE + '/api/cases/%s/analyze' % cid, json={}).status_code == 200
    case = wait_idle(c, cid)
    assert not case.get('located') and not case.get('report'), case
    print('OK  新一轮分析重置定位与报告')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
