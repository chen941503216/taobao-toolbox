"""可注入故障的纯内存驱动：编辑副本与已保存内容严格分开。"""
from copy import deepcopy
from dataclasses import dataclass
import re
from typing import Optional

from toolbox.models import MODULE_ORDER
from .driver import DriverError


@dataclass
class Fault:
    action: str
    kind: str
    module: Optional[str] = None
    item_id: Optional[str] = None
    times: int = 1  # -1 表示每次发生
    message: str = ""
    commit: Optional[bool] = None
    screenshot_path: str = ""


MESSAGES = {
    "captcha": "出现验证码，需要人工介入", "slider": "出现滑块，需要人工介入",
    "login_expired": "登录过期，请人工重新登录", "account_mismatch": "当前登录账号与预期店铺不一致",
    "missing_item": "链接不存在", "no_entry": "当前类目没有此模块入口",
    "timeout": "页面动作超时", "add_failed": "删除后添加素材失败",
    "mismatch": "页面实际内容与预期素材不一致", "save_failed": "平台明确提示保存失败",
    "unknown": "已提交，但保存结果不明", "mandatory_fields": "平台要求补填其他必填项",
}

ACTIONS = frozenset(("open", "check_page", "read_current", "read_title", "capture_acceptance_proof", "delete", "add", "verify", "submit", "confirm_saved", "readback", "close"))


