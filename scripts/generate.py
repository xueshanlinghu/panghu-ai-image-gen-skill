#!/usr/bin/env python3
"""Hermes image skill v2.0.2: two providers, durable recovery, safe failover."""
import argparse
import hashlib
from email.utils import parsedate_to_datetime
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

from dotenv import load_dotenv
import requests

from providers import (Provider, ProviderError, REGISTER, MODELS, MIME, PENDING, SUCCESS, FAILED,
                       canonical, default_model, fallback_model, supported, wire_model)
from storage import Journal, atomic_write, check_url, download, prepare_image, validate_image

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / '.panghu-image-models.json'
TASKS = ROOT / '.tasks'
OUTPUT = ROOT / '\u751f\u6210\u7ed3\u679c'
load_dotenv(ROOT / '.env')
PROVIDERS = ('auto', 'nbility', 'panghu')
FORMATS = ('png', 'jpeg', 'webp', 'gif', 'svg')
KEY_NAMES = {'nbility': 'NBILITY_API_KEY', 'panghu': 'PANGHU_API_KEY'}


def key_for(provider):
    value = os.getenv(KEY_NAMES[provider], '').strip()
    return '' if not value or value.lower() in ('your_api_key_here', 'your_nbility_api_key_here', 'your_panghu_api_key_here') else value


def redact(value):
    text = str(value)
    for provider in KEY_NAMES:
        key = key_for(provider)
        if key:
            text = text.replace(key, '[redacted]')
    text = re.sub(r'sk-[A-Za-z0-9_-]{12,}', '[redacted]', text)
    return re.sub(r'https?://[^\s\'"<>]+', '[URL]', text)[:600]


def is_enabled(name):
    value = os.getenv(name, 'true').strip().lower()
    if value not in ('1', 'true', 'yes', 'on', '0', 'false', 'no', 'off'):
        raise ValueError(f'{name} 必须为 true 或 false')
    return value in ('1', 'true', 'yes', 'on')


def load_config():
    try:
        stored = json.loads(CONFIG.read_text(encoding='utf-8'))
        if not isinstance(stored, dict):
            stored = {}
    except (OSError, ValueError):
        stored = {}
    # Retain all legacy Panghu preference keys, add a separate Nbility profile.
    result = dict(stored)
    for provider in ('panghu', 'nbility'):
        src = stored if provider == 'panghu' else stored.get('nbility')
        src = src if isinstance(src, dict) else {}
        profile = dict(src)
        profile['onboarding_completed'] = src.get('onboarding_completed') is True
        for edit, name in ((False, 'text_to_image_model'), (True, 'image_to_image_model')):
            model = canonical(src.get(name)) if isinstance(src.get(name), str) else None
            profile[name] = model if model and supported(provider, model) else default_model(provider, edit)
        if provider == 'panghu':
            result.update({k: profile[k] for k in ('onboarding_completed', 'text_to_image_model', 'image_to_image_model')})
        else:
            result['nbility'] = profile
    return result


def profile(config, provider):
    return config['nbility'] if provider == 'nbility' else config


def provider_mode(args):
    mode = args.provider or os.getenv('IMAGE_PROVIDER', 'auto').strip().lower()
    if mode not in PROVIDERS:
        raise ValueError('IMAGE_PROVIDER 仅支持 auto / nbility / panghu')
    return mode


def resolve_provider(mode):
    if mode != 'auto':
        return mode
    return 'nbility' if key_for('nbility') or not key_for('panghu') else 'panghu'


def registration_hint():
    print('Nbility 主站尚未配置 API Key。注册地址：' + REGISTER, flush=True)
    print('注册后在账户内获取普通分组 API Key，并配置 NBILITY_API_KEY。', flush=True)


def resolve_model(config, provider, edit, explicit, fmt):
    name = 'image_to_image_model' if edit else 'text_to_image_model'
    model = canonical(explicit) if explicit else profile(config, provider)[name]
    # A saved static model preference cannot be applied to native animation/vector tasks.
    if not explicit and provider == 'nbility' and fmt in ('gif', 'svg') and not supported(provider, model, fmt):
        model = default_model(provider, edit)
    return model


