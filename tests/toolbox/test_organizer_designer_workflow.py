"""美工交付包按尺寸特征归位、人工给名 SKU 点选匹配与就近尺码提取回归测试。"""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openpyxl import Workbook
from PIL import Image

from toolbox.engine.driver import DriverError
from toolbox.gui.service import ToolboxService
from toolbox.materials.precheck import precheck_module, precheck_task
from toolbox.models import Task
from toolbox.organizer.catalog import import_catalog_table, load_catalog, save_catalog, update_catalog
from toolbox.organizer.workspace import MaterialWorkspace
from .pack_d_http import memory_http  # noqa: F401
from .test_pack_d_organizer_server import request
from .test_phase6a_service import RealStub, Session, cmd, real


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

    originals = {p: p.read_bytes() for p in item.rglob('*') if p.is_file()}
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
    # 归位写入副本，已使用和未使用的原片都保留在备选池。
    assert {p: p.read_bytes() for p in originals} == originals
    assert len(after["candidate_pool"]["images_11"]) == 13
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
    # 超过 5 张的 1:1 候选（含错命名为 2160 的 1:1 图及 9:16 竖图原片）
    for i in range(1, 4):
        _pic(item / f"金色{i}.jpg", (200, 200))
        _pic(item / f"银色{i}.jpg", (200, 200))
    _pic(item / "2160_square.jpg", (300, 300))  # 虽含 2160，但实际为 1:1，绝不进长图备选
    _pic(item / "竖图_raw.jpg", (230, 409))     # 虽含 竖图，但实际为 9:16，只能进 other 参考原片
    _pic(item / "商品图/2160.jpg", (300, 450))
    _pic(item / "高清/long_23.jpg", (200, 300))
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
    # 严格按比例分池：2160_square.jpg 进 images_11，竖图_raw.jpg 进 other，long_image 只包含严格 2:3 图
    assert {c["name"] for c in view["candidate_pool"]["long_image"]} == {"2160.jpg", "long_23.jpg"}
    assert all(c["ratio_ok"] for c in view["candidate_pool"]["long_image"])
    assert {c["name"] for c in view["candidate_pool"]["other"]} == {"竖图_raw.jpg"}
    assert len(view["candidate_pool"]["images_11"]) == 7

    res = ws.auto_organize_item(item.name)
    # 同宽详情组自动归入 详情图/（且 PNG 自动转白底真 JPG）
    assert res["modules"]["detail"]["status"] == "ready"
    assert res["modules"]["detail"]["ordered_files"] == ["slice_1.jpg", "slice_2.jpg", "slice_3.jpg", "slice_4.jpg"]
    assert (item / "切片/slice_4.png").is_file()
    with Image.open(item / "切片/slice_4.png") as original, Image.open(item / "详情图/slice_4.jpg") as copy:
        assert original.size == copy.size and original.mode == "RGBA" and copy.mode == "RGB"
    # 1:1 自动填满前 5 槽，来源仍留在备选池；长图优先选中 2160.jpg
    assert res["modules"]["images_11"]["status"] == "ready"
    assert len(res["modules"]["images_11"]["ordered_files"]) == 5
    assert len(res["candidate_pool"]["images_11"]) == 7
    assert res["modules"]["long_image"]["status"] == "ready"
    assert (item / "长图.jpg").is_file()
    assert [c["name"] for c in res["candidate_pool"]["long_image"]] == ["2160.jpg", "long_23.jpg"]

    # 使用备选图替换第 3 槽主图：原第 3 张保留到 备选/ 并回到 1:1 备选池，位置 #3 不变
    third_name = res["modules"]["images_11"]["ordered_files"][2]
    swap_cand = res["candidate_pool"]["images_11"][5]["relpath"]
    swapped = ws.place_candidates(item.name, [{
        "relpath": swap_cand,
        "target_module": "images_11",
        "replace_file": third_name,
    }])
    assert swapped["modules"]["images_11"]["ordered_files"][2] == Path(swap_cand).name
    assert (item / "备选" / third_name).is_file()
    assert any(c["relpath"] == f"备选/{third_name}" for c in swapped["candidate_pool"]["images_11"])

    # 一键替换长图：旧 长图.jpg 退回 备选/ 并留在长图备选池
    swapped_long = ws.place_candidates(item.name, [{
        "relpath": "高清/long_23.jpg",
        "target_module": "long_image",
        "replace": True,
    }])
    assert swapped_long["modules"]["long_image"]["status"] == "ready"
    assert (item / "长图.jpg").is_file() and (item / "高清/long_23.jpg").is_file()
    assert (item / "备选/长图.jpg").is_file()
    assert {c["relpath"] for c in swapped_long["candidate_pool"]["long_image"]} == {
        c["relpath"] for c in res["candidate_pool"]["long_image"]
    } | {"备选/长图.jpg"}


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
    assert (item / "pic.webp").is_file()


