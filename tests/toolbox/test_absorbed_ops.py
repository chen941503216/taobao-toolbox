import struct
from pathlib import Path

import pytest

from toolbox.core.sanitizer import sanitize_raw
from toolbox.materials.media_meta import (parse_mp4, video_problems, video_name, image_code,
    image_name, library_title_matches, image_size, detail_too_tall, disguised_image, sniff_image)
from toolbox.drivers.page_ops import classify_page, exact_title_pattern, required_fields_from_errors, missing_titles


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack('>I4s', 8 + len(payload), kind) + payload


def _mvhd(timescale: int, duration: int) -> bytes:
    return _box(b'mvhd', b'\0\0\0\0' + struct.pack('>IIII', 0, 0, timescale, duration) + b'\0' * 80)


def _tkhd(w: int, h: int, rot90: bool = False, v1: bool = False) -> bytes:
    a, b, c, d = (0, 1 << 16, -(1 << 16) & 0xffffffff, 0) if rot90 else (1 << 16, 0, 0, 1 << 16)
    matrix = struct.pack('>IIIIIIIII', a, b, 0, c, d, 0, 0, 0, 1 << 30)
    if v1:
        head = b'\1\0\0\0' + struct.pack('>QQIIQ', 0, 0, 1, 0, 0)
    else:
        head = b'\0\0\0\0' + struct.pack('>IIIII', 0, 0, 1, 0, 0)
    body = head + b'\0' * 8 + struct.pack('>hhhh', 0, 0, 0, 0) + matrix + struct.pack('>II', w << 16, h << 16)
    return _box(b'tkhd', body)


def _trak(handler: bytes, tkhd: bytes) -> bytes:
    hdlr = _box(b'hdlr', b'\0\0\0\0' + b'\0\0\0\0' + handler + b'\0' * 12)
    return _box(b'trak', tkhd + _box(b'mdia', hdlr))


def _mp4(tmp: Path, w=720, h=960, secs=30.0, rot90=False, v1=False, moov_last=False, brand=b'isom') -> Path:
    ftyp = _box(b'ftyp', brand + b'\0\0\0\1')
    moov = _box(b'moov', _mvhd(1000, int(secs * 1000))
                + _trak(b'soun', _tkhd(0, 0))
                + _trak(b'vide', _tkhd(w, h, rot90, v1)))
    mdat = _box(b'mdat', b'\0' * 64)
    p = tmp / '视频.mp4'
    p.write_bytes(ftyp + (mdat + moov if moov_last else moov + mdat))
    return p


def test_parse_basic(tmp_path):
    m = parse_mp4(_mp4(tmp_path))
    assert m == {'container': 'mp4', 'duration': 30.0, 'width': 720, 'height': 960}


def test_parse_moov_at_end_and_tkhd_v1(tmp_path):
    m = parse_mp4(_mp4(tmp_path, w=1080, h=1920, secs=12.5, v1=True, moov_last=True))
    assert (m['width'], m['height'], m['duration']) == (1080, 1920, 12.5)


def test_parse_rotation_swaps_to_display_size(tmp_path):
    # 手机竖拍：编码 960×720 + 旋转 90° → 显示 720×960
    m = parse_mp4(_mp4(tmp_path, w=960, h=720, rot90=True))
    assert (m['width'], m['height']) == (720, 960)


def test_parse_mov_brand_and_not_mp4(tmp_path):
    assert parse_mp4(_mp4(tmp_path, brand=b'qt  '))['container'] == 'mov'
    p = tmp_path / 'x.mp4'
    p.write_bytes(b'<html>490</html>' * 4)
    assert parse_mp4(p)['container'] is None
    assert video_problems(parse_mp4(p)) == ['不是 mp4/mov 文件（文件头不对，可能下载坏了）']


def test_video_name():
    assert video_name({'merchant_code': 'q530979p HL1'}) == 'q530979p_video_01.mp4'
    assert video_name({'merchant_code': 'HL260709024'}) == 'HL260709024_video_01.mp4'   # 正好 20 字
    # 退回 13 位宝贝ID 会超 20 字：库里截断成「1067591227408_video_」，序号丢失 → 报错
    with pytest.raises(ValueError):
        video_name({'product_id': '1067591227408'})



