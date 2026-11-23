"""无 Tk、无浏览器、无真实节奏等待的 GUI 服务端到端测试。"""
import asyncio
import json
import queue
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image

from toolbox.engine import FakeDriver
from toolbox.engine.plan import default_plan
from toolbox.gui.service import ToolboxService
from toolbox.materials.naming import content_fingerprint
from toolbox.models import MODULE_ORDER
from toolbox.state import StateStore

A, B, C = "123456789001", "123456789002", "123456789003"


def plan(mode="confirm"):
    value = default_plan()
    value["run_mode"] = mode
    for module in MODULE_ORDER:
        value["modules"][module]["enabled"] = module == "images_11"
    return value


def material(root, item_id):
    path = root / (item_id + "_测试")
    (path / "主图1x1").mkdir(parents=True)
    Image.new("RGB", (40, 40), "red").save(path / "主图1x1" / "1.png")
    return path


def command(service, operation, **kwargs):
    return service.submit(operation, **kwargs).result(timeout=10)


def event(service, kind):
    while True:
        value = service.events.get(timeout=10)
        if value["type"] == kind:
            return value


def start(service, value, ids=None, **kwargs):
    scope = "selected" if ids is not None else "all"
    checked = command(service, "precheck", plan=value, scope=scope, selected_ids=ids)
    return service.submit("start", plan=value, scope=scope, selected_ids=ids,
                          precheck_token=checked["token"], confirm_auto=True, **kwargs)


@pytest.fixture
def service_factory(tmp_path):
    instances = []

    def factory(**kwargs):
        clock = [datetime(2026, 11, 11, 9)]

        async def sleep(seconds):
            clock[0] += timedelta(seconds=seconds)
            await asyncio.sleep(0)

        options = {"sleep": sleep, "clock": lambda: clock[0],
                   "random_uniform": lambda lo, hi: lo, "lock_path": tmp_path / "machine.lock"}
        options.update(kwargs.pop("engine_options", {}))
        service = ToolboxService(tmp_path / "data", engine_options=options, **kwargs)
        instances.append(service)
        service.ready.result(timeout=10)
        return service

    yield factory
    for service in instances:
        service.close().result(timeout=10)


def test_service_end_to_end_confirm_interventions_resolution_report(tmp_path, service_factory):
    service = service_factory()
    paths = {item_id: material(tmp_path / "materials", item_id) for item_id in (A, B, C)}
    (tmp_path / "materials" / "无法识别").mkdir()
    imported = command(service, "scan", root=str(tmp_path / "materials"))
    assert imported["imported"] == 3 and imported["unrecognized"]
    checked = command(service, "precheck", plan=plan("dry"))
    assert checked["summary"] == {"runnable": 3, "skipped": 0, "invalid": 0, "total": 3}
    dry = start(service, plan("dry")).result(timeout=10)
    assert [item["status"] for item in dry["items"]] == ["dry"] * 3
    assert service._engine.driver.count("submit") == 0

    running = start(service, plan(), [A, B])
    first = event(service, "confirmation")
    assert first["evidence"]["item_id"] == A
    assert first["evidence"]["modules"][0]["material_files"] == ["1.png"]
    assert service.is_running
    with pytest.raises(RuntimeError, match="正在运行"):
        command(service, "delete", item_ids=[A])
    with pytest.raises(RuntimeError, match="正在运行"):
        command(service, "reset", item_id=A, modules=["images_11"], reason="重跑")
    command(service, "pause")
    event(service, "paused")
    command(service, "resume")
    command(service, "confirm", request_id=first["request_id"], decision="submit")
    second = event(service, "confirmation")
    assert second["evidence"]["item_id"] == B
    command(service, "confirm", request_id=second["request_id"], decision="skip")
    confirmed = running.result(timeout=10)
    assert [item["status"] for item in confirmed["items"]] == ["done", "skipped"]
    assert service._engine.driver.count("submit", A) == 1
    assert service._engine.driver.count("submit", B) == 0
    with pytest.raises(ValueError, match="确认已结束"):
        command(service, "confirm", request_id=first["request_id"], decision="submit")

    opens_c = service._engine.driver.count("open", C)
    halted = start(service, plan("auto"), [B, C], scenario="captcha").result(timeout=10)
    assert halted["status"] == "attention"
    assert service._engine.driver.count("open", C) == opens_c
    with StateStore(service.db_path, readonly=True) as reader:
        assert reader.get_module(B, "images_11")["status"] == "pending"
        assert reader.unresolved_submissions() == {}

    rejected = start(service, plan("auto"), [B], scenario="mandatory_fields").result(timeout=10)
    assert rejected["items"][0]["status"] == "attention"
    with pytest.raises(ValueError, match="source_run_id"):
        command(service, "resolve", item_id=B, outcome="not_saved", reason="缺批次号")
    command(service, "resolve", item_id=B, outcome="not_saved", reason="核查模拟保存未完成", source_run_id=rejected["run_id"])
    unknown = start(service, plan("auto"), [B], scenario="readback_mismatch").result(timeout=10)
    assert unknown["status"] == "attention"
    with pytest.raises(ValueError, match="必须先 resolve"):
        command(service, "reset", item_id=B, modules=["images_11"], reason="不能绕过")
    with pytest.raises(ValueError, match="source_run_id"):
        command(service, "resolve", item_id=B, outcome="saved", reason="省略批次号", source_run_id=None)
    command(service, "resolve", item_id=B, outcome="saved", reason="已核查模拟新图", source_run_id=unknown["run_id"])
    command(service, "reset", item_id=B, modules=["images_11"], reason="再次测试重跑")
    command(service, "note", item_id=B, text="人工核查完成")
    exported = command(service, "export", run_id=unknown["run_id"])
    assert Path(exported["path"]).is_file()
    assert exported["summary"]["待人工"] == 1
    with StateStore(service.db_path, readonly=True) as reader:
        assert reader.get_module(B, "images_11")["status"] == "pending"
        assert reader.list_notes(B)[0]["text"] == "人工核查完成"
        assert any(row["action"] == "resolve" for row in reader.list_events())
        with pytest.raises(PermissionError):
            reader.remove_tasks([B])

    command(service, "delete", item_ids=[B])
    with StateStore(service.db_path, readonly=True) as reader:
        assert B not in {task.item_id for task in reader.list_tasks()}
        assert reader.list_run_items(unknown["run_id"])[0]["item_id"] == B
        assert reader.list_notes(B)
    command(service, "add", item_id=B, material_dir=str(paths[B]))
    with StateStore(service.db_path, readonly=True) as reader:
        assert B in {task.item_id for task in reader.list_tasks()}
        assert reader.list_notes(B)


