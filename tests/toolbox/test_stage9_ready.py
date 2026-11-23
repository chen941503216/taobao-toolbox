from PIL import Image

from tests.toolbox.test_web_console import web, factory, service_factory, material


def test_ready_only_sync_uses_authoritative_workspace_result(web, tmp_path):
    _, client = web
    root, ready = material(tmp_path)
    empty = root / "123456789002_空款"
    empty.mkdir()
    Image.new("RGB", (60, 60)).save(root / "散图.jpg")
    client.post("settings_save", settings={"material_root": str(root)})
    _, _, state = client.request("/api/state")
    by_name = {row["folder_name"]: row for row in state["items"]}
    assert by_name[ready.name]["is_ready"] and not by_name[empty.name]["is_ready"]
    def sync(value):
        return client.request("/api/sync_tasks", method="POST", payload={"scope": state["scope"], "only_ready": value})
    assert sync("false")[0] == 400
    assert sync(True)[2]["imported"] == 1
    assert [row["item_id"] for row in client.state()["tasks"]] == ["123456789001"]
    assert sync(False)[2]["imported"] == 2


def test_apply_root_counts_names_without_image_or_task_reads(web, tmp_path, monkeypatch):
    _, client = web
    root, folder = material(tmp_path)
    (root / "123abc_旧款").mkdir()
    (root / "123456789003_图片未填").mkdir()
    (folder / "主图1x1" / "1.jpg").write_bytes(b"incomplete")
    def unexpected_open(*args, **kwargs):
        raise AssertionError("目录名识别不应打开图片")
    monkeypatch.setattr(Image, "open", unexpected_open)
    result = client.post("settings_save", settings={"material_root": str(root)})
    assert result["ready_folder_count"] == 2
    state = client.state()
    assert state["ready_folder_count"] == 2 and state["tasks"] == []


def test_attention_note_is_pinned_to_unresolved_source(web, tmp_path):
    from toolbox.state import StateStore
    from toolbox.engine.plan import default_plan

    service, client = web
    root, folder = material(tmp_path)
    item_id = folder.name.split("_")[0]
    client.post("scan", root=str(root))
    with StateStore(service.db_path) as store:
        run = store.start_run(default_plan(), driver="fake")
        store.record_item(run, item_id, "attention", error_type="captcha")
        store.finish_run(run, status="attention")
    assert "刷新" in client.post("note", status=400, item_id=item_id, source_run_id="older", text="部分一致")["error"]
    client.post("note", item_id=item_id, source_run_id=run, text="部分一致")
    row, = client.state()["attention_rows"]
    assert row["source_run_id"] == run and row["stage_unknown"] and not row["can_save"]
    note, = client.post("task_detail", item_id=item_id)["notes"]
    assert note["run_id"] == run and note["text"] == "部分一致"
