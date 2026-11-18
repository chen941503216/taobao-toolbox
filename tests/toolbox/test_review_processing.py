"""Offline processing, source identity and schema-1 compatibility."""
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from toolbox.gui.service import ToolboxService
from toolbox.materials.precheck import save_reviewed_chart, precheck_module
from toolbox.models import Task
from sizechart.parse_chart import Chart


def recognize(*args, **kwargs):
    from toolbox.gui.recognition import recognize_chart
    return recognize_chart(*args, **kwargs)


def source(tmp_path, orientation=None):
    path = tmp_path / "尺码表.png"
    image = Image.new("RGB", (80, 40), "white")
    image.paste("red", (0, 0, 20, 20))
    if orientation:
        exif = image.getexif()
        exif[274] = orientation
        image.save(path, exif=exif)
    else:
        image.save(path)
    return path


def chart(path):
    return Chart(["尺寸", "体重"], [["S", "100-120"]])


def test_full_and_crop_use_temp_png_and_keep_original(tmp_path):
    path = source(tmp_path)
    original = path.read_bytes()
    seen = []
    def parse(filename):
        with Image.open(filename) as image:
            seen.append((Path(filename), image.size, image.getpixel((0, 0))))
        return chart(filename)
    full = recognize(path, parse)
    crop = recognize(path, parse, crop_box=(20, 0, 60, 30), weight_jin_to_kg=True)
    assert [entry[1] for entry in seen] == [(80, 40), (40, 30)]
    assert [entry[2] for entry in seen] == [(255, 0, 0), (255, 255, 255)]
    assert all(filename != path and not filename.exists() for filename, _, _ in seen)
    assert path.read_bytes() == original
    assert full["chart"].rows == [["S", "100-120"]]
    assert crop["chart"].rows == [["S", "50-60"]]
    assert crop["image_size"] == (80, 40)
    assert crop["processing"] == {"version": 1, "crop_box": [20, 0, 60, 30], "weight_jin_to_kg": True}
    assert Image.open(io.BytesIO(crop["source_preview_png"])).size == (80, 40)
    assert Image.open(io.BytesIO(crop["preview_png"])).size == (40, 30)


def test_exif_coordinate_system_shared_by_preview_and_parser(tmp_path):
    path = source(tmp_path, 6)
    before = path.read_bytes()
    seen = []
    def parse(filename):
        with Image.open(filename) as image:
            seen.append((image.size, image.getpixel((0, 0))))
        return chart(filename)
    result = recognize(path, parse, crop_box=(20, 0, 40, 20))
    assert result["image_size"] == (40, 80)
    assert seen == [((20, 20), (255, 0, 0))]
    assert Image.open(io.BytesIO(result["source_preview_png"])).getpixel((20, 0)) == (255, 0, 0)
    assert path.read_bytes() == before


@pytest.mark.parametrize("box", [(-1, 0, 20, 20), (0, 0, 81, 20), (1, 1, 1, 20), (0, 0, 7, 20),
                                    (0, 0, 20, 7), (False, 0, 20, 20), (0.0, 0, 20, 20), [0, 0, 20], "0022"])
def test_invalid_crops_never_invoke_parser(tmp_path, box):
    def parse(path):
        pytest.fail("invalid crop reached parser")
    with pytest.raises(ValueError):
        recognize(source(tmp_path), parse, crop_box=box)


def test_temp_cleanup_on_parser_exception(tmp_path):
    seen = []
    def parse(path):
        seen.append(Path(path))
        raise RuntimeError("parser failed")
    with pytest.raises(RuntimeError, match="parser failed"):
        recognize(source(tmp_path), parse)
    assert seen and not seen[0].exists()


def test_strict_conversion_flag(tmp_path):
    with pytest.raises(ValueError):
        recognize(source(tmp_path), chart, weight_jin_to_kg=1)