def test_service_requires_matching_precheck_and_auto_confirmation(tmp_path, service_factory):
    service = service_factory()
    path = material(tmp_path, A)
    command(service, "add", item_id=A, material_dir=str(path))
    with pytest.raises(ValueError, match="先在预检页"):
        command(service, "start", plan=plan())
    checked = command(service, "precheck", plan=plan("auto"))
    with pytest.raises(ValueError, match="再次勾选"):
        command(service, "start", plan=plan("auto"), precheck_token=checked["token"])
    Image.new("RGB", (40, 40), "blue").save(path / "主图1x1" / "1.png")
    with pytest.raises(ValueError, match="已变化"):
        command(service, "start", plan=plan("auto"), precheck_token=checked["token"], confirm_auto=True)
    assert service._engine.driver.count("open") == 0
    result = start(service, plan("auto")).result(timeout=10)
    assert result["status"] == "completed"
    checked = command(service, "precheck", plan=default_plan())
    assert checked["summary"]["skipped"] == 1


def test_service_close_while_confirming_never_submits(tmp_path, service_factory):
    service = service_factory()
    command(service, "add", item_id=A, material_dir=str(material(tmp_path, A)))
    running = start(service, plan())
    event(service, "confirmation")
    service.close().result(timeout=10)
    result = running.result(timeout=10)
    assert result["status"] == "stopped"
    assert service._engine.driver.count("submit") == 0
    assert service._engine.driver.working is None
    assert service.is_closed


def test_service_close_during_commit_waits_for_save_and_readback(tmp_path, service_factory):
    entered, release = threading.Event(), threading.Event()

    class GateDriver(FakeDriver):
        async def confirm_saved(self):
            entered.set()
            while not release.is_set():
                await asyncio.sleep(0)
            return await super().confirm_saved()

    service = service_factory(driver_factory=GateDriver)
    command(service, "add", item_id=A, material_dir=str(material(tmp_path, A)))
    running = start(service, plan("auto"))
    assert entered.wait(10)
    closing = service.close()
    assert not closing.done()
    release.set()
    closing.result(timeout=10)
    result = running.result(timeout=10)
    assert service._engine.driver.count("submit", A) == 1
    assert service._engine.driver.count("confirm_saved", A) == 1
    assert service._engine.driver.count("readback", A, "images_11") == 1
    assert result["items"][0]["status"] == "done"
    with StateStore(service.db_path, readonly=True) as reader:
        assert reader.get_module(A, "images_11")["status"] == "done"
        assert reader.unresolved_submissions() == {}


