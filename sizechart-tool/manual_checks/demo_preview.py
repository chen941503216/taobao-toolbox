# -*- coding: utf-8 -*-
"""预览弹窗演示：加载屏风真实截图，自动开始处理，弹出预览供用户体验。

体验选择：
- 改完红底格子 → 审核通过 → 点「开始生成模板 ▶」→ 仅生成本地文件
- 需要上传时在主窗口显式点击批量上传；人工保存后再检查继续
- 或点「取消此任务」→ 仅关闭弹窗，什么都不发生
"""
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOL))

from gui.app import App, Task

IMAGE = Path(r"C:\Users\YYMY\.zcode\cli\image-cache\sess_f450e0f2-8e06-4c61-9553-f4ae64e302e3\image-068d524adaea1215e8316619e3bb9548.png")

def main():
    app = App()
    app.output_dir.set(str(Path.home() / "Downloads"))
    app.skip_preview.set(False)

    t = Task(id=1, product="屏风", image=IMAGE)
    app.tasks.append(t)
    app._insert_tree(t)
    app._refresh_summary()
    app.start()          # 自动开跑：识别中 → 弹预览
    app.run()            # GUI 主循环（窗口保持打开）


if __name__ == "__main__":
    main()
