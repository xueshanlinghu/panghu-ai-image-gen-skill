"""Opt-in paid integration test of the actual v2 CLI. Share only report.json."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import sys
import time

from PIL import Image, ImageDraw
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import generate as g
from providers import Provider
from storage import Journal, atomic_write

CASES = ('4k', 'multi', 'transparent', 'gif', 'svg')


def args_for(case, root):
    common = ['--provider', 'nbility', '--no-fallback']
    if case == '4k':
        return common + ['--prompt', 'A clean landscape illustration with an orange fox, mountains and a lake.', '--size', '3840x2160']
    if case == 'multi':
        a, b = root / 'input-main.jpg', root / 'input-reference.png'
        im = Image.new('RGB', (1536, 1024), 'white'); ImageDraw.Draw(im).ellipse((500, 260, 1036, 796), fill='blue'); im.save(a)
        im = Image.new('RGB', (1024, 1024), 'white'); ImageDraw.Draw(im).polygon([(512, 180), (850, 820), (174, 820)], fill='orange'); im.save(b)
        return common + ['--prompt', 'Keep the blue circle and white background of the main image. Add the orange triangle from the second image.', '--image', str(a), '--image-extra', str(b), '--size', '1536x1024']
    if case == 'transparent':
        return common + ['--prompt', 'Isolated orange fox icon with a transparent alpha background.', '--size', '1024x1024', '--background', 'transparent']
    if case == 'gif':
        return common + ['--prompt', 'Seamless looping GIF animation of a blue ball bouncing on a white background.', '--output_format', 'gif']
    return common + ['--prompt', 'Minimalist orange fox logo as a static vector SVG, flat shapes, no raster content or scripts.', '--output_format', 'svg']


def summarize(job, case, code, seconds):
    out = [{'format': x.get('format'), 'size': x.get('size'), 'frames': x.get('frames'), 'alpha_min': x.get('alpha_min'), 'alpha_max': x.get('alpha_max'), 'bytes': x.get('bytes')} for x in job.get('outputs', [])]
    ok = code == 0 and bool(out)
    if case == '4k':
        ok = ok and all(x.get('size') and abs(x['size'][0] - 3840) <= 38 and abs(x['size'][1] - 2160) <= 21 for x in out)
    elif case == 'multi':
        ok = ok and job.get('model') == 'gpt-image-2.6-sunburst'
    elif case == 'transparent':
        ok = ok and all(x.get('alpha_min') == 0 and x.get('alpha_max', 0) > 0 for x in out)
    elif case == 'gif':
        ok = ok and all(x['format'] == 'gif' and x.get('frames', 0) > 1 for x in out)
    elif case == 'svg':
        ok = ok and all(x['format'] == 'svg' for x in out)
    result = {'status': job.get('status', 'no_local_task'), 'model': job.get('model'), 'checks_passed': bool(ok), 'files': out, 'elapsed_seconds': round(seconds, 2), 'exit_code': code}
    if job.get('error'):
        result['error'] = g.redact(job['error']).replace(str(Path.home()), '[home]')
    return result


def invoke(args):
    # Do not emit full prompts, signed URLs, raw paths, or credentials to the report.
    started = time.monotonic()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        code = g.main(args)
    return code, time.monotonic() - started


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--run-paid', action='store_true', help='Explicit consent to one generation request per selected case')
    ap.add_argument('--cases', default=','.join(CASES))
    ap.add_argument('--resume', type=Path, help='Existing run directory; GET-only, no new generation')
    args = ap.parse_args()
    if bool(args.run_paid) == bool(args.resume):
        ap.error('Choose exactly one: --run-paid or --resume RUN_DIRECTORY')
    if not g.key_for('nbility'):
        g.registration_hint(); return 1
    selected = list(dict.fromkeys(x.strip() for x in args.cases.split(',') if x.strip()))
    if not selected or any(x not in CASES for x in selected):
        ap.error('Unknown case; choose ' + ','.join(CASES))
    if args.resume:
        root = args.resume.resolve()
        if not (root / 'case-map.json').is_file() or not (root / '.tasks' / 'tasks.sqlite3').is_file():
            ap.error('Existing test run not found')
    else:
        root = g.ROOT / 'live-test-results' / (time.strftime('%Y%m%d-%H%M%S') + '-' + g.uuid.uuid4().hex[:6])
        root.mkdir(parents=True, exist_ok=False)
    g.TASKS = root / '.tasks'; g.OUTPUT = root / 'images'; g.CONFIG = root / '.test-models.json'
    mapping_path, report_path = root / 'case-map.json', root / 'report.json'
    mapping = json.loads(mapping_path.read_text()) if args.resume else {}
    report = json.loads(report_path.read_text()) if report_path.exists() else {'version': 'v2.0.0', 'cases': {}}
    if not args.resume:
        try:
            models = Provider('nbility', g.key_for('nbility')).models()
        except Exception as exc:
            print('Model-list connection failed:', type(exc).__name__); return 1
        report['models'] = {'flare': 'gpt-image-2-6-flare' in models, 'sunburst': 'gpt-image-2-6-sunburst' in models}
        if not all(report['models'].values()):
            print('Required 2.6 models unavailable; no generation submitted.'); return 1
    for case in (list(mapping) if args.resume else selected):
        print('Running', case, '(resume only)' if args.resume else '(one paid generation)', flush=True)
        if args.resume:
            code, elapsed = invoke(['--resume', mapping[case]])
            j = Journal(g.TASKS); job = j.get(mapping[case]) or {}; j.close()
        else:
            j = Journal(g.TASKS); previous = j.get('latest'); j.close()
            code, elapsed = invoke(args_for(case, root))
            j = Journal(g.TASKS); job = j.get('latest') or {}; j.close()
            if previous and job.get('id') == previous.get('id'):
                job = {}
            if job:
                mapping[case] = job['id']
                atomic_write(mapping_path, json.dumps(mapping, indent=2).encode())
        result = summarize(job, case, code, elapsed)
        if result.get('error'):
            result['error'] = result['error'].replace(str(root), '[test-dir]')
        if result['checks_passed']:
            again, _ = invoke(['--resume', job['id']])
            result['cached_recovery_passed'] = again == 0
            result['checks_passed'] = result['checks_passed'] and again == 0
            if case == '4k' and job.get('task_id'):
                try:
                    status, images, _, _, _ = Provider('nbility', g.key_for('nbility')).query(job['task_id'])
                    result['remote_recovery_passed'] = status in ('succeeded', 'success', 'completed') and bool(images)
                except Exception:
                    result['remote_recovery_passed'] = False
                result['checks_passed'] = result['checks_passed'] and result['remote_recovery_passed']
        report['cases'][case] = result
        atomic_write(report_path, (json.dumps(report, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
        print(case, result['status'], 'PASS' if result['checks_passed'] else 'CHECK', flush=True)
    print('Share only:', report_path)
    return 0 if all(x['checks_passed'] for x in report['cases'].values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
