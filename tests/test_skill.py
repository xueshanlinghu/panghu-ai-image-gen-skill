"""Offline regression tests against redacted real response shapes and simulated HTTP."""
import base64
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import generate as g
import providers as p
import storage as s

FIXTURES = json.loads((Path(__file__).parent / 'nbility-response-fixtures.json').read_text(encoding='utf-8'))


def png(size=(16, 16), alpha=255):
    buf = io.BytesIO()
    im = Image.new('RGBA', size, (255, 100, 0, alpha))
    if alpha == 0:
        im.putpixel((0, 0), (255, 100, 0, 255))
    im.save(buf, 'PNG')
    return buf.getvalue()


def gif(size=(16, 16)):
    buf = io.BytesIO()
    frames = [Image.new('RGB', size, c) for c in ('red', 'blue')]
    frames[0].save(buf, 'GIF', save_all=True, append_images=frames[1:], duration=100, loop=0)
    return buf.getvalue()


def response(status, obj=None, raw=None, headers=None):
    r = Mock()
    r.status_code = status
    r.headers = headers or {}
    r.is_redirect = status in (301, 302, 303, 307, 308)
    r.json.return_value = obj
    r.__enter__ = Mock(return_value=r)
    r.__exit__ = Mock(return_value=False)
    r.iter_content.return_value = [raw or b'']
    r.raise_for_status.side_effect = requests.HTTPError('http failure', response=r) if status >= 400 else None
    return r


def submitted(tid):
    return response(200, {'code': 'success', 'data': {'status': 'submitted', 'task_id': tid}})


def succeeded(tid, urls):
    return response(200, {'code': 'success', 'data': {'status': 'succeeded', 'task_id': tid, 'image_urls': urls, 'data': {'image_urls': urls}, 'result_url': ','.join(urls)}})


def panghu_result():
    return response(200, {'success': True, 'data': [{'url': 'https://cdn.example.com/p.png'}], 'elapsed': 1.2, 'cost': {'amount': 5}, 'usage': {'total_tokens': 10}})


