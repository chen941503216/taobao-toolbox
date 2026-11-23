"""Studio exercises the original service on loopback with isolated data and drivers."""
import base64
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
from pathlib import Path
from threading import Event
import time
from unittest.mock import Mock
from urllib.parse import parse_qs, urlencode, urlsplit
from zipfile import ZipFile

import pytest
from PIL import Image

from tests.toolbox.test_phase6a_service import ITEM, OTHER, plan, service_factory
from toolbox.gui import app
from toolbox.gui.presentation import plan_to_form
from toolbox.gui.web_console import COOKIE, CSP, StudioWebServer
from toolbox.materials.precheck import save_reviewed_chart
from toolbox.state import StateStore
from toolbox.version import VERSION


class Client:
    def __init__(self, studio):
        self.studio = studio
        self.cookie = None

    def request(self, path, *, method="GET", payload=None, headers=None, authenticated=True):
        connection = HTTPConnection("127.0.0.1", self.studio.port, timeout=10)
        request_headers = {}
        if self.cookie and authenticated:
            request_headers["Cookie"] = self.cookie
        if method == "POST":
            request_headers["Content-Type"] = "application/json"
            if authenticated:
                request_headers["X-Console-Token"] = self.studio.token
        request_headers.update(headers or {})
        body = json.dumps(payload) if payload is not None else None
        try:
            connection.request(method, path, headers=request_headers, body=body)
            result = connection.getresponse()
            content = result.read()
            mime = result.getheader("Content-Type", "")
            return result.status, dict(result.getheaders()), json.loads(content) if "json" in mime and content else content
        finally:
            connection.close()

    def redeem(self, url=None):
        parts = urlsplit(url or self.studio.bootstrap_url)
        status, headers, content = self.request(parts.path + "?" + parts.query)
        assert status == 302 and content == b""
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        return headers

    def post(self, action, status=200, **payload):
        code, _, result = self.request("/api/console/" + action, method="POST", payload=payload)
        assert code == status, (action, code, result)
        return result

    def state(self):
        status, _, result = self.request("/api/console/state")
        assert status == 200, result
        return result

    def until(self, predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            state = self.state()
            if predicate(state):
                return state
            time.sleep(.015)
        pytest.fail("未收到预期状态：" + str(state))


@pytest.fixture
def factory(service_factory):
    servers = []

    def make(**args):
        service = service_factory(**args)
        studio = StudioWebServer(service)
        servers.append(studio)
        return service, Client(studio)

    yield make
    for studio in servers:
        studio.close()


@pytest.fixture
def web(factory):
    service, client = factory()
    client.redeem()
    return service, client


def material(tmp_path, item=ITEM, chart=False):
    root = tmp_path / "素材"
    folder = root / (item + "_测试")
    (folder / "主图1x1").mkdir(parents=True)
    Image.new("RGB", (64, 64), "red").save(folder / "主图1x1" / "1.jpg")
    if chart:
        Image.new("RGB", (400, 200), "white").save(folder / "尺码表.png")
    return root, folder


def test_runtime_eta_tracks_engine_waits_and_survives_refresh_and_pause(web, monkeypatch):
    from toolbox.engine.plan import default_plan

    _, client = web
    now = 1_800_000_000
    monkeypatch.setattr("toolbox.gui.web_console.time", lambda: now)

    def emit(kind, **fields):
        client.studio._record(dict(type=kind, driver="real", **fields))

    def runtime():
        status, _, result = client.request("/api/console/state?runtime=1")
        assert status == 200
        return result

    plan = default_plan()
    emit("run_accepted", total=2, plan=plan, runnable_ids=[ITEM, OTHER],
         timing=dict(per_item=[10, 20], samples=3, daily_count=0))
    emit("run_started", total=2, item_ids=[ITEM, OTHER])
    emit("item_start", item_id=ITEM)
    emit("wait_start", action="startup_buffer", total_seconds=3)
    assert runtime()["progress"]["remaining_seconds"] == [113, 193]
    now += 3
    emit("wait_end", action="startup_buffer")
    now += 10
    emit("item_start", item_id=OTHER)
    emit("wait_start", action="item_gap", total_seconds=90)
    progress = runtime()["progress"]
    assert progress["remaining_seconds"] == [100, 110]
    eta = [(now + s) * 1000 for s in (100, 110)]
    assert progress["eta_range_ms"] == eta

    now += 85
    emit("waiting", action="item_gap", remaining_seconds=5)
    assert runtime()["progress"]["remaining_seconds"] == [15, 25]
    now += 2
    refreshed = runtime()
    assert refreshed["wait_state"]["remaining_seconds"] == 3
    assert refreshed["progress"]["remaining_seconds"] == [13, 23]
    assert client.state()["progress"]["eta_range_ms"] == eta
    now += 3
    emit("wait_end", action="item_gap")
    now += 4
    assert runtime()["progress"]["remaining_seconds"] == [6, 16]
    assert runtime()["progress"]["eta_range_ms"] == eta

    emit("paused")
    now += 120
    paused = runtime()
    assert paused["paused"] and "eta_range_ms" not in paused["progress"]
    assert paused["progress"]["remaining_seconds"] == [6, 16]
    emit("resumed")
    assert runtime()["progress"]["eta_range_ms"] == [ms + 120_000 for ms in eta]
    now += 18
    overrun = runtime()["progress"]
    assert overrun["remaining_seconds"] == [0, 0]
    assert overrun["overrun"] and overrun.get("eta_range_ms") is None


def test_loopback_origin_session_and_one_use_bootstrap(factory):
    _, client = factory()
    token = client.studio.token
    first = client.studio.bootstrap_url
    second = client.studio.mint_bootstrap_url("#organizer")
    assert first != second and urlsplit(second).fragment == "organizer"
    bootstrap = "/console?" + urlsplit(first).query
    ticket = parse_qs(urlsplit(first).query)["token"][0]
    assert ticket not in (token, client.studio.cookie)
    for header in ({"Host": "localhost:1"}, {"Origin": "https://example.invalid"},
                   {"Referer": "http://127.0.0.1:2/console"}, {"Sec-Fetch-Site": "same-site"},
                   {"Sec-Fetch-Site": "cross-site"}):
        assert client.request(bootstrap, headers=header)[0] == 403
    assert client.request("/?token=" + ticket)[0] == 403
    assert client.request("/console?token=wrong")[0] == 403
    assert client.request("/console?token=" + token)[0] == 403
    assert client.request("/console")[0] == 403
    headers = client.redeem(first)
    assert headers["Location"] == "/console" and token not in str(headers) and ticket not in str(headers)
    assert all(key in headers["Set-Cookie"] for key in (COOKIE, "HttpOnly", "SameSite=Strict", "Path=/"))
    assert client.redeem(second)["Location"] == "/console"
    assert client.request(bootstrap)[0] == 403
    assert client.request("/console")[0] == 200
    for name, value in {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
                        "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
                        "Cache-Control": "no-store"}.items():
        assert client.request("/console.js")[1][name] == value
    for headers in ({"Cookie": COOKIE + "=fake"}, {"Origin": "null"}, {"Sec-Fetch-Site": "same-site"}):
        assert client.request("/api/console/state", headers=headers)[0] == 403
    for route in ("/api/console/pause", "/api/sync_tasks"):
        assert client.request(route, method="POST", payload={}, authenticated=False)[0] == 403
        assert client.request(route, method="POST", payload={}, headers={"X-Console-Token": "wrong"})[0] == 403
        assert client.request(route, method="POST", payload={}, headers={"Cookie": COOKIE + "=fake"})[0] == 403
    for header in ("X-Console-Token", "X-Organizer-Token"):
        for authenticated in (False, True):
            assert client.request("/api/console/state", authenticated=authenticated, headers={header: ticket})[0] == 403
            headers = {header: ticket}
            if authenticated:
                headers["Cookie"] = client.cookie
            assert client.request("/api/console/pause", method="POST", payload={}, authenticated=False, headers=headers)[0] == 403
        assert client.request("/api/console/pause", method="POST", payload={}, authenticated=False,
                              headers={header: token})[0] == 403
    assert client.request("/api/console/pause", method="POST", payload={}, authenticated=False,
                          headers={"Cookie": client.cookie})[0] == 403
    assert client.request("/api/console/pause", method="POST", payload={},
                          headers={"X-Organizer-Token": token})[0] == 403
    assert client.request("/api/console/pause", method="POST", payload={}, authenticated=False,
                          headers={"Cookie": client.cookie, "X-Organizer-Token": token})[0] == 200
    assert client.request("/console/runs/run-old/%2e%2e/%2e%2e/settings.json")[0] == 403
    assert client.request("/console/runs/run-old/%2e%2e%5csettings.json")[0] == 403
    assert client.request("/console/runs/run-old/arbitrary.html")[0] == 403


def test_bootstrap_tickets_are_bounded_expire_and_redeem_atomically(factory, monkeypatch):
    from toolbox.gui import web_console

    _, client = factory()
    now = [100.0]
    monkeypatch.setattr(web_console, "monotonic", lambda: now[0])
    tickets = ["/console?" + urlsplit(client.studio.bootstrap_url).query for _ in range(33)]
    assert len(set(tickets)) == 33
    assert client.request(tickets[0])[0] == 403
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = pool.map(client.request, [tickets[1]] * 2)
        assert sorted(result[0] for result in results) == [302, 403]
    now[0] += 180
    assert client.request(tickets[-1])[0] == 403
    assert client.redeem()["Location"] == "/console"


def test_organizer_single_origin_and_revision(web, tmp_path):
    service, client = web
    code, headers, _ = client.request("/")
    assert code == 302 and headers["Location"] == "/console#need-material-root"
    code, headers, error = client.request("/api/state")
    assert code == 400 and headers["X-Studio-Console"] == "/console" and "素材根目录" in error["error"]
    root, folder = material(tmp_path)
    settings = client.post("settings_save", settings={"material_root": str(root)})
    assert settings["material_root"] == str(root)
    client.post("add", item_id=ITEM, material_dir=str(folder))
    result = client.post("open_organizer", folder=folder.name, item_id=ITEM, module="images_11")
    assert result["url"].startswith("/#folder=") and "&module=images_11" in result["url"]
    assert service._organizer.port is None
    assert client.request("/")[0] == 200
    code, _, state = client.request("/api/state?fast=1")
    assert code == 200 and state["console_url"] == "/console" and state["csrf_token"] == client.studio.token
    assert "initial_focus" not in state  # Web focus belongs to the calling tab's fragment.
    row = state["items"][0]
    image_path = row["modules"]["images_11"]["files"][0]["relpath"]
    image_url = "/image?" + urlencode({"path": folder.name + "/" + image_path, "v": "1", "scope": state["scope"]})
    for suffix in ("", "&w=160"):
        code, headers, data = client.request(image_url + suffix)
        assert code == 200 and data and headers["Cache-Control"] == "no-store"
    assert client.request(image_url + "&w=321")[0] == 400
    payload = dict(scope=state["scope"], folder_name=folder.name, item_id=ITEM, note="已修正")
    missing = client.request("/api/bind", method="POST", payload=payload)
    assert missing[0] == 400 and "expected_revision" in missing[2]["error"]
    assert client.request("/api/bind", method="POST", payload=dict(payload, expected_revision="stale"))[0] == 409
    assert client.request("/api/bind", method="POST", payload=dict(payload, expected_revision=row["revision"]))[0] == 200
    assert client.request("/api/sync_tasks", method="POST", payload={"scope": state["scope"]})[2]["imported"] == 1
    assert client.state()["tasks"][0]["note"] == "已修正"


def test_organizer_get_mount_is_readonly_and_preserves_precheck(web, tmp_path):
    service, client = web
    root, folder = material(tmp_path)
    other_root = tmp_path / "活动素材"
    other_item = other_root / (OTHER + "_待归位")
    scatter = other_item / "商品图"
    scatter.mkdir(parents=True)
    for index in range(1, 6):
        Image.new("RGB", (300, 300), (index, 20, 200)).save(scatter / "{}.jpg".format(index))
    client.post("scan", root=str(root))
    assert client.request("/api/state")[0] == 200  # Mount a different root first.
    client.post("settings_save", settings={"material_root": str(other_root)})
    receipt = client.post("precheck", plan=plan())
    precheck = service._precheck
    before = {path.relative_to(other_root): path.read_bytes() for path in other_root.rglob("*") if path.is_file()}
    settings = service.root_path / "settings.json"
    settings_stat = settings.stat()
    assert not (service.data_path / "catalog_cache.json").exists()

    assert client.request("/")[0] == 200
    code, _, state = client.request("/api/state?fast=1")
    assert code == 200 and state["root"] == str(other_root)
    image = "/image?" + urlencode({"path": other_item.name + "/商品图/1.jpg", "w": 160, "scope": state["scope"]})
    assert client.request(image)[0] == 200
    assert client.request("/api/batch_auto_organize")[0] == 400
    code, _, result = client.request("/api/size-chart/candidates?" + urlencode({"folder_name": other_item.name}))
    assert code == 400 and "必须使用 POST" in result["error"]
    assert {path.relative_to(other_root): path.read_bytes() for path in other_root.rglob("*") if path.is_file()} == before
    assert not (other_item / "主图1x1").exists()
    assert not (service.data_path / "catalog_cache.json").exists()
    assert not (service.data_path / "thumb_cache").exists()
    assert settings.stat().st_mtime_ns == settings_stat.st_mtime_ns
    assert service._precheck is precheck and client.state()["precheck_token"] == receipt["token"]
    assert (folder / "主图1x1" / "1.jpg").is_file()

    client.post("open_organizer")
    assert client.state()["precheck_token"] is None
    assert (service.data_path / "catalog_cache.json").is_file()
    assert (other_item / "主图1x1" / "1.jpg").is_file()


def test_organizer_root_validation_and_nested_task_focus(web, tmp_path):
    service, client = web
    root, direct = material(tmp_path)
    _, nested = material(root / "活动", OTHER)
    client.post("settings_save", settings={"material_root": str(root)})
    client.post("add", item_id=ITEM, material_dir=str(direct))
    client.post("add", item_id=OTHER, material_dir=str(nested))
    bad = str(direct / "..")
    for action, args in (("settings_save", {"settings": {"material_root": bad}}),
                         ("scan", {"root": bad}), ("open_organizer", {"root": bad})):
        assert ".." in client.post(action, status=400, **args)["error"]
    link = tmp_path / "素材链接"
    link.symlink_to(root, target_is_directory=True)
    for action, args in (("settings_save", {"settings": {"material_root": str(link)}}),
                         ("scan", {"root": str(link)}), ("open_organizer", {"root": str(link)})):
        assert "符号链接" in client.post(action, status=400, **args)["error"]
    same = client.post("open_organizer", item_id=ITEM)
    assert same["root"] == str(root) and not same["message"]
    selected = client.post("open_organizer", item_id=OTHER, folder=direct.name, module="images_11")
    focus = parse_qs(urlsplit(selected["url"]).fragment)
    assert selected["root"] == str(nested.parent) and "上级目录" in selected["message"]
    assert focus == {"folder": [nested.name], "item_id": [OTHER], "module": ["images_11"], "parent": ["1"]}
    assert [row["folder_name"] for row in client.request("/api/state")[2]["items"]] == [nested.name]

    nested.rename(nested.with_name("已移动"))
    error = client.post("open_organizer", status=400, item_id=OTHER)["error"]
    assert OTHER in error and str(nested) in error
    client.post("settings_save", settings={"material_root": ""})
    for route in ("/api/state", "/api/item?folder_name=missing"):
        code, headers, body = client.request(route)
        assert code == 400 and headers["X-Studio-Console"] == "/console" and "素材根目录" in body["error"]
    assert service._organizer.workspace.root == nested.parent


@pytest.mark.parametrize("entry", ["studio_task", "classic_folder"])
def test_focused_organizer_open_leaves_sibling_material_untouched(factory, tmp_path, entry):
    service, client = factory(browser_opener=Mock())
    client.redeem()
    parent = tmp_path / "活动素材"
    target = parent / "款A"
    sibling = parent / "款B"
    target.mkdir(parents=True)
    scatter = sibling / "商品图"
    scatter.mkdir(parents=True)
    for index in range(1, 6):
        Image.new("RGB", (300, 300), (index, 20, 200)).save(scatter / f"{index}.jpg")
    original = {path.name: path.read_bytes() for path in scatter.iterdir()}
    client.post("settings_save", settings={"material_root": str(target)})
    if entry == "studio_task":
        client.post("add", item_id=ITEM, material_dir=str(target))
        opened = client.post("open_organizer", item_id=ITEM, module="images_11")
        assert parse_qs(urlsplit(opened["url"]).fragment)["folder"] == [target.name]
    else:
        opened = service.submit("open_organizer", root=str(parent), folder=target.name).result(timeout=5)
        service._browser_opener.assert_called_once()
    assert opened["root"] == str(parent)
    assert list(sibling.iterdir()) == [scatter]
    assert {path.name: path.read_bytes() for path in scatter.iterdir()} == original

    client.post("open_organizer", root=str(parent))
    assert {path.name for path in (sibling / "主图1x1").glob("*.jpg")} == set(original)


def test_store_switch_disposes_a_removed_organizer_root(web, tmp_path):
    service, client = web
    root, folder = material(tmp_path)
    client.post("settings_save", settings={"material_root": str(root)})
    status, _, state = client.request("/api/state")
    assert status == 200
    organizer = service._organizer
    image_url = "/image?" + urlencode({"path": folder.name + "/主图1x1/1.jpg", "v": "1"})
    old_image_url = image_url + "&scope=" + state["scope"]
    root.rename(root.with_name("已移动"))
    status, _, body = client.request(old_image_url)
    assert status == 409 and "已切换或失效，请刷新页面" in body["error"]
    client.post("mode_switch", driver="real", confirmed=True)
    assert service._organizer is None and organizer._closed
    assert client.state()["mode_info"]["driver"] == "real"
    status, headers, _ = client.request("/api/state")
    assert status == 400 and headers["X-Studio-Console"] == "/console"
    for route in (old_image_url, image_url, image_url + "&scope="):
        status, headers, body = client.request(route)
        assert status == 409 and "请刷新" in body["error"]
        assert headers["Cache-Control"] == "no-store"


def test_organizer_image_scope_blocks_same_name_after_switch(web, tmp_path):
    _, client = web
    root_a, folder_a = material(tmp_path / "a")
    root_b, folder_b = material(tmp_path / "b")
    source = folder_b / "主图1x1" / "1.jpg"
    Image.new("RGB", (64, 64), "blue").save(source)
    query = "/image?" + urlencode({"path": folder_a.name + "/主图1x1/1.jpg", "v": "1"})
    client.post("settings_save", settings={"material_root": str(root_a)})
    scope_a = client.request("/api/state")[2]["scope"]
    assert client.request(query + "&scope=" + scope_a)[2] == (folder_a / "主图1x1" / "1.jpg").read_bytes()
    client.post("settings_save", settings={"material_root": str(root_b)})
    for route in (query, query + "&scope=" + scope_a):
        code, _, result = client.request(route)
        assert code == 409 and "切换" in result["error"]
    scope_b = client.request("/api/state")[2]["scope"]
    assert scope_b != scope_a and client.request(query + "&scope=" + scope_b)[2] == source.read_bytes()
    code, headers, _ = client.request("/api/state?scope=" + scope_a)
    assert code == 409 and headers["X-Studio-Console"] == "/console"

    from toolbox.organizer.server import OrganizerServer
    standalone = OrganizerServer(root_b, tmp_path / "standalone")
    try:
        connection = HTTPConnection("127.0.0.1", standalone.port, timeout=5)
        try:
            for suffix, code in (("", 200), ("&scope=" + standalone.scope, 200), ("&scope=" + scope_a, 409)):
                connection.request("GET", query + suffix, headers={"X-Organizer-Token": standalone.token})
                response = connection.getresponse()
                assert response.status == code
                if code == 200:
                    assert response.read() == source.read_bytes()
                else:
                    assert "切换" in json.loads(response.read())["error"]
        finally:
            connection.close()
    finally:
        standalone.close()


def test_mode_shop_history_and_real_pacing(web, tmp_path):
    service, client = web
    fake_space = client.state()["space_key"]
    client.post("mode_switch", status=400, driver="real", confirmed=1)
    client.post("mode_switch", driver="real", confirmed=True)
    assert client.state()["mode_info"]["driver"] == "real"
    client.post("shop_create", shop_id="shop-two", display_name="第二店")
    client.post("shop_switch", shop_id="shop-two")
    client.post("shop_rename", shop_id="shop-two", display_name="二店新名称")
    active = client.state()
    assert active["mode_info"]["shop"]["display_name"] == "二店新名称"
    assert active["mode_info"]["active_shop_id"] == "shop-two"
    client.post("shop_switch", status=409, space_key=fake_space, shop_id="default")

    _, folder = material(tmp_path)
    client.post("add", item_id=ITEM, material_dir=str(folder))
    chosen = plan("dry")
    with StateStore(service.db_path) as store:
        run_id = store.start_run(chosen, driver="fake")
        store.record_item(run_id, ITEM, "done")
        store.set_module(ITEM, "images_11", "done", run_id=run_id, fingerprint="old", source_run_id=run_id)
        store.finish_run(run_id, status="completed")
    row = client.state()["tasks"][0]
    assert row["history_fake"] and row["unfinished"]
    assert row["statuses"]["images_11"] == "pending" and "历史模拟" in row["values"][-1]
    assert client.post("precheck", plan=chosen, scope="unfinished")["summary"]["runnable"] == 1
    form = plan_to_form(chosen)
    form.update(gap_min="89", batch_gap_min="119")
    rejected = client.post("validate_plan", form=form)
    assert not rejected["valid"] and set(rejected["warnings"]) == {"gap_min", "batch_gap_min"}
    assert client.post("precheck", status=400, form=form)["error"]
    assert client.post("task_detail", item_id=ITEM)["statuses"]["images_11"] == "pending"
    client.post("shop_switch", shop_id="default")
    assert client.state()["tasks"] == []


def test_precheck_receipt_is_bound_and_auto_requires_confirmation(web, tmp_path):
    _, client = web
    root, folder = material(tmp_path)
    client.post("add", item_id=ITEM, material_dir=str(folder))
    chosen = plan("auto")
    receipt = client.post("precheck", plan=chosen, scope="all")
    assert receipt["groups"][0]["children"][0]["module"] == "images_11"
    payload = dict(plan=chosen, precheck_token=receipt["token"], scope="all", scenario="success")
    assert "确认" in client.post("start", status=400, **payload)["error"]
    assert "重新预检" in client.post("start", status=400, **dict(payload, confirm_auto=True, scope="selected", selected_ids=[ITEM]))["error"]
    assert "预检" in client.post("start", status=400, **dict(payload, confirm_auto=True))["error"]
    receipt = client.post("precheck", plan=chosen)
    client.post("settings_save", settings={"material_root": str(root)})
    assert client.state()["precheck_token"] is None
    client.post("start", status=400, **dict(payload, precheck_token=receipt["token"], confirm_auto=True))


def test_real_refresh_restores_selfcheck_and_full_chart(factory, tmp_path):
    registry = tmp_path / "charts.json"
    registry.write_text(json.dumps({"size_chart": {"verified": True, "verified_at": "test",
                                                     "evidence": "offline stub"}}), encoding="utf-8")
    service, client = factory(registry_path=registry)
    client.redeem()
    _, folder = material(tmp_path, chart=True)
    screenshot = folder / "尺码表.png"
    save_reviewed_chart(screenshot, ["尺寸", "身高"], [["S", "155-160"], ["M", "160-165"]])
    client.post("mode_switch", driver="real", confirmed=True)
    client.post("add", item_id=ITEM, material_dir=str(folder))
    chosen = plan("confirm", "size_chart")
    receipt = client.post("precheck", plan=chosen)
    assert client.post("start", plan=chosen, precheck_token=receipt["token"]) == {"accepted": True}
    pending = client.until(lambda state: state["active_selfcheck_confirmation"])["active_selfcheck_confirmation"]
    refreshed = Client(client.studio)
    refreshed.cookie = client.cookie
    assert refreshed.request("/console")[0] == 200
    assert refreshed.state()["active_selfcheck_confirmation"] == pending
    assert "甲店" in pending["text"] and service._engine.driver.count("submit") == 0
    refreshed.post("selfcheck_confirm", request_id=pending["request_id"], confirmed=True)
    item = client.until(lambda state: state["active_item_confirmation"])["active_item_confirmation"]
    assert refreshed.state()["active_item_confirmation"] == item
    assert "M | 160-165" in item["chart_preview"] and "secret-cell" not in str(item)
    assert service._engine.driver.count("submit") == 0
    save_reviewed_chart(screenshot, ["尺寸", "身高"], [["S", "150-155"]])
    assert "尺码表" in refreshed.post("confirm", status=400, request_id=item["request_id"], decision="submit")["error"]
    refreshed.post("confirm", request_id=item["request_id"], decision="skip")
    state = client.until(lambda state: not state["running"] and state["last_run_result"])
    assert not state["active_item_confirmation"] and not state["active_selfcheck_confirmation"]
    assert state["mode_info"]["shop_name"] == "甲店"
    _, _, events = client.request("/api/console/events?since=0&limit=7")
    assert events["cursor"] == events["events"][-1]["seq"]
    assert events["latest_cursor"] >= events["cursor"]
    assert "160-165" not in str(events)


def test_attention_before_and_after_submission_and_reports(web, tmp_path):
    _, client = web
    _, folder = material(tmp_path)
    client.post("add", item_id=ITEM, material_dir=str(folder))
    chosen = plan("auto")
    for scenario in ("captcha", "readback_mismatch"):
        receipt = client.post("precheck", plan=chosen)
        client.post("start", plan=chosen, precheck_token=receipt["token"], confirm_auto=True, scenario=scenario)
        state = client.until(lambda value: not value["running"] and value["last_run_result"] and
                             value["attention_rows"] and value["attention_rows"][0]["pre_submit"] == (scenario == "captcha"))
        row = state["attention_rows"][0]
        args = dict(item_id=ITEM, reason="人工核对")
        if scenario == "captcha":
            assert not row["can_save"] and "无需登记" in row["guidance"]
            client.post("resolve", status=400, outcome="saved", source_run_id=row["source_run_id"], **args)
        else:
            assert row["unresolved"] and row["source_run_id"]
            assert state["tasks"][0]["tag"] == "attention" and state["tasks"][0]["attention"]
            client.post("resolve", status=400, outcome="not_saved", **args)
            client.post("resolve", status=400, outcome="not_saved", source_run_id="wrong", **args)
            client.post("reset", status=400, modules=["images_11"], **args)
            assert client.post("resolve", outcome="not_saved", source_run_id=row["source_run_id"], **args)
            run = client.post("visual_report_info", run_id=row["source_run_id"], item_id=ITEM)
            assert run["url"].startswith("/console/report/") and run["url"].endswith("#item-" + ITEM)
            assert run["has_report_xlsx"]
            code, headers, page = client.request(run["url"].split("#", 1)[0])
            assert code == 200 and b"lightbox" in page and "sha256-" in headers["Content-Security-Policy"]
            assert "attachment" in client.request(run["xlsx_url"])[1]["Content-Disposition"]
            client.post("mode_switch", driver="real", confirmed=True)
            assert client.request(run["url"].split("#", 1)[0])[0] == 400


@pytest.mark.parametrize("driver", ["fake", "real"])
def test_zero_runnable_receipt_is_rejected_before_acceptance(factory, tmp_path, driver):
    service, client = factory()
    client.redeem()
    if driver == "real":
        client.post("mode_switch", driver="real", confirmed=True)
    _, folder = material(tmp_path)
    (folder / "主图1x1" / "1.jpg").write_bytes(b"not an image")
    client.post("add", item_id=ITEM, material_dir=str(folder))
    chosen = plan()
    receipt = client.post("precheck", plan=chosen)
    assert receipt["summary"] == {"runnable": 0, "skipped": 0, "invalid": 1, "total": 1}
    error = client.post("start", status=400, plan=chosen, precheck_token=receipt["token"])["error"]
    assert "没有可运行链接" in error
    state = client.state()
    assert not service.is_running and not state["running"] and not state["latest_attention"]
    assert not state["last_run_result"] and not state["runs"]
    assert service._engine.driver.count("open") == 0
    events = client.request("/api/console/events?since=0")[2]["events"]
    assert not {"run_accepted", "selfcheck_confirmation", "attention"} & {event["type"] for event in events}


@pytest.mark.parametrize("studio_mode", [True, False], ids=["studio", "classic"])
@pytest.mark.parametrize("failure", ["summary", "excel"])
def test_report_failure_preserves_committed_batch(web, tmp_path, monkeypatch, failure, studio_mode):
    from toolbox.gui import service as service_module

    service, client = web
    _, folder = material(tmp_path)
    client.post("add", item_id=ITEM, material_dir=str(folder))
    chosen = plan("auto")
    receipt = client.post("precheck", plan=chosen)

    def fail_summary(*args, **kwargs):
        raise OSError("离线报告错误")

    start_run = StateStore.start_run
    report_targets = []

    def start_with_occupied_report(store, *args, **kwargs):
        run_id = start_run(store, *args, **kwargs)
        target = service.data_path / "runs" / run_id / "report.xlsx"
        target.mkdir(parents=True)
        report_targets.append(target)
        return run_id

    args = dict(plan=chosen, precheck_token=receipt["token"], confirm_auto=True)
    with monkeypatch.context() as patches:
        if failure == "summary":
            patches.setattr(service_module, "report_data", fail_summary)
        else:
            patches.setattr(StateStore, "start_run", start_with_occupied_report)
        if studio_mode:
            assert client.post("start", **args)["accepted"]
            state = client.until(lambda value: not value["running"] and value["last_run_result"])
        else:
            error_type, error_text = (OSError, "离线报告错误") if failure == "summary" else (
                ValueError, r"数据资产类型不符合预期.*report\.xlsx")
            with pytest.raises(error_type, match=error_text):
                service.submit("start", **args).result(timeout=5)
            assert not service.is_running
            state = client.until(lambda value: value["latest_attention"])

    events = client.request("/api/console/events?since=0")[2]["events"]
    event_types = {event["type"] for event in events}
    assert service._engine.driver.count("submit", ITEM) == 1
    run_id = state["runs"][0]["run_id"]
    with StateStore(service.db_path, readonly=True) as store:
        assert store.get_run(run_id)["status"] == "completed"
        assert store.get_module(ITEM, "images_11")["status"] == "done"
    if failure == "excel":
        assert report_targets == [service.data_path / "runs" / run_id / "report.xlsx"]
        assert report_targets[0].is_dir() and not state["runs"][0]["xlsx_url"]
    if not studio_mode:
        assert "batch_interrupted" in event_types and not {"run_finished", "report_warning"} & event_types
        assert state["last_run_result"] is None
        return

    result = state["last_run_result"]
    warning = "批次汇总" if failure == "summary" else "Excel"
    assert result["status"] == "completed" and result["items"][0]["status"] == "done"
    assert warning in result["report_error"]
    assert not state["latest_attention"] and not state["attention_message"] and not state["attention_rows"]
    assert "run_finished" in event_types and "attention" not in event_types
    assert any(event["type"] == "report_warning" and "报告生成提示" in "".join(event["text"]) for event in events)

    if failure == "excel":
        report_targets[0].rmdir()
        export = client.post("export_report", run_id=result["run_id"], path=None)
        assert Path(export["path"]) == service.data_path / "runs" / result["run_id"] / "report.xlsx"
        refreshed = client.state()["runs"][0]
        status, headers, data = client.request(refreshed["xlsx_url"])
        assert status == 200 and "attachment" in headers["Content-Disposition"] and data.startswith(b"PK")
        assert Path(service.submit("export").result(timeout=5)["path"]) == service.data_path / "reports" / (
            result["run_id"] + ".xlsx")
        assert client.post("export_report", path=str(tmp_path / "指定.xlsx"))["path"] == str(tmp_path / "指定.xlsx")


def test_stop_releases_item_confirmation_and_does_not_open_next_item(web, tmp_path):
    service, client = web
    root, first = material(tmp_path)
    _, second = material(tmp_path, OTHER)
    client.post("scan", root=str(root))
    chosen = plan("confirm")
    receipt = client.post("precheck", plan=chosen)
    assert client.post("start", plan=chosen, precheck_token=receipt["token"])["accepted"]
    pending = client.until(lambda value: value["active_item_confirmation"])["active_item_confirmation"]
    assert pending["evidence"]["item_id"] == ITEM
    assert service._organizer is None
    assert client.request("/api/state")[0] == 200  # First mount is safe while the batch owns the engine.
    assert client.post("stop") == {"action": "stop"}
    stopped = client.until(lambda value: not value["running"] and value["last_run_result"])
    assert stopped["last_run_result"]["status"] == "stopped" and not stopped["active_item_confirmation"]
    assert not stopped["latest_attention"] and not stopped["attention_message"]
    assert service._engine.driver.count("submit") == 0 and service._engine.driver.count("open", OTHER) == 0
    assert service._confirmation is None
    assert first.is_dir() and second.is_dir()


def test_all_runtime_scopes_use_the_engine_and_receipt(web, tmp_path):
    service, client = web
    third = "123456789003"
    for item_id in (ITEM, OTHER, third):
        _, folder = material(tmp_path, item_id)
        client.post("add", item_id=item_id, material_dir=str(folder))
    chosen = plan("auto")
    selected = client.post("precheck", plan=chosen, scope="selected", selected_ids=[ITEM])
    client.post("start", plan=chosen, scope="selected", selected_ids=[ITEM], precheck_token=selected["token"], confirm_auto=True)
    completed = client.until(lambda value: not value["running"] and value["last_run_result"])["last_run_result"]
    assert completed["items"][0]["status"] == "done"
    rejected = client.post("precheck", plan=chosen, scope="selected", selected_ids=[ITEM])
    assert rejected["summary"]["runnable"] == 0 and rejected["summary"]["skipped"] == 1
    error = client.post("start", status=400, plan=chosen, scope="selected", selected_ids=[ITEM],
                        precheck_token=rejected["token"], confirm_auto=True)["error"]
    assert "没有可运行链接" in error and len(client.state()["runs"]) == 1
    with StateStore(service.db_path) as store:
        run = store.start_run(chosen, driver="fake")
        store.record_item(run, third, "failed", submission_started=False)
        store.finish_run(run, status="failed")
    expected = {"all": [ITEM, OTHER, third], "unfinished": [OTHER, third], "failed": [third], "selected": [OTHER]}
    for scope, ids in expected.items():
        receipt = client.post("precheck", plan=chosen, scope=scope, selected_ids=[OTHER] if scope == "selected" else [])
        assert receipt["scope"] == scope and [row["item_id"] for row in receipt["items"]] == ids
    invalid = client.post("start", status=400, plan=chosen, scope="unfinished", precheck_token=receipt["token"], confirm_auto=True)
    assert "重新预检" in invalid["error"]
    for scope in ("failed", "unfinished"):
        receipt = client.post("precheck", plan=chosen, scope=scope)
        client.post("start", plan=chosen, scope=scope, precheck_token=receipt["token"], confirm_auto=True)
        after = client.until(lambda value: not value["running"] and value["last_run_result"]
                             and value["last_run_result"]["run_id"] != completed["run_id"])
        completed = after["last_run_result"]
        assert [row["item_id"] for row in completed["items"]] == ([third] if scope == "failed" else [OTHER])


def test_legacy_unknown_stage_projects_the_attention_tag(web, tmp_path):
    service, client = web
    _, folder = material(tmp_path)
    client.post("add", item_id=ITEM, material_dir=str(folder))
    with StateStore(service.db_path) as store:
        run = store.start_run(plan(), driver="fake")
        store.record_item(run, ITEM, "attention", error_type="captcha")
        store.finish_run(run, status="attention")
    state = client.state()
    assert state["attention_rows"][0]["stage_unknown"]
    assert state["tasks"][0]["tag"] == "attention" and state["tasks"][0]["attention"]


def test_ocr_import_settings_and_diagnostics(factory, tmp_path):
    from toolbox.compat import setup_legacy_paths
    setup_legacy_paths()
    from sizechart.parse_chart import Chart

    chart = lambda _: Chart(["尺寸", "体重"], [["S", "90-100"], ["M", "100-110"]], suspects={(0, 1)})
    service, client = factory(ocr_parser=chart)
    client.redeem()
    root, folder = material(tmp_path, chart=True)
    client.post("settings_save", settings={"material_root": str(root)})
    csv = "宝贝ID,素材目录\n{},{}\n".format(ITEM, folder.name)
    assert client.post("import_upload", filename="tasks.CSV", content_base64=base64.b64encode(csv.encode()).decode())["imported"] == 1
    assert not list((service.data_path / "_tmp_uploads").iterdir())
    local = tmp_path / "absolute.csv"
    local.write_text("宝贝ID,素材目录\n{},{}\n".format(OTHER, folder), encoding="utf-8")
    assert client.post("import_path", path=str(local))["imported"] == 1
    catalog = "宝贝ID,商品标题\n{},新产品\n".format(ITEM)
    assert client.post("catalog_import_upload", filename="catalog.csv", content=list(catalog.encode()))["imported"] == 1
    assert ITEM in client.post("pending_reviews")["item_ids"]
    assert client.post("review_candidates", item_ids=[ITEM])["candidates"][0]["item_id"] == ITEM
    review = client.post("ocr", item_id=ITEM, weight_jin_to_kg=True)
    assert base64.b64decode(review["preview_png"]).startswith(b"\x89PNG")
    assert review["rows"][0] == ["S", "45-50"]
    fields = {key: review[key] for key in ("item_id", "headers", "rows", "processing", "screenshot_sha256", "review_identity")}
    client.post("save_review", status=400, **dict(fields, review_identity=None))
    client.post("save_review", status=400, **dict(fields, screenshot_sha256="bad"))
    saved = client.post("save_review", **fields)
    assert Path(saved["path"]).is_file()
    client.post("save_review", status=400, **fields)
    client.post("invalidate_review", item_id=ITEM, screenshot_sha256=review["screenshot_sha256"],
                review_identity=saved["review_identity"])
    assert not client.post("pick_path", kind="directory")["supported"]
    client.post("settings_save", settings={"notification": {"enabled": False, "provider": "wecom",
        "url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=offline-example"}})
    assert "offline-example" not in str(client.state()["settings"])
    assert client.post("env_check")["text"]
    path = tmp_path / "diagnostics.zip"
    assert client.post("export_diagnostics", path=str(path))["path"] == str(path)
    with ZipFile(path) as archive:
        assert json.loads(archive.read("manifest.json"))["toolbox_version"] == VERSION


def test_desktop_entry_modes(monkeypatch):
    from toolbox.gui import service

    root, engine, classic, studio = Mock(), Mock(is_closed=True), Mock(), Mock()
    monkeypatch.delenv("TOOLBOX_GUI_CLASSIC", raising=False)
    monkeypatch.setattr(app.tk, "Tk", lambda: root)
    monkeypatch.setattr(service, "ToolboxService", lambda: engine)
    monkeypatch.setattr(app, "ToolboxApp", classic)
    monkeypatch.setattr(app, "StudioLauncherApp", studio)
    assert app.main(["--classic"]) == 0
    classic.assert_called_once_with(root, engine)
    assert app.main([]) == 0
    studio.assert_called_once_with(root, engine, open_browser=True)
    studio.return_value.close.assert_called_once()
    assert app.main(["--no-browser"]) == 0
    assert studio.call_args.kwargs == {"open_browser": False}
    root.mainloop.side_effect = RuntimeError("主循环中断")
    with pytest.raises(RuntimeError, match="主循环中断"):
        app.main([])
    assert studio.return_value.close.call_count == 3
    root.mainloop.side_effect = None
    monkeypatch.setenv("TOOLBOX_GUI_CLASSIC", "1")
    assert app.main([]) == 0 and classic.call_count == 2


@pytest.fixture
def launcher_widgets(monkeypatch):
    root = Mock()
    root.winfo_children.return_value = [Mock()]
    monkeypatch.setattr(app, "configure_display", Mock())
    monkeypatch.setattr(app.tk, "StringVar", lambda **_: Mock())
    for name in ("Frame", "Label", "Button"):
        monkeypatch.setattr(app.ttk, name, lambda *_, **kw: Mock())
    return root


def test_launcher_opens_and_hands_off(monkeypatch, service_factory, launcher_widgets):
    root = launcher_widgets
    opener = Mock(return_value=True)
    classic = Mock()
    monkeypatch.setattr(app, "ToolboxApp", classic)
    service = service_factory()
    launcher = app.StudioLauncherApp(root, service, browser_opener=opener)
    launcher._poll()
    first = opener.call_args.args[0]
    assert first.startswith(launcher.studio.base_url + "/console?token=")
    launcher.open_console("#organizer")
    second = opener.call_args.args[0]
    assert urlsplit(first).query != urlsplit(second).query and urlsplit(second).fragment == "organizer"
    client = Client(launcher.studio)
    client.redeem(first)
    client.redeem(second)
    service.submit("mode_switch", driver="real", confirmed=True).result(timeout=5)
    launcher.request_classic()
    launcher.handoff.result(timeout=5)
    launcher._poll()
    classic.assert_called_once_with(root, service, initial_ready=launcher.handoff)
    assert launcher.handoff.result()["driver"] == "real"
    assert launcher.studio._closed.is_set() and not service.is_closed


@pytest.mark.parametrize("transition", ["request_close", "request_classic"])
def test_picker_single_flight_and_transition_drains_http(monkeypatch, service_factory, launcher_widgets, transition):
    root, service = launcher_widgets, service_factory()
    monkeypatch.setattr(app, "ToolboxApp", Mock())
    native = Mock(return_value="/选中的目录")
    monkeypatch.setattr(app.filedialog, "askdirectory", native)
    launcher = app.StudioLauncherApp(root, service, open_browser=False)
    client = Client(launcher.studio)
    queued = Event()
    original_put = launcher.picker_queue.put

    def enqueue(value):
        original_put(value)
        queued.set()

    monkeypatch.setattr(launcher.picker_queue, "put", enqueue)
    try:
        client.redeem()
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                first = pool.submit(client.post, "pick_path", kind="directory")
                assert queued.wait(2)
                assert "已有系统文件选择窗口" in client.post("pick_path", status=400, kind="directory")["error"]
                launcher._service_picker()
                assert first.result(timeout=2)["path"] == "/选中的目录"
                native.assert_called_once_with(parent=root)
                for call in ("deiconify", "lift", "update_idletasks"):
                    getattr(root, call).assert_called_once_with()
                assert [record.args for record in root.attributes.call_args_list] == [("-topmost", True), ("-topmost", False)]

                queued.clear()
                waiting = pool.submit(client.post, "pick_path", kind="directory")
                assert queued.wait(2)
                getattr(launcher, transition)()
                assert waiting.result(timeout=2)["path"] == ""
                assert launcher.picker_queue.empty() and launcher._picker_active is None
                (launcher.shutdown or launcher.handoff).result(timeout=5)
                launcher._poll()
                assert launcher.studio._closed.is_set()
                assert native.call_count == 1
                if transition == "request_close":
                    root.destroy.assert_called_once_with()
                else:
                    app.ToolboxApp.assert_called_once_with(root, service, initial_ready=launcher.handoff)
            finally:
                launcher.close()
    finally:
        launcher.close()


def test_picker_timeout_clears_the_request(monkeypatch, service_factory, launcher_widgets):
    launcher = app.StudioLauncherApp(launcher_widgets, service_factory(), open_browser=False)
    monkeypatch.setattr(launcher, "PICKER_TIMEOUT", .05)
    native = Mock()
    monkeypatch.setattr(app.filedialog, "askdirectory", native)
    try:
        client = Client(launcher.studio)
        client.redeem()
        for _ in range(2):
            assert "超时" in client.post("pick_path", status=400, kind="directory")["error"]
            assert launcher.picker_queue.empty() and launcher._picker_active is None
        launcher._service_picker()
        native.assert_not_called()
    finally:
        launcher.close()
