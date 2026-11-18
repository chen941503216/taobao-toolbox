"""页面驱动契约：离线素材检查与统一页面事务。"""
from typing import Any, Dict, Mapping, Protocol

from toolbox.models import Precheck, Task


ATTENTION_KINDS = frozenset(("captcha", "slider", "login_expired", "account_mismatch", "attention"))


class DriverError(Exception):
    """驱动只携带证据，不替执行引擎决定重试或补填。"""

    def __init__(self, kind, message, screenshot_path="", *, module=None, item_failure=False):
        super().__init__(message)
        self.kind = kind
        self.screenshot_path = screenshot_path
        self.module = module
        self.item_failure = item_failure


class MissingPreuploadedError(DriverError):
    """已预传但在选择器内搜不到对应文件名，供外层单次补传恢复。"""

    def __init__(self, module, missing_names, message=None):
        self.missing_names = list(missing_names)
        text = message or ("已预传但选择器搜不到图片，停止点取，不提交：" + "、".join(self.missing_names))
        super().__init__("deterministic", text, module=module)


class PageDriver(Protocol):
    is_fake: bool

    async def validate_materials(self, task: Task, materials: Mapping[str, Precheck]) -> None:
        """仅离线检查；不合格抛 invalid_material，可用 module 指明具体模块。"""
        ...

    def preparation_uses_page(self, materials: Mapping[str, Precheck]) -> bool:
        """准备这些素材是否访问平台；引擎据此在调用前计入每日额度。"""
        ...

    async def prepare_materials(self, task: Task, materials: Mapping[str, Precheck]) -> None:
        """等待和额度检查后的素材准备；失败前不应打开或修改商品编辑页。"""
        ...

    async def open(self, item_id: str) -> None: ...
    async def check_page(self) -> None: ...
    async def read_current(self, module: str) -> Dict[str, Any]: ...
    async def read_title(self) -> str:
        """可选只读锚点；引擎对缺失或读取异常降级为空。"""
        ...
    async def capture_acceptance_proof(self, item_id, modules, proof_dir, stage="readback"):
        """可选钩子，只使用当前页面，返回已核对状态摘要，不提交或开页。"""
        ...
    async def delete(self, module: str) -> None: ...
    async def add(self, module: str, material: Precheck) -> None: ...
    async def verify(self, module: str, material: Precheck) -> bool: ...
    async def submit(self) -> None: ...
    async def confirm_saved(self) -> str: ...
    async def readback(self, module: str, material: Precheck) -> bool: ...
    async def close(self) -> None: ...

