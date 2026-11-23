"""工具箱离线媒体元数据、命名与规格校验。"""
import hashlib
import re
import struct
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

IMAGE_KINDS = ('m34', 'm11', 'long', 'sku', 'detail')


def image_code(info: Dict[str, Any]) -> str:
    """图片名前缀：merchant_code（hlg 商家编码）首段；缺失退完整 product_id。"""
    parts = str(info.get('merchant_code') or '').split()
    code = re.sub(r'[^A-Za-z0-9_-]', '', parts[0]) if parts else ''
    if code:
        return code
    pid = re.sub(r'[^A-Za-z0-9]', '', str(info.get('product_id') or ''))
    if pid:
        return pid
    raise RuntimeError('商品信息缺 merchant_code 和 product_id，无法生成唯一图片名')


def image_name(info: Dict[str, Any], kind: str, idx: int) -> str:
    """{编码}_{图类}_{序号}.jpg，如 q532045p_m34_01.jpg / q532045p_detail_001.jpg。"""
    if kind not in IMAGE_KINDS:
        raise ValueError(f'未知图类 {kind!r}')
    return f"{image_code(info)}_{kind}_{idx:0{3 if kind == 'detail' else 2}d}.jpg"


def image_size(path: Path) -> Optional[Tuple[int, int]]:
    """读 JPEG/PNG 文件头取 (宽, 高)，不依赖第三方库；读不出 → None。"""
    try:
        with open(path, 'rb') as f:
            head = f.read(26)
            if head[:8] == b'\x89PNG\r\n\x1a\n':
                w, h = struct.unpack('>II', head[16:24])
                return w, h
            if head[:3] != b'\xff\xd8\xff':
                return None
            f.seek(2)
            while True:
                b = f.read(1)
                while b and b != b'\xff':
                    b = f.read(1)
                while b == b'\xff':
                    b = f.read(1)
                if not b:
                    return None
                if b[0] in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    f.read(3)
                    h, w = struct.unpack('>HH', f.read(4))
                    return w, h
                ln = struct.unpack('>H', f.read(2))[0]
                f.seek(ln - 2, 1)
    except (OSError, struct.error):
        return None

DETAIL_MAX_RATIO = 2.0


def detail_too_tall(path: Path) -> bool:
    wh = image_size(path)
    return bool(wh and wh[0] and wh[1] / wh[0] > DETAIL_MAX_RATIO)