def test_repeated_manual_slot_replacements_preserve_source_and_full_resolution(tmp_path):
    root = tmp_path / "materials"
    item = root / ITEM_ID
    first = _pic(item / "商品图/1920-1.jpg", (1440, 1920), color="red")
    second = _pic(item / "商品图/1920-2.jpg", (1440, 1920), color="blue")
    replacement_sources = {p: p.read_bytes() for p in (first, second)}
    original = _pic(item / "主图3x4/1.jpg", (1440, 1920), color="green")
    original_bytes = original.read_bytes()
    ws = MaterialWorkspace(root)
    slot = original.name
    for source in (first, second, first):
        view = ws.place_candidates(item.name, [{
            "relpath": source.relative_to(item).as_posix(), "target_module": "images_34", "replace_file": slot,
        }])
        slot, = view["modules"]["images_34"]["ordered_files"]
        target = item / "主图3x4" / slot
        assert target.read_bytes() == replacement_sources[source]
        with Image.open(target) as image:
            assert image.size == (1440, 1920)
        assert all(p.read_bytes() == data for p, data in replacement_sources.items())
    assert (item / "备选/1.jpg").read_bytes() == original_bytes


def test_png_original_and_verified_jpg_copy_fill_only_one_slot_after_reopen(tmp_path):
    root = tmp_path / "materials"
    item = root / ITEM_ID
    png = _pic(item / "原图.png", (120, 160), kind="PNG")
    before = png.read_bytes()
    _pic(item / "原图.jpg", (120, 160), color="red")  # same stem but a different photograph
    ws = MaterialWorkspace(root)
    ws.convert_pngs(item.name)
    ws = MaterialWorkspace(root)
    view = ws.auto_organize_item(item.name)
    assert view["png_count"] == 0
    assert view["modules"]["images_34"]["ordered_files"] == ["原图.jpg", "原图_2.jpg"]
    assert png.read_bytes() == before
    (item / "原图_2.jpg").unlink()
    assert ws.inspect_item(item.name)["png_count"] == 1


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
    assert bound["bound"] == [{"from": "270176 枫糖裤", "to": "270176 枫糖裤", "item_id": "1000000000001"}]
    assert (item / "详情/01.jpg").is_file()
    assert (root / "2702 模糊款").is_dir()
    assert (root / "999888 重复款").is_dir()


def test_hlg_qianniu_multirow_sku_export_aggregates_colors_and_strips_specs(tmp_path):
    table = tmp_path / "hlg_sku_export.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.append(["宝贝ID", "商品标题", "商品编码", "销售属性", "SKU规格"])
    sheet.append(["1000000000101", "枫糖裤", "270176", "主要颜色:雅致黑;尺码:S", "雅致黑;S"])
    sheet.append(["1000000000101", "", "", "主要颜色:雅致黑;尺码:M", "雅致黑;M"])
    sheet.append(["1000000000101", "", "", "主要颜色:奶昔白;尺码:S", "奶昔白;S"])
    sheet.append(["1000000000102", "两件套", "270188", "", "款式:杏色两件套;参考身高:160"])
    sheet.append(["1000000000102", "", "", "1627207:28341:燕麦灰;20509:28314:L", ""])
    book.save(table)

    imported = import_catalog_table(table)
    assert imported["warnings"] == []
    by_id = {e["item_id"]: e for e in imported["entries"]}
    assert set(by_id) == {"1000000000101", "1000000000102"}
    assert by_id["1000000000101"]["outer_id"] == "270176"
    assert by_id["1000000000101"]["title"] == "枫糖裤"
    assert by_id["1000000000101"]["colors"] == ["雅致黑", "奶昔白"]
    assert by_id["1000000000102"]["outer_id"] == "270188"
    assert by_id["1000000000102"]["colors"] == ["杏色两件套", "燕麦灰"]

    space = tmp_path / "space"
    space.mkdir()
    update_catalog(space, imported["entries"])

    # 重复宝贝ID列仍然拒绝
    dup = tmp_path / "dup.xlsx"
    dup_book = Workbook()
    dup_sheet = dup_book.active
    dup_sheet.append(["宝贝ID", "商品ID", "颜色"])
    dup_sheet.append(["1000000000101", "1000000000101", "黑色"])
    dup_book.save(dup)
    with pytest.raises(ValueError, match="重复的 item_id 列"):
        import_catalog_table(dup)

    # 清除 .sku_targets.json 覆盖并恢复索引颜色时，原文件进 .originals/，SKU图/*.jpg 保留不动
    mat_root = tmp_path / "materials"
    item_dir = mat_root / "1000000000101_枫糖裤"
    sku_img = _pic(item_dir / "SKU图/雅致黑.jpg", (100, 100))
    sku_bytes = sku_img.read_bytes()
    ws = MaterialWorkspace(mat_root)
    ws.save_sku_targets(item_dir.name, ["手填色"])
    assert (item_dir / ".sku_targets.json").is_file()
    reset = ws.inspect_item(
        ws.save_sku_targets(item_dir.name, [], reset_to_catalog=True)["folder_name"],
        load_catalog(space),
    )
    assert not (item_dir / ".sku_targets.json").exists()
    assert any(".sku_targets.json" in p.name for p in (item_dir / ".originals").iterdir())
    assert sku_img.read_bytes() == sku_bytes
    assert reset["modules"]["sku_images"]["has_custom_targets"] is False
    assert reset["modules"]["sku_images"]["colors"] == ["雅致黑", "奶昔白"]


