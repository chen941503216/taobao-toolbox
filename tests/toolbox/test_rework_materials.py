"""阶段 2 审核项 5/6/8/10/11 的回归。"""
from pathlib import Path

import pytest
from PIL import Image

from toolbox.materials import precheck as checks
from toolbox.materials import naming
from toolbox.materials import MaterialSettings, precheck_task, image_space_name, video_space_name
from toolbox.models import Task
from toolbox.modules.base import Module


ID = "1000000000002"


def picture(path, size=(120, 120), kind="JPEG"):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, "white").save(path, format=kind)
    return path


@pytest.mark.parametrize("system_file", ["Thumbs.db", "desktop.ini", ".DS_Store", ".hidden", "~$临时图.jpg", "THUMBS.DB"])
def test_review5_system_files_do_not_invalidate_images(tmp_path, system_file):
    image = picture(tmp_path / "主图1x1/1.jpg")
    expected = precheck_task(Task(ID, tmp_path))["images_11"].fingerprint
    (image.parent / system_file).write_bytes(b"system metadata")
    result = precheck_task(Task(ID, tmp_path))["images_11"]
    assert result.status == "ready"
    assert result.files == [image]
    assert result.fingerprint == expected


def test_review5_non_image_file_still_names_the_error(tmp_path):
    picture(tmp_path / "主图1x1/1.jpg")
    (tmp_path / "主图1x1/说明.txt").write_text("并非图片", encoding="utf-8")
    result = precheck_task(Task(ID, tmp_path))["images_11"]
    assert result.status == "invalid" and "说明.txt" in result.reasons[0]


def test_review5_non_image_is_named_even_with_five_main_images(tmp_path):
    for index in range(1, 6):
        picture(tmp_path / "主图1x1" / "{}.jpg".format(index))
    extra = tmp_path / "主图1x1/说明.txt"
    extra.write_text("不是图片", encoding="utf-8")
    result = precheck_task(Task(ID, tmp_path))["images_11"]
    assert result.status == "invalid" and "说明.txt" in result.reasons[0]
    extra.unlink()
    picture(tmp_path / "主图1x1/6.jpg")
    result = precheck_task(Task(ID, tmp_path))["images_11"]
    assert result.status == "invalid" and "当前 6 张" in result.reasons[0]


@pytest.mark.parametrize("padded", [False, True])
def test_review6_natural_order_controls_fingerprint_and_space_sequence(tmp_path, padded):
    filenames = ["{:03d}.jpg".format(i) if padded else "{}.jpg".format(i) for i in range(1, 13)]
    paths = [picture(tmp_path / "详情图" / name) for name in reversed(filenames)]
    result = precheck_task(Task(ID, tmp_path))["detail"]
    assert [path.name for path in result.files] == filenames
    expected = list(reversed(paths))
    assert result.fingerprint == naming.fingerprint_files(expected)
    assert result.payload["names"] == [image_space_name(ID, "detail", i, path) for i, path in enumerate(expected, 1)]


def test_review8_image_names_are_short_identifiable_and_configurable(tmp_path):
    path = picture(tmp_path / "1.jpg")
    expected = "{}_dt_02_{}.jpg".format(ID, naming.content_fingerprint(path)[:8])
    assert image_space_name(ID, "detail", 2, path) == expected
    assert len(Path(expected).stem) <= 32
    with pytest.raises(ValueError, match="上限"):
        image_space_name(ID, "detail", 2, path, max_stem_length=20)
    picture(tmp_path / "主图1x1/1.jpg")
    result = precheck_task(Task(ID, tmp_path), MaterialSettings(max_image_name_length=20))["images_11"]
    assert result.status == "invalid" and "上限" in result.reasons[0]


@pytest.mark.parametrize("item_id", ["123456789", "1234567890123", "12345678901234"])
def test_review8_short_video_names_include_id_and_fill_twenty_characters(tmp_path, item_id):
    path = tmp_path / "视频.mp4"
    path.write_bytes(b"video content")
    old = video_space_name(item_id, path)
    assert Path(old).stem.startswith(item_id + "_")
    assert len(Path(old).stem) == 20
    assert old == video_space_name(item_id, path)
    path.write_bytes(b"different content")
    assert old != video_space_name(item_id, path)


def test_review8_long_video_id_falls_back_to_twenty_character_hash(tmp_path):
    path = tmp_path / "视频.mp4"
    path.write_bytes(b"video content")
    first = video_space_name("123456789012345", path)
    assert Path(first).stem.startswith("v") and len(Path(first).stem) == 20
    assert first != video_space_name("123456789012346", path)


def test_review10_module_precheck_does_not_touch_unrelated_video(tmp_path, monkeypatch):
    picture(tmp_path / "主图1x1/1.jpg")
    (tmp_path / "视频.mp4").write_bytes(b"unrelated video")
    def forbidden(*args, **kwargs):
        raise AssertionError("不应复查视频")
    monkeypatch.setattr(checks.legacy_video, "parse_mp4", forbidden)
    result = Module("images_11").precheck(Task(ID, tmp_path))
    assert result.status == "ready"


def test_review10_unchanged_files_reuse_hash_and_changed_files_rehash(tmp_path, monkeypatch):
    image = picture(tmp_path / "主图1x1/1.jpg")
    prechecker = checks.MaterialPrechecker()
    opened = []
    original = Path.open
    def counted(path, mode="r", *args, **kwargs):
        # 哈希只按 rb 打开，图片读取也会打开，因此只跟踪哈希入口更精确。
        if path == image and mode == "rb":
            opened.append(path)
        return original(path, mode, *args, **kwargs)
    monkeypatch.setattr(Path, "open", counted)
    task = Task(ID, tmp_path)
    first = prechecker(task)["images_11"].fingerprint
    initial_count = len(opened)
    second = prechecker.check_module(task, "images_11").fingerprint
    # H1：完整图片校验与哈希均按 stat 复用；变更后两者都必须重新读取。
    cached_reads = len(opened) - initial_count
    assert first == second and initial_count >= 1 and cached_reads == 0
    Image.new("RGB", (120, 120), "red").save(image, format="JPEG")
    before = len(opened)
    changed = prechecker.check_module(task, "images_11").fingerprint
    assert changed != first and len(opened) - before == initial_count


@pytest.mark.parametrize("suffix,kind", [(".png", "PNG"), (".jpeg", "JPEG")])
def test_review11_long_image_accepts_png_and_jpeg_but_not_multiple(tmp_path, suffix, kind):
    path = picture(tmp_path / ("长图" + suffix), (80, 120), kind)
    result = precheck_task(Task(ID, tmp_path))["long_image"]
    assert result.status == "ready" and result.files == [path]
    picture(tmp_path / "长图.jpg", (80, 120))
    result = precheck_task(Task(ID, tmp_path))["long_image"]
    assert result.status == "invalid" and "同时存在" in result.reasons[0]
