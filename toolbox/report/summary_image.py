"""可选的纯离线完工概览；无字体或坏缩略图时仍尽力输出。"""
from pathlib import Path

from toolbox.gui.data_layout import checked_path
from toolbox.report.artifacts import atomic_target


def export_summary_card(run_dir, data=None):
    """只使用显式摘要和本地图片，不下载 CDN；失败返回 None。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
        directory = Path(run_dir).absolute()
        target = checked_path(directory, directory / "summary.png")
        cards = (data or {}).get("cards", [])
        # 限制画布尺寸；超大批次保留统计及前 150 品，避免无限分配。
        shown = cards[:150]
        image = Image.new("RGB", (960, 120 + max(1, len(shown)) * 100), "#f0f4f6")
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default()
        draw.text((24, 24), "TOOLBOX / ACCEPTANCE SUMMARY", fill="#173c4c", font=font)
        draw.text((24, 55), "Total: {} | Showing: {}".format(len(cards), len(shown)), fill="#375768", font=font)
        for index, card in enumerate(shown):
            y = 110 + index * 100
            draw.rounded_rectangle((18, y, 942, y+88), radius=8, fill="white")
            # ASCII 保底确保无中文字体环境仍有清晰的 ID / 状态及逐品行。
            caption = "{} / {}".format(card["item_id"], card["status"])
            draw.text((34, y+20), caption, fill="#173c4c", font=font)
            source = card.get("source")
            if source:
                try:
                    path = checked_path(directory, directory / source)
                    with Image.open(path) as thumb:
                        thumb = thumb.convert("RGB")
                        thumb.thumbnail((100, 75))
                        image.paste(thumb, (810, y+6))
                except Exception:
                    pass
        with atomic_target(target) as temporary:
            image.save(temporary, format="PNG")
        return target
    except Exception:
        return None
