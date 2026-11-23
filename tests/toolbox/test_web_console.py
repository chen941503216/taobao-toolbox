"""Studio exercises the original service on loopback with isolated data and drivers."""
import base64
from http.client import HTTPConnection
import json
from pathlib import Path
import time
from unittest.mock import Mock
from urllib.parse import urlencode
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

    def redeem(self):
        status, headers, content = self.request("/console?" + urlencode({"token": self.studio.token}))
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


def test_loopback_origin_session_and_one_use_bootstrap(factory):
    _, client = factory()
    token = client.studio.token
    bootstrap = "/console?" + urlencode({"token": token})
    for header in ({"Host": "localhost:1"}, {"Origin": "https://example.invalid"},
                   {"Referer": "http://127.0.0.1:2/console"}, {"Sec-Fetch-Site": "same-site"},
                   {"Sec-Fetch-Site": "cross-site"}):
        assert client.request(bootstrap, headers=header)[0] == 403
    assert client.request("/console?token=wrong")[0] == 403
    assert client.request("/console")[0] == 403
    headers = client.redeem()
    assert headers["Location"] == "/console" and token not in str(headers)
    assert all(key in headers["Set-Cookie"] for key in (COOKIE, "HttpOnly", "SameSite=Strict", "Path=/"))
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
    assert client.request("/api/console/pause", method="POST", payload={}, authenticated=False,
                          headers={"X-Organizer-Token": token})[0] == 200
    assert client.request("/console/runs/run-old/%2e%2e/%2e%2e/settings.json")[0] == 403
    assert client.request("/console/runs/run-old/%2e%2e%5csettings.json")[0] == 403
    assert client.request("/console/runs/run-old/arbitrary.html")[0] == 403
    second = client.studio.bootstrap_url.split("?", 1)[1]
    assert token not in second and client.request("/console?" + second)[0] == 302


def test_organizer_single_origin_and_revision(web, tmp_path):
    service, client = web
    code, headers, _ = client.request("/")
    assert code == 302 and headers["Location"] == "/console#need-material-root"
    assert "素材根目录" in client.request("/api/state")[2]["error"]
    root, folder = material(tmp_path)
    settings = client.post("settings_save", settings={"material_root": str(root)})
    assert settings["material_root"] == str(root)
    result = client.post("open_organizer", folder=folder.name, item_id=ITEM, module="images_11")
    assert result["url"].startswith("/#folder=") and "&module=images_11" in result["url"]
    assert service._organizer.port is None
    assert client.request("/")[0] == 200
    code, _, state = client.request("/api/state?fast=1")
    assert code == 200 and state["console_url"] == "/console" and state["csrf_token"] == client.studio.token
    assert state["initial_focus"]["item_id"] == ITEM
    row = state["items"][0]
    image_path = row["modules"]["images_11"]["files"][0]["relpath"]
    query = urlencode({"path": folder.name + "/" + image_path, "w": 160, "v": "1"})
    code, headers, data = client.request("/image?" + query)
    assert code == 200 and data and "immutable" in headers["Cache-Control"]
    assert client.request("/image?" + query.replace("w=160", "w=321"))[0] == 400
    payload = dict(scope=state["scope"], folder_name=folder.name, item_id=ITEM, note="已修正")
    missing = client.request("/api/bind", method="POST", payload=payload)
    assert missing[0] == 400 and "expected_revision" in missing[2]["error"]
    assert client.request("/api/bind", method="POST", payload=dict(payload, expected_revision="stale"))[0] == 409
    assert client.request("/api/bind", method="POST", payload=dict(payload, expected_revision=row["revision"]))[0] == 200
    assert client.request("/api/sync_tasks", method="POST", payload={"scope": state["scope"]})[2]["imported"] == 1
    assert client.state()["tasks"][0]["note"] == "已修正"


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
    assert app.main(["--no-browser"]) == 0
    assert studio.call_args.kwargs == {"open_browser": False}
    monkeypatch.setenv("TOOLBOX_GUI_CLASSIC", "1")
    assert app.main([]) == 0 and classic.call_count == 2


def test_launcher_opens_and_hands_off(monkeypatch, service_factory):
    class Widget(Mock):
        pass

    root = Mock()
    root.winfo_children.return_value = [Mock()]
    opener = Mock(return_value=True)
    monkeypatch.setattr(app, "configure_display", Mock())
    monkeypatch.setattr(app.tk, "StringVar", lambda **_: Widget())
    for name in ("Frame", "Label", "Button"):
        monkeypatch.setattr(app.ttk, name, lambda *_, **kw: Widget())
    classic = Mock()
    monkeypatch.setattr(app, "ToolboxApp", classic)
    service = service_factory()
    launcher = app.StudioLauncherApp(root, service, browser_opener=opener)
    launcher._poll()
    assert opener.call_args.args[0].startswith(launcher.studio.base_url + "/console?token=")
    service.submit("mode_switch", driver="real", confirmed=True).result(timeout=5)
    launcher.request_classic()
    launcher.handoff.result(timeout=5)
    launcher._poll()
    classic.assert_called_once_with(root, service, initial_ready=launcher.handoff)
    assert launcher.handoff.result()["driver"] == "real"
    assert launcher.studio._closed.is_set() and not service.is_closed
