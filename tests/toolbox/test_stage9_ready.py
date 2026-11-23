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