class FakeDriver:
    is_fake = True

    def __init__(self, initial=None, faults=None):
        if initial is not None and (not isinstance(initial, dict) or any(not isinstance(v, dict) for v in initial.values())):
            raise ValueError("假页面初始状态必须是 宝贝ID → 模块内容 的对象")
        if faults is not None and not isinstance(faults, list):
            raise ValueError("假驱动故障配置必须是列表")
        self.saved = deepcopy(initial or {})
        try:
            self.faults = [deepcopy(f) if isinstance(f, Fault) else Fault(**f) for f in (faults or [])]
        except TypeError as exc:
            raise ValueError("假驱动故障字段不合格：" + str(exc)) from exc
        for fault in self.faults:
            if not isinstance(fault.action, str) or not isinstance(fault.kind, str):
                raise ValueError("假驱动故障动作和类型必须是文本")
            if fault.action not in ACTIONS or fault.kind not in set(MESSAGES).union({"transient", "deterministic", "attention"}):
                raise ValueError("假驱动故障动作或类型不识别：{} / {}".format(fault.action, fault.kind))
            if fault.module is not None and (not isinstance(fault.module, str) or fault.module not in MODULE_ORDER):
                raise ValueError("假驱动故障模块不识别：" + str(fault.module))
            if fault.item_id is not None and (not isinstance(fault.item_id, str) or not re.fullmatch(r"[0-9]+", fault.item_id)):
                raise ValueError("假驱动故障宝贝ID必须是数字文本")
            if not isinstance(fault.message, str) or not isinstance(fault.screenshot_path, str):
                raise ValueError("假驱动故障说明和截图路径必须是文本")
            if type(fault.times) is not int or fault.times < -1:
                raise ValueError("假驱动故障次数必须是 -1（每次）或非负整数")
            if fault.commit is not None and type(fault.commit) is not bool:
                raise ValueError("假驱动 commit 必须是布尔值")
        self.calls = []
        self.item_id = None
        self.working = None
        self._before_submit = None
        self._submitted = False
        self._proof_materials = {}

    def count(self, action, item_id=None, module=None):
        return sum(c["action"] == action and (item_id is None or c["item_id"] == item_id)
                   and (module is None or c["module"] == module) for c in self.calls)

    def _call(self, action, module=None):
        self.calls.append({"action": action, "item_id": self.item_id, "module": module})
        for fault in self.faults:
            if (fault.action == action and fault.times != 0
                    and (fault.module is None or fault.module == module)
                    and (fault.item_id is None or fault.item_id == self.item_id)):
                if fault.times > 0:
                    fault.times -= 1
                return fault
        return None

    @staticmethod
    def _raise(fault):
        if fault:
            raise DriverError(fault.kind, fault.message or MESSAGES.get(fault.kind, fault.kind), fault.screenshot_path)

    def _require_page(self):
        if self.working is None:
            raise DriverError("deterministic", "没有打开编辑页")

    async def validate_materials(self, task, materials):
        """假驱动没有额外素材限制，也不产生页面调用。"""
        pass

    def preparation_uses_page(self, materials):
        return False

    async def prepare_materials(self, task, materials):
        """假驱动无需预传；不记录调用，也不创建编辑副本。"""
        pass

    async def open(self, item_id):
        if self.working is not None:
            raise DriverError("deterministic", "上一张编辑页尚未关闭")
        self.item_id = item_id
        self._raise(self._call("open"))
        self.saved.setdefault(item_id, {m: "旧内容:" + m for m in MODULE_ORDER})
        self.working = deepcopy(self.saved[item_id])
        self._submitted = False

    async def check_page(self):
        self._require_page()
        self._raise(self._call("check_page"))

    async def read_current(self, module):
        self._require_page()
        self._raise(self._call("read_current", module))
        return {"value": deepcopy(self.working.get(module)), "screenshot_path": "", "source": "fake"}

    async def delete(self, module):
        self._require_page()
        self._raise(self._call("delete", module))
        self.working[module] = None

    async def add(self, module, material):
        self._require_page()
        self._raise(self._call("add", module))
        self.working[module] = material.fingerprint
        self._proof_materials[module] = deepcopy(material)

    async def read_title(self):
        self._require_page()
        self._raise(self._call("read_title"))
        return str(self.working.get("title", "模拟商品 " + self.item_id))

    async def capture_acceptance_proof(self, item_id, modules, proof_dir, stage="readback"):
        from toolbox.report.artifacts import atomic_target, proof_directory
        from PIL import Image
        self._require_page()
        self._raise(self._call("capture_acceptance_proof"))
        proof_dir = proof_directory(proof_dir.parent.parent, item_id)
        snapshots = {}
        for module in modules:
            material = self._proof_materials.get(module)
            payload = material.payload if material else {}
            if module == "size_chart":
                snapshots[module] = {"headers": payload.get("headers", ["尺寸", "胸围"]),
                                     "rows": payload.get("rows", [["M", "100"]])}
            elif module == "sku_images":
                snapshots[module] = {"images": [{"color": color, "url": "https://img.alicdn.com/fake-{}.jpg".format(index)}
                                                for index, color in enumerate(payload.get("colors", ["模拟白色"]))],
                                     "protection_verified": True}
            elif module == "video":
                snapshots[module] = {"videos": ["123456"], "types": ["宝贝讲解"]}
            else:
                count = len(material.files) if material and material.files else 1
                snapshots[module] = {"sources": ["https://img.alicdn.com/fake-{}-{}.jpg".format(module, i)
                                                 for i in range(count)]}
        with atomic_target(proof_dir / "media.png") as temporary:
            Image.new("RGB", (480, 240), "#e6eef3").save(temporary, format="PNG")
        return {"title": await self.read_title(), "modules": snapshots, "simulated": True, "stage": stage}

    async def verify(self, module, material):
        self._require_page()
        fault = self._call("verify", module)
        if fault and fault.kind == "mismatch":
            return False
        self._raise(fault)
        return self.working.get(module) == material.fingerprint

    async def submit(self):
        self._require_page()
        fault = self._call("submit")
        if self._submitted:
            raise DriverError("deterministic", "同一编辑页不允许重复提交")
        self._submitted = True
        self._before_submit = deepcopy(self.saved[self.item_id])
        should_commit = not fault or fault.commit is True or (fault.kind == "unknown" and fault.commit is not False)
        if should_commit:
            self.saved[self.item_id] = deepcopy(self.working)
        self._raise(fault)

    async def confirm_saved(self):
        self._require_page()
        fault = self._call("confirm_saved")
        if fault and fault.kind == "mandatory_fields":
            self.saved[self.item_id] = deepcopy(self._before_submit)
        if fault and fault.kind in ("unknown", "save_failed"):
            if fault.kind == "save_failed" or fault.commit is False:
                self.saved[self.item_id] = deepcopy(self._before_submit)
            return "failed" if fault.kind == "save_failed" else "unknown"
        self._raise(fault)
        return "success" if self._submitted else "unknown"

    async def readback(self, module, material):
        self._require_page()
        fault = self._call("readback", module)
        if fault and fault.kind == "mismatch":
            return False
        self._raise(fault)
        return self.saved[self.item_id].get(module) == material.fingerprint

    async def close(self):
        fault = self._call("close")
        self.working = None
        self._submitted = False
        self._raise(fault)

