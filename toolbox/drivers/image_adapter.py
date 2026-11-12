"""仅装配旧图片发布器需要的数据；所有图片写操作由原方法执行。"""
import os
import re
import shutil
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from toolbox.compat import setup_legacy_paths
from toolbox.core.paths import data_dir
from toolbox.core.validation import validate_item_id
from toolbox.engine.driver import DriverError

setup_legacy_paths()
from task_runner.executors.taobao_list_real import (
    RealPublisher, detail_too_tall, image_code, image_name,
)


IMAGE_CARDS = {
    'images_34': ('3:4主图', 'm34'),
    'images_11': ('1:1主图', 'm11'),
    'long_image': ('宝贝长图', 'long'),
}
IMAGE_MODULES = frozenset(tuple(IMAGE_CARDS) + ('detail',))
# 上限只算主干（不含扩展名）：审核人 2026-11-12 澄清。13 位 ID 的详情图主干是 31 个字符。
# 这个上限本身未经真实页面确认；不截断 ID 或指纹。
MAX_IMAGE_NAME_LENGTH = 32


def image_file_key(url):
    """提取探查第 5 条的 O1CN 文件键；未知格式返回 None，不证明一致。"""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        filename = unquote(urlsplit(url.strip()).path.rsplit('/', 1)[-1])
    except ValueError:
        return None
    match = re.fullmatch(r'(O1CN[A-Za-z0-9_!\-]+\.(?:jpe?g|png|webp))(?:_.*)?',
                         filename, re.IGNORECASE)
    return match.group(1) if match else None


def _image_info(item_id, material):
    validate_item_id(item_id, min_item_id_digits=1)
    fingerprint = material.fingerprint
    if not isinstance(fingerprint, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', fingerprint):
        raise DriverError('invalid_material', '图片素材缺少有效的模块内容指纹，请重新预检')
    code = '{}_{}'.format(item_id, fingerprint[:6])
    info = {'product_id': item_id, 'merchant_code': code}
    if image_code(info) != code:
        raise DriverError('invalid_material', '图片编码不符合 image_code 的字符规则')
    return info


def validate_image_names(item_id, module, material):
    """开页前可调用的本地校验；名字完全由原 image_name 生成。"""
    if module not in IMAGE_MODULES:
        raise DriverError('not_implemented', str(module) + ' 尚未接入图片适配层')
    info = _image_info(item_id, material)
    files = list(material.files)
    if not files:
        raise DriverError('invalid_material', '没有可上传的图片素材')
    if module == 'detail':
        if len(files) > 100:
            raise DriverError('invalid_material', '详情图片超过原函数的 100 张上限，不能截断上传')
        for path in files:
            if detail_too_tall(Path(path)):
                raise DriverError('invalid_material', '{} 高/宽 > 2，与预检过滤结果不一致，请重新预检'.format(path))
        kind = 'detail'
    else:
        kind = IMAGE_CARDS[module][1]
    names = [image_name(info, kind, index) for index in range(1, len(files) + 1)]
    for name in names:
        stem = name.rsplit('.', 1)[0]
        if len(stem) > MAX_IMAGE_NAME_LENGTH:
            raise DriverError('invalid_material', '{} 图片名主干为 {} 字符，超过 32 字符；不能截断宝贝ID、指纹或原图类'.format(name, len(stem)))
    return names


class ImagePublisherAdapter(RealPublisher):
    """跳过商品信息/类目构造，只初始化图片方法实际读取的属性。

    不覆盖 _card_tile_srcs、_clear_card、_upload_card_images、fill_detail；
    继承的方法（含原分步计时包装）始终来自 taobao_list_real.py。
    """

    def __init__(self, page, item_id, module, material=None, output_dir=None, log=None):
        validate_item_id(item_id, min_item_id_digits=1)
        if module not in IMAGE_MODULES:
            raise DriverError('not_implemented', str(module) + ' 尚未接入图片适配层')
        self.page = page
        self.module = module
        self.files = [Path(path) for path in material.files] if material is not None else []
        self.names = validate_image_names(item_id, module, material) if material is not None else []
        self.info = _image_info(item_id, material) if material is not None else {'product_id': item_id}
        root = Path(output_dir) if output_dir is not None else data_dir() / 'image-uploads'
        root = root.resolve()
        legacy_scripts = Path(__file__).resolve().parents[2] / 'scripts'
        if root == legacy_scripts or legacy_scripts in root.parents:
            raise DriverError('invalid_material', '图片输出目录不能位于 scripts/，本工具不读写旧跑批台账')
        self.out = root / item_id / module / uuid4().hex
        self.folder = self.out / 'input'
        self.ledger_path = self.out / 'preupload_ledger.jsonl'
        self._log = log or (lambda message: None)
        self.notes = []
        self.timings = []
        self._tdepth = 0

    @contextmanager
    def isolated_ledger(self):
        """原函数调用期间隔离环境变量；不创建台账，不读写 scripts 台账。"""
        if self.ledger_path.exists():
            raise DriverError('invalid_material', '本次图片专属台账路径意外已存在，不能据此跳过上传')
        previous = os.environ.get('PREUPLOAD_LEDGER')
        os.environ['PREUPLOAD_LEDGER'] = str(self.ledger_path)
        try:
            yield
        finally:
            if previous is None:
                os.environ.pop('PREUPLOAD_LEDGER', None)
            else:
                os.environ['PREUPLOAD_LEDGER'] = previous

    async def upload(self):
        if not self.files:
            raise DriverError('invalid_material', '没有可上传的图片素材')
        self.out.mkdir(parents=True, exist_ok=True)
        if self.module == 'detail':
            # 原函数只 glob *.jpg 并按字典序排列；复制已过滤的素材为固定宽度编号，
            # 保持预检顺序且字节不变。它看到的“全部详情图”正是这组已过滤文件。
            folder = self.folder / '详情图'
            folder.mkdir(parents=True, exist_ok=True)
            for index, source in enumerate(self.files, 1):
                shutil.copyfile(source, folder / '{:03d}.jpg'.format(index))
        with self.isolated_ledger():
            if self.module == 'detail':
                return await self.fill_detail()
            label, kind = IMAGE_CARDS[self.module]
            return await self._upload_card_images(label, self.files, kind)
