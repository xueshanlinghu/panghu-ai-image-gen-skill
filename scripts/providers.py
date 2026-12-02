"""Provider-specific HTTP contracts. Generation POSTs are never retried here."""
from contextlib import ExitStack
from pathlib import Path
import re
from urllib.parse import quote

import requests

REGISTER = 'https://surl.id/1uNmg07bP1'
NBILITY = 'https://api.nbility.ai/v1'
PANGHU = 'https://api.ace.324567.xyz/openai'
MIME = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png', '.webp': 'image/webp'}
MODELS = ('gpt-image-2', 'gpt-image-2.5-flare', 'gpt-image-2.5-sunburst',
          'gpt-image-2.6', 'gpt-image-2.6-flare', 'gpt-image-2.6-sunburst')
ALIASES = {m.replace('2.', '2-'): m for m in MODELS}
PENDING = {'submitted', 'queued', 'in_progress', 'pending', 'running', 'processing', 'not_start', 'in_queue'}
SUCCESS = {'succeeded', 'success', 'completed'}
FAILED = {'failed', 'failure', 'cancelled', 'canceled', 'error'}


class ProviderError(Exception):
    def __init__(self, message, *, safe_switch=False):
        super().__init__(message)
        self.safe_switch = safe_switch


def canonical(model):
    return ALIASES.get(model, model)


def supported(provider, model, fmt='png'):
    model = canonical(model)
    if model not in MODELS:
        return False
    if provider == 'panghu':
        return model in MODELS[:3] and fmt not in ('gif', 'svg')
    return fmt not in ('gif', 'svg') or model.startswith('gpt-image-2.6')


def default_model(provider, edit):
    return f'gpt-image-2.{"6" if provider == "nbility" else "5"}-{"sunburst" if edit else "flare"}'


def wire_model(provider, model):
    return model.replace('2.', '2-') if provider == 'nbility' else model


def fallback_model(model):
    return {'gpt-image-2.6-flare': 'gpt-image-2.5-flare',
            'gpt-image-2.6-sunburst': 'gpt-image-2.5-sunburst',
            'gpt-image-2.6': 'gpt-image-2'}.get(model, model)


def task_data(obj):
    return obj.get('data') if isinstance(obj.get('data'), dict) else obj


def collect_images(obj):
    """Use URL arrays first, deduplicate repeated nested results, support URL/Base64."""
    found, legacy = [], []
    def add(url=None, b64=None):
        if isinstance(url, str) and url:
            if url.startswith('data:'):
                found.append({'b64_json': url})
            else:
                found.append({'url': url, **({'b64_json': b64} if isinstance(b64, str) and b64 else {})})
        elif isinstance(b64, str) and b64:
            found.append({'b64_json': b64})
    def walk(v):
        if isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, dict):
            for u in v.get('image_urls') or [] if isinstance(v.get('image_urls'), list) else []:
                if isinstance(u, str):
                    add(url=u)
                else:
                    walk(u)
            add(v.get('url') or v.get('image_url'), v.get('b64_json') or v.get('base64'))
            if isinstance(v.get('result_url'), str):
                legacy.extend(re.split(r',\s*(?=https://)', v['result_url']))
            for key in ('data', 'result', 'results', 'images', 'output'):
                walk(v.get(key))
    walk(obj)
    if not found:
        for url in legacy:
            add(url=url.strip())
    result, positions = [], {}
    for item in found:
        marker = item.get('url') or item['b64_json']
        if marker in positions:
            if item.get('b64_json'):
                result[positions[marker]]['b64_json'] = item['b64_json']
        else:
            positions[marker] = len(result)
            result.append(item)
    return result


def error_details(obj):
    err = obj.get('error')
    if not isinstance(err, dict):
        err = {}
    return (str(err.get('code') or err.get('type') or obj.get('code') or '').lower(),
            str(err.get('message') or obj.get('message') or (obj.get('error') if isinstance(obj.get('error'), str) else '') or ''))


def explicit_rejection(http, obj):
    """Only pre-acceptance, explicit billing/auth/model rejection can switch.

    No generic 400/403/429/5xx or ambiguous task failures are considered safe.
    """
    if task_data(obj).get('task_id') or collect_images(obj):
        return False
    code, message = error_details(obj)
    combined = f'{code} {message}'.lower()
    if any(w in combined for w in ('moderation', 'safety', 'content_policy', 'content policy', 'content_filter', 'policy_violation', 'unsafe', '审核', '违规', '敏感', 'blocked')):
        return False
    auth_codes = {'invalid_api_key', 'invalid_token', 'unauthorized', 'authentication_error', 'api_key_invalid', 'token_invalid'}
    quota_codes = {'insufficient_quota', 'insufficient_balance', 'quota_exceeded', 'billing_hard_limit_reached', 'not_enough_quota'}
    model_codes = {'model_not_found', 'model_not_available', 'model_not_supported', 'unsupported_model', 'model_access_denied'}
    return (http == 401 or
            (http in (400, 401, 403, 404, 429) and code in auth_codes | quota_codes | model_codes) or
            (http == 402 and code in quota_codes))


