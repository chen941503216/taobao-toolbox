"""装配原 preupload.py 的输入和路径；页面动作、节奏、重传均执行原代码。"""
import sys
from pathlib import Path
from types import ModuleType

from toolbox.engine.driver import DriverError
from toolbox.models import MODULE_ORDER

from .image_adapter import (IMAGE_CARDS, IMAGE_MODULES, _image_info, image_file_key,
                            ledger_environment, own_data_path, validate_image_names)
from task_runner.executors import taobao_list_real as listing


def load_preupload_module(ledger_path, staging_dir):
    """每个实例独立命名空间，导入时就绑定正确的默认台账参数。

    原导入只增加 sys.path 并建立常量/定义，不启动浏览器、不读台账。
    执行未改动的原文件并恢复 sys.path；compile/exec 不写 scripts/__pycache__。
    __name__ 不是 __main__，绝不进入命令行入口、run、素材遍历或视频流程。
    """
    ledger_path, staging_dir = own_data_path(ledger_path), own_data_path(staging_dir)
    source = Path(__file__).resolve().parents[2] / 'scripts' / 'preupload.py'
    module = ModuleType('toolbox._isolated_preupload')
    module.__file__ = str(source)
    previous_paths = list(sys.path)
    try:
        with ledger_environment(ledger_path):
            exec(compile(source.read_text(encoding='utf-8'), str(source), 'exec'), module.__dict__)
    finally:
        sys.path[:] = previous_paths
    module.STAGING = staging_dir
    return module


class _GuardedPage:
    """沿原 Uploader.guard 的检查时机增加原有登录/风控守卫，并保留验证码异常。"""
    def __init__(self, page, legacy, log):
        self.page, self.legacy, self.log = page, legacy, log

    def __getattr__(self, name):
        return getattr(self.page, name)

    async def evaluate(self, expression, *args, **kwargs):
        result = await self.page.evaluate(expression, *args, **kwargs)
        if expression == self.legacy.CAPTCHA_JS and not result:
            await listing.guard_page(self.page)
            if await listing.risk_widget_visible(self.page):
                raise DriverError('captcha', '素材中心出现验证码或风控滑块，请人工处理，整批停止')
        return result

    async def screenshot(self, *args, **kwargs):
        try:
            return await self.page.screenshot(*args, **kwargs)
        except Exception as exc:
            # 原 guard 先截图再抛 CaptchaStop；截图失败不能把验证码降成普通故障。
            try:
                self.log('验证码截图失败（不覆盖人工介入原因）：' + str(exc))
            except Exception:
                pass
            return None


class ImagePreuploader:
    def __init__(self, ledger_path, staging_dir, log=None):
        self.ledger_path = own_data_path(ledger_path)
        self.staging_dir = own_data_path(staging_dir)
        self.log = log or (lambda message: None)
        self.legacy = load_preupload_module(self.ledger_path, self.staging_dir)

    def _plan(self, item_id, module, material, done):
        names = validate_image_names(item_id, module, material)
        kind = 'detail' if module == 'detail' else IMAGE_CARDS[module][1]
        items, todo, have, conflicts = [], [], [], []
        for name, source in zip(names, material.files):
            source = Path(source)
            item = {'name': name, 'src': source, 'kind': kind,
                    'md5': self.legacy.md5_of(source), 'size': source.stat().st_size}
            items.append(item)
            previous = done.get(name)
            if previous is None:
                todo.append(item)
            elif previous.get('md5') == item['md5']:
                have.append(item)
            else:
                conflicts.append(item)
        if conflicts:
            raise DriverError('deterministic', '同名图片内容与预传台账 md5 不一致：' +
                              '、'.join(item['name'] for item in conflicts), module=module)
        return {'product': item_id, 'code': listing.image_code(_image_info(item_id, material)),
                'items': items, 'todo': todo, 'have': have, 'conflicts': [], 'problems': []}

    async def prepare(self, page, item_id, materials):
        done = self.legacy.load_ledger()
        plans = [(module, self._plan(item_id, module, materials[module], done))
                 for module in MODULE_ORDER if module in materials and module in IMAGE_MODULES]
        if not plans:
            return {}
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        up = self.legacy.Uploader(_GuardedPage(page, self.legacy, self.log), self.log)
        current = plans[0][0]
        try:
            await up.open_home()
            for index, (current, plan) in enumerate(plans):
                result = await self.legacy.upload_product(up, plan, self.log)
                self.legacy.append_ledger({'type': 'product', 'product': item_id, 'module': current,
                                           'code': plan['code'], 'total': len(plan['items']), **result})
                if result.get('status') != 'ready' or result.get('missing'):
                    raise DriverError('deterministic', '图片预传未全部成功：' +
                                      (result.get('note') or str(result)), module=current)
                if index + 1 < len(plans):
                    await self.legacy.nap(5, 15)
        except self.legacy.CaptchaStop as exc:
            raise DriverError('captcha', str(exc), module=current) from exc
        except RuntimeError as exc:
            if '「上传至」下拉里没有文件夹「自动上架」' in str(exc):
                raise DriverError('deterministic', '请先在图片空间建一个名为「自动上架」的文件夹。' + str(exc),
                                  module=current) from exc
            if '素材中心连续 3 次打不开' in str(exc):
                raise DriverError('timeout', str(exc), module=current) from exc
            raise
        done = self.legacy.load_ledger()
        keys = {}
        for module, plan in plans:
            keys[module] = []
            for item in plan['items']:
                record = done.get(item['name'])
                if record is None or record.get('md5') != item['md5']:
                    raise DriverError('deterministic', '预传成功记录缺失或 md5 不一致：' + item['name'], module=module)
                key = image_file_key(record.get('url')) if record.get('via') != 'search' else None
                if key is None and record.get('via') != 'search':
                    raise DriverError('mismatch', '预传响应缺少可识别的文件键，不能核对：' + item['name'], module=module)
                keys[module].append(key)
        return keys