def test_cancelling_client_future_does_not_cancel_engine(tmp_path, service_factory):
    service = service_factory()
    command(service, "add", item_id=A, material_dir=str(material(tmp_path, A)))
    running = start(service, plan())
    pending = event(service, "confirmation")
    assert running.cancel()
    command(service, "confirm", request_id=pending["request_id"], decision="submit")
    result = event(service, "run_finished")["result"]
    assert result["items"][0]["status"] == "done"
    assert service._engine.driver.count("submit") == 1


def test_ocr_off_loop_review_invalidates_and_guards_changed_source(tmp_path, service_factory):
    entered, release = threading.Event(), threading.Event()
    threads = []

    def parse(path):
        from sizechart.parse_chart import Chart
        threads.append(threading.current_thread().name)
        entered.set()
        assert release.wait(10)
        return Chart(["尺寸", "衣长"], [["S", "60"], ["M", "62"]], {(0, 1)})

    service = service_factory(ocr_parser=parse)
    path = material(tmp_path, A)
    screenshot = path / "尺码表.png"
    Image.new("RGB", (100, 60), "white").save(screenshot)
    command(service, "add", item_id=A, material_dir=str(path))
    candidates = command(service, "review_candidates", item_ids=[A])
    assert len(candidates["candidates"]) == 1
    recognizing = service.submit("ocr", item_id=A)
    assert entered.wait(10)
    # 阻塞识别仍能处理控制/设置消息，常驻事件循环没有被 OCR 占住。
    assert command(service, "settings_get")["driver"] == "fake"
    command(service, "stop")
    release.set()
    recognized = recognizing.result(timeout=10)
    assert threads == ["toolbox-ocr_0"]
    assert recognized["preview_png"].startswith(b"\x89PNG")
    assert recognized["suspicious_cells"] == [[0, 1]]
    reviewed = command(service, "save_review", item_id=A, headers=recognized["headers"],
                       rows=recognized["rows"], screenshot_sha256=recognized["screenshot_sha256"],
                       review_identity=recognized["review_identity"])
    assert json.loads(Path(reviewed["path"]).read_text(encoding="utf-8"))["approved"] is True
    assert not command(service, "review_candidates", item_ids=[A])["candidates"]
    loaded = command(service, "ocr", item_id=A)
    assert loaded["approved"] is True and len(threads) == 1
    inv = command(service, "invalidate_review", item_id=A, screenshot_sha256=loaded["screenshot_sha256"],
                  review_identity=loaded["review_identity"])
    assert json.loads(Path(reviewed["path"]).read_text(encoding="utf-8"))["approved"] is False
    with pytest.raises(ValueError):
        command(service, "save_review", item_id=A, headers=["尺寸", "非法123"], rows=[["S", "1"]],
                screenshot_sha256=loaded["screenshot_sha256"], review_identity=inv["review_identity"])
    Image.new("RGB", (100, 60), "yellow").save(screenshot)
    with pytest.raises(ValueError, match="截图已变化"):
        command(service, "save_review", item_id=A, headers=loaded["headers"], rows=loaded["rows"],
                screenshot_sha256=loaded["screenshot_sha256"], review_identity=inv["review_identity"])


@pytest.mark.parametrize("include_reviewed", [False, True])
@pytest.mark.parametrize("problem", ["missing_directory", "missing_image", "duplicate_images"])
def test_review_paths_report_bound_directory_and_distinct_problem(
        tmp_path, service_factory, include_reviewed, problem):
    service = service_factory()
    bound = tmp_path / (A + "_原绑定素材")
    bound.mkdir()
    command(service, "add", item_id=A, material_dir=str(bound))
    if problem == "missing_directory":
        # A matching image elsewhere must not silently repair the task binding.
        moved = bound.rename(tmp_path / (A + "_移动后的素材"))
        Image.new("RGB", (40, 40), "white").save(moved / "尺码表.png")
        expected = ("素材目录不存在", "重新扫描", "手动", "绑定")
    elif problem == "missing_image":
        Image.new("RGB", (40, 40), "white").save(bound / "尺码表.jpeg")
        Image.new("RGB", (40, 40), "white").save(bound / "其他截图.png")
        expected = ("未找到尺码截图", "尺码表.png", "尺码表.jpg")
    else:
        for name in ("尺码表.png", "尺码表.jpg"):
            Image.new("RGB", (40, 40), "white").save(bound / name)
        expected = ("找到 2 张尺码截图", "尺码表.png", "尺码表.jpg", "保留一张")

    result = command(service, "review_candidates", item_ids=[A], include_reviewed=include_reviewed)
    assert result["candidates"] == []
    assert len(result["errors"]) == 1
    error = result["errors"][0]
    assert A in error and str(bound) in error
    assert all(fragment in error for fragment in expected)
    with pytest.raises(ValueError) as raised:
        command(service, "ocr", item_id=A)
    assert str(raised.value) == error
    with StateStore(service.db_path, readonly=True) as reader:
        assert reader.list_tasks()[0].material_dir == bound


