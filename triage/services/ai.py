#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Multi-provider LLM client (OpenAI-compatible + Anthropic native)."""
import json
import re

import httpx


class AIError(Exception):
    pass


class AIJSONError(AIError):
    """Model returned content that could not be parsed as JSON."""

    def __init__(self, message, raw='', position=None, snippet=None, finish_reason=None):
        super().__init__(message)
        self.raw = raw or ''
        self.position = position
        self.snippet = snippet or ''
        self.finish_reason = finish_reason
        self.meta = {}


PROVIDERS = {
    'deepseek': {
        'label': 'DeepSeek（深度求索）',
        'kind': 'openai',
        'base_url': 'https://api.deepseek.com',
        'key_hint': 'sk-...（DeepSeek 控制台 → API keys）',
        'models': ['deepseek-chat', 'deepseek-reasoner'],
        'note': '公网 API；deepseek-chat 快且便宜，deepseek-reasoner 适合难案。模型名以控制台为准。',
        'docs': 'https://platform.deepseek.com/api-docs/',
    },
    'moonshot': {
        'label': 'Kimi（月之暗面 / Moonshot）',
        'kind': 'openai',
        'base_url': 'https://api.moonshot.cn/v1',
        'key_hint': 'sk-...（Moonshot 控制台 → API Key）',
        'models': ['kimi-k2-0905-preview', 'kimi-k2-turbo-preview',
                   'moonshot-v1-8k', 'moonshot-v1-32k', 'moonshot-v1-128k'],
        'note': '参考列表，模型名以控制台为准；长上下文选 128k。',
        'docs': 'https://platform.moonshot.cn/docs',
    },
    'zhipu': {
        'label': '智谱 GLM',
        'kind': 'openai',
        'base_url': 'https://open.bigmodel.cn/api/paas/v4',
        'key_hint': 'id.secret（智谱开放平台 → API Keys）',
        'models': ['glm-4.6', 'glm-4.5', 'glm-4.5-air', 'glm-4-plus', 'glm-4-flash'],
        'note': '参考列表，模型名以智谱控制台为准。',
        'docs': 'https://open.bigmodel.cn/dev/api',
    },
    'dashscope': {
        'label': '阿里云百炼（通义千问）',
        'kind': 'openai',
        'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'key_hint': 'sk-...（百炼控制台 → API-KEY）',
        'models': ['qwen-max', 'qwen-plus', 'qwen-turbo', 'qwen-long', 'qwen3-235b-a22b'],
        'note': '走 OpenAI 兼容模式；模型名以百炼控制台为准。',
        'docs': 'https://help.aliyun.com/zh/model-studio/',
    },
    'ark': {
        'label': '火山方舟（豆包）',
        'kind': 'openai',
        'base_url': 'https://ark.cn-beijing.volces.com/api/v3',
        'key_hint': '方舟 API Key',
        'models': ['doubao-seed-1-6-250615', 'doubao-1-5-pro-32k-250115', 'doubao-1-5-lite-32k-250115'],
        'note': '模型名也可填控制台里的 Endpoint ID（ep-开头）。',
        'docs': 'https://www.volcengine.com/docs/82379',
    },
    'siliconflow': {
        'label': '硅基流动 SiliconFlow',
        'kind': 'openai',
        'base_url': 'https://api.siliconflow.cn/v1',
        'key_hint': 'sk-...（硅基流动控制台）',
        'models': ['deepseek-ai/DeepSeek-V3', 'deepseek-ai/DeepSeek-R1',
                   'Qwen/Qwen2.5-72B-Instruct', 'Qwen/Qwen3-235B-A22B'],
        'note': '聚合平台，模型名带厂商前缀，以控制台为准。',
        'docs': 'https://docs.siliconflow.cn/',
    },
    'openai': {
        'label': 'OpenAI',
        'kind': 'openai',
        'base_url': 'https://api.openai.com/v1',
        'key_hint': 'sk-...（OpenAI platform）',
        'models': ['gpt-4.1', 'gpt-4.1-mini', 'gpt-4o', 'gpt-4o-mini', 'o3-mini'],
        'note': '公网访问可能需代理；模型名以 OpenAI 控制台为准。',
        'docs': 'https://platform.openai.com/docs/models',
    },
    'anthropic': {
        'label': 'Anthropic Claude',
        'kind': 'anthropic',
        'base_url': 'https://api.anthropic.com',
        'key_hint': 'sk-ant-...（Anthropic Console）',
        'models': ['claude-sonnet-4-5', 'claude-opus-4-1', 'claude-haiku-4-5'],
        'note': '原生 Messages API；模型名可用别名，具体以 Anthropic 文档为准。',
        'docs': 'https://docs.anthropic.com/en/docs/about-claude/models',
    },
    'ollama': {
        'label': '本地 Ollama（OpenAI 兼容）',
        'kind': 'openai',
        'base_url': 'http://127.0.0.1:11434/v1',
        'key_hint': '本地不需要 Key，随便填 ollama 即可',
        'models': ['qwen2.5:14b', 'deepseek-r1:14b', 'llama3.1:8b'],
        'note': '本地模型，需先 ollama pull；Base URL 改成本机地址。',
        'docs': 'https://ollama.com/',
    },
    'custom': {
        'label': '自定义（OpenAI 兼容）',
        'kind': 'openai',
        'base_url': '',
        'key_hint': '按你的服务商要求填写',
        'models': [],
        'note': '任何 OpenAI 兼容接口：填 Base URL（到 /v1）+ 模型名。',
        'docs': '',
    },
}


