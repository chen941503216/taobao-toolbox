# -*- coding: utf-8 -*-
"""轻量设置记忆（输出目录、跳过预览偏好），存 JSON 于工具目录。"""
import json
from pathlib import Path

SETTINGS_PATH = Path(__file__).resolve().parent.parent / "settings.json"
_DEFAULTS = {
    "output_dir": str(Path.home() / "Downloads"),
    "skip_preview": False,
}


def load() -> dict:
    data = dict(_DEFAULTS)
    if SETTINGS_PATH.exists():
        try:
            data.update(json.loads(SETTINGS_PATH.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            pass
    return data


def save(**kwargs) -> None:
    data = load()
    data.update(kwargs)
    SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
