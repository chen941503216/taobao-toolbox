"""美工交付包按尺寸特征归位、人工给名 SKU 点选匹配与就近尺码提取回归测试。"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from toolbox.materials.precheck import precheck_module, precheck_task
from toolbox.models import Task
from toolbox.organizer.workspace import MaterialWorkspace


ITEM_ID = "1098765432100"


def _pic(path, size, *, kind="JPEG", color=(120, 140, 160)):
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "RGBA" if kind == "PNG" and isinstance(color, tuple) and len(color) == 4 else "RGB"
    Image.new(mode, size, color).save(path, format=kind)
    return path


def test_designer_package_detail_alias_and_batch_auto_organize(tmp_path):
    root = tmp_path / "10月23日开价新品"
    item = root / "270176 枫糖裤"
    # 美工产出的混装目录：1:1、3:4、2160 长图
    for i in range(1, 6):
        _pic(item / f"商品图/{i}.jpg", (300, 300))
        _pic(item / f"商品图/1920-{i}.jpg", (300, 400))
    _pic(item / "商品图/2160.jpg", (300, 450))
    # 美工产出的详情目录（名为「详情」，其中一张恰好 3:4，不能被拆到主图）
    for name, size in [
        ("小Q详情页_01.jpg", (150, 36)),
        ("小Q详情页_02.jpg", (150, 200)),  # 恰好 3:4
        ("小Q详情页_03.jpg", (150, 64)),
        ("小Q详情页_06.jpg", (150, 84)),
        ("小Q详情页_07.jpg", (150, 140)),
    ]:
        _pic(item / "详情" / name, size)
    # 给美工的参考原片与截图（根目录 + 高清/）
    for i in range(1, 9):
        _pic(item / f"原片_{i}.jpg", (400, 400))
    _pic(item / "截图.png", (479, 222), kind="PNG")
    _pic(item / "高清/1.jpg", (230, 409))

    ws = MaterialWorkspace(root)
    initial = ws.inspect_item(item.name)
    assert initial["modules"]["detail"]["status"] == "ready"
    assert len(initial["modules"]["detail"]["files"]) == 5
    assert initial["modules"]["images_11"]["status"] == "no_material"
    assert initial["modules"]["images_34"]["status"] == "no_material"
    assert initial["modules"]["long_image"]["status"] == "no_material"
    assert len(initial["candidate_pool"]["images_11"]) == 13
    assert len(initial["candidate_pool"]["images_34"]) == 5
    assert len(initial["candidate_pool"]["long_image"]) == 1
    assert len(initial["candidate_pool"]["other"]) == 2

    summary = ws.batch_auto_organize()
    assert summary["organized_count"] == 1
    assert summary["organized_folders"] == ["270176 枫糖裤"]

    after = ws.inspect_item(item.name)
    assert after["modules"]["images_11"]["status"] == "ready"
    assert after["modules"]["images_11"]["ordered_files"] == ["1.jpg", "2.jpg", "3.jpg", "4.jpg", "5.jpg"]
    assert after["modules"]["images_34"]["status"] == "ready"
    assert len(after["modules"]["images_34"]["ordered_files"]) == 5
    assert after["modules"]["long_image"]["status"] == "ready"
    assert (item / "长图.jpg").is_file()
    assert after["modules"]["detail"]["status"] == "ready"
    # 未采纳的原片 1:1 仍保留在备选池，参考原片留在 other，不能阻塞或被误删
    assert len(after["candidate_pool"]["images_11"]) == 8
    assert all((item / f"原片_{i}.jpg").is_file() for i in range(1, 9))
    assert (item / "截图.png").is_file()
    assert (item / "高清/1.jpg").is_file()

    # 离线 precheck 直接通过四个模块
    task = Task(ITEM_ID, item, "270176 枫糖裤")
    checks = precheck_task(task)
    for mod in ("images_11", "images_34", "long_image", "detail"):
        assert checks[mod].status == "ready"


def test_over_five_same_dir_not_auto_crammed_and_same_width_custom_detail_group_detected(tmp_path):
    root = tmp_path / "materials"
    item = root / "270272 耳饰"
    # 根目录 6 张 1:1 无法无歧义选 5 张
    for i in range(1, 4):
        _pic(item / f"金色{i}.jpg", (200, 200))
        _pic(item / f"银色{i}.jpg", (200, 200))
    # 自定义目录名「切片」：同宽 150px、多高度、其中 1 张恰好 3:4
    for name, size in [
        ("slice_1.jpg", (150, 40)),
        ("slice_2.jpg", (150, 200)),  # 3:4
        ("slice_3.jpg", (150, 70)),
        ("slice_4.png", (150, 90)),
    ]:
        _pic(item / "切片" / name, size, kind="PNG" if name.endswith(".png") else "JPEG", color=(255, 0, 0, 0))

    ws = MaterialWorkspace(root)
    view = ws.inspect_item(item.name)
    assert len(view["candidate_pool"]["detail_groups"]) == 1
    assert view["candidate_pool"]["detail_groups"][0]["folder"] == "切片"
    assert view["candidate_pool"]["images_34"] == []  # 3:4 详情切片未被拆去主图
    assert len(view["candidate_pool"]["images_11"]) == 6

    res = ws.auto_organize_item(item.name)
    # 同宽详情组自动归入 详情图/（且 PNG 自动转白底真 JPG）
    assert res["modules"]["detail"]["status"] == "ready"
    assert res["modules"]["detail"]["ordered_files"] == ["slice_1.jpg", "slice_2.jpg", "slice_3.jpg", "slice_4.jpg"]
    assert not (item / "切片/slice_4.png").exists()
    assert any(p.name.endswith("slice_4.png") for p in (item / ".originals").iterdir())
    # 超 5 张同目录 1:1 不硬塞进主图1x1
    assert res["modules"]["images_11"]["status"] == "no_material"

    # 人工点选两张入主图1x1
    placed = ws.place_candidates(item.name, [
        {"relpath": "金色1.jpg", "target_module": "images_11"},
        {"relpath": "银色1.jpg", "target_module": "images_11"},
    ])
    assert placed["modules"]["images_11"]["status"] == "ready"
    assert placed["modules"]["images_11"]["ordered_files"] == ["金色1.jpg", "银色1.jpg"]


def test_place_candidates_rejects_duplicate_and_managed_files_and_supports_webp(tmp_path):
    root = tmp_path / "materials"
    item = root / ITEM_ID
    _pic(item / "主图1x1/existing.jpg", (200, 200))
    _pic(item / "pic.webp", (200, 300), kind="WEBP")
    ws = MaterialWorkspace(root)
    with pytest.raises(ValueError, match="未入槽"):
        ws.place_candidates(item.name, [{"relpath": "主图1x1/existing.jpg", "target_module": "images_11"}])
    with pytest.raises(ValueError, match="重复"):
        ws.place_candidates(item.name, [
            {"relpath": "pic.webp", "target_module": "long_image"},
            {"relpath": "pic.webp", "target_module": "long_image"},
        ])
    res = ws.place_candidates(item.name, [{"relpath": "pic.webp", "target_module": "long_image"}])
    assert res["modules"]["long_image"]["status"] == "ready"
    assert (item / "长图.jpg").read_bytes().startswith(b"\xff\xd8\xff")
    assert not (item / "pic.webp").exists()


def test_human_sku_targets_copy_from_above_rename_and_remove(tmp_path):
    root = tmp_path / "materials"
    item = root / ITEM_ID
    main1 = _pic(item / "主图1x1/1.jpg", (200, 200), color=(200, 50, 50))
    main_png = _pic(item / "商品图/alt.png", (200, 200), kind="PNG", color=(10, 20, 30, 0))
    main1_bytes = main1.read_bytes()

    ws = MaterialWorkspace(root)
    rev1 = ws.inspect_item(item.name)["revision"]
    # 先由人工给出 SKU 名称
    after_targets = ws.save_sku_targets(item.name, ["金色", "银色"], expected_revision=rev1)
    assert after_targets["revision"] != rev1
    assert after_targets["modules"]["sku_images"]["colors"] == ["金色", "银色"]
    assert after_targets["modules"]["sku_images"]["has_custom_targets"] is True
    assert precheck_module(Task(ITEM_ID, item), "sku_images").status == "no_material"

    # 从上方主图和备选 PNG 复制配图，允许一图配多色，且原主图与备选原片完全保留不进 .originals/
    rev2 = after_targets["revision"]
    mapped = ws.apply_sku_mapping(
        item.name,
        [
            {"source_relpath": "主图1x1/1.jpg", "color_name": "金色"},
            {"source_relpath": "主图1x1/1.jpg", "color_name": "香槟金"},
            {"source_relpath": "商品图/alt.png", "color_name": "银色"},
        ],
        copy_sources=True,
        expected_revision=rev2,
    )
    assert main1.is_file() and main1.read_bytes() == main1_bytes
    assert main_png.is_file()
    assert not (item / ".originals").exists()
    assert (item / "SKU图/金色.jpg").read_bytes() == main1_bytes
    assert (item / "SKU图/香槟金.jpg").read_bytes() == main1_bytes
    with Image.open(item / "SKU图/银色.jpg") as silver:
        assert silver.format == "JPEG" and silver.getpixel((0, 0)) == (255, 255, 255)
    assert mapped["modules"]["sku_images"]["colors"] == ["金色", "银色", "香槟金"]
    assert mapped["modules"]["sku_images"]["status"] == "ready"
    assert precheck_module(Task(ITEM_ID, item), "sku_images").status == "ready"

    # 改名迁移图片并备份旧图；移除色槽备份图片
    renamed = ws.save_sku_targets(
        item.name, ["流光金", "银色", "香槟金"], rename_from={"金色": "流光金"}
    )
    assert not (item / "SKU图/金色.jpg").exists()
    assert (item / "SKU图/流光金.jpg").read_bytes() == main1_bytes
    assert renamed["modules"]["sku_images"]["colors"] == ["流光金", "银色", "香槟金"]
    assert any(p.name.endswith("_金色.jpg") for p in (item / ".originals").iterdir())

    removed = ws.save_sku_targets(
        item.name, ["流光金", "银色"], remove_deleted_files=True, removed_colors=["香槟金"]
    )
    assert not (item / "SKU图/香槟金.jpg").exists()
    assert removed["modules"]["sku_images"]["colors"] == ["流光金", "银色"]
    assert any(p.name.endswith("_香槟金.jpg") for p in (item / ".originals").iterdir())


def test_size_chart_scan_prefers_detail_only_and_batch_bind_unique_codes(tmp_path):
    root = tmp_path / "materials"
    item = root / "270176 枫糖裤"
    other = root / "2702 模糊款"
    ambiguous = root / "999888 重复款"
    for p in (other, ambiguous):
        p.mkdir(parents=True)
    _pic(item / "详情/01.jpg", (150, 200))
    _pic(item / "详情/06_chart.jpg", (150, 90))
    _pic(item / "CAD原表.png", (400, 250), kind="PNG")

    ws = MaterialWorkspace(root)
    scanned_files = []

    def fake_ocr(path):
        # _ocr temp file lives in item root; verify OCR runs exactly twice (the 2 detail images)
        scanned_files.append(path)
        return [SimpleNamespace(text="尺码 裤长 腰围", box=[[0, 10], [100, 10], [100, 40], [0, 40]])]

    candidates = ws.scan_size_chart_candidates(item.name, ocr_runner=fake_ocr)
    assert len(scanned_files) == 2
    assert {c["relpath"] for c in candidates} == {"详情/01.jpg", "详情/06_chart.jpg"}

    # 直接整图设为尺码表截图（不传 crop_box）
    extracted = ws.extract_size_chart(item.name, "详情/06_chart.jpg")
    assert extracted["modules"]["size_chart"]["files"][0]["name"] == "尺码表.png"
    with Image.open(item / "尺码表.png") as chart:
        assert chart.size == (150, 90)

    # 批量唯一款号绑定：270176 唯一命中；2702 不应误配 270255；999888 命中两条也不误绑
    catalog = [
        {"item_id": "1000000000001", "outer_id": "", "title": "小Q家新款羊毛【枫糖裤】270176"},
        {"item_id": "1000000000002", "outer_id": "", "title": "小Q家270255神裤"},
        {"item_id": "1000000000003", "outer_id": "999888", "title": "重复款甲"},
        {"item_id": "1000000000004", "outer_id": "999888", "title": "重复款乙"},
    ]
    bound = ws.batch_bind_catalog(catalog)
    assert bound["bound_count"] == 1
    assert bound["bound"] == [{"from": "270176 枫糖裤", "to": "1000000000001_270176 枫糖裤", "item_id": "1000000000001"}]
    assert (root / "2702 模糊款").is_dir()
    assert (root / "999888 重复款").is_dir()