def provider_meta(name):
    p = PROVIDERS.get(name) or PROVIDERS['custom']
    out = dict(p)
    out['id'] = name if name in PROVIDERS else 'custom'
    return out


def resolve(settings):
    pid = settings.get('provider') or 'deepseek'
    meta = provider_meta(pid)
    kind = meta['kind']
    base = (settings.get('base_url') or meta['base_url'] or '').rstrip('/')
    key = (settings.get('api_key') or '').strip()
    model = (settings.get('model') or '').strip()
    return meta, kind, base, key, model


def list_models(settings, timeout=20):
    """Ask the provider for its real model list; fall back to None on failure."""
    meta, kind, base, key, _model = resolve(settings)
    if not base:
        return None
    headers = {}
    url = base + '/models'
    if kind == 'anthropic':
        headers = {'x-api-key': key, 'anthropic-version': '2023-06-01'}
        url = base + '/v1/models'
    else:
        headers = {'Authorization': 'Bearer ' + key}
    try:
        with httpx.Client(timeout=timeout) as c:
            r = c.get(url, headers=headers)
        if r.status_code != 200:
            return None
        data = r.json()
        items = data.get('data') if isinstance(data, dict) else None
        if items is None and isinstance(data, list):
            items = data
        ids = []
        for it in items or []:
            if isinstance(it, str):
                ids.append(it)
            elif isinstance(it, dict):
                v = it.get('id') or it.get('name')
                if v:
                    ids.append(v)
        return ids or None
    except Exception:
        return None


def chat(settings, messages, max_tokens=2000, json_mode=True, temperature=0.2, timeout=180,
         on_delta=None):
    meta, kind, base, key, model = resolve(settings)
    if not key and settings.get('provider') not in ('ollama',):
        raise AIError('未配置 API Key，请到「设置」填写。')
    if not base:
        raise AIError('未配置 Base URL（自定义厂商必填）。')
    if not model:
        raise AIError('未选择模型。')
    if kind == 'anthropic':
        content, usage = _chat_anthropic(base, key, model, messages, max_tokens, temperature, timeout)
        if on_delta and content:
            try:
                on_delta(content, 'content')
            except Exception:
                pass
        return content, usage
    if on_delta:
        return _chat_openai_stream(base, key, model, messages, max_tokens, json_mode,
                                   temperature, timeout, on_delta)
    return _chat_openai(base, key, model, messages, max_tokens, json_mode, temperature, timeout)


def _openai_usage(data, json_mode_used):
    usage = (data or {}).get('usage') or {}
    try:
        msg = ((data or {}).get('choices') or [{}])[0].get('message') or {}
    except Exception:
        msg = {}
    reasoning = msg.get('reasoning_content') or ''
    return {'prompt_tokens': usage.get('prompt_tokens', 0),
            'completion_tokens': usage.get('completion_tokens', 0),
            'finish_reason': ((data or {}).get('choices') or [{}])[0].get('finish_reason'),
            'json_mode_used': json_mode_used,
            'reasoning_chars': len(reasoning or '')}