def validate_request(args, model):
    if not args.prompt or not args.prompt.strip():
        raise ValueError('生成图片时必须提供非空 --prompt')
    if args.image_extra and not args.image:
        raise ValueError('--image-extra 只能与 --image 主图一起使用')
    images = ([args.image] + args.image_extra) if args.image else []
    paths = []
    for name in images:
        path = Path(name).expanduser().resolve()
        if not path.is_file() or path.suffix.lower() not in MIME:
            raise ValueError(f'参考图片不存在或格式不支持：{path.name}（仅 JPG/PNG/WebP）')
        # Open once before any paid request; verify the claimed input encoding.
        from PIL import Image
        with Image.open(path) as im:
            expected = {'.jpg': 'JPEG', '.jpeg': 'JPEG', '.png': 'PNG', '.webp': 'WEBP'}[path.suffix.lower()]
            if im.format != expected:
                raise ValueError(f'参考图文件后缀与实际编码不一致：{path.name}')
            im.verify()
        paths.append(str(path))
    fmt = args.output_format or 'png'
    if paths and fmt in ('gif', 'svg') and not args.allow_untested_native_edit:
        raise ValueError('目前仅实测 GIF/SVG 文生图；参考图编辑输出尚未验证。如需专门测试，请使用 --allow-untested-native-edit')
    if args.background == 'transparent' and fmt == 'jpeg':
        fmt = 'png'
        print('透明背景自动改用 PNG。')
    size = args.size if args.size is not None else ('auto' if fmt in ('gif', 'svg') else '3840x2160')
    size = size.lower().replace('\u00d7', 'x')
    if size != 'auto':
        if not re.fullmatch(r'[1-9]\d{0,4}x[1-9]\d{0,4}', size):
            raise ValueError('尺寸必须为 auto 或 宽x高')
        w, h = map(int, size.split('x'))
        if w % 16 or h % 16:
            raise ValueError('宽高必须均为 16 的倍数，请调整尺寸后再提交')
        if max(w, h) > 3840:
            raise ValueError('最长边不能超过 3840 像素，请调整尺寸后再提交')
        if w * h > 8_294_400:
            raise ValueError('总像素不能超过 8294400，请调整尺寸后再提交')
    if args.exact_size and (size == 'auto' or fmt in ('gif', 'svg')):
        raise ValueError('--exact-size 仅支持具有明确宽高的静态图')
    if args.save and args.no_save:
        raise ValueError('--save 与 --no-save 不能同时使用')
    return {'prompt': args.prompt, 'model': model, 'explicit_model': bool(args.model), 'images': paths,
            'format': fmt, 'explicit_format': bool(args.output_format), 'size': size, 'quality': args.quality,
            'background': args.background, 'save': str(Path(args.save).expanduser().resolve()) if args.save else None,
            'no_save': bool(args.no_save), 'exact_size': bool(args.exact_size)}


def check_provider_request(provider, req):
    if not supported(provider, req['model'], req['format']):
        raise ValueError(f'{provider} 不支持指定模型或输出格式：{req["model"]} / {req["format"]}')
    if provider == 'nbility' and req['size'] != 'auto':
        width, height = map(int, req['size'].split('x'))
        if width * height < 655_360:
            raise ValueError('Nbility 总像素不能低于 655360，请增大尺寸后再提交')
        if max(width, height) > 3 * min(width, height):
            raise ValueError('Nbility 最长边与最短边的比例不能超过 3:1，请调整尺寸后再提交')
    if provider == 'panghu':
        if len(req['prompt']) > 32000:
            raise ValueError('胖狐 AI 提示词超过 32000 字符，请保留原意后精简')


def public_summary(rec):
    return {k: rec.get(k) for k in ('id', 'provider', 'model', 'status', 'task_id', 'created', 'outputs', 'warning', 'error') if k in rec}