def test_live_sku_sync_readonly_gates_pacing_and_checkpoint_recovery(tmp_path, memory_http):
    root = tmp_path / "materials"
    unbound = root / "270000_未绑草稿"
    item1 = root / "1000000000201_单品甲"
    unbound.mkdir(parents=True)
    _pic(item1 / "主图1x1/1.jpg", (120, 120))
    existing_sku = _pic(item1 / "SKU图/金色.jpg", (120, 120), color=(210, 180, 40))
    existing_bytes = existing_sku.read_bytes()

    ws = MaterialWorkspace(root)
    ws.save_sku_targets(item1.name, ["手填旧色"])

    specs = {
        "1000000000201": {"title": "后台标题甲", "colors": ["金色", "银色"]},
        "1000000000202": {"title": "后台标题乙", "colors": ["米白", "奶杏"]},
        "1000000000203": {"title": "后台标题丙", "error": DriverError("no_entry", "该类目无颜色行")},
        "1000000000204": {"title": "后台标题丁", "error": DriverError("captcha", "触发滑块")},
    }
    drivers = []
    waits = []

    class SkuRealStub(RealStub):
        async def open(self, item_id):
            await super().open(item_id)

        async def read_title(self):
            self._require_page()
            return specs[self.item_id]["title"]

        async def read_current(self, module):
            self._require_page()
            self.calls.append({"action": "read_current", "item_id": self.item_id, "module": module})
            info = specs[self.item_id]
            if module == "sku_images" and "error" in info:
                raise info["error"]
            return {"entry": True, "colors": list(info["colors"]), "images": []}

    def make_driver(session, output_dir=None, status_callback=None):
        drv = SkuRealStub(session, output_dir=output_dir, status_callback=status_callback)
        drivers.append(drv)
        return drv

    async def fake_sleep(seconds):
        waits.append(seconds)
        await asyncio.sleep(0)

    registry = tmp_path / "registration.json"
    registry.write_text('{"images_11":{"verified":true,"verified_at":"t","evidence":"stub"}}', encoding="utf-8")
    service = ToolboxService(
        tmp_path / "data",
        session_factory=Session,
        real_driver_factory=make_driver,
        registry_path=registry,
        engine_options={"lock_path": tmp_path / "machine.lock", "sleep": fake_sleep, "random_uniform": lambda a, b: a},
        browser_opener=Mock(),
    )
    service.ready.result(timeout=10)
    try:
        cmd(service, "open_organizer", root=str(root))
        server = service._organizer

        # 1) 模拟模式拒绝读取后台 SKU；GET 只读路径也拒绝
        status, _, body = request(server, "GET", "/api/sync_live_skus?folder_name=" + item1.name)
        assert status == 400
        status, _, body = request(server, "POST", "/api/sync_live_skus", {"scope": server.scope, "folder_name": item1.name})
        assert status == 400 and "真实模式" in json.loads(body)["error"]

        # 2) 切换真实模式：店铺名不符立即拒止并关页，不写入 catalog_cache.json
        real(service)
        service._profiles.bind("default", "另一店")
        driver = drivers[-1]
        assert driver.calls == []
        status, _, body = request(server, "POST", "/api/sync_live_skus", {"scope": server.scope, "folder_name": item1.name})
        assert status == 400 and "另一店" in json.loads(body)["error"]
        assert driver.working is None and driver.count("close") == 1
        assert load_catalog(service.data_path) == []

        # 3) 切到新真实店铺空间：先验证未绑草稿拒绝、已有 outer_id 在刷新后保留、单款同步生效
        cmd(service, "shop_create", display_name="甲店空间", shop_id="shop-a")
        cmd(service, "shop_switch", shop_id="shop-a")
        driver = drivers[-1]
        save_catalog(service.data_path, [{"item_id": "1000000000201", "outer_id": "K201", "title": "旧标题"}])

        status, _, body = request(server, "POST", "/api/sync_live_skus", {"scope": server.scope, "folder_name": unbound.name})
        assert status == 400 and "绑定宝贝 ID" in json.loads(body)["error"]

        status, _, body = request(server, "POST", "/api/sync_live_skus", {"scope": server.scope, "folder_name": item1.name})
        assert status == 200, body.decode("utf-8")
        res = json.loads(body)
        assert res["mode"] == "single" and res["synced_count"] == 1 and res["shop_name"] == "甲店"
        assert res["synced"][0]["colors"] == ["金色", "银色"]
        assert driver.readonly_checks == [True, True]
        assert driver.count("submit") == 0 and driver.count("add") == 0 and driver.count("delete") == 0
        assert driver.working is None

        cached = {e["item_id"]: e for e in load_catalog(service.data_path)}
        assert cached["1000000000201"]["outer_id"] == "K201"
        assert cached["1000000000201"]["title"] == "后台标题甲"
        assert cached["1000000000201"]["colors"] == ["金色", "银色"]
        assert not (item1 / ".sku_targets.json").exists()
        assert any(".sku_targets.json" in p.name for p in (item1 / ".originals").iterdir())
        assert existing_sku.read_bytes() == existing_bytes

        # 4) 整批增量同步：跳过已有颜色的 item1；item2 成功；item3 no_entry 记警告继续；item4 滑块停下但保留前面成果
        (root / "1000000000202_正常款乙").mkdir()
        (root / "1000000000203_无颜色款丙").mkdir()
        (root / "1000000000204_滑块款丁").mkdir()
        waits.clear()

        status, _, body = request(server, "POST", "/api/sync_live_skus", {"scope": server.scope})
        assert status == 200, body.decode("utf-8")
        batch = json.loads(body)
        assert batch["mode"] == "batch"
        assert batch["skipped_count"] == 1
        assert batch["synced_count"] == 1
        assert batch["synced"][0]["item_id"] == "1000000000202"
        assert batch["synced"][0]["colors"] == ["米白", "奶杏"]
        assert len(batch["warnings"]) == 1 and "1000000000203" in batch["warnings"][0]
        assert "1000000000204" in batch["stopped_error"] and "触发滑块" in batch["stopped_error"]
        assert waits == [2.5, 2.5]
        assert driver.count("submit") == 0 and driver.working is None

        cached = {e["item_id"]: e for e in load_catalog(service.data_path)}
        assert cached["1000000000202"]["colors"] == ["米白", "奶杏"]
        assert cached["1000000000203"]["title"] == "后台标题丙"
        assert "1000000000204" not in cached

        # 5) 全部已绑款都已有颜色时，不打开浏览器直接返回 already_complete
        done_root = tmp_path / "done_materials"
        (done_root / "1000000000201_单品甲").mkdir(parents=True)
        cmd(service, "open_organizer", root=str(done_root))
        calls_before = len(driver.calls)
        status, _, body = request(server, "POST", "/api/sync_live_skus", {"scope": server.scope})
        assert status == 200
        done_res = json.loads(body)
        assert done_res["already_complete"] is True and done_res["skipped_count"] == 1
        assert len(driver.calls) == calls_before
    finally:
        service.close().result(timeout=10)