@pytest.mark.parametrize("name", ["尺码表.png", "尺码表.jpg"])
def test_review_paths_accept_single_png_or_jpg_and_include_reviewed(
        tmp_path, service_factory, name):
    def parse(path):
        from sizechart.parse_chart import Chart
        return Chart(["尺寸", "衣长"], [["S", "60"]])

    service = service_factory(ocr_parser=parse)
    bound = tmp_path / (A + "_有效素材")
    bound.mkdir()
    screenshot = bound / name
    Image.new("RGB", (40, 40), "white").save(screenshot)
    command(service, "add", item_id=A, material_dir=str(bound))
    candidates = command(service, "review_candidates", item_ids=[A])
    assert candidates["errors"] == []
    assert candidates["candidates"][0]["screenshot"] == str(screenshot)
    recognized = command(service, "ocr", item_id=A)
    assert recognized["screenshot"] == str(screenshot)
    assert recognized["rows"] == [["S", "60"]]
    command(service, "save_review", item_id=A, headers=recognized["headers"], rows=recognized["rows"],
            screenshot_sha256=recognized["screenshot_sha256"], processing=recognized["processing"],
            review_identity=recognized["review_identity"])
    assert command(service, "review_candidates", item_ids=[A]) == {"candidates": [], "errors": []}
    reopened = command(service, "review_candidates", item_ids=[A], include_reviewed=True)
    assert reopened["errors"] == []
    assert reopened["candidates"][0]["screenshot"] == str(screenshot)
    assert command(service, "ocr", item_id=A)["approved"] is True


def test_settings_and_plan_persist_under_data_dir(tmp_path, service_factory):
    service = service_factory()
    saved = command(service, "settings_save", settings={"material_root": "中文素材", "geometry": "1000x700+10+20", "plan": plan()})
    assert saved["material_root"] == "中文素材"
    command(service, "plan_save", plan=plan(), name="同事的主图方案")
    assert command(service, "plan_list") == ["同事的主图方案"]
    assert command(service, "plan_load", name="同事的主图方案") == plan()
    with pytest.raises(ValueError):
        command(service, "plan_save", plan=plan(), name="../escape")
    with pytest.raises(ValueError, match="真实驱动"):
        command(service, "settings_save", settings={"driver": "real"})
    service.close().result(timeout=10)
    reopened = service_factory()
    assert command(reopened, "settings_get") == saved


def test_import_and_delete_unresolved_are_validated(tmp_path, service_factory):
    service = service_factory()
    path = material(tmp_path, A)
    table = tmp_path / "tasks.csv"
    table.write_text("宝贝ID,素材目录\n{},{}\ninvalid,{}\n".format(A, path, path), encoding="utf-8")
    imported = command(service, "import", path=str(table))
    assert imported["imported"] == 1 and imported["errors"]
    mismatch = start(service, plan("auto"), scenario="readback_mismatch").result(timeout=10)
    with pytest.raises(ValueError, match="未解决提交意图"):
        command(service, "delete", item_ids=[A])
    with pytest.raises(ValueError, match="原因必填"):
        command(service, "resolve", item_id=A, outcome="saved", reason="  ", source_run_id=mismatch["run_id"])


def test_queued_start_cannot_clear_shutdown_request(tmp_path, service_factory):
    from concurrent.futures import Future
    service = service_factory()
    command(service, "add", item_id=A, material_dir=str(material(tmp_path, A)))
    checked = command(service, "precheck", plan=plan("auto"))
    answer = Future()

    def queue_then_close():
        service._schedule("start", {"plan": plan("auto"), "precheck_token": checked["token"],
                                    "confirm_auto": True}, answer)
        service.close()

    service._loop.call_soon_threadsafe(queue_then_close)
    with pytest.raises(RuntimeError, match="安全退出"):
        answer.result(timeout=10)
    service.close().result(timeout=10)
    assert service._engine.driver.count("open") == 0


