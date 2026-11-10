"""主图视频素材：mp4 头解析、平台要求检查、源表取列、链接一一对应（2026-11-10）。"""
from __future__ import annotations

import importlib.util
import json
import struct
from pathlib import Path

import pytest

from task_runner.executors.taobao_video import (
    parse_mp4, ratio_label, video_name, video_problems, video_status)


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


def _load_collect():
    path = Path(__file__).resolve().parents[3] / 'scripts' / 'collect_video.py'
    spec = importlib.util.spec_from_file_location('collect_video_t', path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)   # __main__ 守卫：导入不联网
    return m


# ── mp4 解析 ────────────────────────────────────────────────────────────────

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


# ── 平台要求 ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('w,h,want', [(720, 960, '3:4'), (834, 1112, '3:4'), (1080, 1080, '1:1'),
                                      (1080, 1920, '9:16'), (3840, 2160, None), (720, 1200, None)])
def test_ratio_label(w, h, want):
    assert ratio_label(w, h) == want


@pytest.mark.parametrize('meta,frag', [
    ({'container': 'mp4', 'duration': 4.2, 'width': 720, 'height': 960}, '短于 5 秒'),
    ({'container': 'mp4', 'duration': 301, 'width': 720, 'height': 960}, '超过 5 分钟'),
    ({'container': 'mp4', 'duration': 30, 'width': 1920, 'height': 1080}, '宽高比'),
    ({'container': 'mp4', 'duration': 30, 'width': 540, 'height': 720}, '低于 720p'),
    ({'container': 'mp4', 'duration': None, 'width': 720, 'height': 960}, '读不出时长'),
])
def test_problems(meta, frag):
    assert any(frag in p for p in video_problems(meta))


def test_ok_at_edges():
    assert video_problems({'container': 'mp4', 'duration': 5.0, 'width': 720, 'height': 960}) == []
    assert video_problems({'container': 'mov', 'duration': 300.0, 'width': 1080, 'height': 1080}) == []
    assert video_problems({'container': 'mp4', 'duration': 84, 'width': 720, 'height': 960}) == []


def test_video_name():
    assert video_name({'merchant_code': 'q530979p HL1'}) == 'q530979p_video_01.mp4'
    assert video_name({'merchant_code': 'HL260709024'}) == 'HL260709024_video_01.mp4'   # 正好 20 字
    # 退回 13 位宝贝ID 会超 20 字：库里截断成「1067591227408_video_」，序号丢失 → 报错
    with pytest.raises(ValueError):
        video_name({'product_id': '1067591227408'})


def test_library_title_matches():
    from task_runner.executors.taobao_video import library_title_matches
    assert library_title_matches('q530979p_video_01.mp', 'q530979p_video_01.mp4')   # 11-10 真页标题
    assert library_title_matches('HL260709024_video_01', 'HL260709024_video_01.mp4')
    assert not library_title_matches('q530979p_video_02.mp', 'q530979p_video_01.mp4')
    assert not library_title_matches('', 'q530979p_video_01.mp4')


# ── 发布前判定（一一对应 + 用户定：不合规整个链接不发）────────────────────────

def _info(tmp_path, video=None, pid='111'):
    info = {'product_id': pid}
    if video is not None:
        info['video'] = video
    return info


def test_status_none_when_source_has_no_video(tmp_path):
    assert video_status(tmp_path, _info(tmp_path)) == ('none', '')


def test_status_ok_and_blocked(tmp_path):
    p = _mp4(tmp_path)
    rec = {'url': 'u', 'source_pid': '111', 'size': p.stat().st_size, 'problems': []}
    assert video_status(tmp_path, _info(tmp_path, rec)) == ('ok', '')
    # 宝贝ID对不上（比如按标题找错了目录）
    assert video_status(tmp_path, _info(tmp_path, {**rec, 'source_pid': '222'}))[0] == 'blocked'
    # 文件被换过
    assert video_status(tmp_path, _info(tmp_path, {**rec, 'size': 1}))[0] == 'blocked'
    # 不合规
    st, why = video_status(tmp_path, _info(tmp_path, {**rec, 'problems': ['时长 400.0 秒，超过 5 分钟']}))
    assert st == 'blocked' and '超过 5 分钟' in why
    # 源表有视频但没文件
    p.unlink()
    assert video_status(tmp_path, _info(tmp_path, rec))[0] == 'blocked'


# ── collect_video 纯逻辑 ────────────────────────────────────────────────────

