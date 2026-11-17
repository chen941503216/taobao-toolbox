"""仅装配旧图片发布器需要的数据；所有图片写操作由原方法执行。"""
import os
import re
import shutil
from types import FunctionType
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit
from uuid import uuid4

from PIL import Image

from toolbox.compat import setup_legacy_paths
from toolbox.core.paths import data_dir
from toolbox.core.validation import validate_item_id
from toolbox.engine.driver import DriverError
from toolbox.materials.naming import fingerprint_files

setup_legacy_paths()
from task_runner.executors.taobao_list_real import (
    RealPublisher, detail_too_tall, image_code, image_name,
)
from task_runner.executors import taobao_list_real as listing


IMAGE_CARDS = {
    'images_34': ('3:4主图', 'm34'),
    'images_11': ('1:1主图', 'm11'),
    'long_image': ('宝贝长图', 'long'),
}
IMAGE_MODULES = frozenset(tuple(IMAGE_CARDS) + ('detail',))
# 本地准备/素材中心预传能力；不能用于放行尚未验证的编辑页操作。
IMAGE_PREPARATION_MODULES = IMAGE_MODULES | frozenset(('sku_images',))
# 上限只算主干（不含扩展名）：审核人 2026-11-12 澄清。13 位 ID 的详情图主干是 31 个字符。
# 这个上限本身未经真实页面确认；不截断 ID 或指纹。
MAX_IMAGE_NAME_LENGTH = 32


def own_data_path(path):
    """解析符号链接后再拒绝旧脚本目录；调用前不读取任何旧台账。"""
    path = Path(path).expanduser().resolve()
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    if path == scripts or scripts in path.parents:
        raise DriverError('invalid_material', '图片数据路径不能位于 scripts/，本工具不读写旧跑批台账')
    return path


@contextmanager
def ledger_environment(path):
    previous = os.environ.get('PREUPLOAD_LEDGER')
    os.environ['PREUPLOAD_LEDGER'] = str(own_data_path(path))
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop('PREUPLOAD_LEDGER', None)
        else:
            os.environ['PREUPLOAD_LEDGER'] = previous


def pick_only_method(method):
    """保留原函数代码和计时，仅隔离其查库结果策略，禁止缺名后现场上传。"""
    wrapped = method.__func__
    original = getattr(wrapped, '__wrapped__', wrapped)
    namespace = dict(original.__globals__)
    original_find = namespace['find_preuploaded_in_selector']
    original_all_preuploaded = namespace['all_preuploaded']

    def require_preuploaded(*args, **kwargs):
        if not original_all_preuploaded(*args, **kwargs):
            raise DriverError('deterministic', '预传台账已变动或缺少成功记录，停止点取，不提交')
        return True

    async def require_present(*args, **kwargs):
        missing = await original_find(*args, **kwargs)
        if missing:
            raise DriverError('deterministic', '已预传但选择器搜不到图片，停止点取，不提交：' + '、'.join(missing))
        return missing

    namespace['find_preuploaded_in_selector'] = require_present
    namespace['all_preuploaded'] = require_preuploaded
    function = FunctionType(original.__code__, namespace, original.__name__,
                            original.__defaults__, original.__closure__)
    function.__kwdefaults__ = original.__kwdefaults__
    if getattr(wrapped, '_timed', False):
        function = listing._timed(original.__name__, function)
    return function.__get__(method.__self__, type(method.__self__))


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


def original_image_url(source):
    """只还原已知 CDN 的原图，去除卡片缩略图变换；拒绝其他请求目标。"""
    if not isinstance(source, str):
        raise ValueError('图片原地址缺失')
    parts = urlsplit('https:' + source if source.startswith('//') else source)
    key = image_file_key(source)
    if (parts.scheme != 'https' or parts.netloc != 'img.alicdn.com'
            or not parts.path.startswith('/imgextra/') or not key):
        raise ValueError('图片原地址不是已知 CDN 文件')
    return urlunsplit(('https', parts.netloc, parts.path.rsplit('/', 1)[0] + '/' + key, '', ''))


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