def new_job(req, provider):
    return {'id': uuid.uuid4().hex[:16], 'provider': provider, 'model': req['model'],
            'status': 'created', 'created': time.time(), 'request': req, 'attempts': [], 'outputs': []}


def set_status(journal, rec, status, **fields):
    rec.update(status=status, **fields)
    journal.put(rec)


def submit(journal, rec, provider):
    req = rec['request']
    rec['attempts'].append({'provider': provider.name, 'model': req['model'], 'started_at': time.time(), 'state': 'submitting'})
    attempt = rec['attempts'][-1]
    set_status(journal, rec, 'submitting', provider=provider.name, model=req['model'], task_id=None, results=[], outputs=[])
    print(f'正在提交图片任务：{provider.name} / {wire_model(provider.name, req["model"])} | {req["size"]} | 本地任务 {rec["id"]}', flush=True)
    try:
        result = provider.submit(req)
    except ProviderError as exc:
        # Persist the distinction before considering any automatic failover.
        attempt['state'] = 'rejected' if exc.safe_switch else 'unknown'
        set_status(journal, rec, attempt['state'], error=redact(exc))
        raise
    if result.get('task_id'):
        print('服务端任务 ID：' + result['task_id'], flush=True)
    attempt['state'] = 'accepted'
    rec.pop('error', None)
    status = 'result_received' if result['images'] else 'submitted'
    set_status(journal, rec, status, task_id=result['task_id'], results=result['images'], meta=result.get('meta', {}))


def submit_with_fallback(journal, rec, mode, auto_fallback):
    name = rec['provider']
    try:
        submit(journal, rec, Provider(name, key_for(name)))
        return
    except ProviderError as exc:
        req = rec['request']
        if not (mode == 'auto' and auto_fallback and name == 'nbility' and exc.safe_switch and key_for('panghu')):
            raise
        model = req['model'] if req['explicit_model'] else fallback_model(req['model'])
        backup = dict(req, model=model)
        if not supported('panghu', model, req['format']):
            raise ProviderError('主站明确拒绝，备用站不支持当前模型/格式；未重复提交') from exc
        try:
            check_provider_request('panghu', backup)
        except ValueError as e:
            raise ProviderError('主站明确拒绝，备用站参数不兼容；未重复提交：' + str(e)) from e
        print(f'主站明确拒绝请求，自动切换胖狐 AI：{req["model"]} -> {model}（仅本次）', flush=True)
        rec['request'] = backup
        rec['warning'] = '主站明确拒绝后切换备用站；长期模型偏好未变更'
        submit(journal, rec, Provider('panghu', key_for('panghu')))


def poll(journal, rec, timeout):
    if rec.get('results'):
        return
    tid = rec.get('task_id')
    name = rec['provider']
    if not tid or name != 'nbility':
        raise ProviderError('原任务无可查询的服务端 ID；请勿自动重复提交')
    key = key_for(name)
    if not key:
        registration_hint()
        raise ProviderError('恢复原任务需要同一账户的 Nbility API Key')
    provider = Provider(name, key)
    deadline = time.monotonic() + timeout
    failures = 0
    while time.monotonic() < deadline:
        try:
            status, imgs, progress, retry_after, meta = provider.query(tid)
            failures = 0
        except (ProviderError, requests.RequestException, ValueError) as exc:
            failures += 1
            set_status(journal, rec, 'query_error', error=redact(exc))
            if failures >= 3:
                raise ProviderError('原任务查询暂时失败，请稍后恢复；没有重新提交生图') from exc
            time.sleep(min(3 * failures, max(0, deadline - time.monotonic())))
            continue
        print(f'任务 {rec["id"]}：{status or "unknown"} {progress or ""}', flush=True)
        if status in SUCCESS and imgs:
            rec.pop('error', None)
            set_status(journal, rec, 'result_received', results=imgs, meta=meta)
            return
        if status in FAILED:
            set_status(journal, rec, 'server_failed', error='服务端任务已失败，扣费/退款未确认，不自动切换')
            raise ProviderError(rec['error'])
        if status not in PENDING:
            set_status(journal, rec, 'query_error', error='未知任务状态或成功但缺少图片结果')
            raise ProviderError(rec['error'])
        set_status(journal, rec, 'pending', progress=progress)
        try:
            delay = max(3, int(retry_after or '3'))
        except (ValueError, TypeError):
            try:
                delay = max(3, parsedate_to_datetime(retry_after).timestamp() - time.time())
            except (ValueError, TypeError, OverflowError):
                delay = 3
        time.sleep(min(delay, max(0, deadline - time.monotonic())))
    set_status(journal, rec, 'poll_timeout', error='本次查询超时，任务记录已保留')
    raise ProviderError(rec['error'] + '，使用 --resume 恢复')


