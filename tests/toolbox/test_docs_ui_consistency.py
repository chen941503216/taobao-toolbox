from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB_BUTTONS = ("选择目录", "直接读取为任务", "扫描目录", "打开整理台整理", "更多导入方式", "完成整理，去检查方案",
               "只同步就绪款（N）", "检查素材", "确认并开始", "确认并开始（先只读自检）", "暂停", "继续", "安全停止", "查看历史报告")


def test_daily_workflow_uses_web_button_labels():
    manual = (ROOT / "docs/toolbox/使用说明.md").read_text(encoding="utf-8")
    section = manual.split("日常主流程", 1)[1].split("\n## ", 1)[0]
    assets = "\n".join((ROOT / path).read_text(encoding="utf-8") for path in (
        "toolbox/gui/static/console.html", "toolbox/gui/static/console.js",
        "toolbox/organizer/static/index.html", "toolbox/organizer/static/app.js"))
    for label in WEB_BUTTONS:
        assert "「" + label + "」" in section, label
        if label == "只同步就绪款（N）":
            assert "'只同步就绪款（' + readyCount + '）'" in assets
        else:
            assert label in assets, label


def test_failure_threshold_label_matches_guides_and_advanced_settings():
    label = "连续失败多少次后停止本批（需重新检查再开跑）"
    for relative in ("docs/toolbox/使用说明.md", "docs/toolbox/图文操作指南.md", "toolbox/gui/static/console.js"):
        assert label in (ROOT / relative).read_text(encoding="utf-8")
    html = (ROOT / "toolbox/gui/static/console.html").read_text(encoding="utf-8")
    assert "节奏、重试与停止本批条件" in html