def test_close_waits_for_blocking_ocr_without_killing_thread(tmp_path, service_factory):
    entered, release = threading.Event(), threading.Event()

    def parse(path):
        from sizechart.parse_chart import Chart
        entered.set()
        assert release.wait(10)
        return Chart(["尺寸", "衣长"], [["S", "60"]])

    service = service_factory(ocr_parser=parse)
    path = material(tmp_path, A)
    Image.new("RGB", (40, 40), "white").save(path / "尺码表.png")
    command(service, "add", item_id=A, material_dir=str(path))
    recognizing = service.submit("ocr", item_id=A)
    assert entered.wait(10)
    closing = service.close()
    assert not closing.done()
    release.set()
    assert recognizing.result(timeout=10)["rows"] == [["S", "60"]]
    closing.result(timeout=10)
    assert service.is_closed


def test_ocr_rejects_source_changed_during_recognition(tmp_path, service_factory):
    def parse(path):
        from sizechart.parse_chart import Chart
        Image.new("RGB", (40, 40), "blue").save(screenshot)
        return Chart(["尺寸", "衣长"], [["S", "60"]])

    service = service_factory(ocr_parser=parse)
    path = material(tmp_path, A)
    screenshot = path / "尺码表.png"
    Image.new("RGB", (40, 40), "white").save(screenshot)
    command(service, "add", item_id=A, material_dir=str(path))
    with pytest.raises(ValueError, match="识别期间"):
        command(service, "ocr", item_id=A)
    assert not (path / "尺码表.json").exists()


def test_open_path_only_opens_local_reports_and_data_folders(tmp_path, service_factory, monkeypatch):
    import toolbox.gui.service as service_module
    opened = []
    monkeypatch.setattr(service_module.subprocess, "Popen", lambda args: opened.append(args))
    monkeypatch.setattr(service_module.os, "startfile", lambda path: opened.append([path]), raising=False)
    service = service_factory()
    command(service, "open_path", path=str(service.data_path))
    report = service.data_path / "报告.xlsx"
    report.write_bytes(b"test")
    command(service, "open_path", path=str(report))
    assert len(opened) == 2
    assert opened[-1][-1] == str(report.resolve())
    with pytest.raises(ValueError, match="只允许"):
        command(service, "open_path", path=str(tmp_path))
    forbidden = service.data_path / "脚本.py"
    forbidden.write_text("pass", encoding="utf-8")
    with pytest.raises(ValueError, match="只能打开"):
        command(service, "open_path", path=str(forbidden))
    assert len(opened) == 2


def test_old_phase2_database_remains_readable_without_migration(tmp_path):
    from toolbox.models import Task
    path = tmp_path / "old.sqlite3"
    with StateStore(path) as store:
        store.upsert_task(Task(A, tmp_path))
        store.connection.execute("DROP TABLE archived_tasks")
        store.connection.commit()
    with StateStore(path, readonly=True) as reader:
        assert reader.list_tasks()[0].item_id == A


def test_service_processing_roundtrip_force_and_precheck_token(tmp_path, service_factory):
    seen = []
    def parse(filename):
        from sizechart.parse_chart import Chart
        with Image.open(filename) as image:
            seen.append(image.size)
        return Chart(["尺寸", "体重"], [["S", "100-120"]])
    service = service_factory(ocr_parser=parse)
    path = material(tmp_path, A)
    Image.new("RGB", (80, 40), "white").save(path / "尺码表.png")
    command(service, "add", item_id=A, material_dir=str(path))
    result = command(service, "ocr", item_id=A, force_ocr=True,
                     crop_box=[10, 0, 50, 30], weight_jin_to_kg=True)
    assert result["item_id"] == A and not result["approved"]
    assert seen == [(40, 30)] and result["rows"] == [["S", "50-60"]]
    command(service, "save_review", item_id=A, headers=result["headers"], rows=result["rows"],
            screenshot_sha256=result["screenshot_sha256"], processing=result["processing"],
            review_identity=result["review_identity"])
    loaded = command(service, "ocr", item_id=A, crop_box=None, weight_jin_to_kg=True)
    assert loaded["approved"] and loaded["rows"] == result["rows"]
    assert loaded["processing"] == result["processing"] and seen == [(40, 30)]
    value = default_plan()
    value["run_mode"] = "dry"
    for module in MODULE_ORDER:
        value["modules"][module]["enabled"] = module == "size_chart"
    checked = command(service, "precheck", plan=value)
    review = path / "尺码表.json"
    data = json.loads(review.read_text(encoding="utf-8"))
    data["processing"]["weight_jin_to_kg"] = False
    review.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="已变化"):
        command(service, "start", plan=value, precheck_token=checked["token"])
    forced = command(service, "ocr", item_id=A, force_ocr=True, weight_jin_to_kg=True)
    assert forced["processing"]["crop_box"] is None
    assert forced["rows"] == [["S", "50-60"]] and seen == [(40, 30), (80, 40)]