def test_old_review_load_never_reconverts_or_fabricates_processing(tmp_path):
    path = source(tmp_path)
    save_reviewed_chart(path, ["尺寸", "体重"], [["S", "50-60"]])
    service = ToolboxService.__new__(ToolboxService)
    service._ocr_parser = lambda path: pytest.fail("old review reran OCR")
    result = service._recognize("123456789001", path, True, None, True)
    assert result["rows"] == [["S", "50-60"]]
    assert result["processing"] is None
    save_reviewed_chart(path, result["headers"], result["rows"], processing=result["processing"])
    assert "processing" not in json.loads((tmp_path / "尺码表.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("processing", [
    {"version": True, "crop_box": None, "weight_jin_to_kg": False},
    {"version": 1, "crop_box": None, "weight_jin_to_kg": 1},
    {"version": 1, "crop_box": [0, 0, 81, 20], "weight_jin_to_kg": False},
    {"version": 1, "crop_box": [False, 0, 20, 20], "weight_jin_to_kg": False},
    {"version": 1, "crop_box": [0, 0, 7, 20], "weight_jin_to_kg": False},
    {"version": 1, "weight_jin_to_kg": False},
    [],
])
def test_invalid_processing_cannot_replace_review(tmp_path, processing):
    path = source(tmp_path)
    review = save_reviewed_chart(path, ["尺寸", "体重"], [["S", "50"]])
    original = review.read_bytes()
    with pytest.raises(ValueError):
        save_reviewed_chart(path, ["尺寸", "体重"], [["S", "60"]], processing=processing)
    assert review.read_bytes() == original


def test_processing_saved_validated_and_fingerprinted(tmp_path):
    path = source(tmp_path, 6)
    processing = {"version": 1, "crop_box": [0, 0, 40, 80], "weight_jin_to_kg": True}
    review = save_reviewed_chart(path, ["尺寸", "体重"], [["S", "50"]], processing=processing)
    data = json.loads(review.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1 and data["processing"] == processing
    task = Task("123456789001", tmp_path)
    first = precheck_module(task, "size_chart")
    assert first.status == "ready"
    data["processing"]["weight_jin_to_kg"] = False
    review.write_text(json.dumps(data), encoding="utf-8")
    assert precheck_module(task, "size_chart").fingerprint != first.fingerprint
    data["processing"]["crop_box"] = [0, 0, 80, 40]
    review.write_text(json.dumps(data), encoding="utf-8")
    assert precheck_module(task, "size_chart").status == "invalid"


def test_save_hash_guard_keeps_previous_review_and_removes_temp(tmp_path, monkeypatch):
    path = source(tmp_path)
    review = save_reviewed_chart(path, ["尺寸", "体重"], [["S", "50"]])
    original = review.read_bytes()
    write_text = Path.write_text
    def change_source_after_temp_write(filename, *args, **kwargs):
        result = write_text(filename, *args, **kwargs)
        if filename.name == "尺码表.json.tmp":
            Image.new("RGB", (80, 40), "blue").save(path)
        return result
    monkeypatch.setattr(Path, "write_text", change_source_after_temp_write)
    with pytest.raises(ValueError, match="保存期间"):
        save_reviewed_chart(path, ["尺寸", "体重"], [["S", "60"]])
    assert review.read_bytes() == original
    assert not (tmp_path / "尺码表.json.tmp").exists()


def test_atomic_replace_failure_preserves_review(tmp_path, monkeypatch):
    path = source(tmp_path)
    review = save_reviewed_chart(path, ["尺寸", "体重"], [["S", "50"]])
    original = review.read_bytes()
    def fail_replace(*args):
        raise OSError("replace failed")
    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        save_reviewed_chart(path, ["尺寸", "体重"], [["S", "60"]],
                            processing={"version": 1, "crop_box": None, "weight_jin_to_kg": True})
    assert review.read_bytes() == original


def test_preview_scaling_does_not_change_semantic_crop_coordinates(tmp_path):
    path = tmp_path / "尺码表.png"
    Image.new("RGB", (2000, 1000), "white").save(path)
    seen = []
    def parse(filename):
        with Image.open(filename) as image:
            seen.append(image.size)
        return chart(filename)
    result = recognize(path, parse, crop_box=[1000, 0, 2000, 1000])
    assert seen == [(1000, 1000)]
    assert result["image_size"] == (2000, 1000)
    assert result["processing"]["crop_box"] == [1000, 0, 2000, 1000]
    assert Image.open(io.BytesIO(result["source_preview_png"])).size == (840, 420)
    assert Image.open(io.BytesIO(result["preview_png"])).size == (420, 420)
