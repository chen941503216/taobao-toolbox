"""整理台后台只读与写入/切店锁闭环；内存 HTTP，无真实监听或浏览器。"""
import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from PIL import Image

from toolbox.gui.service import ToolboxService
from toolbox.organizer.server import OrganizerConflict, OrganizerServer
from .pack_d_http import memory_http

pytestmark = pytest.mark.usefixtures('memory_http')


def material_root(root, count=1):
    for index in range(count):
        folder = root / str(1234567890000 + index // 5) / '详情图'
        folder.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (80, 60), 'red').save(folder / (str(index) + '.jpg'))
    return root


@pytest.mark.asyncio
async def test_200_images_state_keeps_20ms_heartbeat_and_second_read_hits_cache(tmp_path, monkeypatch):
    root = material_root(tmp_path / 'materials', 200)
    server = OrganizerServer(root, tmp_path / 'space')
    service = SimpleNamespace(_closing=threading.Event(), _organizer=server)
    original = Image.open
    opens = []
    def slow_disk_open(*args, **kwargs):
        # 注入稳定的文件头 I/O 延迟，避免速度断言依赖本机磁盘冷热。
        time.sleep(.001)
        opens.append(threading.get_ident())
        return original(*args, **kwargs)
    monkeypatch.setattr(Image, 'open', slow_disk_open)
    ticks, done = [], asyncio.Event()
    async def heartbeat():
        ticks.append(time.monotonic())
        while not done.is_set():
            await asyncio.sleep(.02)
            ticks.append(time.monotonic())
    task = asyncio.create_task(heartbeat())
    await asyncio.sleep(0)
    try:
        started = time.monotonic()
        first = await ToolboxService._dispatch(service, 'organizer_request',
                                               {'action': 'state', 'data': {}, 'readonly': True})
        cold = time.monotonic() - started
        first_opens = len(opens)
        started = time.monotonic()
        second = await ToolboxService._dispatch(service, 'organizer_request',
                                                {'action': 'state', 'data': {}, 'readonly': True})
        warm = time.monotonic() - started
    finally:
        done.set()
        await task
        server.close()
    assert first == second and len(first['items']) == 40
    assert first_opens >= 600 and len(opens) == first_opens
    assert all(ident != threading.get_ident() for ident in opens)
    assert warm < cold * .65, (cold, warm)
    assert len(ticks) > 5
    assert max(right - left for left, right in zip(ticks, ticks[1:])) < .15


@pytest.mark.parametrize('operation', ['configure', 'write'])
def test_perform_holds_same_reentrant_lock_as_configuration_and_writes(tmp_path, monkeypatch, operation):
    root = material_root(tmp_path / 'materials')
    server = OrganizerServer(root, tmp_path / 'space')
    entered, release, attempted = threading.Event(), threading.Event(), threading.Event()
    old_scope = server.scope
    original = server.workspace.list_items
    def blocked(entries):
        entered.set()
        assert release.wait(5)
        return original(entries)
    monkeypatch.setattr(server.workspace, 'list_items', blocked)
    def concurrent():
        attempted.set()
        if operation == 'configure':
            return server.configure(root, tmp_path / 'other-space', '另一店铺')
        return server.perform('order', {'scope': old_scope, 'folder_name': '1234567890000',
                                       'module': 'detail', 'ordered_files': ['0.jpg']})
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            reader = pool.submit(server.request, 'state', {}, True)  # request -> perform 嵌套 RLock
            try:
                assert entered.wait(3)
                writer = pool.submit(concurrent)
                assert attempted.wait(3)
                assert not writer.done()
                assert not (root / '1234567890000/详情图/.order.json').exists()
            finally:
                release.set()
            assert reader.result(timeout=5)['scope'] == old_scope
            writer.result(timeout=5)
        if operation == 'configure':
            assert server.space_name == '另一店铺' and server.scope != old_scope
            with pytest.raises(OrganizerConflict, match='切换'):
                server.perform('state', {'scope': old_scope}, True)
        else:
            assert (root / '1234567890000/详情图/.order.json').is_file()
    finally:
        release.set()
        server.close()



@pytest.mark.asyncio
async def test_organizer_write_runs_in_worker_thread_without_blocking_event_loop(tmp_path, monkeypatch):
    import base64, io
    from toolbox.core.lock import SingleInstanceLock
    root = material_root(tmp_path / "materials", 1)
    server = OrganizerServer(root, tmp_path / "space")
    service = SimpleNamespace(
        _closing=threading.Event(), is_closed=False, _cleanup_error=None, is_running=False,
        _mode_changing=False, _diagnostic_jobs=0, _organizer_jobs=0, _organizer_write_jobs=0,
        _review_jobs=set(), _organizer=server, _engine=SimpleNamespace(lock_path=tmp_path / "run.lock"),
        _idle=lambda allow_organizer_writes=False: None,
        _organizer_write_guard=lambda: None,
    )
    buf = io.BytesIO()
    Image.new("RGB", (400, 400), "white").save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    rev = server.perform("item", {"folder_name": "1234567890000"}, True)["revision"]
    orig_prepare = server.workspace.prepare_upload_files
    worker_threads = []
    def slow_prepare(*args, **kwargs):
        worker_threads.append(threading.get_ident())
        time.sleep(0.08)
        return orig_prepare(*args, **kwargs)
    monkeypatch.setattr(server.workspace, "prepare_upload_files", slow_prepare)
    ticks, done = [], asyncio.Event()
    async def heartbeat():
        ticks.append(time.monotonic())
        while not done.is_set():
            await asyncio.sleep(0.015)
            ticks.append(time.monotonic())
    hb = asyncio.create_task(heartbeat())
    await asyncio.sleep(0)
    try:
        await ToolboxService._dispatch(service, "organizer_request", {
            "action": "upload", "readonly": False,
            "data": {"scope": server.scope, "folder_name": "1234567890000", "module": "detail",
                     "expected_revision": rev, "op_id": "w-1",
                     "files": [{"filename": "new.png", "content_base64": b64}]},
        })
    finally:
        done.set()
        await hb
        server.close()
    assert worker_threads and all(t != threading.get_ident() for t in worker_threads)
    assert max(r - l for l, r in zip(ticks, ticks[1:])) < 0.06