def test_thumbnail_endpoint_cache_headers_lock_freedom_and_exif_rgba(tmp_path, memory_http):
    import io
    from urllib.parse import quote
    from toolbox.organizer.server import OrganizerServer

    root = tmp_path / "materials"
    space = tmp_path / "space"
    space.mkdir()
    folder = root / "1000000000301_测试大图"
    (folder / "主图1x1").mkdir(parents=True)
    # 旋转 EXIF JPG 与带透明通道的 RGBA PNG
    exif = Image.Exif()
    exif[274] = 6  # 旋转 90 度：原始 1000x800，视觉尺寸 800x1000
    Image.new("RGB", (1000, 800), (20, 90, 160)).save(folder / "主图1x1/rot.jpg", format="JPEG", exif=exif)
    Image.new("RGBA", (900, 900), (255, 0, 0, 0)).save(folder / "主图1x1/alpha.png", format="PNG")

    srv = OrganizerServer(root, space)
    try:
        rot_q = quote(f"{folder.name}/主图1x1/rot.jpg", safe="")
        alpha_q = quote(f"{folder.name}/主图1x1/alpha.png", safe="")

        # 无 v 参数仍保留 no-store；带 v 参数返回 private immutable 缓存头
        s_plain, h_plain, b_plain = request(srv, path=f"/image?path={rot_q}")
        assert s_plain == 200 and h_plain["Cache-Control"] == "no-store"

        s_thumb, h_thumb, b_thumb = request(srv, path=f"/image?path={rot_q}&v=1_1&w=320")
        assert s_thumb == 200 and h_thumb["Cache-Control"] == "private, max-age=3600, immutable"
        assert h_thumb["Content-Type"] == "image/jpeg"
        with Image.open(io.BytesIO(b_thumb)) as im:
            assert im.width <= 320 and im.height > im.width  # EXIF 已转正为竖图

        # RGBA PNG 缩略图安全合成为白底 JPEG
        s_png, h_png, b_png = request(srv, path=f"/image?path={alpha_q}&v=1_2&w=750")
        assert s_png == 200 and h_png["Content-Type"] == "image/jpeg"
        with Image.open(io.BytesIO(b_png)) as im:
            assert im.width == 750 and im.getpixel((0, 0)) >= (250, 250, 250)

        # 非法缩略尺寸与多余参数拒绝 400
        assert request(srv, path=f"/image?path={rot_q}&w=999")[0] == 400
        assert request(srv, path=f"/image?path={rot_q}&w=320&extra=1")[0] == 400

        # 证明 /image 不被 server._lock 阻塞（无锁并行读取）
        import threading
        srv._lock.acquire()
        results = []
        try:
            t = threading.Thread(target=lambda: results.append(request(srv, path=f"/image?path={rot_q}&v=1_1&w=320")[0]))
            t.start()
            t.join(timeout=2)
            assert not t.is_alive() and results == [200]
        finally:
            srv._lock.release()
    finally:
        srv.close()