@pytest.mark.parametrize("replacement_review", [False, True])
def test_reload_source_change_requires_matching_disk_review(tmp_path, service_factory, replacement_review):
    service = service_factory()
    path = material(tmp_path, A)
    screenshot = path / "尺码表.png"
    Image.new("RGB", (40, 40), "white").save(screenshot)
    command(service, "add", item_id=A, material_dir=str(path))
    old_hash = content_fingerprint(screenshot)
    args = dict(item_id=A, headers=["尺寸", "衣长"], rows=[["S", "60"]])
    saved1 = command(service, "save_review", screenshot_sha256=old_hash, review_identity={"sha256": None}, **args)
    Image.new("RGB", (40, 40), "blue").save(screenshot)
    if replacement_review:
        command(service, "save_review", screenshot_sha256=content_fingerprint(screenshot),
                review_identity=saved1["review_identity"], **args)
        before = (path / "尺码表.json").read_bytes()
        with pytest.raises(ValueError, match="磁盘审核身份"):
            command(service, "invalidate_review", item_id=A, screenshot_sha256=old_hash,
                    review_identity=saved1["review_identity"], allow_source_changed=True)
        assert (path / "尺码表.json").read_bytes() == before
    else:
        response = command(service, "invalidate_review", item_id=A, screenshot_sha256=old_hash,
                           review_identity=saved1["review_identity"], allow_source_changed=True)
        assert response["source_changed"] is True
        assert not json.loads((path / "尺码表.json").read_text(encoding="utf-8"))["approved"]


def test_reload_source_change_does_not_swallow_write_failure(tmp_path, service_factory, monkeypatch):
    service = service_factory()
    path = material(tmp_path, A)
    screenshot = path / "尺码表.png"
    Image.new("RGB", (40, 40), "white").save(screenshot)
    command(service, "add", item_id=A, material_dir=str(path))
    old_hash = content_fingerprint(screenshot)
    saved = command(service, "save_review", item_id=A, screenshot_sha256=old_hash,
                    review_identity={"sha256": None}, headers=["尺寸", "衣长"], rows=[["S", "60"]])
    before = (path / "尺码表.json").read_bytes()
    Image.new("RGB", (40, 40), "blue").save(screenshot)
    def fail(*args):
        raise OSError("disk full")
    monkeypatch.setattr(service, "_write_json", fail)
    with pytest.raises(OSError, match="disk full"):
        command(service, "invalidate_review", item_id=A, screenshot_sha256=old_hash,
                review_identity=saved["review_identity"], allow_source_changed=True)
    assert (path / "尺码表.json").read_bytes() == before



def test_reload_source_change_does_not_bypass_machine_lock(tmp_path, service_factory):
    from toolbox.core.lock import LockOccupied, SingleInstanceLock
    service = service_factory()
    path = material(tmp_path, A)
    screenshot = path / "尺码表.png"
    Image.new("RGB", (40, 40), "white").save(screenshot)
    command(service, "add", item_id=A, material_dir=str(path))
    old_hash = content_fingerprint(screenshot)
    saved = command(service, "save_review", item_id=A, screenshot_sha256=old_hash,
                    review_identity={"sha256": None}, headers=["尺寸", "衣长"], rows=[["S", "60"]])
    before = (path / "尺码表.json").read_bytes()
    Image.new("RGB", (40, 40), "blue").save(screenshot)
    with SingleInstanceLock(service._engine.lock_path):
        with pytest.raises(LockOccupied, match="占用锁"):
            command(service, "invalidate_review", item_id=A, screenshot_sha256=old_hash,
                    review_identity=saved["review_identity"], allow_source_changed=True)
    assert (path / "尺码表.json").read_bytes() == before