def test_image_code_uses_merchant_code_head_then_full_pid():
    assert image_code({'merchant_code': 'q532045p', 'product_id': '1097487488073'}) == 'q532045p'
    # 多编码空格分隔（含双空格）→ 取首段
    assert image_code({'merchant_code': 'HL260428014  HL260428015'}) == 'HL260428014'
    assert image_code({'merchant_code': 'HL260428011-1 X'}) == 'HL260428011-1'
    # 缺失/空白 → 完整 product_id（不再截尾 6 位）
    assert image_code({'merchant_code': '  ', 'product_id': '1097487488073'}) == '1097487488073'
    assert image_code({'product_id': 1097487488073}) == '1097487488073'
    with pytest.raises(RuntimeError):
        image_code({})


def test_image_name_formats_per_kind():
    info = {'merchant_code': 'q532045p'}
    assert image_name(info, 'm34', 1) == 'q532045p_m34_01.jpg'
    assert image_name(info, 'm11', 5) == 'q532045p_m11_05.jpg'
    assert image_name(info, 'long', 1) == 'q532045p_long_01.jpg'
    assert image_name(info, 'sku', 12) == 'q532045p_sku_12.jpg'
    assert image_name(info, 'detail', 7) == 'q532045p_detail_007.jpg'
    assert image_name(info, 'detail', 100) == 'q532045p_detail_100.jpg'
    with pytest.raises(ValueError):
        image_name(info, '1:1', 1)


def test_exact_title_pattern_rejects_substring_hits():
    p = exact_title_pattern('q532045p_sku_01')
    assert p.search('q532045p_sku_01') and p.search(' q532045p_sku_01.jpg ') and p.search('q532045p_sku_01.JPG')
    assert not p.search('Xq532045p_sku_01')        # 别品编码以本编码结尾
    assert not p.search('q532045p_sku_010')
    assert not p.search('q532045p_sku_01 (1)')
    assert exact_title_pattern('a.b_m34_01').search('a.b_m34_01') and \
        not exact_title_pattern('a.b_m34_01').search('aXb_m34_01')   # 编码里的点按字面


def _fake_jpeg(path, w, h):
    import struct
    sof = b'\xff\xc0' + struct.pack('>HBHHB', 11, 8, h, w, 1) + b'\x01\x11\x00'
    path.write_bytes(b'\xff\xd8\xff\xe0' + struct.pack('>H', 16) + b'JFIF\x00' + b'\x00' * 9 + sof + b'\xff\xd9')


def _fake_png(path, w, h):
    import struct
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + b'IHDR' + struct.pack('>II', w, h) + b'\x08\x02\x00\x00\x00')


def test_image_size_and_detail_too_tall(tmp_path):
    _fake_jpeg(tmp_path / 'a.jpg', 1200, 4079)
    _fake_jpeg(tmp_path / 'b.jpg', 1200, 2400)          # 正好 2 倍：不算超长
    _fake_png(tmp_path / 'c.jpg', 750, 1600)
    assert image_size(tmp_path / 'a.jpg') == (1200, 4079) and image_size(tmp_path / 'c.jpg') == (750, 1600)
    assert detail_too_tall(tmp_path / 'a.jpg') and not detail_too_tall(tmp_path / 'b.jpg')
    assert detail_too_tall(tmp_path / 'c.jpg')
    (tmp_path / 'x.jpg').write_bytes(b'junk')
    assert image_size(tmp_path / 'x.jpg') is None and not detail_too_tall(tmp_path / 'x.jpg')


def test_required_fields_from_errors():
    lines = ['适用人群为必填项，不能为空', '必填项品牌不能为空', '麻色 - 2XL：裤长不能为空。',
             '适用人群为必填项，不能为空', '面料为必填项，不能为空']
    assert required_fields_from_errors(lines) == ['适用人群', '品牌', '面料']


def test_format_guards(tmp_path):
    p = tmp_path / 'wrong.JPG'
    p.write_bytes(b'GIF89a')
    assert sniff_image(p.read_bytes()) == disguised_image(p) == 'gif'
    assert library_title_matches('01234567890123456789', '01234567890123456789.mp4')
    assert missing_titles(['a.jpg', 'b.png'], ['a']) == ['b.png']
    assert classify_page('https://login.taobao.com/') == 'login'
    assert classify_page('https://qn.taobao.com/', '安全验证') == 'risk_control'
    assert sanitize_raw('token=example') == 'token=***'
    meta = dict(container='mp4', duration=90, width=720, height=960)
    assert not video_problems(meta)
    assert video_problems(dict(meta, duration=301))
    assert video_problems(dict(meta, width=1024, height=576))
    assert video_problems(dict(meta, width=640, height=640))