def test_move_cache_inheritance_and_single_inspect_per_write(tmp_path, monkeypatch):
    from toolbox.organizer.server import OrganizerServer
    from toolbox.materials import precheck as precheck_mod

    root = tmp_path / "materials"
    space = tmp_path / "space"
    space.mkdir()
    folder = root / "1000000000302_缓存继承"
    folder.mkdir(parents=True)
    _pic(folder / "1.jpg", (400, 400))
    _pic(folder / "2.jpg", (400, 400))

    srv = OrganizerServer(root, space)
    try:
        # 相同素材根目录 configure / open 复用同一个 MaterialWorkspace 与缓存
        ws_before = srv.workspace
        srv.configure(root, space, "店铺2")
        assert srv.workspace is ws_before

        st = srv.perform("state", {}, readonly=True)
        rev = st["items"][0]["revision"]

        inspect_calls = []
        orig_inspect = ws_before.inspect_item
        def tracked_inspect(*args, **kwargs):
            inspect_calls.append(args[0])
            return orig_inspect(*args, **kwargs)
        monkeypatch.setattr(ws_before, "inspect_item", tracked_inspect)

        precheck_calls = []
        orig_precheck = ws_before.prechecker
        def tracked_precheck(task):
            precheck_calls.append(task.material_dir.name)
            return orig_precheck(task)
        monkeypatch.setattr(ws_before, "prechecker", tracked_precheck)

        # 单次 place_candidates：_revision_guard 走 item_revision，server.perform 命中 (folder, rev) 视图缓存，prechecker 只跑 1 次！
        placed = srv.perform("place", {
            "scope": srv.scope,
            "folder_name": folder.name,
            "expected_revision": rev,
            "assignments": [{"relpath": "1.jpg", "target_module": "images_11"}],
        })
        assert len(precheck_calls) == 1
        assert len(inspect_calls) >= 1

        # 从 主图1x1 -> order 调序也只跑 1 次 prechecker；且被移动图片已继承 check_image 结果不重复全像素解码
        precheck_calls.clear()
        decoded_moves = []
        orig_check_img = precheck_mod._check_image
        def tracked_check(path, settings):
            decoded_moves.append(path.name)
            return orig_check_img(path, settings)
        monkeypatch.setattr(precheck_mod, "_check_image", tracked_check)

        # 再放入 2.jpg 后调序：2.jpg 首次入槽解码 1 次，之后调序因 hash_cache 命中不再重解码 1.jpg / 2.jpg
        placed2 = srv.perform("place", {
            "scope": srv.scope,
            "folder_name": folder.name,
            "expected_revision": placed["revision"],
            "assignments": [{"relpath": "2.jpg", "target_module": "images_11"}],
        })
        assert decoded_moves == ["2.jpg"]
        decoded_moves.clear()
        reordered = srv.perform("order", {
            "scope": srv.scope,
            "folder_name": folder.name,
            "module": "images_11",
            "ordered_files": ["2.jpg", "1.jpg"],
            "disabled_files": [],
            "expected_revision": placed2["revision"],
        })
        assert reordered["modules"]["images_11"]["ordered_files"] == ["2.jpg", "1.jpg"]
        assert decoded_moves == []
    finally:
        srv.close()


