"""只为模拟界面提供可核对数量的假页面摘要，不包含页面操作。"""
from toolbox.engine.fake import FakeDriver


class GuiFakeDriver(FakeDriver):
    def __init__(self, initial=None, faults=None):
        super().__init__(initial=initial, faults=faults)
        self.material_summaries = {}

    async def add(self, module, material):
        await super().add(module, material)
        names = [path.name for path in material.files]
        # 尺码表的截图与JSON是同一份审核资料，不当成两张待换图。
        count = 1 if module == "size_chart" else len(names)
        self.material_summaries[(module, material.fingerprint)] = {
            "count": count, "files": names}

    async def read_current(self, module):
        summary = await super().read_current(module)
        value = summary.get("value")
        if isinstance(value, str) and (module, value) in self.material_summaries:
            summary.update(self.material_summaries[(module, value)])
        elif value == "旧内容:" + module:
            summary.update(count=1, files=["模拟旧素材"], simulated=True)
        elif value is None:
            summary.update(count=0, files=[])
        return summary