def sniff_image(head: bytes) -> str:
    """按文件头认图片格式：jpeg / png / webp / gif / ''（认不出）。"""
    if head[:3] == b'\xff\xd8\xff':
        return 'jpeg'
    if head[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'webp'
    if head[:6] in (b'GIF87a', b'GIF89a'):
        return 'gif'
    return ''


def disguised_image(path: Path) -> Optional[str]:
    """文件名是 .jpg、内容却是平台不收的格式（webp/gif）→ 返回格式名；正常或认不出 → None。
    2026-11-09：图片 CDN 改为按 User-Agent 协商，采集脚本拿到 WebP 存成 .jpg，平台按内容拒收
    （选择器里显示「图片类型不符」），56 品主图传不上。"""
    try:
        with open(path, 'rb') as f:
            kind = sniff_image(f.read(12))
    except OSError:
        return None
    return kind if kind in ('webp', 'gif') else None


VIDEO_FILE = '视频.mp4'
MIN_SECONDS = 5.0
MAX_SECONDS = 60.0
MIN_SHORT_SIDE = 480
ALLOWED_RATIOS = ((1, 1), (16, 9), (3, 4), (9, 16))
RATIO_TOLERANCE = 0.02
LIBRARY_TITLE_LEN = 20


def video_name(info: Dict[str, Any], idx: int = 1) -> str:
    """素材库里的唯一名：{编码}_video_{NN}.mp4（编码规则同图片 image_code）。
    去掉 .mp4 后必须 ≤ 20 字，否则库里截断后序号丢失、不同视频撞名 → 直接报错，不悄悄截。"""
    stem = f'{image_code(info)}_video_{idx:02d}'
    if len(stem) > LIBRARY_TITLE_LEN:
        raise ValueError(f'视频名 {stem} 超过 {LIBRARY_TITLE_LEN} 字，视频库会截断，换短编码')
    return stem + '.mp4'


def library_title_matches(title: str, name: str) -> bool:
    """选择器卡片标题（库里截断到 20 字）是否就是这个视频名。"""
    return (title or '').strip()[:LIBRARY_TITLE_LEN] == name[:LIBRARY_TITLE_LEN]

_CONTAINERS = {b'moov', b'trak', b'mdia', b'edts', b'minf', b'stbl'}


def _boxes(buf: bytes, start: int = 0, end: Optional[int] = None):
    end = len(buf) if end is None else end
    i = start
    while i + 8 <= end:
        size, kind = struct.unpack('>I4s', buf[i:i + 8])
        hdr = 8
        if size == 1:
            if i + 16 > end:
                return
            size = struct.unpack('>Q', buf[i + 8:i + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - i
        if size < hdr or i + size > end:
            return
        yield kind, i + hdr, i + size
        i += size


def _read_moov(path: Path) -> Optional[bytes]:
    """顶层逐个 box 跳读，只把 moov 读进内存（moov 在文件头或尾都行）。"""
    with open(path, 'rb') as f:
        f.seek(0, 2)
        total = f.tell()
        pos = 0
        while pos + 8 <= total:
            f.seek(pos)
            head = f.read(16)
            size, kind = struct.unpack('>I4s', head[:8])
            hdr = 8
            if size == 1:
                size = struct.unpack('>Q', head[8:16])[0]
                hdr = 16
            elif size == 0:
                size = total - pos
            if size < hdr:
                return None
            if kind == b'moov':
                f.seek(pos)
                return f.read(size)
            pos += size
    return None


def _fix16(v: int) -> float:
    if v >= 1 << 31:
        v -= 1 << 32
    return v / 65536.0


def parse_mp4(path: Path) -> Dict[str, Any]:
    """→ {container, duration, width, height}；解析不了的字段为 None。
    width/height 已按 tkhd 旋转矩阵换算成显示方向（手机竖拍常见 90° 旋转）。"""
    out: Dict[str, Any] = {'container': None, 'duration': None, 'width': None, 'height': None}
    with open(path, 'rb') as f:
        head = f.read(12)
    if len(head) >= 12 and head[4:8] == b'ftyp':
        brand = head[8:12]
        out['container'] = 'mov' if brand == b'qt  ' else 'mp4'
    else:
        return out
    moov = _read_moov(path)
    if not moov:
        return out

    def walk(s: int, e: int, track: Dict[str, Any], tracks: List[Dict[str, Any]]):
        for kind, b, end in _boxes(moov, s, e):
            if kind == b'mvhd':
                ver = moov[b]
                if ver == 1:
                    ts, dur = struct.unpack('>IQ', moov[b + 20:b + 32])
                else:
                    ts, dur = struct.unpack('>II', moov[b + 12:b + 20])
                if ts:
                    out['duration'] = round(dur / ts, 3)
            elif kind == b'trak':
                t: Dict[str, Any] = {}
                walk(b, end, t, tracks)
                tracks.append(t)
            elif kind == b'tkhd':
                # tkhd（ISO 14496-12）：v0 matrix 在 +40、宽高在 +76；v1 时间字段 64 位，各后移 12
                mat_at = b + (52 if moov[b] == 1 else 40)
                a, _b, _u, _c, d = struct.unpack('>iiiii', moov[mat_at:mat_at + 20])
                w, h = struct.unpack('>II', moov[mat_at + 36:mat_at + 44])
                track['w'], track['h'] = round(_fix16(w)), round(_fix16(h))
                track['rot90'] = (a == 0 and d == 0)
            elif kind == b'hdlr':
                track['handler'] = moov[b + 8:b + 12]
            elif kind in _CONTAINERS:
                walk(b, end, track, tracks)

    tracks: List[Dict[str, Any]] = []
    for kind, b, end in _boxes(moov, 0, len(moov)):
        if kind == b'moov':
            walk(b, end, {}, tracks)
    vids = [t for t in tracks if t.get('handler') == b'vide' and t.get('w')]
    if vids:
        t = vids[0]
        w, h = t['w'], t['h']
        if t.get('rot90'):
            w, h = h, w
        out['width'], out['height'] = w, h
    return out


def ratio_label(width: int, height: int) -> Optional[str]:
    if not width or not height:
        return None
    r = width / height
    for w, h in ALLOWED_RATIOS:
        want = w / h
        if abs(r - want) / want <= RATIO_TOLERANCE:
            return f"{w}:{h}"
    return None


def video_problems(meta: Dict[str, Any]) -> List[str]:
    """按工具箱离线规格检查（parse_mp4 的结果）；返回问题列表，空 = 合规。"""
    probs: List[str] = []
    if meta.get('container') not in ('mp4', 'mov'):
        return ['不是 mp4/mov 文件（文件头不对，可能下载坏了）']
    dur = meta.get('duration')
    if dur is None:
        probs.append('读不出时长')
    elif dur < MIN_SECONDS:
        probs.append(f'时长 {dur:.1f} 秒，短于 {MIN_SECONDS:.0f} 秒')
    elif dur > MAX_SECONDS:
        probs.append(f'时长 {dur:.1f} 秒，超过 {MAX_SECONDS:.0f} 秒')
    w, h = meta.get('width'), meta.get('height')
    if not w or not h:
        probs.append('读不出画面尺寸')
    else:
        if ratio_label(w, h) is None:
            probs.append(f'宽高比 {w}×{h} 不是 1:1 / 16:9 / 3:4 / 9:16')
        if min(w, h) < MIN_SHORT_SIDE:
            probs.append(f'清晰度 {w}×{h} 短边低于 {MIN_SHORT_SIDE}')
    return probs


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()
