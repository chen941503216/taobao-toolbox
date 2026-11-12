"""全部使用临时目录和本地生成素材，不启动浏览器。"""
import os
import json
import struct
from pathlib import Path

import pytest
from PIL import Image
from openpyxl import Workbook

from toolbox.materials import (MaterialSettings, content_fingerprint, fingerprint_files,
                               image_space_name, import_tasks, precheck_task,
                               save_reviewed_chart, scan_root, video_space_name)
from toolbox.materials import precheck as checks
from toolbox.models import MODULE_ORDER, Task


def picture(path, size=(120, 120), color="white", kind="JPEG"):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format=kind)
    return path


def video(path, width=720, height=960, duration=30):
    def box(kind, body):
        return struct.pack(">I4s", len(body) + 8, kind) + body
    mvhd = box(b"mvhd", bytes(12) + struct.pack(">II", 1000, duration * 1000) + bytes(80))
    matrix = struct.pack(">9I", 1 << 16, 0, 0, 0, 1 << 16, 0, 0, 0, 1 << 30)
    tkhd = box(b"tkhd", bytes(40) + matrix + struct.pack(">II", width << 16, height << 16))
    hdlr = box(b"hdlr", bytes(8) + b"vide" + bytes(12))
    path.write_bytes(box(b"ftyp", b"isom" + bytes(4)) + box(b"moov", mvhd + box(b"trak", tkhd + box(b"mdia", hdlr))))
    return path


def test_scan_reports_unrecognized_and_never_silently_chooses_duplicate_ids(tmp_path):
    for name in ("123456789_白色", "456456456_测试", "456456456测试", "无ID", "１２３全角", "789789789_一", "789789789_二"):
        (tmp_path / name).mkdir()
    result = scan_root(tmp_path)
    assert [(task.item_id, task.note) for task in result.tasks] == [("123456789", "白色"), ("456456456", "测试")]
    assert {Path(name).name for name in result.unrecognized} == {"无ID", "１２３全角", "456456456测试"}
    assert any("789789789" in error and "重复" in error for error in result.errors)


@pytest.mark.parametrize("suffix", [".csv", ".xlsx"])
def test_import_tables_resolves_relative_paths_and_preserves_text_ids(tmp_path, suffix):
    (tmp_path / "素材").mkdir()
    path = tmp_path / ("任务" + suffix)
    rows = [["宝贝ID", "素材目录"], ["001234567890123456", "素材"], ["错误", "素材"], ["456456456", "不存在"]]
    if suffix == ".csv":
        import csv
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            csv.writer(stream).writerows(rows)
    else:
        book = Workbook()
        for row in rows:
            book.active.append(row)
        book.save(path)
    result = import_tasks(path)
    assert len(result.tasks) == 1
    assert result.tasks[0] == Task("001234567890123456", tmp_path / "素材")
    assert len(result.errors) == 2


def test_import_requires_exact_header_and_reports_duplicate_rows(tmp_path):
    path = tmp_path / "任务.csv"
    path.write_text("编号,路径\n123,.\n", encoding="utf-8")
    assert "表头" in import_tasks(path).errors[0]
    path.write_text("宝贝ID,素材目录\n123456789,.\n123456789,.\n", encoding="utf-8")
    result = import_tasks(path)
    assert result.tasks == [] and "重复" in result.errors[0]


def test_broken_xlsx_and_numeric_ids_losing_precision_are_reported(tmp_path):
    path = tmp_path / "任务.xlsx"
    path.write_bytes(b"not an xlsx")
    assert "读取任务表失败" in import_tasks(path).errors[0]
    book = Workbook()
    book.active.append(["宝贝ID", "素材目录"])
    book.active.append([1234567890123456, "."])
    book.save(path)
    result = import_tasks(path)
    assert result.tasks == [] and "15 位精度" in result.errors[0]


def test_fingerprints_detect_content_order_and_names_but_not_absolute_paths(tmp_path):
    a, b = tmp_path / "a.jpg", tmp_path / "b.jpg"
    a.write_bytes(b"a")
    b.write_bytes(b"b")
    first = fingerprint_files([a, b])
    assert fingerprint_files([b, a]) != first
    (tmp_path / "copy").mkdir()
    copy_a, copy_b = tmp_path / "copy/a.jpg", tmp_path / "copy/b.jpg"
    copy_a.write_bytes(b"a")
    copy_b.write_bytes(b"b")
    assert fingerprint_files([copy_a, copy_b]) == first
    b.write_bytes(b"B")
    assert fingerprint_files([a, b]) != first
    assert fingerprint_files([a]) != fingerprint_files([b])
    a.rename(tmp_path / "红.jpg")
    assert fingerprint_files([tmp_path / "红.jpg", copy_b]) != first