def test_video_urls_by_header_and_conflicts():
    cv = _load_collect()
    rows = [{'A': '宝贝ID', 'CC': '新版视频1', 'CE': '新版视频2'},
            {'A': '1', 'CC': 'https://cloud.video.taobao.com/a.mp4'},
            {'A': '1', 'CC': 'https://cloud.video.taobao.com/a.mp4', 'CE': 'https://cloud.video.taobao.com/z.mp4'},
            {'A': '2'},
            {'A': '3', 'CC': 'https://cloud.video.taobao.com/b.mp4'},
            {'A': '3', 'CC': 'https://cloud.video.taobao.com/c.mp4'}]
    urls, conflicts = cv.video_urls(rows)
    assert urls == {'1': 'https://cloud.video.taobao.com/a.mp4'}
    assert conflicts == {'3': ['https://cloud.video.taobao.com/b.mp4', 'https://cloud.video.taobao.com/c.mp4']}
    # 列位置变了也按表头名找
    urls2, _ = cv.video_urls([{'A': '宝贝ID', 'CD': '新版视频1'}, {'A': '9', 'CD': 'https://cloud.video.taobao.com/x.mp4'}])
    assert urls2 == {'9': 'https://cloud.video.taobao.com/x.mp4'}
    with pytest.raises(RuntimeError):
        cv.video_urls([{'A': '宝贝ID'}])


def test_url_ok():
    cv = _load_collect()
    assert cv.url_ok('https://cloud.video.taobao.com/play/u/1/p/1/e/6/t/1/2.mp4')
    assert not cv.url_ok('https://evil.example.com/a.mp4')
    assert not cv.url_ok('https://cloud.video.taobao.com.evil.com/a.mp4')
    assert not cv.url_ok('https://cloud.video.taobao.com/a.m3u8')


def _folder(root: Path, name: str, pid: str, video=None) -> Path:
    d = root / name
    d.mkdir(parents=True)
    info = {'product_id': pid}
    if video:
        info['video'] = video
    (d / '商品信息.json').write_text(json.dumps(info, ensure_ascii=False), encoding='utf-8')
    return d


def test_folders_by_pid_and_duplicates(tmp_path):
    cv = _load_collect()
    _folder(tmp_path, 'A品', '1')
    _folder(tmp_path, 'B品', '2')
    assert {k: v.name for k, v in cv.folders_by_pid(tmp_path).items()} == {'1': 'A品', '2': 'B品'}
    _folder(tmp_path, 'C品', '2')
    with pytest.raises(RuntimeError):
        cv.folders_by_pid(tmp_path)


def test_plan_action_and_record(tmp_path):
    cv = _load_collect()
    d = _folder(tmp_path, 'A品', '1')
    info = {'product_id': '1'}
    assert cv.plan_action(d, info, 'u') == 'download'
    _mp4(d)
    assert cv.plan_action(d, info, 'u') == 'verify'
    rec = cv.video_record('1', 'u', d / '视频.mp4')
    assert rec['problems'] == [] and rec['width'] == 720 and rec['source_pid'] == '1'
    cv.write_info_video(d, rec)
    info = json.loads((d / '商品信息.json').read_text(encoding='utf-8'))
    assert cv.plan_action(d, info, 'u') == 'skip'
    assert cv.plan_action(d, info, 'u2') == 'verify'      # 源表换了地址 → 重新核对
    assert video_status(d, info) == ('ok', '')


def test_collect_detail_finds_folder_by_pid_not_title_prefix(tmp_path, monkeypatch):
    """11-10 实例：【老肩巨猾】长裙/背心标题前 20 字相同，长裙素材被写进背心目录。"""
    path = Path(__file__).resolve().parents[3] / 'scripts' / 'collect_detail.py'
    spec = importlib.util.spec_from_file_location('collect_detail_t', path)
    cd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cd)
    monkeypatch.setattr(cd, 'MATERIAL', tmp_path)
    vest = _folder(tmp_path, 'HERLAND崔婶儿【老肩巨猾】黑色斜肩针织背心女夏季无袖吊带上衣', '893624796828')
    skirt = _folder(tmp_path, 'HERLAND崔婶儿【老肩巨猾】黑色斜肩针织长裙女夏季设计感连衣裙', '893244093470')
    assert cd.find_material_folder('HERLAND崔婶儿【老肩巨猾】黑色斜肩针织长裙女夏季设计感连衣裙', '893244093470') == skirt
    assert cd.find_material_folder('HERLAND崔婶儿【老肩巨猾】黑色斜肩针织背心女夏季无袖吊带上衣', '893624796828') == vest
    # 目录还没登记宝贝ID的新品：按标题回退，但不会落进已登记成别的ID的目录
    new = cd.find_material_folder('HERLAND崔婶儿【老肩巨猾】黑色斜肩针织半裙', '999')
    assert new not in (vest, skirt)


# ── 选择器点取 / 预传 / 已发布补视频（2026-11-10）────────────────────────────

def test_pick_card_first_matching_title():
    from task_runner.executors.taobao_video import pick_card
    cards = [{'k': 0, 'title': '首页视频 HERLAN…'}, {'k': 1, 'title': 'q530979p_video_01.mp'},
             {'k': 2, 'title': 'q530979p_video_01.mp'}]          # 库里同名重复条目（11-10 实测）
    assert pick_card(cards, 'q530979p_video_01.mp4')['k'] == 1
    assert pick_card(cards, 'q530979p_video_02.mp4') is None
    assert pick_card([], 'q530979p_video_01.mp4') is None


