# -*- coding: utf-8 -*-
"""审核窗口演示（两阶段流程）：
阶段1 = 识别+审核+生成本地文件（点「开始处理」自动进入）
阶段2 = 批量上传（主窗口「⬆ 批量上传」按钮，本次演示不触发，零风险）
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
    app.start()   # 自动开跑：识别 → 弹审核窗口（任务栏+预览）
    app.run()


if __name__ == "__main__":
    main()