def filename(text, max_len=20):
    clean = re.sub(r'[\\/*?:"<>|\x00-\x1f]', '', text).strip(' .').replace(' ', '_')[:max_len].rstrip(' .')
    return clean or 'generated_image'


def output_path(rec, fmt, index, count):
    req = rec['request']
    suffix = '.' + fmt
    if req.get('save'):
        path = Path(req['save'])
        base = path.with_suffix('') if path.suffix else path
        # Preserve .jpg spelling for explicitly requested JPEG paths.
        if fmt == 'jpeg' and path.suffix.lower() == '.jpg':
            suffix = '.jpg'
        return base.parent / (base.name + (f'-{index}' if count > 1 else '') + suffix)
    return OUTPUT / f'{filename(req.get("prompt", "recovered"))}_{time.strftime("%Y%m%d_%H%M%S", time.localtime(rec["created"]))}_{rec["id"][:8]}_{index}{suffix}'


def valid_existing(output):
    try:
        path = Path(output['path'])
        if not path.is_file() or path.stat().st_size != output['bytes']:
            return False
        return hashlib.sha256(path.read_bytes()).hexdigest() == output['sha256']
    except (OSError, KeyError):
        return False


def deliver(journal, rec, refresh=True):
    req = rec['request']
    items = rec['results']
    if req.get('no_save') and req['format'] in ('png', 'jpeg', 'webp') and not req.get('exact_size') and all(x.get('url') for x in items):
        # Legacy static URL-only mode intentionally skips file validation/download.
        for x in items:
            check_url(x['url'])
            print('图片地址：' + x['url'])
        set_status(journal, rec, 'urls_returned')
        return
    if req.get('no_save'):
        print('Base64、原生动图/矢量图或尺寸校验任务需要本地保存，避免丢失结果。')
    existing = {x['index']: x for x in rec.get('outputs', []) if valid_existing(x)}
    errors = []
    rec['outputs'] = list(existing.values())
    for index, item in enumerate(items, 1):
        if index in existing:
            continue
        try:
            raw = download(item)
            if req['format'] == 'auto':
                info, warnings = validate_image(raw), []
            else:
                raw, info, warnings = prepare_image(raw, req)
            path = output_path(rec, info['format'], index, len(items))
            atomic_write(path, raw)
            entry = {'index': index, 'path': str(path), 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(), **info, 'warnings': warnings}
            rec['outputs'].append(entry)
            journal.put(rec)
            for warning in warnings:
                print('注意：' + warning, flush=True)
            print('已保存：' + str(path), flush=True)
        except Exception as exc:
            # A failed download/validation is not a failed generation.
            errors.append(f'文件 {index}: {redact(exc)}')
    rec['outputs'].sort(key=lambda x: x['index'])
    if errors and refresh and rec.get('task_id') and rec['provider'] == 'nbility':
        # GET only; a fresh query can supply refreshed CDN links. Never create a new task.
        try:
            key = key_for('nbility')
            if key:
                status, updated, _, _, _ = Provider('nbility', key).query(rec['task_id'])
                if status in SUCCESS and updated and updated != items and len(updated) == len(items):
                    set_status(journal, rec, 'result_received', results=updated)
                    return deliver(journal, rec, refresh=False)
        except (ProviderError, requests.RequestException, ValueError):
            pass
    if errors:
        set_status(journal, rec, 'partial_download' if rec['outputs'] else 'download_error', error='; '.join(errors))
        raise ProviderError('图片已生成，部分/全部文件未成功保存；使用 --resume 恢复原结果。' + rec['error'])
    rec.pop('error', None)
    set_status(journal, rec, 'saved')
    print(f'图片生成成功，共 {len(rec["outputs"])} 个文件。', flush=True)
    if req['format'] == 'gif' and len(rec['outputs']) > 1:
        best = max(rec['outputs'], key=lambda x: x['size'][0] * x['size'][1])
        print('推荐优先展示较大动图：' + best['path'])
    if rec.get('meta'):
        meta = rec['meta']
        if isinstance(meta.get('elapsed'), (int, float)):
            print(f'服务端耗时：{meta["elapsed"]:.1f} 秒')
        cost = meta.get('cost')
        if isinstance(cost, dict) and isinstance(cost.get('amount'), (int, float)):
            print(f'服务端返回消耗积分：{cost["amount"]}')
        usage = meta.get('usage')
        if isinstance(usage, dict) and isinstance(usage.get('total_tokens'), (int, float)):
            print(f'总Token用量：{usage["total_tokens"]}')