def _validate_sku_material(material):
    try:
        if (getattr(material, 'module', None) != 'sku_images' or
                getattr(material, 'status', None) != 'ready' or not material.files):
            raise ValueError('SKU 图片必须先通过素材预检，且有可用文件')
        files = [Path(path) for path in material.files]
        colors = material.payload.get('colors') if isinstance(material.payload, dict) else None
        if (not isinstance(colors, list) or len(colors) != len(files) or
                any(not isinstance(color, str) or not color for color in colors)):
            raise ValueError('SKU colors 必须为与图片等长的非空颜色字符串列表')
        if any(color != path.stem for color, path in zip(colors, files)):
            raise ValueError('SKU 颜色必须逐项精确等于图片文件名主干，请重新预检')
        if len({color.casefold() for color in colors}) != len(colors):
            raise ValueError('SKU 颜色文件名重复（不区分大小写）')
        for path in files:
            with Image.open(path) as image:
                if image.format != 'JPEG':
                    raise ValueError('{}：SKU 预传只支持真实 JPEG 图片'.format(path.name))
                image.verify()
            with Image.open(path) as image:
                image.load()
        if fingerprint_files(files) != material.fingerprint:
            raise ValueError('SKU 图片内容或文件名已变动，与预检指纹不一致，请重新预检')
    except (OSError, ValueError, TypeError, SyntaxError, Image.DecompressionBombError) as exc:
        raise DriverError('invalid_material', str(exc), module='sku_images') from exc


def validate_image_names(item_id, module, material):
    """开页前可调用的本地校验；名字完全由原 image_name 生成。"""
    if module not in IMAGE_PREPARATION_MODULES:
        raise DriverError('not_implemented', str(module) + ' 尚未接入图片适配层')
    if module == 'sku_images':
        _validate_sku_material(material)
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
    elif module == 'sku_images':
        kind = 'sku'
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

    def __init__(self, page, item_id, module, material=None, output_dir=None, log=None, ledger_path=None):
        validate_item_id(item_id, min_item_id_digits=1)
        if module not in IMAGE_MODULES:
            raise DriverError('not_implemented', str(module) + ' 尚未接入图片适配层')
        self.page = page
        self.module = module
        self.files = [Path(path) for path in material.files] if material is not None else []
        self.names = validate_image_names(item_id, module, material) if material is not None else []
        self.info = _image_info(item_id, material) if material is not None else {'product_id': item_id}
        root = Path(output_dir) if output_dir is not None else data_dir() / 'image-uploads'
        root = own_data_path(root)
        self.out = root / item_id / module / uuid4().hex
        self.folder = self.out / 'input'
        self.ledger_path = own_data_path(ledger_path if ledger_path is not None else root / 'preupload_ledger.jsonl')
        self._log = log or (lambda message: None)
        self.notes = []
        self.timings = []
        self._tdepth = 0

    async def shot(self, name):
        """仍用原截图动作；留证失败不能覆盖原详情裁剪/长图等错误。"""
        try:
            return await super().shot(name)
        except Exception as exc:
            try:
                self._log('图片截图失败（不覆盖原错误）：' + str(exc))
            except Exception:
                pass

    @contextmanager
    def isolated_ledger(self):
        """原点取方法读取本工具的持久预传台账；退出时恢复环境变量。"""
        with ledger_environment(self.ledger_path):
            yield

    async def upload(self):
        if not self.files:
            raise DriverError('invalid_material', '没有可上传的图片素材')
        from .preupload_adapter import load_preupload_module
        preupload = load_preupload_module(self.ledger_path, self.out / 'preupload-staging')
        done = preupload.load_ledger()
        for name, source in zip(self.names, self.files):
            if name not in done:
                raise DriverError('deterministic', '图片尚未预传成功，不能进入点取：' + name)
            if done[name].get('md5') != preupload.md5_of(source):
                raise DriverError('deterministic', '图片内容与预传台账 md5 不一致：' + name)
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
                return await pick_only_method(self.fill_detail)()
            label, kind = IMAGE_CARDS[self.module]
            return await pick_only_method(self._upload_card_images)(label, self.files, kind)