def test_names_keep_image_identity_and_video_stem_within_twenty_characters(tmp_path):
    image = picture(tmp_path / "1.jpg")
    name = image_space_name("1234567890123", "images_11", 1, image)
    assert name == "1234567890123_m11_01_{}.jpg".format(content_fingerprint(image)[:8])
    path = video(tmp_path / "视频.mp4")
    old = video_space_name("12345678901234567890", path)
    assert len(Path(old).stem) == 20
    assert old != video_space_name("9" * 300, path)
    path.write_bytes(path.read_bytes() + b"changed")
    assert old != video_space_name("12345678901234567890", path)
    assert old[:20] != video_space_name("12345678901234567890", path)[:20]


def test_empty_materials_and_invalid_task_ids(tmp_path):
    assert list(precheck_task(Task("123456789", tmp_path))) == list(MODULE_ORDER)
    assert all(result.status == "no_material" for result in precheck_task(Task("123456789", tmp_path)).values())
    assert all(result.status == "invalid" for result in precheck_task(Task("１２３", tmp_path)).values())
    assert all(result.status == "invalid" for result in precheck_task(Task("123456789", tmp_path / "missing")).values())


@pytest.mark.parametrize("module,new,old,size", [
    ("images_11", "主图1x1", "1:1主图", (120, 120)),
    ("images_34", "主图3x4", "3:4主图", (90, 120)),
])
@pytest.mark.skipif(os.name == "nt", reason="Windows 文件名不支持冒号；旧目录兼容在 POSIX 验证")
def test_legacy_aliases_work_and_conflicts_are_invalid(tmp_path, module, new, old, size):
    picture(tmp_path / old / "1.jpg", size)
    assert precheck_task(Task("123456789", tmp_path))[module].status == "ready"
    (tmp_path / new).mkdir()
    result = precheck_task(Task("123456789", tmp_path))[module]
    assert result.status == "invalid" and "同时存在" in result.reasons[0]


def test_long_image_alias_and_conflict(tmp_path):
    picture(tmp_path / "竖图.jpg", (80, 120))
    assert precheck_task(Task("123456789", tmp_path))["long_image"].status == "ready"
    picture(tmp_path / "长图.jpg", (80, 120))
    assert precheck_task(Task("123456789", tmp_path))["long_image"].status == "invalid"


def test_every_module_accepts_real_local_materials(tmp_path):
    picture(tmp_path / "主图1x1/1.jpg")
    picture(tmp_path / "主图3x4/1.png", (90, 120), kind="PNG")
    picture(tmp_path / "长图.jpg", (80, 120))
    picture(tmp_path / "详情图/001.jpg", (100, 200))
    picture(tmp_path / "SKU图/蓝色 V领.jpg")
    picture(tmp_path / "尺码表.png", kind="PNG")
    save_reviewed_chart(tmp_path / "尺码表.png", ["尺寸", "胸围"], [["S", "80"], ["M", "84"]])
    video(tmp_path / "视频.mp4")
    results = precheck_task(Task("123456789", tmp_path))
    assert all(result.status == "ready" for result in results.values())
    assert results["sku_images"].payload["colors"] == ["蓝色 V领"]
    assert all(result.fingerprint for result in results.values())


def test_images_call_existing_helpers_and_detect_webp_disguised_as_jpg(tmp_path, monkeypatch):
    used = []
    for name in ("sniff_image", "disguised_image", "image_size", "detail_too_tall"):
        function = getattr(checks.legacy_images, name)
        def wrapped(*args, _name=name, _function=function, **kwargs):
            used.append(_name)
            return _function(*args, **kwargs)
        monkeypatch.setattr(checks.legacy_images, name, wrapped)
    picture(tmp_path / "详情图/1.jpg")
    assert precheck_task(Task("123456789", tmp_path))["detail"].status == "ready"
    assert set(used) == {"sniff_image", "disguised_image", "image_size", "detail_too_tall"}
    picture(tmp_path / "主图1x1/1.jpg", kind="WEBP")
    result = precheck_task(Task("123456789", tmp_path))["images_11"]
    assert result.status == "invalid" and "webp" in result.reasons[0]


def test_corrupt_and_unreadable_images_are_invalid(tmp_path, monkeypatch):
    file = picture(tmp_path / "主图1x1/1.jpg")
    file.write_bytes(file.read_bytes()[:160])
    assert precheck_task(Task("123456789", tmp_path))["images_11"].status == "invalid"
    original = checks.fingerprint_files
    def unreadable(files):
        if any(path.parent.name == "主图1x1" for path in files):
            raise PermissionError("无法读取文件")
        return original(files)
    monkeypatch.setattr(checks, "fingerprint_files", unreadable)
    result = precheck_task(Task("123456789", tmp_path))
    assert result["images_11"].status == "invalid"
    assert result["detail"].status == "no_material"