def _chat_openai_stream(base, key, model, messages, max_tokens, json_mode, temperature,
                        timeout, on_delta):
    """Streaming OpenAI-compatible call. Falls back to a regular request if the
    provider ignores `stream` or does not support response_format."""
    url = base + '/chat/completions'
    headers = {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'}
    base_body = {'model': model, 'messages': messages, 'temperature': temperature,
                 'max_tokens': max_tokens, 'stream': True}
    json_mode_used = bool(json_mode)

    def parse_full(text):
        try:
            data = json.loads(text)
            content = data['choices'][0]['message']['content']
        except Exception:
            raise AIError('返回格式异常：%s' % text[:400])
        return content, _openai_usage(data, True)

    def one(use_json_mode):
        body = dict(base_body)
        if use_json_mode:
            body['response_format'] = {'type': 'json_object'}
        parts = []
        reasoning_parts = []
        finish = None
        usage = {}
        saw_event = False
        with httpx.Client(timeout=timeout) as c:
            with c.stream('POST', url, headers=headers, json=body) as r:
                if r.status_code == 400 and json_mode and use_json_mode:
                    r.read()
                    return None
                if r.status_code != 200:
                    err = r.read().decode('utf-8', 'replace')[:400]
                    raise AIError('HTTP %s：%s' % (r.status_code, err))
                ctype = (r.headers.get('content-type') or '').lower()
                if 'text/event-stream' not in ctype:
                    content, _u = parse_full(r.read().decode('utf-8', 'replace'))
                    if content:
                        on_delta(content, 'content')
                    return content, {'prompt_tokens': _u['prompt_tokens'],
                                     'completion_tokens': _u['completion_tokens'],
                                     'finish_reason': _u['finish_reason'],
                                     'json_mode_used': True,
                                     'reasoning_chars': _u.get('reasoning_chars', 0)}
                for line in r.iter_lines():
                    line = (line or '').strip()
                    if not line.startswith('data:'):
                        continue
                    payload = line[5:].strip()
                    if payload == '[DONE]':
                        break
                    saw_event = True
                    try:
                        obj = json.loads(payload)
                    except Exception:
                        continue
                    choice = (obj.get('choices') or [{}])[0]
                    delta = choice.get('delta') or {}
                    txt = delta.get('content') or ''
                    reasoning = delta.get('reasoning_content') or ''
                    if reasoning:
                        reasoning_parts.append(reasoning)
                        try:
                            on_delta(reasoning, 'reasoning')
                        except Exception:
                            pass
                    if txt:
                        parts.append(txt)
                        try:
                            on_delta(txt, 'content')
                        except Exception:
                            pass
                    if choice.get('finish_reason'):
                        finish = choice['finish_reason']
                    if obj.get('usage'):
                        usage = obj['usage']
        if not saw_event and not parts and not reasoning_parts:
            return None
        return ''.join(parts), {
            'prompt_tokens': usage.get('prompt_tokens', 0),
            'completion_tokens': usage.get('completion_tokens', 0),
            'finish_reason': finish,
            'json_mode_used': use_json_mode,
            'reasoning_chars': sum(len(x) for x in reasoning_parts),
        }

    try:
        result = one(json_mode)
        if result is None:
            json_mode_used = False
            result = one(False)
        if result is None:
            # streaming not supported by this gateway: regular request fallback
            content, u = _chat_openai(base, key, model, messages, max_tokens, False,
                                      temperature, timeout)
            if content:
                try:
                    on_delta(content, 'content')
                except Exception:
                    pass
            u['json_mode_used'] = False
            return content, u
        content, usage = result
        usage['json_mode_used'] = json_mode_used if usage.get('json_mode_used', True) else False
        return content, usage
    except httpx.HTTPError as e:
        raise AIError('请求失败：%s' % e)


def _chat_openai(base, key, model, messages, max_tokens, json_mode, temperature, timeout):
    url = base + '/chat/completions'
    payload = {
        'model': model,
        'messages': messages,
        'temperature': temperature,
        'max_tokens': max_tokens,
        'stream': False,
    }
    headers = {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'}
    body = dict(payload)
    json_mode_used = bool(json_mode)
    if json_mode:
        body['response_format'] = {'type': 'json_object'}
    try:
        with httpx.Client(timeout=timeout) as c:
            r = c.post(url, headers=headers, json=body)
            if r.status_code == 400 and json_mode:
                # Some models/gateways do not support response_format: retry without it,
                # but remember that JSON mode was dropped (surfaced in usage metadata).
                json_mode_used = False
                body.pop('response_format', None)
                r = c.post(url, headers=headers, json=body)
    except httpx.HTTPError as e:
        raise AIError('请求失败：%s' % e)
    if r.status_code != 200:
        raise AIError('HTTP %s：%s' % (r.status_code, r.text[:400]))
    try:
        data = r.json()
        content = data['choices'][0]['message']['content']
    except Exception:
        raise AIError('返回格式异常：%s' % r.text[:400])
    usage = data.get('usage') or {}
    return content, {'prompt_tokens': usage.get('prompt_tokens', 0),
                     'completion_tokens': usage.get('completion_tokens', 0),
                     'finish_reason': (data.get('choices') or [{}])[0].get('finish_reason'),
                     'json_mode_used': json_mode_used}


def _chat_anthropic(base, key, model, messages, max_tokens, temperature, timeout):
    system = ''.join(m['content'] for m in messages if m.get('role') == 'system')
    conv = [m for m in messages if m.get('role') != 'system']
    url = base + '/v1/messages'
    headers = {'x-api-key': key, 'anthropic-version': '2023-06-01',
               'Content-Type': 'application/json'}
    payload = {'model': model, 'max_tokens': max_tokens, 'temperature': temperature,
               'system': system, 'messages': conv}
    try:
        with httpx.Client(timeout=timeout) as c:
            r = c.post(url, headers=headers, json=payload)
    except httpx.HTTPError as e:
        raise AIError('请求失败：%s' % e)
    if r.status_code != 200:
        raise AIError('HTTP %s：%s' % (r.status_code, r.text[:400]))
    data = r.json()
    content = ''.join(b.get('text', '') for b in data.get('content', []) if b.get('type') == 'text')
    usage = data.get('usage') or {}
    return content, {'prompt_tokens': usage.get('input_tokens', 0),
                     'completion_tokens': usage.get('output_tokens', 0),
                     'finish_reason': data.get('stop_reason'),
                     'json_mode_used': False}


def _balanced_object(text):
    """Extract the first top-level {...} object, respecting JSON strings.

    Only the object beginning at the first '{' is considered: if it is truncated
    (unclosed), extraction fails instead of accidentally returning a nested object.
    """
    text = text or ''
    start = text.find('{')
    if start < 0:
        return ''
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return ''


def _repair_text(text):
    # remove stray trailing commas before } / ]
    return re.sub(r',\s*([}\]])', r'\1', text)


def parse_json(content, finish_reason=None):
    """Parse model output as JSON with tolerant extraction/repair.

    Raises AIJSONError with the raw content and error position on failure.
    """
    raw = (content or '').strip()
    text = raw.lstrip('\ufeff\u200b\u200c\u200d ').strip()
    if not text:
        raise AIJSONError('模型返回为空（finish_reason=%s）' % finish_reason, raw,
                          finish_reason=finish_reason)
    no_fence = re.sub(r'```[a-zA-Z]*', ' ', text).replace('```', ' ')
    no_fence = re.sub(r'~~~[a-zA-Z]*', ' ', no_fence).replace('~~~', ' ').strip()
    candidates = []
    for c in (text, no_fence):
        if c and c not in candidates:
            candidates.append(c)
    for c in (text, no_fence):
        bal = _balanced_object(c)
        if bal and bal not in candidates:
            candidates.append(bal)
    last_exc = None
    used = ''
    for cand in candidates:
        for attempt in (cand, _repair_text(cand)):
            for strict in (True, False):
                try:
                    return json.loads(attempt, strict=strict)
                except Exception as e:
                    last_exc = e
                    used = attempt
    pos = getattr(last_exc, 'pos', None)
    snippet = ''
    if pos is not None and used:
        snippet = used[max(0, pos - 40):pos + 40].replace('\n', ' ')
    msg = '模型返回的 JSON 不合法：%s' % (last_exc or '未知')
    if finish_reason == 'length':
        msg += '（finish_reason=length，输出可能被 max_tokens 截断）'
    if pos is not None:
        msg += '；位置 %s 附近：…%s…' % (pos, snippet)
    raise AIJSONError(msg, raw, position=pos, snippet=snippet, finish_reason=finish_reason)


def estimate_tokens(text):
    if not text:
        return 0
    cjk = sum(1 for ch in text if ord(ch) > 0x2E80)
    return int(cjk / 1.5 + (len(text) - cjk) / 4) + 1