def test_open_organizer_auto_populates_respects_clear_and_supports_single_item_root(tmp_path, memory_http):
    from urllib.parse import quote
    from .test_phase6a_service import service_factory

    # 1) 汇总根目录打开即自动填充空槽；清空后保留记录不再回填，仅单款强制「按比例归位」时重填
    batch_root = tmp_path / "10月23日开价新品"
    item = batch_root / "270176 枫糖裤"
    for i in range(1, 6):
        _pic(item / f"商品图/d{i}.jpg", (300, 300), color=(200, 10, 10))
        _pic(item / f"商品图/1920-{i}.jpg", (300, 400))
    _pic(item / "商品图/2160.jpg", (200, 300))
    for i in range(1, 6):
        _pic(item / f"原片_{i}.jpg", (400, 400), color=(10, 10, 200))
    for i, size in enumerate([(150, 40), (150, 90), (150, 120), (150, 60)], 1):
        _pic(item / f"详情/dt_{i}.jpg", size)

    # 2) 直接打开单品目录也能正确识别、优先选商品图/并支持绑定 ID 与任务同步
    single_root = tmp_path / "270225 单品直开"
    for i in range(1, 6):
        _pic(single_root / f"商品图/s{i}.jpg", (300, 300), color=(20, 180, 20))
    _pic(single_root / "原片_extra.jpg", (400, 400), color=(90, 90, 90))
    _pic(single_root / "高清/raw.jpg", (230, 409))
    for i, size in enumerate([(150, 50), (150, 80)], 1):
        _pic(single_root / f"详情/x{i}.jpg", size)

    from toolbox.gui.service import ToolboxService
    service = ToolboxService(
        tmp_path / "data",
        session_factory=Session,
        engine_options={"lock_path": tmp_path / "machine.lock"},
        browser_opener=Mock(),
    )
    service.ready.result(timeout=10)
    try:
        cmd(service, "open_organizer", root=str(batch_root))
        srv = service._organizer
        st = json.loads(request(srv)[2])
        row = st["items"][0]
        assert row["modules"]["images_11"]["ordered_files"] == [f"d{i}.jpg" for i in range(1, 6)]
        assert len(row["modules"]["images_34"]["ordered_files"]) == 5
        assert row["modules"]["long_image"]["status"] == "ready"
        assert row["modules"]["detail"]["status"] == "ready"
        assert len(row["candidate_pool"]["images_11"]) == 10

        # 主动清空 1:1 模块后，重新打开或整批归位都不会偷偷回填
        st_clr, _, body_clr = request(srv, "POST", "/api/clear", {
            "scope": srv.scope, "folder_name": item.name, "module": "images_11",
            "expected_revision": row["revision"], "op_id": "op-clr-1",
        })
        assert st_clr == 200
        cleared = json.loads(body_clr)
        assert "images_11" in cleared["cleared_modules"]
        assert cleared["modules"]["images_11"]["status"] == "no_material"

        cmd(service, "open_organizer", root=str(batch_root))
        st_reopen = json.loads(request(srv)[2])
        assert st_reopen["items"][0]["modules"]["images_11"]["status"] == "no_material"

        # 显式单款按比例归位 (force=True) 应重新填充并清除 cleared 标记
        st_force, _, body_force = request(srv, "POST", "/api/auto_organize", {
            "scope": srv.scope, "folder_name": item.name,
            "expected_revision": st_reopen["items"][0]["revision"], "op_id": "op-force-1",
        })
        assert st_force == 200
        forced = json.loads(body_force)
        assert forced["modules"]["images_11"]["status"] == "ready"
        assert forced["cleared_modules"] == []

        # 打开单品直开目录：只产出 1 款，优先级商品图 > 根目录，仅允许同比例入池，/image 与绑定、同步任务全链路正常
        cmd(service, "open_organizer", root=str(single_root))
        assert srv.workspace.single_item_mode is True
        single_state = json.loads(request(srv)[2])
        assert len(single_state["items"]) == 1
        srow = single_state["items"][0]
        assert srow["folder_name"] == single_root.name
        assert srow["modules"]["images_11"]["ordered_files"] == [f"s{i}.jpg" for i in range(1, 6)]
        assert [c["relpath"] for c in srow["candidate_pool"]["images_11"]] == [
            *[f"商品图/s{i}.jpg" for i in range(1, 6)], "原片_extra.jpg"
        ]
        assert [c["relpath"] for c in srow["candidate_pool"]["other"]] == ["高清/raw.jpg"]
        assert srow["modules"]["detail"]["ordered_files"] == ["x1.jpg", "x2.jpg"]

        img_url = srow["modules"]["images_11"]["files"][0]["url"]
        img_status, _, _ = request(srv, path=img_url + "&w=320")
        assert img_status == 200

        st_bind, _, body_bind = request(srv, "POST", "/api/bind", {
            "scope": srv.scope, "folder_name": single_root.name, "item_id": ITEM_ID,
            "note": "单品直开款", "expected_revision": srow["revision"], "op_id": "op-s-bind",
        })
        assert st_bind == 200
        bound_single = json.loads(body_bind)
        assert bound_single["bound"] is True and bound_single["item_id"] == ITEM_ID
        assert bound_single["folder_name"] == single_root.name and single_root.is_dir()

        sync_res = cmd(service, "organizer_sync_tasks")
        assert sync_res["imported"] == 1
        from toolbox.state import StateStore
        with StateStore(service.db_path, readonly=True) as store:
            tasks = store.list_tasks()
            assert len(tasks) == 1 and tasks[0].item_id == ITEM_ID and tasks[0].material_dir == single_root.resolve()
    finally:
        service.close().result(timeout=10)


