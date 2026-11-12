"""taobao_list 真实执行器测试（docs/software-autolist.md 工作包）。

覆盖纯逻辑部分（浏览器流程需真实店铺，不进单测）：
- 类目矩阵：build_leaf_map 变体判定 / match_category 叶子与模糊回退 / inject_required_defaults 候选首选注入
- scan_products：批量根 / 单品根 / products 过滤 / 坏文件夹 skipped / 空根报错
- prune_volatile_checkpoints：冷启动只作废「未提交商品」的浏览器态步（open/fill），
  已提交（autofix_submit 检查点）商品的步与失败标记保留；同进程重放（scratch）不再清
- run_real_pipeline 输入校验：material_root 缺失/不存在 → 立即失败（不触浏览器）
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from task_runner.executors.taobao_list_real import (
    SEQ_STRIDE,
    SUB_FAIL,
    SUB_FILL,
    SUB_OPEN,
    SUB_SKU,
    SUB_SUBMIT,
    build_leaf_map,
    diff_sku_rows,
    inject_required_defaults,
    ledger_append,
    ledger_key,
    ledger_load,
    ledger_path,
    ledger_seed_plan,
    match_category,
    prune_volatile_checkpoints,
    run_real_pipeline,
    scan_products,
    truncate_width,
)
from task_runner.state import append_checkpoint

# 迷你矩阵：套装=C 变体（kb_leaf 命中）+ 品牌必填；连衣裙=A/B + 必填候选
MATRIX = {
    'categories': {
        '套装': {
            'kb_leaf': '时尚套装', 'kb_matched': True, 'sku_variant_live': 'C-创建规格抽屉',
            'brand_required_page': True,
            'required_fields': [
                {'label': '上市年份季节', 'control': 'select', 'mode': 'single',
                 'candidates': [{'disabled': False, 'label': '2025年春季', 'value': '2025年春季'},
                                {'disabled': True, 'label': '禁用项', 'value': 'x'}]},
                {'label': '适用季节', 'control': 'select', 'mode': 'single', 'candidates': []},
            ],
        },
        '连衣裙': {
            'kb_leaf': '连衣裙', 'kb_matched': True, 'sku_variant_live': 'A-行内',
            'required_fields': [
                {'label': '面料', 'control': 'select', 'mode': 'single',
                 'candidates': [{'disabled': False, 'label': '醋酸纤维', 'value': '醋酸纤维'}]},
            ],
        },
    }
}


def _product_info(title='测试连衣裙', category_path='女装->连衣裙', skus=1) -> dict:
    return {
        'product_id': '1', 'title': title, 'category_path': category_path,
        'brand': '', 'price': '199', 'material': '', 'attributes': '面料：醋酸纤维',
        'shipping_from': '浙江/湖州',
        'skus': [{'color': '米白', 'spec': '颜色分类:米白;尺码:M', 'price': '199',
                  'stock': '50', 'code': 'p001', 'sku_img': ''}] * skus,
    }


@pytest.fixture
def material_root(tmp_path: Path) -> Path:
    root = tmp_path / '素材412'
    for name, cat in (('青丘', '女装->连衣裙'), ('套装A', '女装->时尚套装')):
        d = root / name
        (d / '主图3x4').mkdir(parents=True)
        (d / '主图1x1').mkdir()
        (d / '主图3x4' / '01.jpg').write_bytes(b'fake-jpg')
        (d / '商品信息.json').write_text(
            json.dumps(_product_info(title=name, category_path=cat), ensure_ascii=False),
            encoding='utf-8')
    (root / '杂物').mkdir()  # 无 商品信息.json → skipped
    return root


# ── 矩阵 ─────────────────────────────────────────────────────────────────

def test_build_leaf_map_variants():
    m = build_leaf_map(MATRIX)
    assert m['时尚套装'] == ('C', True)   # kb_leaf 优先 + sku_variant_live C 前缀 + 品牌必填
    assert m['连衣裙'] == ('AB', False)


def test_match_category_leaf_then_fuzzy():
    assert match_category({'category_path': '女装->连衣裙', 'title': 'x'}, MATRIX) is MATRIX['categories']['连衣裙']
    # 叶子名不在键集（kb_leaf 差异）→ 标题/路径包含类目名回退
    assert match_category({'category_path': '女装/女士精品', 'title': '轻奢套装女秋冬'}, MATRIX) \
        is MATRIX['categories']['套装']
    assert match_category({'category_path': '', 'title': '无关'}, MATRIX) is None


def test_inject_required_defaults_first_enabled_candidate():
    attrs = {'面料': '醋酸纤维'}  # 已覆盖的不动
    inject_required_defaults(attrs, MATRIX['categories']['连衣裙'])
    assert attrs == {'面料': '醋酸纤维'}  # 面料已覆盖 → 不注入

    attrs2 = inject_required_defaults({}, MATRIX['categories']['套装'])
    assert attrs2 == {'上市年份季节': '2025年春季'}  # 跳过 disabled 候选；无候选字段不注入
    assert inject_required_defaults({}, None) == {}


# ── 素材扫描 ──────────────────────────────────────────────────────────────

def test_scan_products_batch_root(material_root: Path):
    out = scan_products(material_root, None, MATRIX)
    names = {p['name']: p for p in out['products']}
    assert set(names) == {'青丘', '套装A'}
    assert names['青丘']['variant'] == 'AB'
    assert names['套装A']['variant'] == 'C'
    assert names['套装A']['brand_required'] is True
    assert names['青丘']['sku_count'] == 1
    assert names['青丘']['img34_count'] == 1
    assert out['skipped'] == [{'folder': '杂物', 'reason': '缺少 商品信息.json'}]


def test_scan_products_single_root_and_filter(material_root: Path):
    # 单品根：根自身含 商品信息.json
    single = scan_products(material_root / '青丘', None, MATRIX)
    assert len(single['products']) == 1
    # 过滤：名字互为包含（空格不敏感）
    assert [p['name'] for p in scan_products(material_root, ['套装'], MATRIX)['products']] == ['套装A']


def test_scan_products_errors(tmp_path: Path):
    with pytest.raises(RuntimeError, match='不存在'):
        scan_products(tmp_path / 'nope', None, MATRIX)
    empty = tmp_path / 'empty'
    empty.mkdir()
    with pytest.raises(RuntimeError, match='没有可用商品'):
        scan_products(empty, None, MATRIX)


# ── 冷启动检查点整理 ─────────────────────────────────────────────────────

def _cp(ctx_path: Path, seq: int, key: str, detail=None) -> None:
    append_checkpoint(ctx_path, {'seq': seq, 'key': key,
                                 'state_json': json.dumps({'detail': detail or {}}, ensure_ascii=False)})


async def test_prune_volatile_checkpoints(fake_ctx):
    p = fake_ctx.checkpoints_path
    _cp(p, 101, 'open_publish'); _cp(p, 102, 'fill_form')
    _cp(p, 103, 'autofix_submit', {'item_id': '109'}); _cp(p, 104, 'sku_fill')
    _cp(p, 201, 'open_publish'); _cp(p, 202, 'fill_form')      # 商品2：未提交 → 作废
    _cp(p, 299, 'product_failed')                              # 失败标记 → 保留
    fake_ctx._checkpoints = None  # 强制重读文件

    dropped = prune_volatile_checkpoints(fake_ctx)
    assert dropped == 2
    remaining = {(cp['seq'], cp['key']) for cp in fake_ctx.checkpoints}
    # 商品1 全保留（有 item_id：重启后凭 104/103 直跳 sku 链）；商品2 只剩失败标记
    assert remaining == {(101, 'open_publish'), (102, 'fill_form'), (103, 'autofix_submit'),
                         (104, 'sku_fill'), (299, 'product_failed')}
    # 同进程重放（attention resume）不清：scratch 标记生效
    _cp(p, 202, 'fill_form')
    fake_ctx._checkpoints = None
    assert prune_volatile_checkpoints(fake_ctx) == 0
    assert any(cp['seq'] == 202 for cp in fake_ctx.checkpoints)


async def test_prune_volatile_checkpoints_cold_start_only_once(fake_ctx):
    p = fake_ctx.checkpoints_path
    _cp(p, 101, 'open_publish')
    fake_ctx._checkpoints = None
    assert prune_volatile_checkpoints(fake_ctx) == 1
    assert fake_ctx.checkpoints == []  # 内存清空；文件仍保留（审计）


# ── 分发与输入校验 ────────────────────────────────────────────────────────



async def test_run_real_pipeline_validates_material_root(fake_ctx, tmp_path):
    fake_ctx.inputs = {'real': True}  # 缺 material_root
    with pytest.raises(RuntimeError, match='material_root'):
        await run_real_pipeline(None, fake_ctx)  # 输入校验先于用执行器
    fake_ctx.inputs = {'real': True, 'material_root': str(tmp_path / 'nope')}
    with pytest.raises(RuntimeError, match='不存在'):
        await run_real_pipeline(None, fake_ctx)  # 输入校验先于用执行器


async def test_run_real_pipeline_requires_matrix(fake_ctx, tmp_path, monkeypatch):
    """矩阵文件缺失 → 明确报错（不做静默降级，缺类目信息会错填变体）。"""
    fake_ctx.inputs = {'real': True, 'material_root': str(tmp_path),
                       'matrix_path': str(tmp_path / 'no_matrix.json')}
    with pytest.raises(Exception):
        await run_real_pipeline(None, fake_ctx)  # 输入校验先于用执行器


# ── 发布台账（跨任务幂等） ────────────────────────────────────────────────

async def test_ledger_roundtrip_and_plans(fake_ctx, tmp_path):
    p = tmp_path / 'taobao-list-ledger.jsonl'
    key = ledger_key(Path('/m/素材412'), '青丘')
    ledger_append(p, key, item_id='109')          # published 事件
    ledger_append(p, key, item_id='109', sku_done=True)  # sku 完成事件
    ledger_append(p, '别的键', item_id='1')       # 另一商品
    p.write_text(p.read_text(encoding='utf-8') + '{broken\n', encoding='utf-8')  # 半行容忍

    done = ledger_load(p)
    assert done[key] == {'key': key, 'item_id': '109', 'sku_done': True}
    assert ledger_seed_plan(done[key]) == 'full'                       # 已发布+SKU → 全跳
    assert ledger_seed_plan({'item_id': '109'}) == 'sku_only'          # 已发布未补 SKU
    assert ledger_seed_plan({}) is None and ledger_seed_plan(None) is None
    assert ledger_path(fake_ctx).name == 'taobao-list-ledger.jsonl'
    assert ledger_path(fake_ctx).parent == fake_ctx.checkpoints_path.parent.parent.parent


def test_ledger_missing_file_empty(tmp_path):
    assert ledger_load(tmp_path / 'nope.jsonl') == {}


def test_step_seq_layout():
    """步骤号布局合同（doc：seq=商品序号*100+步号；+99 失败标记）。"""
    assert (SUB_OPEN, SUB_FILL, SUB_SUBMIT, SUB_SKU, SUB_FAIL) == (1, 2, 3, 4, 99)
    assert SEQ_STRIDE == 100


def test_truncate_width():
    """导购标题宽度截断（汉字 2 / 半角 1，平台 30 字符=15 汉字上限）。"""
    assert truncate_width('豹纹羊毛半裙女秋冬新款显瘦裙子', 30) == '豹纹羊毛半裙女秋冬新款显瘦裙子'  # 14 汉字=28
    assert truncate_width('豹纹羊毛半裙女秋冬新款显瘦裙子啊', 30) == '豹纹羊毛半裙女秋冬新款显瘦裙子'  # 15 汉字超 30 截断
    assert truncate_width('abc', 30) == 'abc'
    assert truncate_width('', 30) == ''


# ── 2026-11-07 P0：防重复发布 / SKU 表逐行比对 ─────────────────────────────

def test_ledger_unknown_blocks_republish(tmp_path):
    """已点提交但结果不明 → 'unknown'（跳过该品，禁止自动重发）；对账后放行。"""
    p = tmp_path / 'taobao-list-ledger.jsonl'
    key = ledger_key(Path('/m/素材412'), '青丘')
    ledger_append(p, key, status='submitting')
    assert ledger_seed_plan(ledger_load(p)[key]) == 'unknown'
    ledger_append(p, key, status='unknown', error='提交后 90s 无结果')
    assert ledger_seed_plan(ledger_load(p)[key]) == 'unknown'
    ledger_append(p, key, status='reconciled_absent')        # 对账：仓库里没有 → 允许重发
    assert ledger_seed_plan(ledger_load(p)[key]) is None
    ledger_append(p, key, status='fail', error='预检缺')      # 未点提交的失败可重试
    assert ledger_seed_plan(ledger_load(p)[key]) is None


def test_ledger_unknown_then_item_id_resolves(tmp_path):
    p = tmp_path / 'l.jsonl'
    ledger_append(p, 'k', status='submitting')
    ledger_append(p, 'k', item_id='109', status='published')
    assert ledger_seed_plan(ledger_load(p)['k']) == 'sku_only'


def test_diff_sku_rows_exact_match_dedupes_scroll_reads():
    data = {('黑', 'S'): ('2', 'A1'), ('黑', 'M'): ('0', 'A2')}
    rows = [{'c': '黑', 's': 'S', 'qty': '2', 'code': 'A1'},
            {'c': '黑', 's': 'M', 'qty': '0', 'code': 'A2'}] * 5   # 滚动 5 步重复读到
    d = diff_sku_rows(rows, data)
    assert d == {'ok': 2, 'bad': [], 'miss': [], 'extra': []}


def test_diff_sku_rows_bad_miss_extra():
    data = {('黑', 'S'): ('2', 'A1'), ('黑', 'M'): ('3', 'A2'), ('白', 'S'): ('1', 'B1')}
    rows = [{'c': '黑', 's': 'S', 'qty': '2', 'code': 'A1'},
            {'c': '黑', 's': 'M', 'qty': '', 'code': 'A2'},      # 库存空 → bad
            {'c': '灰', 's': 'S', 'qty': '5', 'code': 'X'},      # 源数据没有 → extra
            {'c': '', 's': '', 'qty': '?', 'code': '?'}]          # 非 SKU 行，不算 extra
    d = diff_sku_rows(rows, data)
    assert d['ok'] == 1
    assert d['bad'] == ['黑|M']
    assert d['miss'] == ['白|S']
    assert d['extra'] == ['灰|S']



# ── A.6 填写规则（2026-11-07）─────────────────────────────────────────────────
from task_runner.executors.taobao_list_real import (  # noqa: E402
    DEFAULT_REGION,
    expected_image_count,
    parse_attrs,
    parse_region,
    parse_sku_prices,
    parse_tag_price,
    same_price,
    sku_stock_total,
)


def _skus_info(rows):
    return {'skus': [{'spec': f'颜色分类:{c};尺码:{s}', 'stock': st, 'code': cd, 'price': pr}
                     for c, s, st, cd, pr in rows]}


def test_parse_attrs_no_default_values_and_notes_derived_fabric():
    notes = []
    a = parse_attrs({'attributes': '风格：复古风，工艺：，材质成分：苎麻 100.0'}, notes)
    assert '适用性别' not in a          # 默认值表取消：信息表没有就不注入
    assert '工艺' not in a              # 空值不收
    assert a['面料'] == '苎麻'           # 推导保留……
    assert [(n['source'], n['field'], n['value']) for n in notes] == [('推导', '面料', '苎麻')]  # ……并登记


def test_inject_required_defaults_skips_placeholder_and_brand_and_notes():
    cat = {'required_fields': [
        {'label': '工艺', 'candidates': [{'label': '请选择'}, {'label': '暂不可选择'}, {'label': '印花'}]},
        {'label': '品牌', 'candidates': [{'label': '无品牌'}]},
    ]}
    notes = []
    attrs = inject_required_defaults({}, cat, notes)
    assert attrs == {'工艺': '印花'}     # 跳过占位项；品牌不走默认候选
    assert notes[0]['source'] == '默认规则' and notes[0]['field'] == '工艺'


def test_sku_prices_and_diff_checks_price_numerically():
    info = _skus_info([('黑', 'S', '2', 'A1', '457.41'), ('黑', 'M', '3', 'A2', '')])
    prices = parse_sku_prices(info)
    assert prices == {('黑', 'S'): '457.41'}   # 无价格的行不收
    data = {('黑', 'S'): ('2', 'A1', '457.41'), ('黑', 'M'): ('3', 'A2', '')}
    ok_rows = [{'c': '黑', 's': 'S', 'qty': '2', 'code': 'A1', 'price': '457.410'},
               {'c': '黑', 's': 'M', 'qty': '3', 'code': 'A2', 'price': '?'}]  # 源无价格 → 不比
    assert diff_sku_rows(ok_rows, data)['bad'] == []
    bad_rows = [dict(ok_rows[0], price='457.4'), ok_rows[1]]
    assert diff_sku_rows(bad_rows, data)['bad'] == ['黑|S']
    assert same_price('100', '100.00') and not same_price('?', '100') and not same_price('', '')


def test_sku_stock_total_sums_or_refuses():
    assert sku_stock_total(_skus_info([('黑', 'S', '2', 'A', ''), ('黑', 'M', '7', 'B', '')])) == 9
    assert sku_stock_total(_skus_info([('黑', 'S', '2', 'A', ''), ('黑', 'M', '', 'B', '')])) is None
    assert sku_stock_total({'skus': []}) is None   # 不再写死 100


def test_parse_tag_price_and_region():
    assert parse_tag_price('1099元') == '1099'
    assert parse_tag_price('¥1099.50') == '1099.5'
    assert parse_tag_price('约1000') is None and parse_tag_price('') is None
    assert parse_region('浙江/嘉兴') == ('浙江', '嘉兴')
    assert parse_region('') == DEFAULT_REGION == ('浙江', '湖州')


def test_expected_image_count_uses_collected_record():
    assert expected_image_count({'image_expect': {'m34': 4}}, 'm34', 4, 5) == (4, True)   # 源头就 4 张
    assert expected_image_count({'image_expect': {'m34': 5}}, 'm34', 3, 5) == (5, True)   # 下载不全 → 应有 5
    assert expected_image_count({}, 'm34', 3, 5) == (3, False)                           # 旧素材：退用本地数
    assert expected_image_count({'image_expect': {'detail': 14}}, 'detail', 14) == (14, True)


# ── 图片唯一名：商家编码 + 图类 + 序号（2026-11-07）────────────────────────────
from task_runner.executors.taobao_list_real import (  # noqa: E402
    exact_title_pattern, image_code, image_name,
)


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


def _load_collector():
    import importlib.util
    path = Path(__file__).resolve().parents[3] / 'scripts' / 'collect_from_hlg.py'
    spec = importlib.util.spec_from_file_location('collect_from_hlg_t', path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)   # __main__ 守卫：导入不开跑采集
    return m


def test_collector_stores_merchant_code_and_flags_duplicate_heads():
    m = _load_collector()
    rows = [{'A': '1097487488073', 'F': ' HL260709001 HL260709002 ', 'I': '标题', 'AG': '颜色分类:黑;尺码:S',
             'AM': 'DB264q532045p14305'}]
    info, _ = m.build_product('1097487488073', rows)
    assert info['merchant_code'] == 'HL260709001 HL260709002'   # 存原值，首段由发布侧取
    assert image_code(info) == 'HL260709001'
    assert m.code_head('  ') == ''
    assert m.duplicate_code_heads({'1': 'q1p', '2': 'q2p q1p', '3': 'q1p q9p', '4': ''}) == {'q1p': ['1', '3']}


# ── SKU 大表虚拟滚动（2026-11-07 类 A：滚页面只见 17/56 行）──────────────────
import asyncio  # noqa: E402

from task_runner.executors.taobao_list_real import (  # noqa: E402
    ROWS_JS, TABLE_SCROLL_JS, SkuFiller,
)


class _VirtualTablePage:
    """假页面：SKU 行挂在内部滚动容器里，只渲染视口附近的行（同真实 .ver-scroll-wrap）。
    inner=False 时模拟小表：全量渲染、无内部滚动。"""

    def __init__(self, rows, inner=True, row_h=61, client_h=592, overscan=1):
        self.rows, self.inner = rows, inner
        self.row_h, self.client_h, self.overscan = row_h, client_h, overscan
        self.top = 0
        self.sh = len(rows) * row_h

    def mounted(self):
        if not self.inner:
            return list(self.rows)
        first = max(0, self.top // self.row_h - self.overscan)
        last = min(len(self.rows), (self.top + self.client_h) // self.row_h + 1 + self.overscan)
        return self.rows[first:last]

    async def evaluate(self, js, arg=None):
        if js == TABLE_SCROLL_JS:
            if not self.inner:
                return {'inner': False}
            op, val = arg
            before = self.top
            if op == 'top':
                self.top = 0
            elif op == 'next':
                self.top = before + max(40, int(self.client_h * 0.8))
            elif op == 'set':
                self.top = val
            self.top = max(0, min(self.top, self.sh - self.client_h))
            return {'inner': True, 'moved': self.top != before, 'top': self.top}
        if js == ROWS_JS:
            return [dict(r) for r in self.mounted()]
        if 'innerHeight' in js:   # 页面到底判定：小表一屏即到底
            return True
        return None


def _big_table(tmp_path, n_colors=14, sizes=('S', 'M', 'L', 'XL')):
    skus = [{'color': f'色{i}', 'spec': f'颜色分类:色{i};尺码:{s}', 'price': '',
             'stock': '2', 'code': f'C{i}{s}'} for i in range(n_colors) for s in sizes]
    d = tmp_path / '大表品'
    d.mkdir()
    (d / '商品信息.json').write_text(json.dumps({'product_id': '9', 'title': '大表品', 'skus': skus},
                                                 ensure_ascii=False), encoding='utf-8')
    rows = [{'c': f'色{i}', 's': s, 'qty': '2', 'code': f'C{i}{s}', 'price': '?'}
            for i in range(n_colors) for s in sizes]
    return d, rows


def _filler(page, folder, tmp_path):
    sf = SkuFiller(page, folder, 'x', tmp_path / 'task', lambda m: None)
    return sf


def test_verify_all_scans_inner_container_to_see_every_row(tmp_path, monkeypatch):
    monkeypatch.setattr(asyncio, 'sleep', _no_sleep)
    folder, rows = _big_table(tmp_path)
    page = _VirtualTablePage(rows)
    assert len(page.mounted()) < 15            # 一屏只挂载十来行（真实页 17/56 的来源）
    ok, bad, miss = asyncio.run(_filler(page, folder, tmp_path).verify_all())
    assert (ok, bad, miss) == (56, [], 0)


def test_verify_all_small_table_falls_back_to_page_scroll(tmp_path, monkeypatch):
    monkeypatch.setattr(asyncio, 'sleep', _no_sleep)
    folder, rows = _big_table(tmp_path, n_colors=2)
    ok, bad, miss = asyncio.run(_filler(_VirtualTablePage(rows, inner=False), folder, tmp_path).verify_all())
    assert (ok, bad, miss) == (8, [], 0)


def test_scan_table_restores_scroll_when_visit_moves_container(tmp_path, monkeypatch):
    """visit 里 scrollIntoView 会挪容器；不恢复就会跳过中间的行。"""
    monkeypatch.setattr(asyncio, 'sleep', _no_sleep)
    folder, rows = _big_table(tmp_path)
    page = _VirtualTablePage(rows)
    sf = _filler(page, folder, tmp_path)
    seen = set()

    async def visit():
        seen.update((r['c'], r['s']) for r in page.mounted())
        page.top = page.sh - page.client_h       # 模拟聚焦末行把容器拖到底

    assert asyncio.run(sf._scan_table(visit)) is True
    assert len(seen) == 56


def test_verify_all_reports_wrong_rows_beyond_first_screen(tmp_path, monkeypatch):
    monkeypatch.setattr(asyncio, 'sleep', _no_sleep)
    folder, rows = _big_table(tmp_path)
    rows[50] = dict(rows[50], qty='9')           # 第 6 屏的错行，旧版滚页面看不到
    ok, bad, miss = asyncio.run(_filler(_VirtualTablePage(rows), folder, tmp_path).verify_all())
    assert (ok, miss) == (55, 0) and bad == ['色12|L']


_real_sleep = asyncio.sleep


async def _no_sleep(*_a, **_k):
    await _real_sleep(0)


def test_fill_rows_reaches_rows_beyond_first_screen(tmp_path, monkeypatch):
    """旧版 fill_rows 滚页面，屏外行从未挂载 → 根本没填。"""
    from task_runner.executors.taobao_list_real import FOCUS_JS
    monkeypatch.setattr(asyncio, 'sleep', _no_sleep)
    folder, rows = _big_table(tmp_path)
    blank = [dict(r, qty='', code='') for r in rows]
    page = _VirtualTablePage(blank)
    focused = set()
    base_eval = page.evaluate

    async def evaluate(js, arg=None):
        if js == FOCUS_JS:
            hit = any(r['c'] == arg['color'] and r['s'] == arg['size'] for r in page.mounted())
            if hit:
                focused.add((arg['color'], arg['size']))
            return hit
        return await base_eval(js, arg)

    class _KB:
        async def type(self, *_a, **_k): pass
        async def press(self, *_a, **_k): pass

    page.evaluate, page.keyboard = evaluate, _KB()
    asyncio.run(_filler(page, folder, tmp_path).fill_rows())
    assert len(focused) == 56


# ── 品牌兜底（2026-11-07：皮衣 50008904 搜不到 HERLAND、也没有「其他」→ 选「无品牌/无注册商标」）──
import re as _re  # noqa: E402

import task_runner.executors.taobao_list_real as _real_mod  # noqa: E402
from task_runner.executors.taobao_list_real import (  # noqa: E402
    BRAND_NO_BRAND, FIND_CTRL, RealPublisher,
)


class _BrandPage:
    """假页面：品牌下拉按搜索词返回选项（late=前几次查询还没回来，模拟远程搜索慢）。"""

    def __init__(self, results, late=0):
        self.results, self.late = results, late
        self.term, self.polls, self.val, self.clicked = None, 0, '请选择', []
        self.keyboard = self.mouse = self

    async def press(self, *_):
        pass

    async def click(self, *_):
        pass

    async def evaluate(self, js, arg=None):
        if js == FIND_CTRL:
            return {'x': 1, 'y': 1, 'val': self.val, 'kind': 'sel'}
        self.polls += 1
        opts = [] if self.polls <= self.late else self.results.get(self.term, [])
        hit = next((o for o in opts if (o == arg['pattern'] if arg['exact']
                                        else _re.search(arg['pattern'], o))), None)
        if hit:
            self.clicked.append(hit)
            self.val = hit
        return hit


def _brand_pub(page):
    pub = object.__new__(RealPublisher)
    pub.page, pub.notes, pub._log = page, [], lambda *_: None

    async def search(term):
        page.term, page.polls = term, 0
    pub._popup_search = search
    return pub


@pytest.fixture
def _fast_brand(monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr(_real_mod.asyncio, 'sleep', lambda *_: real_sleep(0))
    monkeypatch.setattr(_real_mod, 'BRAND_SEARCH_WAIT', 0.05)


async def test_brand_falls_back_to_no_brand_when_no_qita(_fast_brand):
    page = _BrandPage({'HERLAND': [], '她地': ['她池', '与她', '她图'],
                       '其他': ['Tagkita/她及其他', 'qiuqiugg/其他秋哥'],
                       '无品牌': ['无品牌', BRAND_NO_BRAND]})
    pub = _brand_pub(page)
    r = await pub.fill_brand()
    assert r == {'brand': BRAND_NO_BRAND, 'row': True, 'fallback': True}
    assert page.clicked == [BRAND_NO_BRAND]          # 没误点「…其他」类别家品牌
    assert [n['field'] for n in pub.notes] == ['品牌'] and BRAND_NO_BRAND in pub.notes[0]['value']


async def test_brand_prefers_qita_over_no_brand(_fast_brand):
    page = _BrandPage({'其他': ['其他'], '无品牌': [BRAND_NO_BRAND]})
    r = await _brand_pub(page).fill_brand()
    assert r['brand'] == '其他' and r['fallback'] is True


async def test_brand_primary_waits_for_slow_remote_search(_fast_brand, monkeypatch):
    monkeypatch.setattr(_real_mod, 'BRAND_SEARCH_WAIT', 5)
    page = _BrandPage({'HERLAND': ['HERLAND/她地']}, late=2)   # 前两次查还没结果
    r = await _brand_pub(page).fill_brand()
    assert r == {'brand': 'HERLAND/她地', 'row': True, 'fallback': False}


async def test_brand_ignores_lookalike_brands(_fast_brand):
    page = _BrandPage({'HERLAND': ['HERLANDxx'], '她地': ['她地生活'], '无品牌': [BRAND_NO_BRAND]})
    r = await _brand_pub(page).fill_brand()
    assert r['brand'] == BRAND_NO_BRAND and page.clicked == [BRAND_NO_BRAND]


async def test_brand_nothing_selectable_reports_not_set(_fast_brand):
    r = await _brand_pub(_BrandPage({})).fill_brand()
    assert r['error'] == 'not-set'


# ── 发货地（2026-11-07：必须设置并回读；不设 = 默认 浙江/湖州，不再「保持店铺默认」）──
def test_region_matches_requires_both_prov_and_city():
    from task_runner.executors.taobao_list_real import region_matches
    assert region_matches('浙江 / 湖州', '浙江', '湖州')
    assert not region_matches('安徽 / 合肥', '浙江', '湖州')     # 店铺默认值，旧代码一直停在这
    assert not region_matches('浙江 / 杭州', '浙江', '湖州')
    assert not region_matches(None, '浙江', '湖州')


def test_publisher_region_defaults_to_setting_not_shop_default(tmp_path):
    from task_runner.executors.taobao_list_real import DEFAULT_REGION, RealPublisher
    d = tmp_path / '品'
    d.mkdir()
    (d / '商品信息.json').write_text(json.dumps({'product_id': '1', 'skus': []}), encoding='utf-8')
    pub = RealPublisher(None, d, tmp_path, lambda *_: None)
    assert pub.region == DEFAULT_REGION == ('浙江', '湖州')
    assert RealPublisher(None, d, tmp_path, lambda *_: None, region=('浙江', '嘉兴')).region == ('浙江', '嘉兴')


# 2026-11-09：属性值带斜杠（「亮丝/亮片」「其他/other」）时旧读法取到属性框 → 只在「单一发货地」附近找
def test_region_lookup_anchored_to_single_origin_radio():
    from task_runner.executors import taobao_list_real as real
    js = real.FIND_REGION_JS
    assert '单一发货地' in js and 'DOCUMENT_POSITION_FOLLOWING' in js
    assert "includes('/')" not in js                  # 不再靠「文字带 /」认发货地
    assert real.READ_REGION_JS is js and real.REGION_TRIGGER == '[data-yd-region]'


async def test_select_region_refuses_when_logistics_select_not_found(tmp_path):
    from task_runner.executors.taobao_list_real import RealPublisher

    class _Page:
        async def evaluate(self, js, *a):
            return None                                   # 找不到单一发货地 → 不去点别的下拉框

        def locator(self, *_a, **_k):
            raise AssertionError('不该去点任何下拉框')
    d = tmp_path / '品'
    d.mkdir()
    (d / '商品信息.json').write_text(json.dumps({'product_id': '1', 'skus': []}), encoding='utf-8')
    pub = RealPublisher(_Page(), d, tmp_path, lambda *_: None)
    with pytest.raises(RuntimeError, match='没找到物流区的发货地选择框'):
        await pub._select_region('浙江', '湖州')


class _Frame:
    def __init__(self, hit=None, boom=False):
        self.hit, self.boom = hit, boom

    async def evaluate(self, js, *a):
        if self.boom:
            raise RuntimeError('Frame was detached')
        return self.hit


class _ShotPage:
    def __init__(self, frames):
        self.frames, self.shots = frames, []

    async def screenshot(self, path):
        self.shots.append(path)


async def test_risk_widget_visible_checks_every_frame():
    from task_runner.executors.taobao_list_real import risk_widget_visible
    assert await risk_widget_visible(_ShotPage([_Frame(), _Frame(boom=True)])) is None
    assert await risk_widget_visible(_ShotPage([_Frame(), _Frame(boom=True),
                                                _Frame('.J_MIDDLEWARE_FRAME_WIDGET')])) == '.J_MIDDLEWARE_FRAME_WIDGET'


async def test_pick_failed_screenshots_and_stops_on_risk_widget(tmp_path):
    from task_runner.executor_base import AttentionRequired
    from task_runner.executors.taobao_list_real import RealPublisher
    d = tmp_path / '品'
    d.mkdir()
    (d / '商品信息.json').write_text(json.dumps({'product_id': '1', 'skus': []}), encoding='utf-8')
    plain = _ShotPage([_Frame()])
    pub = RealPublisher(plain, d, tmp_path, lambda *_: None)
    assert await pub._pick_failed('1:1主图', '第 2 槽选择器未开') is None      # 没风控层 → 调用方按普通失败抛
    assert plain.shots and plain.shots[0].endswith('pick_fail_11主图.png')
    risky = _ShotPage([_Frame(), _Frame('#nc_wrapper')])
    pub = RealPublisher(risky, d, tmp_path, lambda *_: None)
    with pytest.raises(AttentionRequired) as ei:
        await pub._pick_failed('1:1主图', '第 4 槽点图')
    assert ei.value.kind == 'captcha' and '不要绕过' in ei.value.detail and risky.shots


# ── 必填属性补填（2026-11-07：编辑补齐把已填多选点掉 → 保存报必填）──────────────
def test_required_fields_from_errors():
    from task_runner.executors.taobao_list_real import required_fields_from_errors
    lines = ['适用人群为必填项，不能为空', '必填项品牌不能为空', '麻色 - 2XL：裤长不能为空。',
             '适用人群为必填项，不能为空', '面料为必填项，不能为空']
    assert required_fields_from_errors(lines) == ['适用人群', '品牌', '面料']


def test_resolve_key_never_maps_to_a_different_row(tmp_path):
    """2026-11-09 石矶：「面料工艺」被子串匹配成「面料」→ 补填改错行、面料工艺一直空。"""
    from task_runner.executors.taobao_list_real import RealPublisher
    d = tmp_path / '品'
    d.mkdir()
    (d / '商品信息.json').write_text(json.dumps({'product_id': '1', 'skus': [],
        'attributes': '面料：桑蚕丝，面料工艺：烧花，款式：A字，腰型：高腰，版型：宽松'}), encoding='utf-8')
    pub = RealPublisher(None, d, tmp_path, lambda *_: None)
    assert pub.resolve_key('面料工艺') == '面料工艺'
    assert pub.resolve_key('*款式细节') == '款式细节'          # 信息表没有 → 用页面标签本身，不借「款式」
    assert pub.resolve_key('腰型设计') == '腰型设计'
    assert pub.resolve_key('版型') == '版型'                   # 精确优先于别名表（版型分类）
    assert pub.resolve_key('领口设计') == '领型设计'           # 别名表照旧


async def test_fix_required_fields_fabric_craft_picks_first_on_its_own_row(tmp_path, monkeypatch):
    import task_runner.executors.taobao_list_real as real
    d = tmp_path / '品'
    d.mkdir()
    (d / '商品信息.json').write_text(json.dumps({'product_id': '1', 'skus': [],
        'attributes': '面料：桑蚕丝，面料工艺：烧花'}), encoding='utf-8')
    pub = real.RealPublisher(None, d, tmp_path, lambda *_: None)
    calls = []

    async def fill_attr(key, want):
        calls.append(('fill', key, want))
        return False                                    # 「烧花」不是本类目选项

    async def pick_first_option(key):
        calls.append(('first', key))
        return '丝光'

    async def nap(*_a, **_k):
        return None
    pub.fill_attr, pub.pick_first_option = fill_attr, pick_first_option
    monkeypatch.setattr(real.asyncio, 'sleep', nap)
    await pub.fix_required_fields(['面料工艺'])
    assert calls == [('fill', '面料工艺', '烧花'), ('first', '面料工艺')]     # 不碰「面料」行
    note = next(n for n in pub.notes if n['field'] == '面料工艺')
    assert note['value'] == '丝光' and '烧花' in note['detail']


def test_fix_required_fields_uses_sheet_value_then_first_option(tmp_path):
    import asyncio as _a
    from task_runner.executors.taobao_list_real import RealPublisher
    d = tmp_path / '品'
    d.mkdir()
    (d / '商品信息.json').write_text(json.dumps({'product_id': '1', 'skus': [],
                                                'attributes': '适用人群：女士、通用，面料：火星纤维'}), encoding='utf-8')
    pub = RealPublisher(None, d, tmp_path, lambda *_: None)
    calls = []

    async def fill_attr(key, want):
        calls.append(('fill', key, want))
        return True if key == '适用人群' else '请选择'      # 面料：信息表值页面没有

    async def pick_first_option(key):
        calls.append(('first', key))
        return '棉'

    async def nap(*_a2, **_k):
        return None
    pub.fill_attr, pub.pick_first_option = fill_attr, pick_first_option
    import task_runner.executors.taobao_list_real as real
    orig = real.asyncio.sleep
    real.asyncio.sleep = nap
    try:
        _a.run(pub.fix_required_fields(['适用人群', '面料', '适用场景']))
    finally:
        real.asyncio.sleep = orig
    assert ('fill', '适用人群', '女士、通用') in calls and ('first', '适用人群') not in calls
    assert ('fill', '面料', '火星纤维') in calls and ('first', '面料') in calls
    assert ('first', '适用场景') in calls                     # 信息表没有 → 直接选第一个
    fields = {n['field']: n for n in pub.notes if n['source'] == '默认规则'}
    assert '面料' in fields and '适用场景' in fields and '适用人群' not in fields


# ── 编辑补齐 1:1 主图（2026-11-07：旧实现直接点「从3:4主图裁剪」把 1:1 原图换掉）──────────
def test_plan_11_images():
    from task_runner.executors.taobao_list_real import plan_11_images
    real = '//img.alicdn.com/imgextra/i1/1/O1CN01x_!!1.jpg'
    crop = '//img.alicdn.com/imgextra/i1/1/O1CN01x~crop,0,150,900,900~_!!1.jpg'
    assert plan_11_images([real] * 5, True, 5) == 'skip'           # 已是原图且够数：不动
    assert plan_11_images([crop] * 5, True, 5) == 'replace'        # 裁剪图 + 有素材：清空重填
    assert plan_11_images([real, crop], True, 5) == 'replace'
    assert plan_11_images([], True, 5) == 'fill'
    assert plan_11_images(None, True, 5) == 'fill'
    assert plan_11_images([real, None], True, 5) == 'fill'         # 续填
    assert plan_11_images([], False, 0) == 'crop'                  # 没素材才裁剪
    assert plan_11_images([crop] * 5, False, 0) == 'skip'          # 没素材时裁剪图就是对的


def test_plan_long_image():
    from task_runner.executors.taobao_list_real import plan_long_image
    assert plan_long_image(None, True) == 'absent'                 # 页面没这张卡
    assert plan_long_image(['https://x/a.jpg'], True) == 'skip'    # 已有长图不动
    assert plan_long_image([None], True) == 'fill'                 # 空卡 + 有竖图 → 补
    assert plan_long_image([], True) == 'fill'
    assert plan_long_image([None], False) == 'missing'             # 没竖图素材


def test_instrument_timings_records_steps_and_sleep():
    import asyncio
    from task_runner.executors import taobao_list_real as m

    class Dummy:
        def __init__(self):
            self.lines = []
            self._log = self.lines.append

        async def inner(self):
            await m._sleep(0.01)

        async def outer(self):
            await self.inner()
            await m._sleep(0.02)

        async def boom(self):
            raise ValueError('x')

    m.instrument_timings(Dummy, ['outer', 'inner', 'boom'])
    d = Dummy()
    asyncio.run(d.outer())
    try:
        asyncio.run(d.boom())
    except ValueError:
        pass
    steps = {t['step']: t for t in d.timings}
    assert steps['inner']['depth'] == 1 and steps['outer']['depth'] == 0
    assert steps['outer']['sleep'] >= 0.0 and steps['boom']['ok'] is False
    s = m.timing_summary(d.timings)
    assert [x[0] for x in s['steps']] == ['outer', 'boom'] and s['steps'][1][-1] == 'fail'
    assert s['sub'][0][0] == 'inner'
    assert any('[计时] outer' in line for line in d.lines)


def test_no_mac_only_select_all():
    from pathlib import Path
    import task_runner.executors.taobao_list_real as m
    assert "'Meta+a'" not in Path(m.__file__).read_text(encoding='utf-8')


# ── SKU 参数列：空格/被商家编码污染的格（2026-11-08 3M棉裤实测）────────────────
def _sku_filler(tmp_path):
    from task_runner.executors.taobao_list_real import SkuFiller
    (tmp_path / '商品信息.json').write_text(json.dumps({'skus': [
        {'spec': '颜色分类:藏青色;尺码:XS', 'stock': '3', 'code': 'DB262q530883p20722', 'price': '704.71'},
        {'spec': '颜色分类:藏青色;尺码:S', 'stock': '2', 'code': 'DB262q530883p20723', 'price': '704.71'},
    ]}, ensure_ascii=False), encoding='utf-8')
    return SkuFiller(None, tmp_path, '1', tmp_path, lambda m: None)


def test_param_cell_polluted_by_merchant_code(tmp_path):
    sf = _sku_filler(tmp_path)
    assert sf._polluted('DB262q530883p20722')
    assert sf._polluted('DB262q530883p207')       # 读值截 16 字
    assert not sf._polluted('七分裤') and not sf._polluted('')
    cols = [('厚薄', 6, True), ('裤长', 8, True)]
    seen = {('藏青色', 'XS'): ['常规', 'DB262q530883p20722'], ('藏青色', 'S'): ['请选择', '长裤']}
    assert sf._empties(cols, seen) == [(('藏青色', 'XS'), '裤长', 8), (('藏青色', 'S'), '厚薄', 6)]


def test_sku_keys_ignore_spaces_in_source_colors(tmp_path):
    """信息表颜色带空格（孝利pro「蓝色 V领」）：页面读格子会去空白，键必须一致，否则整表 miss+extra。"""
    from task_runner.executors.taobao_list_real import SkuFiller
    (tmp_path / '商品信息.json').write_text(json.dumps({'skus': [
        {'spec': '颜色分类:蓝色 V领;尺码:XS', 'stock': '2', 'code': 'A1', 'price': '99'}]}, ensure_ascii=False),
        encoding='utf-8')
    sf = SkuFiller(None, tmp_path, '1', tmp_path, lambda m: None)
    assert sf.want_colors == ['蓝色 V领']                       # 打字仍用原名
    page_rows = [{'c': '蓝色V领', 's': 'XS', 'qty': '2', 'code': 'A1', 'price': '99'}]
    assert diff_sku_rows(page_rows, sf.data) == {'ok': 1, 'bad': [], 'miss': [], 'extra': []}


async def test_poll_returns_early_and_times_out(monkeypatch):
    """提速阶段 2 的轮询：条件满足立即返回；不满足等到上限后返回最后结果（不抛错，交调用方照旧处理）。"""
    from task_runner.executors import taobao_list_real as T
    slept = []

    async def fake_sleep(sec):
        slept.append(sec)
    monkeypatch.setattr(T, '_sleep', fake_sleep)
    calls = iter([0, 0, 'ok'])

    async def check():
        return next(calls)
    assert await T.poll(check, 5.0) == 'ok' and len(slept) == 2

    slept.clear()

    async def never():
        return None
    assert await T.poll(never, 1.0, 0.25) is None
    assert abs(sum(slept) - 1.0) < 1e-9


# ── 2026-11-09：尺寸表新模板 64 格，旧上限 60 → 每品残留 4 格，SKU 提交被拒 ─────────
class _SizeTablePage:
    """假尺寸表：rows×cols 个输入，empty 为空格集合；stuck 里的格子打不进值。"""

    def __init__(self, rows=8, cols=8, stuck=(), covered=(), popup_sticky=False, focus_ok=True, cover_by='SKU智能助手上线!'):
        self.empty = {(r, c) for r in range(rows) for c in range(cols)}
        self.stuck, self.cur, self.typed = set(stuck), None, []
        self.covered, self.popup, self.sticky, self.dismissed = set(covered), bool(covered), popup_sticky, 0
        self.clicks, self.focused, self.focus_ok, self.cover_by = [], [], focus_ok, cover_by
        outer = self

        class _Mouse:
            async def click(self, x, y):
                outer.cur = (int(y), int(x))
                outer.clicks.append(outer.cur)

        class _Kb:
            async def type(self, text, delay=0):
                outer.typed.append((outer.cur, text))
                if outer.cur not in outer.stuck:
                    outer.empty.discard(outer.cur)

            async def press(self, key):
                return None
        self.mouse, self.keyboard = _Mouse(), _Kb()

    async def evaluate(self, js, *args):
        if 'heightIdx, blanks' in js:
            return {'heightIdx': 1, 'blanks': [{'ri': r, 'ci': c} for r, c in sorted(self.empty)]}
        if '我知道了' in js:
            if self.popup:
                self.dismissed += 1
                if not self.sticky:
                    self.popup = False
                return ['SKU智能助手上线!']
            return []
        if 'res({ri' in js:
            if not self.empty:
                return None
            r, c = min(self.empty)
            cov = self.popup and (r, c) in self.covered
            return {'ri': r, 'ci': c, 'x': c, 'y': r, 'covered': cov, 'by': self.cover_by if cov else ''}
        if 'activeElement === inp' in js:          # FOCUS_CELL_JS：聚焦盖住的格（不点击）
            cell = tuple(args[0])
            self.focused.append(cell)
            if self.focus_ok:
                self.cur = cell
            return self.focus_ok
        if 'reduce((n, tr)' in js:
            return len(self.empty)
        if ".next-error').length" in js:
            return 0
        raise AssertionError(js[:60])

    async def screenshot(self, path):
        return None


def _size_sf(tmp_path, page):
    from task_runner.executors.taobao_list_real import SkuFiller
    d = tmp_path / '品'
    d.mkdir(exist_ok=True)
    (d / '商品信息.json').write_text(json.dumps({'product_id': '1', 'skus': []}), encoding='utf-8')
    return SkuFiller(page, d, '9', tmp_path, lambda *_: None)


async def test_size_table_fills_all_64_cells(tmp_path, monkeypatch):
    import task_runner.executors.taobao_list_real as real

    async def nap(*_a, **_k):
        return None
    monkeypatch.setattr(real, '_sleep', nap)
    page = _SizeTablePage(rows=8, cols=8)
    sf = _size_sf(tmp_path, page)
    r = await sf.fill_size_table()
    assert r['filled'] == 64 and r['blanks_left'] == 0 and not page.empty
    assert ((0, 0), '120') in page.typed and ((1, 1), '45') in page.typed   # 身高列 120+10n，其余 40+5n
    assert any(n['field'] == '尺寸表' and '64' in n['value'] for n in sf.notes)


async def test_size_table_stuck_cell_stops_before_submit(tmp_path, monkeypatch):
    import task_runner.executors.taobao_list_real as real

    async def nap(*_a, **_k):
        return None
    monkeypatch.setattr(real, '_sleep', nap)
    page = _SizeTablePage(rows=2, cols=4, stuck={(1, 2)})
    sf = _size_sf(tmp_path, page)
    with pytest.raises(RuntimeError, match='尺寸表残留 2 个空格'):
        await sf.fill_size_table()
    assert sum(1 for cell, _ in page.typed if cell == (1, 2)) == 3      # 同一格最多试 3 次，不死循环


async def test_size_table_dismisses_guide_popup_then_fills_covered_cells(tmp_path, monkeypatch):
    """二号机 11-09：「SKU智能助手」弹窗盖住 XL 腰围 + 2XL 整行 → 先点「我知道了」再填，盖着时不点。"""
    import task_runner.executors.taobao_list_real as real

    async def nap(*_a, **_k):
        return None
    monkeypatch.setattr(real, '_sleep', nap)
    covered = {(4, 2), (5, 0), (5, 1), (5, 2)}
    page = _SizeTablePage(rows=6, cols=3, covered=covered)
    r = await _size_sf(tmp_path, page).fill_size_table()
    assert r['filled'] == 18 and r['blanks_left'] == 0 and page.dismissed == 1
    assert not page.popup


async def test_size_table_never_clicks_through_a_popup_that_wont_close(tmp_path, monkeypatch):
    """关不掉的浮层：盖着的格一次都不点；聚焦也失败 → 同格 3 次后停手，提交前报残留。"""
    import task_runner.executors.taobao_list_real as real

    async def nap(*_a, **_k):
        return None
    monkeypatch.setattr(real, '_sleep', nap)
    page = _SizeTablePage(rows=2, cols=3, covered={(1, 1)}, popup_sticky=True, focus_ok=False)
    with pytest.raises(RuntimeError, match='尺寸表残留 2 个空格'):
        await _size_sf(tmp_path, page).fill_size_table()
    assert (1, 1) not in page.clicks                          # 盖着的格子一次都没点
    assert not any(cell == (1, 1) for cell, _ in page.typed)  # 聚焦没成功就不打字


async def test_size_table_focus_types_cells_under_preview_float(tmp_path, monkeypatch):
    """三号机 11-10 蓝色妖姬（Issue #4）：腰围列被「预览效果」浮窗 / next-loading-wrap 盖住、清障无效
    → 不点击，JS 聚焦后键盘输入，全表填满。"""
    import task_runner.executors.taobao_list_real as real

    async def nap(*_a, **_k):
        return None
    monkeypatch.setattr(real, '_sleep', nap)
    covered = {(r, 2) for r in range(5)}
    page = _SizeTablePage(rows=5, cols=3, covered=covered, popup_sticky=True, cover_by='next-loading-wrap')
    logs = []
    sf = _size_sf(tmp_path, page)
    sf._log = lambda *a: logs.append(' '.join(map(str, a)))
    r = await sf.fill_size_table()
    assert r['filled'] == 15 and r['blanks_left'] == 0 and r['focus_typed'] == 5
    assert not covered & set(page.clicks)                     # 盖着的格一次都没点
    assert ((0, 2), '40') in page.typed and ((4, 2), '60') in page.typed
    assert any('聚焦输入（不点击）' in m and 'next-loading-wrap' in m for m in logs)


def test_focus_cell_js_only_focuses_never_clicks():
    from task_runner.executors.taobao_list_real import FOCUS_CELL_JS
    assert '.focus()' in FOCUS_CELL_JS and '.click()' not in FOCUS_CELL_JS
    assert '商品尺寸表' in FOCUS_CELL_JS and 'inp.value) return false' in FOCUS_CELL_JS


# ── 2026-11-10：「宝贝发布异常 / 当前登录账号发生变化」页以前认不出 → 按登录异常停批 ──────
class _GuardPage:
    def __init__(self, body, url='https://upload.taobao.com/auction/publish/edit.htm?itemId=1'):
        self.url, self.body = url, body

    async def title(self):
        return '商品发布'

    async def evaluate(self, js, *a):
        return self.body if 'innerText' in js else None


async def test_guard_page_stops_on_account_changed_page():
    from task_runner.executor_base import AttentionRequired
    from task_runner.executors.taobao_list_real import guard_page
    page = _GuardPage('宝贝发布异常\n当前登录账号发生变化，请尝试刷新页面或切换成正确的商家账号进行发布')
    with pytest.raises(AttentionRequired) as ei:
        await guard_page(page)
    assert ei.value.kind == 'login_expired' and '账号' in ei.value.detail
    await guard_page(_GuardPage('销售信息 颜色分类 尺码'))          # 正常页不拦


# ── 2026-11-10：套装抽屉尺码互相覆盖（2色×6码只生成 2 行）。真页验证修复后 12/12 ─────
def test_set_drawer_size_loop_targets_empty_slot_and_never_backspaces():
    import inspect
    from task_runner.executors.taobao_list_real import SkuFiller
    src = inspect.getsource(SkuFiller.set_props_drawer)
    loop = src[src.index('if need_s:'):src.index('# 终值核对')]
    assert '|| i.value) continue' in loop                 # 只点空框，已填的跳过
    assert "press('Backspace')" not in loop               # 不再清框（就是它删掉了上一个尺码）
    assert 'icon-add' in loop                              # 没有空框就加行
    assert '尺码不全' in src                               # 确认创建前核对尺码齐不齐



# ── 2026-11-10：套装回读色/码恒为 0（页面没有 A/B 的主色/尺码输入框）→ 按逐行比对判定 ─────
async def test_verify_saved_set_variant_takes_colors_sizes_from_rows(tmp_path):
    from task_runner.executors.taobao_list_real import SkuFiller
    d = tmp_path / '品'
    d.mkdir()
    skus = [{'spec': f'颜色分类:{c};尺码:{s}', 'stock': '1', 'code': 'x'} for c in ('上衣', '裤子') for s in ('S', 'M')]
    (d / '商品信息.json').write_text(json.dumps({'product_id': '1', 'skus': skus}), encoding='utf-8')

    class _P:
        async def evaluate(self, js, *a):
            return {'rows': 4, 'detail': 3, 'longimg': True, 'sku_img_entries': 0, 'sku_img_filled': 0}

    async def nothing(*a, **k):
        return None

    async def no_vals(*a, **k):
        return []

    for variant, diff, want_ok in (('C', {'ok': 4, 'bad': [], 'miss': [], 'extra': []}, True),
                                   ('C', {'ok': 3, 'bad': [], 'miss': [('裤子', 'M')], 'extra': []}, False),
                                   ('AB', {'ok': 4, 'bad': [], 'miss': [], 'extra': []}, False)):
        sf = SkuFiller(_P(), d, '9', tmp_path, lambda *_: None, variant=variant)
        sf.open_edit, sf.vals = nothing, no_vals

        async def va(sf=sf, diff=diff):
            sf.last_table_diff = diff
        sf.verify_all = va
        out = await sf.verify_saved()
        assert out['checks']['colors'] is want_ok and out['checks']['sizes'] is want_ok, (variant, diff)
    # A/B 读不到色码仍判失败（不放宽）；C 缺一行也判失败


# ── 2026-11-10：散类目入矩阵；矩阵键名≠平台叶子名时按探测路径末段匹配 ─────────────────
def test_match_category_by_picked_path_leaf_and_variant_lookup():
    from task_runner.executors.taobao_list_real import build_leaf_map, match_category
    matrix = {'categories': {
        'T恤': {'cat_id': '50000671', 'picked_path': '女装/女士精品>T恤', 'sku_variant_live': 'A/B'},
        '吊带背心': {'cat_id': '121412004', 'picked_path': '女装/女士精品>背心吊带', 'sku_variant_live': 'A/B'},
        '汉服上装': {'kb_leaf': '汉服上装', 'cat_id': '202058815', 'picked_path': '女装/女士精品>汉服>汉服上装',
                   'sku_variant_live': 'C-创建规格'},
        '打底衫': {'cat_id': '', 'picked_path': '女装/女士精品>裤子>打底裤'},          # 没 catId 的不认
    }}
    hit = match_category({'category_path': '女装/女士精品->背心吊带', 'title': '百搭背心'}, matrix)
    assert hit['cat_id'] == '121412004'
    assert match_category({'category_path': '女装/女士精品->裤子->打底裤', 'title': '打底裤'}, matrix) is None
    lm = build_leaf_map(matrix)
    assert lm['背心吊带'][0] == 'AB' and lm['汉服上装'][0] == 'C'


def test_real_matrix_has_new_leaf_categories():
    from task_runner.executors.taobao_list_real import build_leaf_map, default_matrix_path
    m = json.loads(default_matrix_path().read_text(encoding='utf-8'))
    want = {'风衣': ('50008901', 'AB'), '西装': ('50008897', 'AB'), '马夹': ('50013196', 'AB'),
            '打底裤': ('50007068', 'AB'), '真丝上装': ('201410704', 'AB'), '卫衣/绒衫': ('50008898', 'AB'),
            '汉服上装': ('202058815', 'C'), '汉服裤装': ('202059913', 'C'), '腰带/皮带/腰链': ('50009032', 'C'),
            '围巾/丝巾/披肩': ('50007003', 'C'), '领带': ('121476004', 'C')}
    lm = build_leaf_map(m)
    for leaf, (cid, var) in want.items():
        assert m['categories'][leaf]['cat_id'] == cid and lm[leaf][0] == var, leaf


# ── 2026-11-10：抽屉维度标签按数据对齐（汉服裤装默认「裤口+颜色」、尺码没选）─────────────
class _ChipPage:
    def __init__(self, chips):
        self.chips = [dict(t=t, sel=s) for t, s in chips]
        self.clicks = []
        outer = self

        class _M:
            async def click(self, x, y):
                c = outer.chips[int(x)]
                outer.clicks.append(c['t'])
                c['sel'] = not c['sel']
        self.mouse = _M()

    async def evaluate(self, js, *a):
        return [dict(t=c['t'], sel=c['sel'], x=i, y=0) for i, c in enumerate(self.chips)]


async def test_drawer_align_props(tmp_path, monkeypatch):
    import task_runner.executors.taobao_list_real as real

    async def nap(*_a, **_k):
        return None
    monkeypatch.setattr(real, '_sleep', nap)
    d = tmp_path / '品'
    d.mkdir()
    skus = [{'spec': '颜色:灰;尺码:均码', 'stock': '1', 'code': 'x'}]
    (d / '商品信息.json').write_text(json.dumps({'product_id': '1', 'skus': skus}), encoding='utf-8')
    page = _ChipPage([('裤口', True), ('颜色', True), ('尺码', False)])
    sf = real.SkuFiller(page, d, '', tmp_path, lambda *_: None, variant='C')
    assert await sf.drawer_align_props() == ['颜色', '尺码']
    assert page.clicks == ['裤口', '尺码']                        # 先取消多余的，再补选缺的
    page2 = _ChipPage([('颜色分类', True), ('尺码', True)])           # 套装：已对齐，不点
    sf2 = real.SkuFiller(page2, d, '', tmp_path, lambda *_: None, variant='C')
    assert await sf2.drawer_align_props() == ['颜色分类', '尺码'] and page2.clicks == []
    page3 = _ChipPage([('总长度', True), ('颜色分类', True)])         # 有尺码数据却没有尺码维度 → 不确认创建
    sf3 = real.SkuFiller(page3, d, '', tmp_path, lambda *_: None, variant='C')
    with pytest.raises(RuntimeError, match='没有尺码维度'):
        await sf3.drawer_align_props()


# ── 2026-11-10 风筝：详情超长图 → 平台「长图分割」盖住提交 30s；没点上却记成「结果不明」 ─────
def test_submit_stops_on_long_split_and_unclicked_is_not_unknown():
    import inspect
    from task_runner.executors.taobao_list_real import LONG_SPLIT_JS, RealPublisher
    src = inspect.getsource(RealPublisher.submit)
    assert src.index('LONG_SPLIT_JS') < src.index('before_submit_click()')       # 先查对话框，再落「提交中」
    assert "'performing click action' not in str(e)" in src and 'self.submit_clicked = False' in src
    assert '长图分割' in LONG_SPLIT_JS and '确认全部分割' in LONG_SPLIT_JS
    assert '[^\n]' not in LONG_SPLIT_JS        # 正则里不能是真换行（11-10 继承人/亚瑟：JS 语法错，详情步骤崩）
    assert 'LONG_SPLIT_JS' in inspect.getsource(RealPublisher.fill_detail)      # 选完详情图就查，早停


# ── 2026-11-10：详情超长图（高/宽>2）跳过并备注（用户定），回读不计入应有张数 ───────────
def _fake_jpeg(path, w, h):
    import struct
    sof = b'\xff\xc0' + struct.pack('>HBHHB', 11, 8, h, w, 1) + b'\x01\x11\x00'
    path.write_bytes(b'\xff\xd8\xff\xe0' + struct.pack('>H', 16) + b'JFIF\x00' + b'\x00' * 9 + sof + b'\xff\xd9')


def _fake_png(path, w, h):
    import struct
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + b'IHDR' + struct.pack('>II', w, h) + b'\x08\x02\x00\x00\x00')


def test_image_size_and_detail_too_tall(tmp_path):
    from task_runner.executors.taobao_list_real import detail_too_tall, image_size
    _fake_jpeg(tmp_path / 'a.jpg', 1200, 4079)
    _fake_jpeg(tmp_path / 'b.jpg', 1200, 2400)          # 正好 2 倍：不算超长
    _fake_png(tmp_path / 'c.jpg', 750, 1600)
    assert image_size(tmp_path / 'a.jpg') == (1200, 4079) and image_size(tmp_path / 'c.jpg') == (750, 1600)
    assert detail_too_tall(tmp_path / 'a.jpg') and not detail_too_tall(tmp_path / 'b.jpg')
    assert detail_too_tall(tmp_path / 'c.jpg')
    (tmp_path / 'x.jpg').write_bytes(b'junk')
    assert image_size(tmp_path / 'x.jpg') is None and not detail_too_tall(tmp_path / 'x.jpg')


def test_fill_detail_skips_tall_keeps_numbering():
    import inspect
    from task_runner.executors.taobao_list_real import RealPublisher, SkuFiller
    src = inspect.getsource(RealPublisher.fill_detail)
    assert 'detail_too_tall' in src and 'for j, src in keep:' in src and "image_name(self.info, 'detail', j)" in src
    assert "self.note('默认规则', '详情图'" in src
    assert 'detail_too_tall' in inspect.getsource(SkuFiller.verify_saved)      # 回读应有张数扣掉超长图


# ── 2026-11-10 三号机木瓜：Y 列空 → 材质取 W 列；可输入下拉按标题关键词选 ──
from task_runner.executors.taobao_list_real import material_from_w, title_option  # noqa: E402


def test_material_from_w_converts_to_y_format():
    assert material_from_w('苎麻100.0%') == '苎麻 100.0'
    assert material_from_w('聚酰胺纤维(锦纶)47% 羊毛33% 改性聚丙烯腈纤维(改性腈纶)20%') == \
        '聚酰胺纤维(锦纶) 47、羊毛 33、改性聚丙烯腈纤维(改性腈纶) 20'
    assert material_from_w('') == '' and material_from_w(None) == ''
    assert material_from_w('聚酯纤维 其他') == ''            # 没百分比：不猜
    assert material_from_w('棉60% 其他材质') == ''           # 有一段解析不了：整条不用


def test_parse_attrs_uses_w_material_when_y_empty():
    notes = []
    a = parse_attrs({'attributes': '', 'material': '聚酯纤维60% 棉40%'}, notes)
    assert a['材质成分'] == '聚酯纤维 60、棉 40'
    assert a['面料'] == '聚酯纤维'                           # 面料照旧从材质成分第一项推导
    assert [(n['source'], n['field']) for n in notes] == [('源数据', '材质成分'), ('推导', '面料')]


def test_parse_attrs_prefers_y_material_over_w():
    a = parse_attrs({'attributes': '材质成分：苎麻 100.0', 'material': '棉100%'})
    assert a['材质成分'] == '苎麻 100.0'


def test_title_option_matches_title_keyword():
    opts = ['伞兵裤', '低档垮裤', '弯刀裤', '阔腿裤', '直筒裤']
    assert title_option(opts, 'HERLAND崔婶儿【木瓜】松弛高级感休闲裤女秋冬宽松百搭弯刀长裤') == '弯刀裤'
    assert title_option(['中低腰', '高腰'], '高腰阔腿裤') == '高腰'
    assert title_option(opts, '松弛休闲长裤') == ''          # 对不上：调用方退回第一个


def test_pick_first_option_js_mirrors_title_option():
    import inspect
    src = inspect.getsource(_real_mod.RealPublisher.pick_first_option)
    assert "kind'] != 'sel'" not in src                     # 可输入下拉（kind=inp）也要能选
    assert '(裤|型|款|风|式)$' in src and "evaluate" in src


# ── 2026-11-10 用户定：Y 列（类目属性）为空的新品跳过 ──
from task_runner.executors.taobao_list_real import SKIP_NO_ATTRS, scan_products, source_attrs_missing  # noqa: E402


def test_source_attrs_missing():
    assert source_attrs_missing({'attributes': ''})
    assert source_attrs_missing({})
    assert source_attrs_missing({'attributes': '风格：，面料：'})          # 只有键没有值也算空
    assert not source_attrs_missing({'attributes': '风格：休闲，面料：'})
    assert source_attrs_missing({'attributes': '', 'material': '棉100%'})  # W 列有材质也不算有类目属性


def test_scan_products_skips_empty_y(tmp_path):
    for name, attrs in (('HERLAND【有属性】休闲裤', '风格：休闲'), ('HERLAND【新品】休闲裤', '')):
        d = tmp_path / name
        (d / '主图3x4').mkdir(parents=True)
        (d / '商品信息.json').write_text(json.dumps(
            {'title': name, 'attributes': attrs, 'category_path': '女装->休闲裤'}, ensure_ascii=False), encoding='utf-8')
    r = scan_products(tmp_path, None, {})
    assert [p['name'] for p in r['products']] == ['HERLAND【有属性】休闲裤']
    assert r['skipped'] == [{'folder': 'HERLAND【新品】休闲裤', 'reason': SKIP_NO_ATTRS}]


def test_scan_products_all_empty_y_says_why(tmp_path):
    d = tmp_path / 'HERLAND【新品】休闲裤'
    d.mkdir()
    (d / '商品信息.json').write_text(json.dumps({'title': 'x', 'attributes': ''}), encoding='utf-8')
    with pytest.raises(RuntimeError, match='1 品因类目属性为空'):
        scan_products(tmp_path, None, {})


# ── 2026-11-10 二号机：img-crop 浮层拦提交（8 品）→ 提交前/选完详情图就查，报浮层文字，不点确认 ──
def test_img_crop_guard_before_submit_and_after_detail():
    import inspect
    from task_runner.executors.taobao_list_real import IMG_CROP_JS
    sub = inspect.getsource(_real_mod.RealPublisher.submit)
    assert sub.index('IMG_CROP_JS') < sub.index('before_submit_click()')     # 先查浮层，再落「提交中」
    assert 'IMG_CROP_JS' in inspect.getsource(_real_mod.RealPublisher.fill_detail)
    assert '.img-crop-footer' in IMG_CROP_JS and 'offsetParent' in IMG_CROP_JS
    assert '.click()' not in IMG_CROP_JS                                       # 只读：不点裁剪确认（素材原样上传）
    assert '挡住的是' in sub                                                   # 没点上时报出挡住的元素
