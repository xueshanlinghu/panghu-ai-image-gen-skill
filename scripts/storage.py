"""Private durable task journal and validated file delivery."""
import base64
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from urllib.parse import urljoin, urlparse
import xml.etree.ElementTree as ET

import requests
from PIL import Image

MAX_BYTES = 100 * 1024 * 1024


class Journal:
    def __init__(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = directory / 'tasks.sqlite3'
        self.db = sqlite3.connect(str(path), timeout=15)
        try:
            path.chmod(0o600)
        except OSError:
            pass
        self.db.execute('PRAGMA busy_timeout=15000')
        self.db.execute('CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, updated REAL NOT NULL, record TEXT NOT NULL)')
        self.db.commit()

    def put(self, record):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO jobs VALUES (?, ?, ?)', (record['id'], time.time(), json.dumps(record, ensure_ascii=False)))

    def get(self, local_id):
        if local_id == 'latest':
            row = self.db.execute('SELECT record FROM jobs ORDER BY updated DESC LIMIT 1').fetchone()
        else:
            row = self.db.execute('SELECT record FROM jobs WHERE id=?', (local_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def list(self):
        for row in self.db.execute('SELECT record FROM jobs ORDER BY updated DESC LIMIT 50'):
            yield json.loads(row[0])

    def close(self):
        self.db.close()


def atomic_write(path, raw):
    """Unique temp file, fsync and bounded sharing-violation retries (Windows)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.' + path.name + '.', suffix='.part', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(5):
            try:
                os.replace(name, path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.15 * 2 ** attempt)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def check_url(url):
    p = urlparse(url)
    if p.scheme != 'https' or not p.hostname or p.username or p.password:
        raise ValueError('拒绝非 HTTPS 或含认证信息的下载链接')
    host = p.hostname.lower().rstrip('.')
    if host == 'localhost' or host.endswith(('.localhost', '.local', '.internal')) or '.' not in host and ':' not in host:
        raise ValueError('拒绝本地下载地址')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return
    if not address.is_global:
        raise ValueError('拒绝非公网 IP 下载地址')


def download_once(item):
    if item.get('b64_json'):
        raw = item['b64_json']
        if raw.startswith('data:'):
            raw = raw.split(',', 1)[1]
        if len(raw) > MAX_BYTES * 1.4:
            raise ValueError('Base64 超过本地大小限制')
        return base64.b64decode(raw, validate=True)
    url = item['url']
    if url.startswith('data:'):
        return download_once({'b64_json': url})
    for _ in range(5):
        check_url(url)
        # Never forward provider bearer credentials to CDN or redirects.
        with requests.get(url, stream=True, timeout=(15, 180), allow_redirects=False) as r:
            if r.is_redirect:
                url = urljoin(url, r.headers['Location'])
                continue
            r.raise_for_status()
            result = bytearray()
            for chunk in r.iter_content(65536):
                result.extend(chunk)
                if len(result) > MAX_BYTES:
                    raise ValueError('下载超过本地大小限制')
            return bytes(result)
    raise ValueError('图片跳转次数过多')



def download(item):
    # Read-only retry, never a second generation. 4xx expired URL is handled by task refresh.
    for attempt in range(3):
        try:
            return download_once(item)
        except requests.RequestException as exc:
            code = exc.response.status_code if exc.response is not None else None
            if attempt == 2 or (code is not None and code < 500 and code != 429):
                raise
            time.sleep(0.5 * 2 ** attempt)


SVG_TAGS = set('svg g path rect circle ellipse line polyline polygon text tspan defs linearGradient radialGradient stop clipPath mask pattern use title desc symbol'.split())
SVG_NS = 'http://www.w3.org/2000/svg'
XLINK_NS = 'http://www.w3.org/1999/xlink'


def svg_info(raw):
    if re.search(br'<!\s*(DOCTYPE|ENTITY)|<\?xml-stylesheet|@import', raw, re.I):
        raise ValueError('SVG 含不安全的 XML/CSS 声明')
    root = ET.fromstring(raw)
    if root.tag not in ('svg', '{' + SVG_NS + '}svg'):
        raise ValueError('XML 文件不是 SVG')
    for node in root.iter():
        ns, _, tag = node.tag.rpartition('}')
        if ns not in ('', '{' + SVG_NS) or tag not in SVG_TAGS:
            raise ValueError('SVG 含未允许的元素：' + tag)
        for key, val in node.attrib.items():
            ns, _, attr = key.rpartition('}')
            attr = attr.lower()
            if ns not in ('', '{' + XLINK_NS, '{http://www.w3.org/XML/1998/namespace') or attr.startswith('on') or attr in ('style', 'src', 'base'):
                raise ValueError('SVG 含未允许的属性：' + attr)
            if attr == 'href' and not val.startswith('#'):
                raise ValueError('SVG 引用了外部资源')
            if re.search(r'javascript\s*:|@import|\\', val, re.I):
                raise ValueError('SVG 含可疑属性值')
            for match in re.finditer(r'url\s*\(([^)]*)\)', val, re.I):
                if not match.group(1).strip(' \t\r\n\'"').startswith('#'):
                    raise ValueError('SVG 引用了外部 URL')
    return {'format': 'svg', 'width': root.get('width'), 'height': root.get('height'), 'viewBox': root.get('viewBox')}


def validate_image(raw):
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError('空文件或文件过大')
    if raw.lstrip(b'\xef\xbb\xbf \r\n\t').startswith(b'<'):
        return svg_info(raw)
    with Image.open(io.BytesIO(raw)) as im:
        fmt = {'PNG': 'png', 'JPEG': 'jpeg', 'WEBP': 'webp', 'GIF': 'gif'}.get(im.format)
        if not fmt:
            raise ValueError('不支持的图片编码')
        frames = getattr(im, 'n_frames', 1)
        if frames > 1000 or im.width * im.height * frames > 150_000_000:
            raise ValueError('图片解码体积过大')
        for i in range(frames):
            im.seek(i)
            im.load()
        im.seek(0)
        a = im.convert('RGBA').getchannel('A').getextrema()
        return {'format': fmt, 'size': list(im.size), 'frames': frames, 'alpha_min': a[0], 'alpha_max': a[1]}


def prepare_image(raw, req):
    info = validate_image(raw)
    fmt = req['format']
    warnings = []
    if fmt in ('gif', 'svg') and (info['format'] != fmt or fmt == 'gif' and info.get('frames', 0) < 2):
        raise ValueError('服务商未返回所需的原生动图/矢量图')
    if fmt not in ('gif', 'svg') and info['format'] in ('gif', 'svg'):
        raise ValueError('静态图片任务返回了意外的格式')
    if req.get('background') == 'transparent' and info.get('alpha_min', 255) == 255 and fmt != 'svg':
        warnings.append('结果不含有效透明通道，保留原图，不自动重新生成')
    size = req.get('size', 'auto')
    target = list(map(int, size.split('x'))) if re.fullmatch(r'\d+x\d+', size) else None
    actual = info.get('size')
    resize = False
    if target and actual and actual != target:
        warnings.append(f'实际尺寸 {actual[0]}x{actual[1]}，请求尺寸 {size}')
        if req.get('exact_size') and info.get('frames') == 1:
            ratio = actual[0] / actual[1] / (target[0] / target[1])
            if abs(ratio - 1) <= 0.01:
                resize = True
            else:
                warnings.append('比例偏差超过 1%，避免拉伸，保留原尺寸')
    convert = req.get('explicit_format') and fmt in ('png', 'jpeg', 'webp') and info['format'] != fmt
    if (resize or convert) and info.get('frames') == 1:
        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            if resize:
                im = im.resize(tuple(target), Image.Resampling.LANCZOS)
            target_fmt = fmt if convert else info['format']
            if target_fmt == 'jpeg':
                if 'A' in im.convert('RGBA').getbands() and im.convert('RGBA').getchannel('A').getextrema()[0] < 255:
                    bg = Image.new('RGB', im.size, 'white')
                    bg.paste(im.convert('RGBA'), mask=im.convert('RGBA').getchannel('A'))
                    im = bg
                else:
                    im = im.convert('RGB')
            out = io.BytesIO()
            im.save(out, format={'png': 'PNG', 'jpeg': 'JPEG', 'webp': 'WEBP'}[target_fmt])
            raw = out.getvalue()
        info = validate_image(raw)
    return raw, info, warnings