class Regression(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(patch.dict(os.environ, {'NBILITY_API_KEY': 'mock-nbility-key', 'PANGHU_API_KEY': 'mock-panghu-key', 'IMAGE_PROVIDER': 'auto', 'IMAGE_AUTO_FALLBACK': 'true'}, clear=True))
        for attr, value in [('CONFIG', self.root / 'models.json'), ('TASKS', self.root / 'tasks'), ('OUTPUT', self.root / 'output')]:
            self.stack.enter_context(patch.object(g, attr, value))
        self.stack.enter_context(patch('generate.time.sleep'))
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.stack.close)

    def run_cli(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = g.main(list(args))
        return code, buf.getvalue()

    def job(self):
        j = s.Journal(g.TASKS)
        try:
            return j.get('latest')
        finally:
            j.close()

    def test_real_response_shapes(self):
        for name, data in FIXTURES.items():
            with self.subTest(name=name):
                self.assertEqual(p.task_data(data)['status'], 'succeeded')
                items = p.collect_images(data)
                self.assertEqual(len(items), 2 if name == 'gif' else 1)
                self.assertTrue(all(',' not in x['url'] for x in items))
        self.assertEqual(len(p.collect_images({'result_url': 'https://cdn.example.com/a.gif,https://cdn.example.com/b.gif'})), 2)

    def test_config_and_signup(self):
        code, out = self.run_cli('--dry-run', '--prompt', 'test')
        self.assertEqual(code, 0, out)
        self.assertIn('gpt-image-2-6-flare', out)
        with patch.dict(os.environ, {'NBILITY_API_KEY': ''}):
            code, out = self.run_cli('--dry-run', '--prompt', 'test')
        self.assertEqual(code, 0, out)
        self.assertIn(p.REGISTER, out)
        self.assertIn('gpt-image-2.5-flare', out)

    def test_invalid_request_sizes_rejected_before_submission(self):
        invalid = [
            ('1500x500', '16'), ('1504x500', '16'), ('1500x512', '16'),
            ('3856x16', '3840'), ('16x3856', '3840'),
            ('3840x2176', '8294400'), ('2176x3840', '8294400'),
            ('0x16', '尺寸'), ('16x0', '尺寸'), ('-16x16', '尺寸'),
            ('16', '尺寸'), ('', '尺寸'), ('16.0x16', '尺寸'),
        ]
        with patch('providers.requests.post') as post, patch('providers.requests.get') as get:
            for provider in ('auto', 'nbility', 'panghu'):
                for dry_run in (True, False):
                    for size, error in invalid:
                        with self.subTest(provider=provider, dry_run=dry_run, size=size):
                            extra = ['--dry-run'] if dry_run else []
                            code, out = self.run_cli('--provider', provider, '--prompt', 'test', '--size=' + size, *extra)
                            self.assertEqual(code, 1, out)
                            self.assertIn(error, out)
            post.assert_not_called()
            get.assert_not_called()
            self.assertFalse(g.TASKS.exists())

    def test_nbility_size_limits_rejected_without_network(self):
        invalid = [('768x768', '655360'), ('2048x640', '3:1'), ('640x2048', '3:1')]
        reference = self.root / 'ref.png'
        reference.write_bytes(png())
        with patch('providers.requests.post') as post, patch('providers.requests.get') as get:
            for provider in ('nbility', 'auto'):
                for image in ([], ['--image', str(reference)]):
                    for mode in ([], ['--dry-run']):
                        for size, error in invalid:
                            with self.subTest(provider=provider, image=bool(image), dry_run=bool(mode), size=size):
                                code, out = self.run_cli('--provider', provider, '--prompt', 'test',
                                                         '--size', size, *image, *mode)
                                self.assertEqual(code, 1, out)
                                self.assertIn(error, out)
            post.assert_not_called()
            get.assert_not_called()
            self.assertFalse(g.TASKS.exists())

    def test_panghu_keeps_its_existing_size_rules(self):
        with patch.dict(os.environ, {'NBILITY_API_KEY': ''}), patch('providers.requests.post') as post:
            for provider in ('panghu', 'auto'):
                for size in ('768x768', '2048x640', '640x2048', '16x16', '3840x16'):
                    with self.subTest(provider=provider, size=size):
                        args = ['--prompt', 'test', '--size', size, '--dry-run']
                        if provider == 'panghu':
                            args.extend(['--provider', provider])
                        code, out = self.run_cli(*args)
                        self.assertEqual(code, 0, out)
                        result = json.loads(out[out.index('{'):])
                        self.assertEqual(result['provider'], 'panghu')
                        self.assertEqual(result['payload']['size'], size)
            post.assert_not_called()

    def test_valid_request_size_boundaries(self):
        valid = [('3840x2160', '3840x2160'), ('2160x3840', '2160x3840'),
                 ('2880x2880', '2880x2880'), ('2448x3264', '2448x3264'),
                 ('1024x640', '1024x640'), ('1920x640', '1920x640'),
                 ('640x1920', '640x1920'), ('2048x1152', '2048x1152'),
                 ('1024×1024', '1024x1024'), ('1024X1024', '1024x1024'),
                 ('auto', 'auto')]
        with patch('providers.requests.post') as post, patch('providers.requests.get') as get:
            for provider in ('auto', 'nbility', 'panghu'):
                for size, expected in valid:
                    with self.subTest(provider=provider, size=size):
                        code, out = self.run_cli('--provider', provider, '--dry-run', '--prompt', 'test', '--size', size)
                        self.assertEqual(code, 0, out)
                        self.assertEqual(json.loads(out)['payload']['size'], expected)
            for fmt in ('gif', 'svg'):
                code, out = self.run_cli('--provider', 'nbility', '--dry-run', '--prompt', 'test', '--output_format', fmt)
                self.assertEqual(code, 0, out)
                self.assertEqual(json.loads(out)['payload']['size'], 'auto')
            post.assert_not_called()
            get.assert_not_called()
            self.assertFalse(g.TASKS.exists())

    def test_legacy_preferences_migrate(self):
        g.CONFIG.write_text(json.dumps({'onboarding_completed': True, 'text_to_image_model': 'gpt-image-2', 'image_to_image_model': 'gpt-image-2.5-flare'}))
        code, out = self.run_cli('--set-text-model', 'gpt-image-2-6-sunburst')
        self.assertEqual(code, 0, out)
        c = json.loads(g.CONFIG.read_text())
        self.assertEqual(c['text_to_image_model'], 'gpt-image-2')
        self.assertEqual(c['image_to_image_model'], 'gpt-image-2.5-flare')
        self.assertEqual(c['nbility']['text_to_image_model'], 'gpt-image-2.6-sunburst')

    def test_static_generation_and_resume(self):
        url = 'https://cdn.example.com/x.png'
        with patch('providers.requests.post', return_value=submitted('task_a')) as post, patch('providers.requests.get', side_effect=[succeeded('task_a', [url]), response(200, raw=png())]) as get:
            code, out = self.run_cli('--prompt', 'fox', '--size', '1024x640')
        self.assertEqual(code, 0, out)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs['json']['model'], 'gpt-image-2-6-flare')
        self.assertEqual(post.call_args.kwargs['headers']['X-New-Api-Async-Task'], 'true')
        self.assertNotIn('Authorization', get.call_args.kwargs.get('headers', {}))
        job = self.job()
        self.assertEqual(job['status'], 'saved')
        self.assertTrue(Path(job['outputs'][0]['path']).exists())
        with patch('providers.requests.post') as post, patch('providers.requests.get') as get:
            code, out = self.run_cli('--resume', job['id'])
        self.assertEqual(code, 0, out)
        post.assert_not_called(); get.assert_not_called()

    def test_multiref_multipart(self):
        a = self.root / 'a.jpg'; b = self.root / 'b.png'; c = self.root / 'c.webp'
        for path in (a, b, c):
            Image.new('RGB', (24, 16), 'white').save(path)
        with patch('providers.requests.post', return_value=submitted('task_edit')) as post, patch('providers.requests.get', side_effect=[succeeded('task_edit', ['https://cdn.example.com/e.png']), response(200, raw=png((32, 16)))]) as get:
            code, out = self.run_cli('--prompt', 'edit', '--image', str(a), '--image-extra', str(b), '--image-extra', str(c), '--size', '1024x640')
        self.assertEqual(code, 0, out)
        self.assertEqual(post.call_args.args[0], p.NBILITY + '/images/edits')
        fields = post.call_args.kwargs['files']
        self.assertEqual([x[0] for x in fields], ['image', 'image[]', 'image[]'])
        self.assertEqual([x[1][2] for x in fields], ['image/jpeg', 'image/png', 'image/webp'])
        self.assertTrue(all(x[1][1].closed for x in fields))
        self.assertEqual(post.call_args.kwargs['data']['model'], 'gpt-image-2-6-sunburst')

    def test_panghu_legacy_sync(self):
        with patch.dict(os.environ, {'NBILITY_API_KEY': ''}), patch('providers.requests.post', return_value=panghu_result()) as post, patch('providers.requests.get', return_value=response(200, raw=png())):
            code, out = self.run_cli('--prompt', 'fox', '--size', '16x16')
        self.assertEqual(code, 0, out)
        self.assertIn(p.REGISTER, out)
        self.assertEqual(post.call_args.args[0], p.PANGHU + '/images/generations')
        self.assertEqual(post.call_args.kwargs['json']['n'], '1')
        self.assertEqual(post.call_args.kwargs['json']['model'], 'gpt-image-2.5-flare')
        self.assertNotIn('X-New-Api-Async-Task', post.call_args.kwargs['headers'])

    def test_safe_fallback(self):
        with patch('providers.requests.post', side_effect=[response(401, {'error': {'code': 'invalid_api_key'}}), panghu_result()]) as post, patch('providers.requests.get', return_value=response(200, raw=png())):
            code, out = self.run_cli('--prompt', 'fox', '--size', '1024x640')
        self.assertEqual(code, 0, out)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0].kwargs['headers']['Authorization'], 'Bearer mock-nbility-key')
        self.assertEqual(post.call_args_list[1].kwargs['headers']['Authorization'], 'Bearer mock-panghu-key')
        self.assertEqual(post.call_args_list[1].kwargs['json']['model'], 'gpt-image-2.5-flare')
        self.assertEqual([a['state'] for a in self.job()['attempts']], ['rejected', 'accepted'])
        self.assertFalse(g.CONFIG.exists())

    def test_no_unsafe_fallback(self):
        variants = [
            (response(401, {'error': {'code': 'invalid_api_key'}}), ['--model', 'gpt-image-2-6-flare']),
            (response(401, {'error': {'code': 'invalid_api_key'}}), ['--provider', 'nbility']),
            (response(401, {'error': {'code': 'invalid_api_key'}}), ['--no-fallback']),
            (response(401, {'error': {'code': 'invalid_api_key'}}), ['--output-format', 'gif']),
            (response(403, {'error': {'code': 'content_policy_violation', 'message': 'blocked'}}), []),
            (response(502, {'error': {'code': 'upstream_timeout'}}), []),
            (response(429, {'error': {'code': 'rate_limit'}}), []),
            (requests.ReadTimeout('read timeout'), []),
        ]
        for first, extra in variants:
            with self.subTest(extra=extra, first=first), patch('providers.requests.post', side_effect=[first]) as post:
                code, out = self.run_cli('--prompt', 'fox', '--size', '1024x640', *extra)
                self.assertEqual(code, 1, out)
                self.assertEqual(post.call_count, 1)

    def test_ambiguous_submission_cannot_resume_post(self):
        with patch('providers.requests.post', side_effect=requests.ReadTimeout) as post:
            code, out = self.run_cli('--prompt', 'fox')
        self.assertEqual(code, 1, out)
        self.assertEqual(self.job()['status'], 'unknown')
        with patch('providers.requests.post') as post, patch('providers.requests.get') as get:
            code, out = self.run_cli('--resume')
        self.assertEqual(code, 1, out)
        post.assert_not_called(); get.assert_not_called()

    def test_failed_accepted_task_does_not_switch(self):
        with patch('providers.requests.post', return_value=submitted('task_fail')) as post, patch('providers.requests.get', return_value=response(200, {'data': {'task_id': 'task_fail', 'status': 'failed'}})):
            code, out = self.run_cli('--prompt', 'fox')
        self.assertEqual(code, 1, out)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self.job()['status'], 'server_failed')

    def test_gif_multiple_and_partial_resume(self):
        data = FIXTURES['gif']; task = p.task_data(data)['task_id']
        q = response(200, data)
        with patch('providers.requests.post', return_value=submitted(task)), patch('providers.requests.get', side_effect=[q, response(200, raw=gif()), response(404), q]):
            code, out = self.run_cli('--prompt', 'gif', '--output-format', 'gif')
        self.assertEqual(code, 1, out)
        j = self.job()
        self.assertEqual(j['status'], 'partial_download')
        self.assertEqual(len(j['outputs']), 1)
        with patch('providers.requests.post') as post, patch('providers.requests.get', return_value=response(200, raw=gif((32, 32)))) as get:
            code, out = self.run_cli('--resume', j['id'])
        self.assertEqual(code, 0, out)
        post.assert_not_called()
        self.assertEqual(get.call_count, 1)
        j = self.job()
        self.assertEqual(len(j['outputs']), 2)
        self.assertTrue(all(x['frames'] > 1 for x in j['outputs']))
        self.assertIn('推荐优先展示', out)

    def test_refresh_expired_cdn(self):
        old, new = 'https://cdn.example.com/old.png', 'https://cdn.example.com/new.png'
        with patch('providers.requests.post', return_value=submitted('task_exp')) as post, patch('providers.requests.get', side_effect=[succeeded('task_exp', [old]), response(404), succeeded('task_exp', [new]), response(200, raw=png())]):
            code, out = self.run_cli('--prompt', 'image', '--size', '1024x640')
        self.assertEqual(code, 0, out)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self.job()['results'][0]['url'], new)

    def test_remote_recovery_get_only(self):
        with patch('providers.requests.post') as post, patch('providers.requests.get', side_effect=[succeeded('task_recover', ['https://cdn.example.com/r.png']), response(200, raw=png())]):
            code, out = self.run_cli('--resume-task', 'task_recover')
        self.assertEqual(code, 0, out)
        post.assert_not_called()

    def test_svg_native_and_security(self):
        safe = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><path d="M0 0L10 10" fill="red"/></svg>'
        with patch('providers.requests.post', return_value=submitted('task_svg')) as post, patch('providers.requests.get', side_effect=[succeeded('task_svg', ['https://cdn.example.com/x.svg']), response(200, raw=safe)]):
            code, out = self.run_cli('--prompt', 'logo', '--output-format', 'svg')
        self.assertEqual(code, 0, out)
        body = post.call_args.kwargs['json']
        self.assertEqual(body['output_format'], 'svg')
        self.assertEqual(body['response_format'], 'both')
        self.assertEqual(body['size'], 'auto')
        self.assertEqual(Path(self.job()['outputs'][0]['path']).read_bytes(), safe)
        for bad in [b'<svg><script>alert(1)</script></svg>', b'<svg onload="alert(1)"/>', b'<svg><use href="https://evil.invalid/a"/></svg>', b'<!DOCTYPE svg><svg/>', b'<svg><rect fill="url(https://evil.invalid/a)"/></svg>']:
            with self.assertRaises(ValueError):
                s.validate_image(bad)

    def test_base64_response(self):
        raw = png((16, 16), 0)
        b64 = base64.b64encode(raw).decode()
        body = {'data': [{'b64_json': b64}]}
        with patch('providers.requests.post', return_value=response(200, body)), patch('providers.requests.get') as get:
            code, out = self.run_cli('--prompt', 'transparent', '--size', '1024x640', '--background', 'transparent', '--no-save')
        self.assertEqual(code, 0, out)
        get.assert_not_called()
        self.assertEqual(self.job()['outputs'][0]['alpha_min'], 0)

    def test_dimension_and_static_conversion(self):
        req = {'format': 'png', 'size': '3840x2160', 'background': 'auto'}
        raw = png((3838, 2160))
        _, info, warnings = s.prepare_image(raw, req)
        self.assertEqual(info['size'], [3838, 2160]); self.assertTrue(warnings)
        _, info, _ = s.prepare_image(raw, dict(req, exact_size=True))
        self.assertEqual(info['size'], [3840, 2160])
        _, info, _ = s.prepare_image(png(), {'format': 'jpeg', 'size': '16x16', 'explicit_format': True, 'background': 'auto'})
        self.assertEqual(info['format'], 'jpeg')

    def test_windows_sharing_violation_retry(self):
        original = os.replace
        calls = []
        def flaky(src, dest):
            calls.append(src)
            if len(calls) == 1:
                raise PermissionError('simulated WinError 5')
            return original(src, dest)
        path = self.root / 'test.bin'
        with patch('storage.os.replace', side_effect=flaky):
            s.atomic_write(path, b'abc')
        self.assertEqual(path.read_bytes(), b'abc')
        self.assertEqual(len(calls), 2)
        self.assertFalse(list(self.root.glob('*.part')))

    def test_poll_error_then_resume_get_only(self):
        with patch('providers.requests.post', return_value=submitted('task_pending')) as post, patch('providers.requests.get', side_effect=requests.ReadTimeout('temporary')) as get:
            code, out = self.run_cli('--prompt', 'fox', '--size', '1024x640')
        self.assertEqual(code, 1, out)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(get.call_count, 3)
        j = self.job()
        self.assertEqual(j['status'], 'query_error')
        with patch('providers.requests.post') as post, patch('providers.requests.get', side_effect=[response(200, {'data': {'status': 'processing', 'task_id': 'task_pending'}}), succeeded('task_pending', ['https://cdn.example.com/ok.png']), response(200, raw=png())]):
            code, out = self.run_cli('--resume', j['id'])
        self.assertEqual(code, 0, out)
        post.assert_not_called()
        self.assertEqual(self.job()['status'], 'saved')

    def test_native_edit_guard(self):
        path = self.root / 'a.png'; path.write_bytes(png())
        with patch('providers.requests.post') as post:
            code, out = self.run_cli('--prompt', 'animate', '--image', str(path), '--output_format', 'gif')
        self.assertEqual(code, 1, out)
        post.assert_not_called()
        code, out = self.run_cli('--dry-run', '--prompt', 'animate', '--image', str(path), '--output_format', 'gif', '--allow-untested-native-edit')
        self.assertEqual(code, 0, out)
        self.assertIn('gpt-image-2-6-sunburst', out)

    def test_paid_smoke_runner_integration(self):
        sys.path.insert(0, str(Path(__file__).parent))
        import live_smoke
        with patch.object(g, 'ROOT', self.root), patch.object(sys, 'argv', ['live_smoke.py', '--run-paid', '--cases', 'gif']), patch('providers.requests.post', return_value=submitted('task_live')) as post, patch('providers.requests.get', side_effect=[response(200, {'data': [{'id': 'gpt-image-2-6-flare'}, {'id': 'gpt-image-2-6-sunburst'}]}), succeeded('task_live', ['https://cdn.example.com/g.gif']), response(200, raw=gif())]), contextlib.redirect_stdout(io.StringIO()):
            code = live_smoke.main()
        self.assertEqual(code, 0)
        self.assertEqual(post.call_count, 1)
        report = json.loads(next((self.root / 'live-test-results').glob('*/report.json')).read_text())
        self.assertTrue(report['cases']['gif']['checks_passed'])
        self.assertTrue(report['cases']['gif']['cached_recovery_passed'])
        self.assertNotIn('mock-nbility-key', json.dumps(report))
        self.assertNotIn('https://', json.dumps(report))

    def test_provider_error_code_sanitization(self):
        provider = p.Provider('nbility', 'mock-key')
        req = {'model': 'gpt-image-2.6-flare', 'prompt': 'test', 'size': '16x16',
               'quality': 'high', 'format': 'png', 'background': 'auto', 'images': []}
        for code, expected, status, safe_switch in [
            ('invalid_api_key', 'invalid_api_key', 401, True),
            ('Bad code/with spaces!', 'bad_code_with_spaces_', 502, False),
            ('x' * 100, 'x' * 80, 502, False),
            ('', 'unknown', 502, False),
        ]:
            with self.subTest(code=code), patch('providers.requests.post', return_value=response(status, {'error': {'code': code}})) as post:
                with self.assertRaises(p.ProviderError) as caught:
                    provider.submit(req)
                self.assertIn(str(status), str(caught.exception))
                self.assertIn(expected, str(caught.exception))
                self.assertEqual(caught.exception.safe_switch, safe_switch)
                post.assert_called_once()

    def test_error_rejection_matrix(self):
        self.assertTrue(p.explicit_rejection(402, {'error': {'code': 'insufficient_quota'}}))
        self.assertTrue(p.explicit_rejection(404, {'error': {'code': 'model_not_found'}}))
        self.assertFalse(p.explicit_rejection(402, {'data': {'task_id': 'task_x'}, 'error': {'code': 'insufficient_quota'}}))
        self.assertFalse(p.explicit_rejection(503, {'error': {'code': 'model_not_found'}}))
        self.assertFalse(p.explicit_rejection(403, {'error': {'code': 'invalid_token', 'message': 'content moderation failed'}}))

    def test_model_list_and_missing_key(self):
        with patch('providers.requests.get', return_value=response(200, {'data': [{'id': 'gpt-image-2-6-flare'}, {'id': 'gpt-image-2-6-sunburst'}]})) as get:
            code, out = self.run_cli('--list-models')
        self.assertEqual(code, 0, out)
        self.assertIn('gpt-image-2-6-sunburst', out)
        self.assertEqual(get.call_args.args[0], p.NBILITY + '/models')
        with patch.dict(os.environ, {'NBILITY_API_KEY': '', 'PANGHU_API_KEY': ''}), patch('providers.requests.post') as post:
            code, out = self.run_cli('--prompt', 'image')
        self.assertEqual(code, 1, out); self.assertIn(p.REGISTER, out); post.assert_not_called()


if __name__ == '__main__':
    unittest.main()