def test_fast_mode_keepalive_disk_thumb_cache_and_inode_rename_hit(tmp_path, monkeypatch):
    import http.client
    from toolbox.organizer.server import OrganizerServer

    root = tmp_path / "materials"
    space = tmp_path / "space"
    space.mkdir()
    item = root / f"{ITEM_ID}_极速测试"
    for i in range(1, 5):
        _pic(item / f"主图1x1/m{i}.jpg", (900, 900))
    moved_src = _pic(item / "原片/cand.jpg", (900, 900), color=(40, 120, 200))
    _pic(item / "长图.jpg", (900, 1350))
    _pic(item / "详情/d1.jpg", (750, 600))
    (_pic(item / ".originals/deep/sub/backup.jpg", (900, 900)))

    orig_verify = Image.Image.verify
    orig_load = Image.Image.load
    orig_open = Image.open
    verify_calls = 0
    load_calls = 0
    open_calls = 0

    def spy_verify(self, *args, **kwargs):
        nonlocal verify_calls
        verify_calls += 1
        return orig_verify(self, *args, **kwargs)

    def spy_load(self, *args, **kwargs):
        nonlocal load_calls
        load_calls += 1
        return orig_load(self, *args, **kwargs)

    def spy_open(*args, **kwargs):
        nonlocal open_calls
        open_calls += 1
        return orig_open(*args, **kwargs)

    srv1 = OrganizerServer(root, space, space_name="测试空间")
    try:
        # 1) _revision 剪枝隐藏 .originals/ 深层文件
        rev_before = srv1.workspace.item_revision(item.name)
        _pic(item / ".originals/deep/sub/extra.jpg", (900, 900))
        assert srv1.workspace.item_revision(item.name) == rev_before

        # 2) HTTP/1.1 keep-alive + fast=1 不做全像素 verify/load 且不污染 FingerprintCache
        headers = {"Host": f"127.0.0.1:{srv1.port}", "X-Organizer-Token": srv1.token}
        conn = http.client.HTTPConnection("127.0.0.1", srv1.port, timeout=5)
        try:
            monkeypatch.setattr(Image.Image, "verify", spy_verify)
            monkeypatch.setattr(Image.Image, "load", spy_load)
            conn.request("GET", "/api/state?fast=1", headers=headers)
            resp1 = conn.getresponse()
            body1 = resp1.read()
            assert resp1.status == 200
            assert resp1.getheader("Connection", "").lower() == "keep-alive"
            sock_id = conn.sock.getsockname()
            state1 = json.loads(body1)
            assert state1["items"][0]["modules"]["images_11"]["status"] == "ready"
            assert verify_calls == 0 and load_calls == 0
            assert srv1.workspace.prechecker.hash_cache._entries == {}
            assert srv1.workspace.prechecker.hash_cache._image_checks == {}

            # 等后台预热完成，再复用同一个 TCP keep-alive socket 读取缩略图
            if srv1._prewarm_thread is not None:
                srv1._prewarm_thread.join(timeout=5)
            thumb_files = list((space / "thumb_cache").glob("*.thumb"))
            assert len(thumb_files) >= 5

            open_before = open_calls
            monkeypatch.setattr(Image, "open", spy_open)
            img_url = state1["items"][0]["modules"]["images_11"]["files"][0]["url"]
            conn.request("GET", img_url + "&w=320", headers=headers)
            resp2 = conn.getresponse()
            raw2 = resp2.read()
            assert resp2.status == 200 and raw2.startswith(b"\xff\xd8")
            assert conn.sock.getsockname() == sock_id  # 同一个 keep-alive 连接
            assert open_calls == open_before

            # 3) 手动归位保留原图。新副本首次生成缩略图，此后无需重解码。
            cand_url = next(c["url"] for c in state1["items"][0]["candidate_pool"]["images_11"]
                            if c["relpath"] == "原片/cand.jpg")
            conn.request("GET", cand_url + "&w=320", headers=headers)
            cand_resp = conn.getresponse()
            assert cand_resp.status == 200 and cand_resp.read().startswith(b"\xff\xd8")
            assert moved_src.exists()
            assert not srv1._prewarm_stop.is_set()
            placed = srv1.perform("place", {
                "scope": srv1.scope, "folder_name": item.name, "op_id": "op-inode-1", "fast": True,
                "assignments": [{"relpath": "原片/cand.jpg", "target_module": "images_11"}],
            })
            assert srv1._prewarm_stop.is_set()
            assert moved_src.read_bytes() == (item / "主图1x1/cand.jpg").read_bytes()
            copied_url = next(f["url"] for f in placed["modules"]["images_11"]["files"] if f["name"] == "cand.jpg")
            conn.request("GET", copied_url + "&w=320", headers=headers)
            resp3 = conn.getresponse()
            assert resp3.status == 200 and resp3.read().startswith(b"\xff\xd8")
            open_mid = open_calls
            conn.request("GET", copied_url + "&w=320", headers=headers)
            resp4 = conn.getresponse()
            assert resp4.status == 200 and resp4.read().startswith(b"\xff\xd8")
            assert open_calls == open_mid
            # 原图改名时 inode 未变，仍使用同一份预览缓存。
            renamed = moved_src.with_name("renamed.jpg")
            moved_src.rename(renamed)
            raw, mime = srv1.read_image(f"{item.name}/原片/renamed.jpg", max_width=320)
            assert mime == "image/jpeg" and raw.startswith(b"\xff\xd8")
            assert open_calls == open_mid
            # 4) Windows 兼容：st_ino==0 (exFAT/SMB) 按路径区分缓存键
            zero_stat = SimpleNamespace(st_dev=0, st_ino=0, st_size=12345, st_mtime_ns=999999)
            k_a = srv1._thumb_key(item / "主图1x1/m1.jpg", zero_stat, 320)
            k_b = srv1._thumb_key(item / "主图1x1/m2.jpg", zero_stat, 320)
            assert k_a != k_b and k_a[0] == "path" and k_b[0] == "path"
            assert srv1._thumb_cache_path(k_a) != srv1._thumb_cache_path(k_b)
        finally:
            conn.close()

        # 4) 保持一个空闲 HTTP/1.1 keep-alive 连接时 close() 也必须在超时内安全结束
        idle_conn = http.client.HTTPConnection("127.0.0.1", srv1.port, timeout=5)
        idle_conn.request("GET", "/api/state?fast=1", headers=headers)
        assert idle_conn.getresponse().read()
        try:
            srv1.close()
        finally:
            idle_conn.close()
        assert not srv1.thread.is_alive()
    finally:
        srv1.close()

    # 5) 进程重启（全新 OrganizerServer + 清空内存缓存）仍命中持久化磁盘 thumb_cache，不调 Image.open
    srv2 = OrganizerServer(root, space, space_name="测试空间")
    try:
        assert srv2._thumb_cache == {} and srv2._verified_images == {}
        st2 = srv2.perform("state", {"fast": True}, readonly=True)
        url2 = st2["items"][0]["modules"]["images_11"]["files"][0]["url"]
        monkeypatch.setattr(Image, "open", spy_open)
        open_restart = open_calls
        raw_restart, mime_restart = srv2.read_image(
            f"{item.name}/主图1x1/" + st2["items"][0]["modules"]["images_11"]["files"][0]["name"],
            max_width=320,
        )
        assert mime_restart == "image/jpeg" and raw_restart.startswith(b"\xff\xd8")
        assert open_calls == open_restart
    finally:
        srv2.close()
