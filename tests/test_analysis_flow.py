#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Server test: progress visibility, retry-after-error, concurrency cap.

Uses a local fake LLM (SSE streaming) so no real API/tokens are used.
Requires a fresh isolated data-dir server started by tests/run_all.py.

Run:  python tests/test_analysis_flow.py http://127.0.0.1:8785
"""
import http.server
import json
import os
import threading
import time
import uuid

import httpx

BASE = (os.sys.argv[1] if len(os.sys.argv) > 1 else 'http://127.0.0.1:8785').rstrip('/')

JSON_OK = {
    'summary': '定界到 L4：0x55 未转发',
    'boundary': {'layer': 'L4', 'side': '设备侧', 'conclusion': '定界到 L4 业务状态机', 'confidence': '中'},
    'timeline': [{'time': '18:47:24', 'event': 'nMsgId:85 未转发', 'evidence': 'MA=>VA_COCKPIT nMsgId:85'}],
    'layers': [{'layer': 'L1', 'verdict': '已排除', 'evidence': 'no link error'},
               {'layer': 'L4', 'verdict': '异常', 'evidence': 'nMsgId:85 未转发'}],
    'confirmed_by_test': ['0x8108 已收到并解析'],
    'suspected_mechanism': '疑似 UI 解析失败（待开发确认）',
    'pending': [], 'next_steps': [], 'handoff': '交接单',
}
MD = ('# 测试问题分析报告\n\n## 结论\n定界到 L4：0x55 未转发。\n\n'
      '## 分层定界\n- L1 已排除\n- L4 异常：nMsgId:85 未转发\n')


class FakeLLM(http.server.BaseHTTPRequestHandler):
    fail = False
    slow = 0.12
    active = 0
    max_active = 0
    lock = threading.Lock()

    def do_POST(self):
        n = int(self.headers.get('Content-Length', 0) or 0)
        body = self.rfile.read(n).decode('utf-8', 'replace')
        try:
            req = json.loads(body)
            system = ' '.join(m.get('content', '') for m in req.get('messages', [])
                              if m.get('role') == 'system')
            stream = bool(req.get('stream'))
        except Exception:
            system, stream = '', False
        if FakeLLM.fail:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b'{"error":"fake failure"}')
            return
        with FakeLLM.lock:
            FakeLLM.active += 1
            FakeLLM.max_active = max(FakeLLM.max_active, FakeLLM.active)
        try:
            if '定向检索' in system:
                content = json.dumps({'reasoning': '先查 0x55', 'done': True, 'queries': []},
                                     ensure_ascii=False)
            elif 'JSON 结构化器' in system:
                content = json.dumps(JSON_OK, ensure_ascii=False)
            else:
                content = MD
            if stream:
                self.protocol_version = 'HTTP/1.1'
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Cache-Control', 'no-cache')
                self.send_header('Connection', 'close')
                self.end_headers()
                self.close_connection = True
                chunks = [content[i:i + 40] for i in range(0, len(content), 40)]
                for idx, piece in enumerate(chunks):
                    delta = {'content': piece}
                    if idx == 0:
                        delta['reasoning_content'] = '思考：先定位 0x8108/0x55 链路。'
                    evt = {'id': 'x', 'choices': [{'delta': delta, 'finish_reason': None}]}
                    self.wfile.write(('data: %s\n\n' % json.dumps(evt, ensure_ascii=False)).encode('utf-8'))
                    self.wfile.flush()
                    time.sleep(FakeLLM.slow)
                fin = {'id': 'x', 'choices': [{'delta': {}, 'finish_reason': 'stop'}],
                       'usage': {'prompt_tokens': 50, 'completion_tokens': 20}}
                self.wfile.write(('data: %s\n\ndata: [DONE]\n\n'
                                  % json.dumps(fin, ensure_ascii=False)).encode('utf-8'))
                self.wfile.flush()
            else:
                data = {'id': 'x', 'choices': [{'message': {'content': content}, 'finish_reason': 'stop'}],
                        'usage': {'prompt_tokens': 50, 'completion_tokens': 20}}
                raw = json.dumps(data, ensure_ascii=False).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
        finally:
            with FakeLLM.lock:
                FakeLLM.active -= 1

    def log_message(self, *a):
        pass


def wait_health():
    for _ in range(60):
        try:
            r = httpx.get(BASE + '/api/health', timeout=2)
            if r.status_code == 200 and r.json().get('ok'):
                return r.json()
        except Exception:
            pass
        time.sleep(0.3)
    raise SystemExit('服务未启动：' + BASE)


def make_case(c, suffix, marker):
    case = c.post(BASE + '/api/cases', json={
        'title': 'flow ' + suffix, 'event_time': '2026-11-24 18:47:21', 'time_type': 'pc',
        'project': 'demo', 'module': 'OTA', 'symptom': 'CASE_MARKER:' + marker,
        'grade': 'P1',
    }).json()
    cid = case['id']
    c.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'x.log'},
           content=('[18:47:24:000]2026-11-24 18:47:21 WARN payload parse fail msgId=0x55 %s\n'
                    '[18:47:25:000]2026-11-24 18:47:25 INFO COCKPIT=>UI uCmdID:0x55\n' % marker).encode(),
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    c.post(BASE + '/api/cases/%s/preprocess' % cid).raise_for_status()
    return cid


def analyze(c, cid):
    r = c.post(BASE + '/api/cases/%s/analyze' % cid, json={'profile': 'p2'})
    assert r.status_code == 200, r.text
    return r.json()['analysis_id']


def wait_analysis(c, cid, aid, want_done=True, timeout=60):
    seen = set()
    saw_progress = False
    deadline = time.time() + timeout
    rec = {}
    while time.time() < deadline:
        try:
            rec = c.get(BASE + '/api/cases/%s/analyses/%s' % (cid, aid)).json()
        except Exception:
            time.sleep(0.2)
            continue
        if rec.get('phase'):
            seen.add(rec['phase'])
        if rec.get('progress_text') or rec.get('reasoning_text'):
            saw_progress = True
        if rec.get('status') in ('done', 'error', 'cancelled'):
            break
        time.sleep(0.1)
    if want_done:
        assert rec.get('status') == 'done', rec.get('error')
    else:
        assert rec.get('status') == 'error', rec
    return rec, seen, saw_progress


def wait_case_idle(c, cid, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        cc = c.get(BASE + '/api/cases/%s' % cid).json()
        if not cc.get('active_analysis') and cc.get('status') not in ('analyzing', 'preprocessing'):
            return cc
        time.sleep(0.1)
    raise AssertionError('case not idle: %s' % cc.get('status'))


def main():
    health = wait_health()
    concurrency = int(health.get('analyze_concurrency') or 2)
    print('health concurrency=', concurrency)
    llm = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeLLM)
    threading.Thread(target=llm.serve_forever, daemon=True).start()
    llm_url = 'http://127.0.0.1:%d' % llm.server_address[1]
    suffix = uuid.uuid4().hex[:6]
    c = httpx.Client(timeout=120)
    c.post(BASE + '/api/auth/register', json={'username': 'flow_' + suffix, 'password': '123456'}).raise_for_status()
    c.post(BASE + '/api/me/settings', json={
        'provider': 'custom', 'base_url': llm_url, 'api_key': 'fake', 'model': 'fake',
        'mock': False}).raise_for_status()
    try:
        # 1) progress + result
        cid = make_case(c, suffix, 'FLOW')
        aid = analyze(c, cid)
        rec, seen, saw_progress = wait_analysis(c, cid, aid)
        wait_case_idle(c, cid)
        assert rec.get('result', {}).get('analysis_md', '').startswith('# 测试问题分析报告'), rec.get('result')
        assert saw_progress, 'no progress_text/reasoning_text observed; seen phases=%s' % seen
        print('OK  进度可见：阶段=%s，进度文本=True，Markdown 结果已生成' % sorted(seen))

        # 2) error then retry works
        FakeLLM.fail = True
        aid2 = analyze(c, cid)
        rec2, _seen2, _ = wait_analysis(c, cid, aid2, want_done=False)
        wait_case_idle(c, cid)
        FakeLLM.fail = False
        assert rec2.get('status') == 'error'
        aid3 = analyze(c, cid)
        rec3, seen3, _ = wait_analysis(c, cid, aid3)
        wait_case_idle(c, cid)
        assert rec3.get('status') == 'done'
        print('OK  错误后重试：第一次 error，第二次 done（阶段=%s）' % sorted(seen3))

        # 3) concurrency cap
        FakeLLM.max_active = 0
        FakeLLM.slow = 0.05
        cids = [make_case(c, suffix + 'c%d' % i, 'CONC%d' % i) for i in range(3)]
        aids = [analyze(c, cid) for cid in cids]
        for cid, aid in zip(cids, aids):
            wait_analysis(c, cid, aid)
            wait_case_idle(c, cid)
        assert FakeLLM.max_active <= concurrency, (FakeLLM.max_active, concurrency)
        assert FakeLLM.max_active >= 1
        print('OK  并发上限：max_active=%d <= analyze_concurrency=%d，3 个分析全部完成'
              % (FakeLLM.max_active, concurrency))

        # 4) stale preprocess -> analyze returns need-preprocess style 400
        bad = c.post(BASE + '/api/cases', json={
            'title': 'no-prep ' + suffix, 'event_time': '2026-11-24 18:47:21',
            'time_type': 'pc', 'symptom': 'x'}).json()
        c.post(BASE + '/api/cases/%s/upload' % bad['id'], params={'name': 'y.log'},
               content=b'[10:00:01:000]2026-11-24 10:00:01 INFO x\n',
               headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
        r = c.post(BASE + '/api/cases/%s/analyze' % bad['id'], json={'profile': 'p2'})
        assert r.status_code == 400 and '预处理' in r.text, r.text
        print('OK  未预处理分析 -> 400（前端可引导“重新预处理并分析”）')
        print('\nALL PASSED')
    finally:
        llm.shutdown()


if __name__ == '__main__':
    main()