def _ok_folder(root: Path, name: str, pid: str, code: str) -> Path:
    d = root / name
    d.mkdir(parents=True)
    p = _mp4(d)
    info = {'product_id': pid, 'merchant_code': code,
            'video': {'url': 'u', 'source_pid': pid, 'size': p.stat().st_size, 'md5': 'm1', 'problems': []}}
    (d / '商品信息.json').write_text(json.dumps(info, ensure_ascii=False), encoding='utf-8')
    return d


def _load_script(name: str):
    path = Path(__file__).resolve().parents[3] / 'scripts' / f'{name}.py'
    spec = importlib.util.spec_from_file_location(f'{name}_t', path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_preupload_video_plan(tmp_path):
    pv = _load_script('preupload_video')
    a = _ok_folder(tmp_path, 'A品', '1', 'qa1p')
    b = _ok_folder(tmp_path, 'B品', '2', 'qb2p')
    c = _ok_folder(tmp_path, 'C品', '3', 'qc3p')
    n = _folder(tmp_path, 'N品', '4')                                   # 源表无视频
    bad = _ok_folder(tmp_path, 'X品', '5', 'qx5p')
    info = json.loads((bad / '商品信息.json').read_text(encoding='utf-8'))
    info['video']['problems'] = ['时长 400.0 秒，超过 5 分钟']
    (bad / '商品信息.json').write_text(json.dumps(info, ensure_ascii=False), encoding='utf-8')
    done = {'qb2p_video_01.mp4': {'md5': 'm1'}, 'qc3p_video_01.mp4': {'md5': 'old'}}
    p = pv.plan_videos([a, b, c, n, bad], done)
    assert [x['name'] for x in p['todo']] == ['qa1p_video_01.mp4']
    assert [x['name'] for x in p['have']] == ['qb2p_video_01.mp4']
    assert [x['name'] for x in p['conflict']] == ['qc3p_video_01.mp4']
    assert [x['product'] for x in p['none']] == ['N品']
    assert [x['product'] for x in p['blocked']] == ['X品'] and '超过 5 分钟' in p['blocked'][0]['why']


def test_preupload_video_ledger_roundtrip(tmp_path):
    pv = _load_script('preupload_video')
    led = tmp_path / 'l.jsonl'
    pv.append_ledger({'type': 'video', 'name': 'a_video_01.mp4', 'md5': 'x', 'status': 'fail'}, led)
    pv.append_ledger({'type': 'file', 'name': 'a_m34_01.jpg', 'md5': 'y', 'status': 'ok'}, led)
    pv.append_ledger({'type': 'video', 'name': 'a_video_01.mp4', 'md5': 'x', 'status': 'ok'}, led)
    assert list(pv.uploaded_videos(led)) == ['a_video_01.mp4']


def test_add_video_published_items_and_plan(tmp_path):
    av = _load_script('add_video')
    led = tmp_path / 'pub.jsonl'
    lines = [{'product': 'A品', 'status': 'submitting'}, {'product': 'A品', 'status': 'published', 'item_id': '11'},
             {'product': 'A品', 'status': 'done', 'item_id': '11'},
             {'product': 'B品', 'status': 'done', 'item_id': '22'}, {'product': 'B品', 'status': 'unknown'},
             {'product': 'C品', 'status': 'fail_verify', 'item_id': '33'},
             {'product': 'N品', 'status': 'done', 'item_id': '44'}]
    led.write_text('\n'.join(json.dumps(x, ensure_ascii=False) for x in lines), encoding='utf-8')
    items = av.published_items(led)
    assert items == {'A品': '11', 'N品': '44'}          # B 最新是 unknown、C 没 done → 都不碰
    _ok_folder(tmp_path, 'A品', '1', 'qa1p')
    _folder(tmp_path, 'N品', '4')
    p = av.plan(items, {}, material=tmp_path)
    assert [x['product'] for x in p['todo']] == ['A品'] and [x['product'] for x in p['none']] == ['N品']
    p2 = av.plan(items, {'A品': {'status': 'done', 'item_id': '11'}}, material=tmp_path)
    assert [x['product'] for x in p2['done']] == ['A品'] and not p2['todo']
    with pytest.raises(SystemExit):
        av.plan(items, {}, only=['品'], material=tmp_path)    # 片段不唯一


def test_scan_products_skips_blocked_video(tmp_path):
    from task_runner.executors.taobao_list_real import video_skip_reason
    ok = _ok_folder(tmp_path, 'A品', '1', 'qa1p')
    info = json.loads((ok / '商品信息.json').read_text(encoding='utf-8'))
    assert video_skip_reason(ok, info) == ''
    (ok / '视频.mp4').unlink()
    why = video_skip_reason(ok, info)
    assert '整个链接不发' in why and '没有视频.mp4' in why
    assert video_skip_reason(_folder(tmp_path, 'N品', '4'), {'product_id': '4'}) == ''