@pytest.mark.parametrize("recover_first", [False, True])
def test_reload_after_source_change_can_repeat_before_save(tmp_path, service_factory, recover_first):
    def parse(path):
        from sizechart.parse_chart import Chart
        return Chart(["尺寸", "衣长"], [["S", "60"]])
    service = service_factory(ocr_parser=parse)
    path = material(tmp_path, A)
    screenshot = path / "尺码表.png"
    Image.new("RGB", (40, 40), "white").save(screenshot)
    command(service, "add", item_id=A, material_dir=str(path))
    old_hash = content_fingerprint(screenshot)
    saved = command(service, "save_review", item_id=A, screenshot_sha256=old_hash,
                    review_identity={"sha256": None}, headers=["尺寸", "衣长"], rows=[["S", "60"]])
    Image.new("RGB", (40, 40), "blue").save(screenshot)
    if recover_first:
        command(service, "invalidate_review", item_id=A, screenshot_sha256=old_hash,
                review_identity=saved["review_identity"], allow_source_changed=True)
    candidate = command(service, "ocr", item_id=A)
    for _ in range(2):
        command(service, "invalidate_review", item_id=A,
                screenshot_sha256=candidate["screenshot_sha256"],
                review_identity=candidate.get("review_identity"), allow_source_changed=True)
        candidate = command(service, "ocr", item_id=A, force_ocr=True)
    assert candidate["screenshot_sha256"] != old_hash


def test_observed_review_identity_rejects_newer_same_source_review(tmp_path, service_factory):
    def parse(path):
        from sizechart.parse_chart import Chart
        return Chart(["尺寸", "衣长"], [["S", "60"]])
    service = service_factory(ocr_parser=parse)
    path = material(tmp_path, A)
    screenshot = path / "尺码表.png"
    Image.new("RGB", (40, 40), "white").save(screenshot)
    command(service, "add", item_id=A, material_dir=str(path))
    candidate = command(service, "ocr", item_id=A)
    command(service, "save_review", item_id=A, screenshot_sha256=candidate["screenshot_sha256"],
            review_identity=candidate["review_identity"], headers=["尺寸", "衣长"], rows=[["S", "61"]])
    before = (path / "尺码表.json").read_bytes()
    with pytest.raises(ValueError, match="磁盘审核身份"):
        command(service, "invalidate_review", item_id=A,
                screenshot_sha256=candidate["screenshot_sha256"],
                review_identity=candidate.get("review_identity"), allow_source_changed=True)
    assert (path / "尺码表.json").read_bytes() == before


def test_delete_is_atomic_for_mixed_unresolved_and_preserves_files(tmp_path, service_factory):
    service = service_factory()
    paths = {key: material(tmp_path, key) for key in (A, B)}
    for key, path in paths.items():
        command(service, "add", item_id=key, material_dir=str(path))
        (path / "generated.xls").write_bytes(b"generated evidence")
    start(service, plan("auto"), [B], scenario="readback_mismatch").result(10)
    before = {str(p): p.read_bytes() for path in paths.values() for p in path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="未解决提交意图"):
        command(service, "delete", item_ids=[A, B])
    with StateStore(service.db_path, readonly=True) as store:
        assert {t.item_id for t in store.list_tasks()} == {A, B}
    command(service, "delete", item_ids=[A])
    assert all(Path(p).read_bytes() == data for p, data in before.items())


def test_late_ocr_does_not_reinsert_archived_task(tmp_path, service_factory):
    entered, release = threading.Event(), threading.Event()
    def parser(filename):
        from sizechart.parse_chart import Chart
        entered.set(); assert release.wait(10)
        return Chart(["尺寸", "衣长"], [["S", "60"]])
    service = service_factory(ocr_parser=parser)
    path = material(tmp_path, A)
    Image.new("RGB", (100, 50)).save(path / "尺码表.png")
    command(service, "add", item_id=A, material_dir=str(path))
    future = service.submit("ocr", item_id=A)
    try:
        assert entered.wait(10)
        command(service, "delete", item_ids=[A])
    finally:
        release.set()
    future.result(10)
    with StateStore(service.db_path, readonly=True) as store:
        assert not store.list_tasks()
    assert (path / "尺码表.png").is_file()
    assert not (path / "尺码表.json").exists()


