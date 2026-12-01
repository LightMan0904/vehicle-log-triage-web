#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for evidence engine v2 (event-centred selection, no server needed).

Run:  python tests/test_evidence.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from triage.services import evidence  # noqa: E402


def _make_case_dir():
    d = tempfile.mkdtemp(prefix='triage_evidence_test_')
    txt = os.path.join(d, 'txt')
    os.makedirs(txt)
    log_lines = []
    # 400 lines of early-window noise: the old engine's first-140-hot-lines logic
    # filled its quota with these and never reached the incident lines below.
    for i in range(400):
        log_lines.append('[18:45:%02d:%03d]2026-11-24 18:45:%02d WARN video noise msgId=%d'
                         % (i % 60, i % 1000, i % 60, i))
    log_lines += [
        '[18:47:21:100]2026-11-24 18:47:21 WARN MessageCodec MA gbk utf8 invalid nul=1 payload parse fail msgId=0x55',
        '[18:47:21:200]2026-11-24 18:47:21 INFO COCKPIT=>UI uCmdID:0x55 qml_msg_activity_center_update_notice',
        '[18:47:22:000]2026-11-24 18:47:22 INFO MA=>VA_COCKPIT nMsgId:85 ProcMappCmd 585/442',
        '[18:47:22:100]2026-11-24 18:47:22 INFO uOtaStep: 1 >> 2, uOtaState: 9 >> 23',
        '[18:47:23:000]2026-11-24 18:47:23 INFO file_download_url:https://example.invalid/x.yet fileSize:93937800 md5Value:abc',
        '[18:47:24:000]2026-11-24 18:47:24 WARN oemTboxDisConnectCnt=6 CheckOemTboxConnectFunc',
        '[18:52:00:000]2026-11-24 18:52:00 INFO boot ok success',
    ]
    with open(os.path.join(txt, 'slice_system.log.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(log_lines))
    rtf_lines = ['000001\t 串4  18:47:20  Text    [TX] uOtaStep: 0 >> 1, uOtaState: 0 >> 3',
                 '000002\t 串4  18:47:21  Text    [TX] Receive 0X8108 Data.Len=218',
                 '000003\t 串4  18:47:22  Text    [TX] uOtaStep: 1 >> 2, uOtaState: 9 >> 23',
                 '000004\t 串4  18:47:23  Text    [TX] fileSize:93937800 file_download_url:https://example.invalid/x.yet']
    with open(os.path.join(txt, 'slice_trace.rtf.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(rtf_lines))
    with open(os.path.join(txt, 'pcap_test.pcap.txt'), 'w', encoding='utf-8') as f:
        f.write('sessions=1 retrans=0')
    return d


def test_event_centred_selection():
    d = _make_case_dir()
    case = {
        'title': 'evidence test', 'event_time': '2026-11-24 18:47:21', 'time_type': 'pc',
        'project': 'demo', 'module': 'OTA', 'version': '1', 'grade': 'P1',
        'symptom': '0x8108 下发后未下载', 'files': [],
    }
    for name, kind, size in (('system.log', 'log', 1000), ('trace.rtf', 'rtf', 200),
                             ('test.pcap', 'pcap', 300)):
        case['files'].append({'name': name, 'kind': kind, 'size': size})
    text, manifest = evidence.build_evidence(case, d, '18:45:21 - 18:53:21')
    for kw in ('payload parse fail', '0x55', 'uCmdID', 'ProcMappCmd', 'gbk',
               'uOtaStep', 'uOtaState', '0x8108', 'fileSize', '93937800'):
        assert kw in text, 'missing key evidence: %s' % kw
    assert '状态机序列' in text
    assert '检索命中统计' in text
    assert manifest['categories']['ota_protocol']['window'] >= 1
    assert manifest['categories']['parse_error']['window'] >= 1
    assert manifest['categories']['ota_state']['window'] >= 1
    assert manifest['files'][0]['selected'] > 0
    assert manifest['chars'] == len(text)
    assert len(text) <= evidence.MAX_EVIDENCE_CHARS + 100
    print('OK  事件中心选证：400 行噪声之后的关键证据仍被选中（%s）' % manifest['categories'])


def test_clock_alignment_and_missing_items():
    d = _make_case_dir()
    raw = os.path.join(d, 'raw')
    os.makedirs(raw)
    with open(os.path.join(raw, 'system.log'), 'w', encoding='utf-8') as f:
        for i in range(20):
            f.write('[18:47:%02d:000]2026-11-24 18:47:%02d INFO line\n' % (i, i))
    info = evidence.detect_pc_device_offset(os.path.join(raw, 'system.log'))
    assert info['samples'] >= 5 and info['offset_seconds'] == 0, info
    print('OK  时钟对齐：无偏移样本正确识别（samples=%d, offset=%+ds）'
          % (info['samples'], info['offset_seconds']))


def test_budget():
    d = _make_case_dir()
    case = {'title': 'budget test', 'event_time': '2026-11-24 18:47:21', 'files': [
        {'name': 'system.log', 'kind': 'log', 'size': 1},
        {'name': 'trace.rtf', 'kind': 'rtf', 'size': 1},
    ]}
    old = evidence.MAX_EVIDENCE_CHARS
    evidence.MAX_EVIDENCE_CHARS = 1200
    try:
        text, manifest = evidence.build_evidence(case, d, 'x')
        assert len(text) <= 1200 + 100, len(text)
        assert '截断' in text or len(text) <= 1200
        print('OK  证据预算：超限截断生效（%d 字符）' % len(text))
    finally:
        evidence.MAX_EVIDENCE_CHARS = old


def main():
    test_event_centred_selection()
    test_clock_alignment_and_missing_items()
    test_budget()
    print('\nALL PASSED')


if __name__ == '__main__':
    main()