def parser_for():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--prompt')
    p.add_argument('--image')
    p.add_argument('--image-extra', action='append', default=[])
    p.add_argument('--model', type=canonical, choices=MODELS)
    p.add_argument('--provider', choices=PROVIDERS)
    p.add_argument('--no-fallback', action='store_true')
    p.add_argument('--set-text-model', type=canonical, choices=MODELS)
    p.add_argument('--set-edit-model', type=canonical, choices=MODELS)
    p.add_argument('--show-model-config', action='store_true')
    p.add_argument('--check-config', action='store_true')
    p.add_argument('--list-models', action='store_true')
    p.add_argument('--size', help='auto 或宽x高；宽高均为 16 的倍数，最长边不超过 3840，总像素不超过 8294400')
    p.add_argument('--quality', choices=('auto', 'high', 'medium', 'low'), default='high')
    p.add_argument('--background', choices=('auto', 'transparent', 'opaque'), default='auto')
    p.add_argument('--output_format', '--output-format', dest='output_format', choices=FORMATS)
    p.add_argument('--save')
    p.add_argument('--no-save', action='store_true')
    p.add_argument('--exact-size', action='store_true')
    p.add_argument('--allow-untested-native-edit', action='store_true', help='仅供确认后的实验性 GIF/SVG 参考图编辑测试')
    p.add_argument('--resume', nargs='?', const='latest', metavar='LOCAL_ID')
    p.add_argument('--resume-task', metavar='NBILITY_TASK_ID')
    p.add_argument('--list-tasks', action='store_true')
    p.add_argument('--poll-timeout', type=int, default=1800)
    p.add_argument('--dry-run', action='store_true', help='只校验配置及显示脱敏请求，不提交付费请求')
    return p