def test_sizechart_integrated_offline_edit_run_reopen(tmp_path, service_factory):
    from toolbox.gui.review import ReviewDraft
    from sizechart.parse_chart import Chart
    seen = []
    def parser(filename):
        with Image.open(filename) as image: seen.append(image.size)
        return Chart(["尺寸", "体重", "衣长"], [["036", "100-120", "60"], ["3XL", "140", "70"]])
    service = service_factory(ocr_parser=parser)
    path = material(tmp_path, A)
    Image.new("RGB", (100, 50)).save(path / "尺码表.png")
    imported = command(service, "scan", root=str(tmp_path))
    assert imported["imported"] == 1
    initial = command(service, "ocr", item_id=A)
    result = command(service, "ocr", item_id=A, force_ocr=True, crop_box=[5, 5, 85, 45], weight_jin_to_kg=True)
    draft = ReviewDraft.from_result(result)
    draft.delete_row(1); draft.set_cell(0, 2, "61"); draft.undo_delete()
    draft.delete_column(1); draft.set_cell(0, 1, "62"); draft.undo_delete()
    assert draft.rows == [["036", "50-60", "62"], ["3XL", "70", "70"]]
    command(service, "save_review", **draft.approval_payload())
    value = plan("auto")
    for module in MODULE_ORDER:
        value["modules"][module]["enabled"] = module == "size_chart"
    checked = command(service, "precheck", plan=value)
    assert checked["summary"]["runnable"] == 1
    result = command(service, "start", plan=value, precheck_token=checked["token"], confirm_auto=True)
    assert result["items"][0]["status"] == "done"
    assert service._engine.driver.count("submit", A) == 1
    service.close().result(10)
    reopened = service_factory(ocr_parser=parser)
    loaded = command(reopened, "ocr", item_id=A)
    assert loaded["approved"] and loaded["rows"] == draft.rows
    assert loaded["processing"] == draft.processing
    assert seen == [(100, 50), (80, 40)]


def test_source_changes_during_save_requires_honest_reload_identity(tmp_path, service_factory, monkeypatch):
    import toolbox.gui.service as module
    from sizechart.parse_chart import Chart
    service = service_factory(ocr_parser=lambda p: Chart(["尺寸", "衣长"], [["S", "60"]]))
    path = material(tmp_path, A); screenshot = path / "尺码表.png"
    Image.new("RGB", (100, 50), "white").save(screenshot)
    command(service, "add", item_id=A, material_dir=str(path))
    candidate = command(service, "ocr", item_id=A)
    original = module.save_reviewed_chart
    def changed(*args, **kwargs):
        saved = original(*args, **kwargs)
        Image.new("RGB", (100, 50), "blue").save(screenshot)
        return saved
    monkeypatch.setattr(module, "save_reviewed_chart", changed)
    with pytest.raises(ValueError, match="保存期间"):
        command(service, "save_review", item_id=A, headers=candidate["headers"], rows=candidate["rows"],
                screenshot_sha256=candidate["screenshot_sha256"], review_identity=candidate["review_identity"])
    assert not json.loads((path / "尺码表.json").read_text(encoding="utf8"))["approved"]
    with pytest.raises(ValueError, match="磁盘审核身份"):
        command(service, "invalidate_review", item_id=A, screenshot_sha256=candidate["screenshot_sha256"], review_identity=candidate["review_identity"], allow_source_changed=True)
    monkeypatch.setattr(module, "save_reviewed_chart", original)
    # Reopening obtains the real current disk identity; never manufacture a CAS token.
    reloaded = command(service, "ocr", item_id=A)
    command(service, "invalidate_review", item_id=A, screenshot_sha256=reloaded["screenshot_sha256"], review_identity=reloaded["review_identity"], allow_source_changed=True)
    fresh = command(service, "ocr", item_id=A, force_ocr=True)
    command(service, "save_review", item_id=A, headers=fresh["headers"], rows=fresh["rows"],
            screenshot_sha256=fresh["screenshot_sha256"], processing=fresh["processing"],
            review_identity=fresh["review_identity"])
    assert command(service, "ocr", item_id=A)["approved"]


@pytest.mark.parametrize("bad_identity", [(), None])
def test_review_writes_reject_missing_or_none_review_identity(tmp_path, service_factory, bad_identity):
    from sizechart.parse_chart import Chart
    service = service_factory(ocr_parser=lambda p: Chart(["尺寸", "衣长"], [["S", "60"]]))
    path = material(tmp_path, A)
    screenshot = path / "尺码表.png"
    Image.new("RGB", (80, 40), "white").save(screenshot)
    command(service, "add", item_id=A, material_dir=str(path))
    digest = content_fingerprint(screenshot)
    extra = {} if bad_identity == () else {"review_identity": None}

    with pytest.raises(ValueError, match="review_identity"):
        command(service, "save_review", item_id=A, headers=["尺寸", "衣长"], rows=[["S", "60"]],
                screenshot_sha256=digest, **extra)
    assert not (path / "尺码表.json").exists()

    with pytest.raises(ValueError, match="review_identity"):
        command(service, "invalidate_review", item_id=A, screenshot_sha256=digest, **extra)