def test_image_counts_ratios_size_limits_and_natural_order(tmp_path):
    for name in ("2.jpg", "10.jpg", "1.jpg"):
        picture(tmp_path / "主图1x1" / name)
    task = Task("123456789", tmp_path)
    result = precheck_task(task)["images_11"]
    assert [path.name for path in result.files] == ["1.jpg", "2.jpg", "10.jpg"]
    assert precheck_task(task, MaterialSettings(max_image_bytes=10))["images_11"].status == "invalid"
    for name in ("3.jpg", "4.jpg", "5.jpg"):
        picture(tmp_path / "主图1x1" / name)
    assert precheck_task(task)["images_11"].status == "invalid"
    picture(tmp_path / "主图3x4/1.jpg", (76, 100))
    assert precheck_task(task)["images_34"].status == "ready"
    assert precheck_task(task, {"ratio_tolerance": 0})["images_34"].status == "invalid"


def test_detail_tall_images_are_excluded_and_all_tall_is_no_material(tmp_path):
    picture(tmp_path / "详情图/001.jpg", (100, 201))
    picture(tmp_path / "详情图/002.jpg", (100, 200))
    task = Task("123456789", tmp_path)
    result = precheck_task(task)["detail"]
    assert result.status == "ready"
    assert [path.name for path in result.files] == ["002.jpg"]
    assert "001.jpg" in result.reasons[0]
    (tmp_path / "详情图/002.jpg").unlink()
    result = precheck_task(task)["detail"]
    assert result.status == "no_material" and result.files == []
    assert result.fingerprint


def test_duplicate_sku_color_names_are_invalid(tmp_path):
    picture(tmp_path / "SKU图/红色.jpg")
    picture(tmp_path / "SKU图/红色.png", kind="PNG")
    assert precheck_task(Task("123456789", tmp_path))["sku_images"].status == "invalid"


@pytest.mark.parametrize("width,height,duration,phrase", [(720, 960, 4, "短于"), (720, 960, 301, "超过"), (640, 640, 30, "720p"), (1280, 720, 30, "宽高比")])
def test_video_reuses_platform_constraints(tmp_path, width, height, duration, phrase):
    video(tmp_path / "视频.mp4", width, height, duration)
    result = precheck_task(Task("123456789", tmp_path))["video"]
    assert result.status == "invalid" and phrase in result.reasons[0]


def test_invalid_video_header_is_reported(tmp_path):
    (tmp_path / "视频.mp4").write_bytes(b"not a video")
    assert precheck_task(Task("123456789", tmp_path))["video"].status == "invalid"


def test_review_requires_screenshot_and_detects_content_changed_after_review(tmp_path):
    screenshot = picture(tmp_path / "尺码表.png", kind="PNG")
    task = Task("123456789", tmp_path)
    assert "先人工审核" in precheck_task(task)["size_chart"].reasons[0]
    save_reviewed_chart(screenshot, ["尺寸", "胸围"], [["S", "80"]], "2026-11-11T12:00:00+08:00")
    assert precheck_task(task)["size_chart"].status == "ready"
    picture(screenshot, color="red", kind="PNG")
    assert "重新审核" in precheck_task(task)["size_chart"].reasons[0]
    screenshot.unlink()
    assert "缺少" in precheck_task(task)["size_chart"].reasons[0]


@pytest.mark.parametrize("headers,rows,phrase", [
    (["尺寸", "Chest"], [["S", "80"]], "列头"),
    (["尺寸", "胸围"], [["S", "80"], ["S", "84"]], "重复"),
    (["尺寸", "胸围"], [["S", 80]], "非文本"),
])
def test_review_calls_existing_header_and_size_validation(tmp_path, headers, rows, phrase):
    screenshot = picture(tmp_path / "尺码表.png", kind="PNG")
    with pytest.raises(ValueError, match=phrase):
        save_reviewed_chart(screenshot, headers, rows)
    review = {"schema_version": 1, "approved": True, "reviewed_at": "2026-11-11T00:00:00Z",
              "screenshot_sha256": content_fingerprint(screenshot), "headers": headers, "rows": rows}
    (tmp_path / "尺码表.json").write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")
    result = precheck_task(Task("123456789", tmp_path))["size_chart"]
    assert result.status == "invalid" and phrase in result.reasons[0]


def test_two_review_screenshots_are_ambiguous(tmp_path):
    picture(tmp_path / "尺码表.png", kind="PNG")
    picture(tmp_path / "尺码表.jpg")
    assert precheck_task(Task("123456789", tmp_path))["size_chart"].status == "invalid"


@pytest.mark.parametrize("kwargs", [{"max_image_bytes": 0}, {"max_image_bytes": True}, {"ratio_tolerance": float("nan")}, {"ratio_tolerance": -1}, {"ratio_tolerance": 1}])
def test_material_settings_reject_invalid_values(kwargs):
    with pytest.raises(ValueError):
        MaterialSettings(**kwargs)