class Provider:
    def __init__(self, name, key):
        self.name, self.key = name, key
        self.base = NBILITY if name == 'nbility' else PANGHU

    def headers(self):
        return {'Accept': 'application/json', 'Authorization': 'Bearer ' + self.key}

    def payload(self, request):
        p = {'model': wire_model(self.name, request['model']), 'prompt': request['prompt'],
             'n': 1, 'size': request['size'], 'quality': request['quality'], 'response_format': 'url'}
        fmt, bg = request['format'], request['background']
        if self.name == 'panghu':
            p.update(n='1', output_format=fmt, background=bg, moderation='low')
        else:
            if bg != 'auto':
                p['background'] = bg
            # Static PNG is the verified default; explicit static conversions are local.
            if fmt in ('gif', 'svg'):
                p['output_format'] = fmt
            if fmt == 'svg':
                p['response_format'] = 'both'
        return p

    def submit(self, request):
        p, h = self.payload(request), self.headers()
        if self.name == 'nbility':
            h['X-New-Api-Async-Task'] = 'true'
        timeout = (15, 90 if self.name == 'nbility' else 1800)
        try:
            with ExitStack() as stack:
                files = []
                for i, name in enumerate(request['images']):
                    path = Path(name)
                    file = stack.enter_context(path.open('rb'))
                    files.append(('image' if i == 0 else 'image[]', (path.name, file, MIME[path.suffix.lower()])))
                if files:
                    r = requests.post(self.base + '/images/edits', headers=h, data=p, files=files, timeout=timeout, allow_redirects=False)
                else:
                    r = requests.post(self.base + '/images/generations', headers=h, json=p, timeout=timeout, allow_redirects=False)
        except requests.RequestException as exc:
            raise ProviderError(f'提交连接异常，任务状态未知：{exc.__class__.__name__}') from exc
        try:
            obj = r.json()
            if not isinstance(obj, dict):
                raise ValueError('response is not an object')
        except ValueError as exc:
            raise ProviderError(f'提交返回非 JSON（HTTP {r.status_code}），任务状态未知') from exc
        # A task ID is evidence of acceptance even when HTTP/body reports an error.
        d = task_data(obj)
        tid = d.get('task_id') or obj.get('task_id')
        imgs = collect_images(obj)
        if tid and self.name == 'nbility':
            return {'task_id': str(tid), 'images': imgs if str(d.get('status') or d.get('status_raw') or '').lower() in SUCCESS else [], 'meta': {}}
        if 200 <= r.status_code < 300 and imgs and (self.name != 'panghu' or obj.get('success') is True):
            return {'task_id': str(tid) if tid else None, 'images': imgs, 'meta': {k: obj[k] for k in ('elapsed', 'cost', 'usage') if k in obj}}
        code, _ = error_details(obj)
        safe = explicit_rejection(r.status_code, obj)
        safe_code = re.sub(r'[^A-Za-z0-9_.-]', '_', code[:80]) or 'unknown'
        raise ProviderError(f'提交未完成（HTTP {r.status_code}，错误码 {safe_code}）', safe_switch=safe)

    def query(self, tid):
        if self.name != 'nbility':
            raise ProviderError('胖狐 AI 同步任务暂不支持远程查询')
        r = requests.get(self.base + '/images/tasks/' + quote(tid, safe=''), headers=self.headers(), timeout=(15, 30), allow_redirects=False)
        if not 200 <= r.status_code < 300:
            raise ProviderError(f'查询失败 HTTP {r.status_code}，请恢复原任务')
        obj = r.json()
        if not isinstance(obj, dict):
            raise ProviderError('查询响应格式异常')
        d = task_data(obj)
        if d.get('task_id') and str(d['task_id']) != tid:
            raise ProviderError('查询返回的任务 ID 不一致')
        status = str(d.get('status') or d.get('status_raw') or '').lower()
        start, finish = d.get('start_time'), d.get('finish_time')
        meta = {'elapsed': finish - start} if isinstance(start, (int, float)) and isinstance(finish, (int, float)) and finish >= start > 0 else {}
        return status, collect_images(obj) if status in SUCCESS else [], d.get('progress'), r.headers.get('Retry-After'), meta

    def models(self):
        r = requests.get(self.base + '/models', headers=self.headers(), timeout=(15, 30), allow_redirects=False)
        if not 200 <= r.status_code < 300:
            raise ProviderError(f'模型查询失败 HTTP {r.status_code}')
        data = r.json().get('data', [])
        return [x['id'] for x in data if isinstance(x, dict) and isinstance(x.get('id'), str)]