def main(argv=None):
    args = parser_for().parse_args(argv)
    journal = None
    rec = None
    try:
        if args.save and args.no_save:
            raise ValueError('--save 与 --no-save 不能同时使用')
        if not 1 <= args.poll_timeout <= 86400:
            raise ValueError('--poll-timeout 必须为 1 至 86400 秒')
        if sum(bool(x) for x in (args.resume, args.resume_task, args.list_tasks)) > 1:
            raise ValueError('任务查询、恢复操作只能选择一种')
        if (args.resume or args.resume_task or args.list_tasks) and (args.prompt or args.image or args.image_extra or args.dry_run or args.set_text_model or args.set_edit_model):
            raise ValueError('恢复/查询命令不能同时提交新生图或修改模型偏好')
        mode = provider_mode(args)
        name = resolve_provider(mode)
        auto_fallback = is_enabled('IMAGE_AUTO_FALLBACK') and not args.no_fallback
        config = load_config()
        if args.set_text_model or args.set_edit_model:
            prefs = profile(config, name)
            for field, model in (('text_to_image_model', args.set_text_model), ('image_to_image_model', args.set_edit_model)):
                if model:
                    if not supported(name, model):
                        raise ValueError(f'{name} 不支持模型 {model}')
                    prefs[field] = model
            prefs['onboarding_completed'] = True
            atomic_write(CONFIG, (json.dumps(config, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
            print('默认模型偏好已保存：' + name)
            print('文生图：' + prefs['text_to_image_model'] + '\n图生图：' + prefs['image_to_image_model'])
        if args.show_model_config:
            print(json.dumps(dict(config, active_provider=name), ensure_ascii=False, indent=2))
        if args.check_config:
            print(json.dumps({'provider': name, 'mode': mode, 'configured': {p: bool(key_for(p)) for p in KEY_NAMES}, 'auto_fallback': auto_fallback}, ensure_ascii=False))
            if not key_for('nbility'):
                registration_hint()
        if args.list_models:
            if name != 'nbility':
                print(json.dumps([x for x in MODELS if supported('panghu', x)], ensure_ascii=False))
            elif key_for(name):
                print(json.dumps(Provider(name, key_for(name)).models(), ensure_ascii=False))
            else:
                registration_hint()
                return 1
        if args.list_tasks:
            journal = Journal(TASKS)
            print(json.dumps([public_summary(x) for x in journal.list()], ensure_ascii=False, indent=2))
            return 0
        if args.resume or args.resume_task:
            journal = Journal(TASKS)
            if args.resume_task:
                if not re.fullmatch(r'[A-Za-z0-9_-]{1,256}', args.resume_task):
                    raise ValueError('服务端任务 ID 格式无效')
                if not key_for('nbility'):
                    registration_hint()
                    return 1
                req = {'format': 'auto', 'size': 'auto', 'prompt': 'recovered', 'save': str(Path(args.save).resolve()) if args.save else None, 'no_save': args.no_save, 'model': 'unknown', 'background': 'auto'}
                rec = new_job(req, 'nbility')
                set_status(journal, rec, 'submitted', task_id=args.resume_task)
            else:
                rec = journal.get(args.resume)
                if not rec:
                    raise ValueError('找不到本地任务；可用 --list-tasks 查看')
            print(f'恢复原任务：{rec["id"]} / {rec["provider"]}，不会再次提交生图请求。', flush=True)
            poll(journal, rec, args.poll_timeout)
            deliver(journal, rec)
            return 0
        if not args.prompt and any((args.set_text_model, args.set_edit_model, args.show_model_config, args.check_config, args.list_models)):
            return 0
        if not key_for('nbility') and mode != 'panghu':
            registration_hint()
        fmt = args.output_format or 'png'
        model = resolve_model(config, name, bool(args.image), args.model, fmt)
        req = validate_request(args, model)
        check_provider_request(name, req)
        if args.dry_run:
            p = Provider(name, '').payload(req)
            p['prompt'] = f'{len(req["prompt"])} characters'
            print(json.dumps({'provider': name, 'payload': p, 'file_count': len(req['images']), 'configured': bool(key_for(name))}, ensure_ascii=False, indent=2))
            return 0
        if not key_for(name):
            raise ValueError(f'未配置 {KEY_NAMES[name]}，未发起生成请求')
        journal = Journal(TASKS)
        rec = new_job(req, name)
        journal.put(rec)
        submit_with_fallback(journal, rec, mode, auto_fallback)
        poll(journal, rec, args.poll_timeout)
        deliver(journal, rec)
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        print('处理未完成：' + redact(exc), file=sys.stderr, flush=True)
        if rec:
            # Never overwrite the durable state with an ambiguous terminal success/failure.
            print(f'本地任务 ID：{rec["id"]}；如已提交，请使用 --resume {rec["id"]}，不要直接重新生成。', file=sys.stderr, flush=True)
            if rec.get('task_id') and rec['provider'] == 'nbility':
                print('也可使用 --resume-task ' + rec['task_id'] + ' 查询原服务端任务。', file=sys.stderr, flush=True)
        return 1
    finally:
        if journal:
            journal.close()


if __name__ == '__main__':
    raise SystemExit(main())
