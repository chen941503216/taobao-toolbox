# -*- coding: utf-8 -*-
"""GUI 端到端（两阶段架构：审核+生成 | 上传）。

A. 跳过审核：识别 → 直接本地生成（不上传）
B. 审核窗口：任务栏变绿 → 全部生成（仅本地文件）→ 批量上传（桩）收到修正后的 chart
"""
import sys
import time
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOL))

IMAGE = Path(r"C:\Users\YYMY\.zcode\cli\image-cache\sess_f450e0f2-8e06-4c61-9553-f4ae64e302e3\image-b4172071b05c4b780e1a1c4915203111.png")


def pump(app, seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.root.update()
        time.sleep(0.02)


def wait_worker(app, seconds: float = 90) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.root.update()
        if not app._worker_alive():
            pump(app, 1.2)  # 排空队列，让 _poll 处理最后的状态消息
            return
        time.sleep(0.05)


def main() -> int:
    import gui.app as app_mod
    from gui.app import App, S_FAIL, S_GEN, S_OK, Task
    from uploader import UploadResult

    captured = {}

    def fake_upload(product, **kw):
        captured[product] = kw.get("chart")
        return UploadResult("测试桩：已验证保存", saved=True)

    app_mod.upload_file = fake_upload
    app_mod.uploader_ready = lambda: True

    app = App()
    app.cfg["gap_range"] = (0, 0)
    app.output_dir.set(str(TOOL / "tests" / "out"))

    # ── A. 跳过审核：识别 → 本地生成 ──
    app.skip_preview.set(True)
    t = Task(id=990, product="GUI直通_边水往事", image=IMAGE)
    app.tasks.append(t)
    app._insert_tree(t)
    app.start()
    wait_worker(app)
    assert t.status == S_GEN, f"A 期望已生成，实际 {t.status} {t.message}"
    assert Path(t.out_file).exists(), "A 输出文件不存在"
    assert "GUI直通" not in captured, "A 不应触发上传"
    print("A 跳过审核路径: OK ->", Path(t.out_file).name)

    # ── B. 审核窗口流程 ──
    app.skip_preview.set(False)
    t2 = Task(id=991, product="GUI审核_边水往事", image=IMAGE)
    app.tasks.append(t2)
    app._insert_tree(t2)
    app._refresh_summary()

    app._open_review_window([t2.id])
    pump(app, 1.0)
    # 注入识别结果（含已知可疑格 M行裙长=06）
    from sizechart.parse_chart import parse_image
    chart = parse_image(str(IMAGE))
    assert (2, 6) in chart.suspects
    app.q.put(("ocr_done", t2.id, chart))
    pump(app, 1.5)
    assert app._rv and app._rv["current"] == t2.id, "审核窗口未自动加载首个任务"

    # 在预览表格中修正 06 → 90（按值定位，稳过按索引）
    def all_entries(widget):
        out = []
        for ch in widget.winfo_children():
            if isinstance(ch, app_mod.tk.Entry):
                out.append(ch)
            else:
                out.extend(all_entries(ch))
        return out

    holder = app._rv["holder"]
    target = [e for e in all_entries(holder) if e.get() == "06"]
    assert len(target) == 1, f"应恰好一个 06 可疑格，找到 {len(target)}"
    target[0].delete(0, "end")
    target[0].insert(0, "90")

    # 审核通过 → 任务栏应变绿（状态=已审核）
    app._rv_approve_next()
    pump(app, 0.5)
    assert t2.approved, "审核状态应保存在任务中"

    # 全部生成（仅本地文件）
    app._rv_generate_all()
    pump(app, 1.0)
    wait_worker(app)
    assert t2.status == S_GEN, f"B 期望已生成，实际 {t2.status} {t2.message}"
    assert Path(t2.out_file).exists(), "B 输出文件不存在"
    print("B 审核窗口生成路径: OK ->", Path(t2.out_file).name)

    # 批量上传（桩）：所有「已生成」任务都会被选中，修正值应随 chart 传给上传模块
    app.btn_upload.config(state="normal")
    app.start_upload()
    wait_worker(app)
    assert t2.status == S_OK, f"B 上传期望成功，实际 {t2.status} {t2.message}"
    assert t.status == S_OK, f"A 任务批量上传期望成功，实际 {t.status} {t.message}"
    b_chart = captured.get("GUI审核_边水往事")
    assert b_chart is not None and b_chart.rows[2][6] == "90", "修正值未传到上传模块"
    print("B 批量上传路径: OK（修正值 90 已随 chart 传递，批量含 A 任务）")

    app._close()
    print("GUI E2E PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
