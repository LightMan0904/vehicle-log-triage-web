#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for the skill method pack loader (no server needed).

Run:  python tests/test_skillpack.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from triage.services import skillpack  # noqa: E402


def _skill_dir():
    env = os.environ.get('TRIAGE_SKILL_DIR')
    if env and os.path.isfile(os.path.join(env, 'SKILL.md')):
        return env
    default = os.path.join(os.path.expanduser('~'), '.dsh', 'skills', 'vehicle-log-triage')
    if os.path.isfile(os.path.join(default, 'SKILL.md')):
        return default
    d = tempfile.mkdtemp(prefix='triage_skill_test_')
    with open(os.path.join(d, 'SKILL.md'), 'w', encoding='utf-8') as f:
        f.write('# demo\n\n## 0. 硬门槛\n- 测试只做定界，不做定因。\n\n'
                '## 8. 输出规范\n- 每条结论必须引原文。\n')
    return d


def main():
    d = _skill_dir()
    text, meta = skillpack.load_method_pack(d, module='OTA', max_chars=4000)
    assert text and len(text) <= 4000 + 200
    assert ('定界' in text) or ('输出规范' in text)
    assert meta['chars'] == len(text)
    print('OK  方法提示包：%d 字符，%d 节（%s）' % (len(text), len(meta['sections']), d))

    text2, meta2 = skillpack.load_method_pack(d, module='OTA', max_chars=4000)
    assert text2 == text, 'cache should be stable'
    print('OK  方法提示包缓存复用')

    text3, meta3 = skillpack.load_method_pack('', max_chars=100)
    assert text3 == '' and meta3['source'] == 'none'
    skillpack.clear_cache()
    print('OK  缺少 skill 目录时安全回退')

    missing = skillpack.load_method_pack(os.path.join(d, 'does-not-exist'))
    assert missing[0] == ''
    print('OK  无效 skill 目录回退')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
