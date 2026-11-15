# 素材整理台（全景槽位看板与拖入换图）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将本地 Web 素材整理台升级为单款一屏全景槽位看板，支持模块一键清空（备份至 `.originals/`）、从系统文件夹直接拖入图片替换/插入/追加、乐观并发自动保存调序与撤销、跨批隐藏暂存零半套导入及可视化尺码框选裁切。

**Architecture:** 维持 `toolbox/organizer/static/{index.html,app.css,app.js}` 零第三方依赖三文件结构与 `127.0.0.1` 受控 JSON 会话边界；后端在 `order_manifest.py` 与 `workspace.py` 加固文件签名校验回滚与受管隐藏暂存目录 `.__upload_stage_<batch_id>/`，在 `server.py` 实现 HTTP 入口强制 `expected_revision`、`op_id` 幂等、跨批五态收尾与 `rollback_conflicts` 锁存，并在 `service.py` 将非 SQLite 写操作移入工作线程且分离桌面忙态与同会话续传守卫。

**Tech Stack:** Python 3.9 语法兼容（运行于根 `.venv` Python 3.11）、Pillow、`ThreadingHTTPServer`、`asyncio`、原生 HTML5 Drag-and-Drop / `<dialog>` / Vanilla JS（零 `innerHTML`）、`pytest`、Node `vm`（`organizer_dom.cjs`）。

**Spec:** `docs/archive/superpowers/specs/2026-11-15-organizer-workbench-redesign-design.md`

## Global Constraints

- 全仓 Python 源码必须通过 `ast.parse(..., feature_version=(3, 9))` 语法检查，测试统一运行 `.venv/bin/python -m pytest -q` 且退出码为 `0`。
- 严禁连接真实淘宝、严禁启动真实 Chrome/Edge、严禁修改 `scripts/`、`services/task-runner/task_runner/executors/taobao_list_real.py`、`toolbox/drivers/verified_modules.json`、`toolbox/bundle_manifest.py` 的静态三文件白名单。
- 前端仅限 `index.html`、`app.css`、`app.js` 三文件；`app.js` 严禁包含 `['innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval(']` 或 `renderReview|review_save|api('recognize'`；`index.html` 严禁包含 `https://` 或 `onclick=`；`app.css` 必须保留 `.phone{width:375px` 与 `.phone img{display:block;width:100%;height:auto;margin:0;padding:0;border:0`。
- 任何替换、清空、转码或尺码重提绝不直接删除用户原图，一律移入该款 `.originals/`（格式 `{stamp}_{parent_tag}_{uuid8}_{path.name}`）；`video` 模块保持只读检视，不支持拖入或清空。
- 活文档 `docs/toolbox/*.md` 严格保持既有 5 个文件且总大小 `< 200,000` 字节；设计/计划文档仅存放在 `docs/archive/superpowers/`。

## Review Focus

- **跨平台危险文件名与大小写重名拖入（如 `C:\fakepath\CON.png`、`..a..webp`、已有 `a.jpg` 时拖入 `A.png`）**：必须清洗为合法基名（如 `_CON.jpg`、`a_2.jpg`），在大小写不敏感文件系统上零误覆盖，并同步写入 `.order.json`（见 Task 2 测试）。
- **同名文件原位替换（已有 `a.jpg`，拖入新 `a.jpg` 到该槽位替换）**：旧 `a.jpg` 必须先备份进 `.originals/`，新 `a.jpg` 保持在 `ordered_files` 原索引位置不重复，且返回的 `url` 携带变化后的 `&v=<mtime_ns>_<size>` 防浏览器旧图缓存（见 Task 2 测试）。
- **超像素炸弹头（`9000x8000 = 72MP`）、截断坏 JPEG 与动图 WebP**：必须在 `Image.open` 读头后、`load()` 分配像素内存前拦截 `> 64MP`，对直通 JPEG 也完整执行 `verify()` + `load()`，失败时目标目录与 `.originals/` 零改动（见 Task 2 测试）。
- **连续排队调序/换图期间用户快速切到另一款（`款A` 连发两步时切到 `款B`）**：队列第 2 步仍须携带冻结的 `款A` 身份并继承第 1 步响应返回的新 `revision`，完成后仅更新 `state.items` 中的 `款A`，不污染当前正在浏览的 `款B`（见 Task 5 测试）。
- **商品缓存含非法文件名字符或大小写重名的颜色名（如 `黑/白` 或同时含 `abc` 与 `ABC`）**：前端将该色槽标为只读警示禁止直投，后端 `_color_name` 对非法字符/保留名严格抛 `ValueError` 拒绝落盘（见 Task 1/2/5 测试）。

---

### Task 1: 事务全动作回滚加固、权威预检对齐与散落图扩展

**Files:**
- Modify: `toolbox/materials/order_manifest.py:120-159`
- Modify: `toolbox/organizer/workspace.py:58-108,147-277,364-443,540-556`
- Test: `tests/toolbox/test_pack_d_order_manifest.py`
- Test: `tests/toolbox/test_pack_d_catalog_and_workspace.py`

**Interfaces:**
- Produces:
  - `toolbox.materials.order_manifest.OrganizerRollbackError(RuntimeError)`（属性 `conflicts: list[str]`）
  - `toolbox.materials.order_manifest.file_signature(path: Path) -> Optional[tuple[int, int, int]]`（返回 `(st_size, st_mtime_ns, st_ino)` 或不存在时 `None`）
  - `MaterialWorkspace.inspect_item(folder_name, catalog_entries=()) -> dict`（新增顶层 `'revision': str`，各模块新增 `'accepted_files': list[str]`、`'over_99_limit': bool`，文件项 `url` 含 `&v=<mtime_ns>_<size>`，`detail` 的 `too_tall` 对齐 `legacy_images.detail_too_tall`）
  - `MaterialWorkspace.route_loose_files(folder_name, assignments=None)`（显式 `assignments` 支持真实 `'WEBP'` 转白底 `.jpg` 及归入 `'sku_images'`）

- [ ] **Step 1: 在 `tests/toolbox/test_pack_d_order_manifest.py` 与 `tests/toolbox/test_pack_d_catalog_and_workspace.py` 编写失败测试**

```python
# tests/toolbox/test_pack_d_order_manifest.py 追加：
def test_renumber_rollback_continues_on_error_and_protects_external_edits(tmp_path, monkeypatch):
    from toolbox.materials.order_manifest import OrganizerRollbackError, renumber_ordered_files, write_order_manifest
    folder = tmp_path / "详情图"
    folder.mkdir()
    for name, body in [("b.jpg", b"old-b"), ("a.jpg", b"old-a")]:
        (folder / name).write_bytes(body)
    write_order_manifest(folder, ["b.jpg", "a.jpg"])
    real_write = __import__("toolbox.materials.order_manifest", fromlist=["write_order_manifest"]).write_order_manifest
    def fail_manifest(target_folder, ordered, disabled=()):
        # 模拟重命名阶段完成后外部程序改写了 01.jpg，随后写清单抛错触发回滚
        (target_folder / "01.jpg").write_bytes(b"external-edit-must-survive")
        raise OSError("disk full on manifest")
    monkeypatch.setattr("toolbox.materials.order_manifest.write_order_manifest", fail_manifest)
    with pytest.raises(OrganizerRollbackError) as exc_info:
        renumber_ordered_files(folder)
    assert (folder / "01.jpg").read_bytes() == b"external-edit-must-survive"
    assert (folder / "a.jpg").read_bytes() == b"old-a"
    assert any("01.jpg" in item for item in exc_info.value.conflicts)

# tests/toolbox/test_pack_d_catalog_and_workspace.py 追加：
def test_transaction_rollback_protects_external_edit_and_backup_includes_parent_tag(tmp_path):
    from toolbox.materials.order_manifest import OrganizerRollbackError
    from toolbox.organizer.workspace import MaterialWorkspace
    root = tmp_path / "materials"
    item = root / "1234567890123"
    (item / "主图1x1").mkdir(parents=True)
    src = item / "主图1x1" / "old.jpg"
    Image.new("RGB", (800, 800), "white").save(src, format="JPEG")
    ws = MaterialWorkspace(root)
    target = item / "主图1x1" / "new.jpg"
    with pytest.raises(OrganizerRollbackError) as exc_info:
        with ws._transaction(item) as tx:
            backup_path = tx.backup(src)
            assert "_主图1x1_" in backup_path.name
            tx.write(target, b"organizer-bytes")
            target.write_bytes(b"user-external-bytes")
            raise ValueError("boom")
    assert target.read_bytes() == b"user-external-bytes"
    assert src.is_file()
    assert any("new.jpg" in c for c in exc_info.value.conflicts)

def test_inspect_revision_accepted_files_over99_exif_tall_and_webp_sku_route(tmp_path):
    from toolbox.organizer.workspace import MaterialWorkspace
    root = tmp_path / "materials"
    item = root / "1234567890123"
    detail = item / "详情图"
    detail.mkdir(parents=True)
    for idx in range(100):
        Image.new("RGB", (100, 100), "white").save(detail / f"{idx:03d}.jpg", format="JPEG")
    ws = MaterialWorkspace(root)
    info = ws.inspect_item("1234567890123")
    assert isinstance(info["revision"], str) and len(info["revision"]) == 64
    assert info["modules"]["detail"]["status"] == "invalid"
    assert info["modules"]["detail"]["accepted_files"] == []
    assert info["modules"]["detail"]["over_99_limit"] is True
    assert "&v=" in info["modules"]["detail"]["files"][0]["url"]
    # EXIF Orientation=6 (文件头 1000x400 不超高，转正后 400x1000) 与 legacy_images.detail_too_tall 保持严格一致
    from toolbox.materials import legacy_images
    exif = Image.Exif(); exif[274] = 6
    exif_img = detail / "000.jpg"
    Image.new("RGB", (1000, 400), "white").save(exif_img, format="JPEG", exif=exif.tobytes())
    rechecked = ws.inspect_item("1234567890123")
    first_file = next(f for f in rechecked["modules"]["detail"]["files"] if f["name"] == "000.jpg")
    assert first_file["too_tall"] is legacy_images.detail_too_tall(exif_img)
    # 散落 WebP 归入 SKU图 生成白底真 JPG，原件备份 .originals/
    Image.new("RGBA", (800, 800), (255, 0, 0, 128)).save(item / "黑色.webp", format="WEBP")
    updated = ws.route_loose_files("1234567890123", [{"file": "黑色.webp", "target_module": "sku_images", "color_name": "黑色"}])
    assert updated["revision"] != info["revision"]
    assert (item / "SKU图" / "黑色.jpg").is_file()
    assert not (item / "黑色.webp").exists()
    assert any(p.name.endswith("_root_" + p.name.split("_root_")[-1]) and "黑色.webp" in p.name for p in (item / ".originals").iterdir())
    # 透明尺码截图提取自动合成白底 RGB
    Image.new("RGBA", (400, 300), (0, 0, 0, 0)).save(item / "transparent_source.png", format="PNG")
    ws.extract_size_chart("1234567890123", "transparent_source.png")
    with Image.open(item / "尺码表.png") as chart:
        assert chart.mode == "RGB" and chart.getpixel((0, 0)) == (255, 255, 255)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/Users/chenxiangyu/Documents/ChatGPT/淘宝电商工具箱/taobao-toolbox-mac-debug/.venv/bin/python -m pytest tests/toolbox/test_pack_d_order_manifest.py tests/toolbox/test_pack_d_catalog_and_workspace.py -q`
Expected: FAIL（`ImportError: cannot import name 'OrganizerRollbackError'`）

- [ ] **Step 3: 实现回滚加固、版本摘要、权威预检对齐与散落图扩展**

1. 在 `toolbox/materials/order_manifest.py` 定义 `OrganizerRollbackError(RuntimeError)`（接收 `(message, conflicts)`）与 `file_signature(path)`（`lstat` 返回 `(st.st_size, st.st_mtime_ns, st.st_ino)`，不存在返 `None`）。改造 `renumber_ordered_files(folder)`：每步 `rename` 记录 `(source, target, file_signature(target))`，写清单后记录 `manifest_after_sig`；`except BaseException as exc` 中逐项捕获 `(OSError, ValueError)`，核验 `checked_path`、当前签名仍等于 `after_sig` 且原位未占用才恢复，否则将相对路径追加进 `conflicts`；若 `conflicts` 非空则 `raise OrganizerRollbackError(f"{exc}；部分文件回滚冲突：{conflicts}", conflicts) from exc`。
2. 在 `toolbox/organizer/workspace.py`：
   - 复用 `OrganizerRollbackError` 与 `file_signature`；`_Transaction` 提供 `move(source, target)`、`write(path, content)`、`write_json(path, data)`（替换 `_rewrite_order` 中的 `tx.snapshot` + `atomic_json`）与 `backup(path)`，所有撤销闭包核验 `after_sig` 并在 `rollback(cause=None)` 中收集 `(OSError, ValueError)` 与签名冲突，存在冲突时抛 `OrganizerRollbackError`。
   - `_backup_target(item, path)` 生成 `{stamp}_{parent_tag}_{uuid8}_{path.name}`（`path.parent == item` 时 `parent_tag = 'root'`，否则对 `path.parent.name` 清洗非法字符）。
   - `_info(item, path, module=None)` 的 `url` 追加 `'&v={}_{}'.format(stat.st_mtime_ns, stat.st_size)`；`too_tall` 改为 `legacy_images.detail_too_tall(path) if module == 'detail' else False`（从 `toolbox.materials import legacy_images` 导入）。
   - `inspect_item` 为每个模块计算 `'accepted_files': [p.name for p in check.files] if check.status == 'ready' else []` 与 `'over_99_limit'`（有序模块按 `[n for n in value['ordered_files'] if not by_name.get(n, {}).get('too_tall')]` 长度 `> 99`；`sku_images` 按 `len(value['files']) > 99`；其余模块 `False`），顶层用 `hashlib.sha256` 汇总目录名、全部模块文件/根散落文件的 `(relpath, size, mtime_ns, ino)` 及存在的所有 `.order.json` / `尺码表.json` 字节生成 64 位十六进制 `'revision'`。
   - 抽公共静态方法 `_composite_rgb(image)` 将含透明通道图像铺在 `(255, 255, 255)` 白底转 `RGB`，用于 `_jpeg` 与 `extract_size_chart`。
   - `route_loose_files` 在显式传入 `assignments` 时支持 `'JPEG'`、`'PNG'`、`'WEBP'`（支持 `item['skip']` 跳过）：若 `target_module == 'sku_images'`，校验 `color = self._color_name(assignment.get('color_name') or source.stem)`、拦截 `SKU图/` 下同 `stem.casefold()` 任意图片扩展名冲突，先 `tx.backup(source)` 再写入 `SKU图/<color>.jpg`（`'JPEG'` 且方向为 `None`/`1` 保原字节，否则转白底真 JPEG）；若源为 `'WEBP'` 归入有序模块或 `long_image`，同样先 `tx.backup(source)` 再输出 `.jpg` 并同步 `_rewrite_order(..., append=...)`。

- [ ] **Step 4: 运行测试确认通过**

Run: `/Users/chenxiangyu/Documents/ChatGPT/淘宝电商工具箱/taobao-toolbox-mac-debug/.venv/bin/python -m pytest tests/toolbox/test_pack_d_order_manifest.py tests/toolbox/test_pack_d_catalog_and_workspace.py -q`
Expected: PASS

- [ ] **Step 5: 提交本任务（若环境允许写 `.git`）**

Run: `git add toolbox/materials/order_manifest.py toolbox/organizer/workspace.py tests/toolbox/test_pack_d_order_manifest.py tests/toolbox/test_pack_d_catalog_and_workspace.py && git commit -m "feat(organizer): harden transaction rollback and align workspace precheck metadata"`

---

### Task 2: 模块一键清空、安全图像导入与跨批受管暂存目录

**Files:**
- Modify: `toolbox/organizer/workspace.py`
- Test: `tests/toolbox/test_pack_d_catalog_and_workspace.py`

**Interfaces:**
- Consumes: Task 1 `_Transaction`、`OrganizerRollbackError`、`_composite_rgb`、`_color_name`、`inspect_item`
- Produces:
  - `MaterialWorkspace.clear_module(folder_name: str, module: str) -> dict`
  - `MaterialWorkspace.sanitize_upload_stem(filename: str) -> str`
  - `MaterialWorkspace.prepare_upload_files(raw_files: list[dict], module: str) -> list[tuple[str, bytes]]`（单批 `<= 50` 张、累计输出 `<= 20MB`、单张输入/输出 `<= settings.max_image_bytes`、读头后 `load()` 前拦截 `> 64_000_000` 像素与动图、直通 JPEG 亦完整 `verify()+load()`）
  - `toolbox.organizer.workspace.UploadAnchorConflict(RuntimeError)`（当 `mode == 'insert'` 且 `before_file` 不在当前 `ordered` 时抛出，由 `server.py` 映射为 `409 OrganizerConflict`，避开 `KeyError -> 400`）
  - `MaterialWorkspace.upload_files(folder_name: str, module: str, files: list[dict], *, mode: str = 'append', target_file: Optional[str] = None, before_file: Optional[str] = None, color_name: Optional[str] = None) -> dict`
  - `MaterialWorkspace.create_upload_stage(folder_name: str, batch_id: str, meta: dict) -> Path`
  - `MaterialWorkspace.append_upload_stage(folder_name: str, batch_id: str, batch_index: int, payload_sha256: str, raw_files: list[dict], module: str) -> dict`
  - `MaterialWorkspace.commit_upload_stage(folder_name: str, batch_id: str) -> dict`
  - `MaterialWorkspace.cleanup_upload_stage(folder_name: str, batch_id: str) -> None`

- [ ] **Step 1: 在 `tests/toolbox/test_pack_d_catalog_and_workspace.py` 编写清空、安全解码、同名替换、跨平台命名及受管暂存测试**

```python
def test_clear_module_preflight_rejects_unknown_files_and_backs_up_cleanly(tmp_path):
    from toolbox.organizer.workspace import MaterialWorkspace
    root = tmp_path / "materials"
    item = root / "1234567890123"
    m34 = item / "主图3x4"
    m34.mkdir(parents=True)
    Image.new("RGB", (600, 800), "white").save(m34 / "01.jpg", format="JPEG")
    (m34 / "notes.txt").write_text("keep", encoding="utf-8")
    ws = MaterialWorkspace(root)
    with pytest.raises(ValueError, match="未知"):
        ws.clear_module("1234567890123", "images_34")
    assert (m34 / "01.jpg").is_file()
    (m34 / "notes.txt").unlink()
    res = ws.clear_module("1234567890123", "images_34")
    assert res["modules"]["images_34"]["files"] == []
    assert any("01.jpg" in p.name for p in (item / ".originals").iterdir())

def test_replace_same_filename_preserves_slot_and_bumps_cache_version(tmp_path):
    import base64, io
    from toolbox.organizer.workspace import MaterialWorkspace
    root = tmp_path / "materials"
    item = root / "1234567890123"
    m11 = item / "主图1x1"
    m11.mkdir(parents=True)
    for name, color in [("a.jpg", "red"), ("b.jpg", "blue")]:
        Image.new("RGB", (800, 800), color).save(m11 / name, format="JPEG")
    ws = MaterialWorkspace(root)
    before_url = ws.inspect_item("1234567890123")["modules"]["images_11"]["files"][0]["url"]
    buf = io.BytesIO()
    Image.new("RGB", (800, 800), "green").save(buf, format="PNG")
    res = ws.upload_files(
        "1234567890123", "images_11",
        [{"filename": "a.png", "content_base64": base64.b64encode(buf.getvalue()).decode()}],
        mode="replace", target_file="a.jpg",
    )
    assert res["modules"]["images_11"]["ordered_files"] == ["a.jpg", "b.jpg"]
    after_url = res["modules"]["images_11"]["files"][0]["url"]
    assert after_url != before_url
    assert any("a.jpg" in p.name for p in (item / ".originals").iterdir())

def test_upload_sanitizes_windows_reserved_and_casefold_collisions(tmp_path):
    import base64, io
    from toolbox.organizer.workspace import MaterialWorkspace
    root = tmp_path / "materials"
    (root / "1234567890123" / "详情图").mkdir(parents=True)
    Image.new("RGB", (400, 400), "white").save(root / "1234567890123/详情图/a.jpg", format="JPEG")
    ws = MaterialWorkspace(root)
    buf = io.BytesIO()
    Image.new("RGB", (400, 400), "black").save(buf, format="WEBP")
    b64 = base64.b64encode(buf.getvalue()).decode()
    res = ws.upload_files(
        "1234567890123", "detail",
        [{"filename": r"C:\fakepath\CON.webp", "content_base64": b64},
         {"filename": "..A..webp", "content_base64": b64}],
        mode="append",
    )
    assert res["modules"]["detail"]["ordered_files"] == ["a.jpg", "_CON.jpg", "A_2.jpg"]

def test_upload_rejects_bomb_header_truncated_jpeg_and_animated_webp_without_mutating(tmp_path):
    import base64, io, struct
    from toolbox.organizer.workspace import MaterialWorkspace
    root = tmp_path / "materials"
    m11 = root / "1234567890123" / "主图1x1"
    m11.mkdir(parents=True)
    Image.new("RGB", (800, 800), "white").save(m11 / "keep.jpg", format="JPEG")
    ws = MaterialWorkspace(root)
    # 1) 截断 JPEG
    buf = io.BytesIO()
    Image.new("RGB", (800, 800), "red").save(buf, format="JPEG")
    truncated = buf.getvalue()[:-120]
    with pytest.raises(ValueError):
        ws.upload_files("1234567890123", "images_11",
                        [{"filename": "bad.jpg", "content_base64": base64.b64encode(truncated).decode()}],
                        mode="replace", target_file="keep.jpg")
    # 2) 动图 WebP
    anim = io.BytesIO()
    f1, f2 = Image.new("RGB", (64, 64), "red"), Image.new("RGB", (64, 64), "blue")
    f1.save(anim, format="WEBP", save_all=True, append_images=[f2])
    with pytest.raises(ValueError, match="动图|多帧"):
        ws.upload_files("1234567890123", "images_11",
                        [{"filename": "anim.webp", "content_base64": base64.b64encode(anim.getvalue()).decode()}])
    # 3) 伪造 9000x8000 (72MP > 64MP) PNG IHDR 文件头，在 load() 解码前即被拦截
    png_buf = io.BytesIO()
    Image.new("RGB", (16, 16), "white").save(png_buf, format="PNG")
    raw_png = bytearray(png_buf.getvalue())
    raw_png[16:24] = struct.pack(">II", 9000, 8000)
    import zlib
    raw_png[29:33] = struct.pack(">I", zlib.crc32(bytes(raw_png[12:29])) & 0xFFFFFFFF)
    with pytest.raises(ValueError, match="像素|尺寸"):
        ws.upload_files("1234567890123", "images_11",
                        [{"filename": "bomb.png", "content_base64": base64.b64encode(bytes(raw_png)).decode()}])
    assert [p.name for p in m11.iterdir()] == ["keep.jpg"]
    assert not (root / "1234567890123" / ".originals").exists()

def test_managed_stage_never_deletes_unmanaged_dot_directory(tmp_path):
    import base64, io
    from toolbox.organizer.workspace import MaterialWorkspace
    root = tmp_path / "materials"
    item = root / "1234567890123"
    unmanaged = item / ".__upload_stage_user_custom_dir"
    unmanaged.mkdir(parents=True)
    (unmanaged / "precious.txt").write_text("do-not-touch", encoding="utf-8")
    ws = MaterialWorkspace(root)
    assert (unmanaged / "precious.txt").is_file()
    buf = io.BytesIO()
    Image.new("RGB", (400, 400), "white").save(buf, format="JPEG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    ws.create_upload_stage("1234567890123", "batch_valid_01", {"module": "detail", "mode": "append", "batch_total": 2})
    ws.append_upload_stage("1234567890123", "batch_valid_01", 0, "sha-0", [{"filename": "1.jpg", "content_base64": b64}], "detail")
    assert not (item / "详情图").exists()
    ws.cleanup_upload_stage("1234567890123", "batch_valid_01")
    assert not (item / ".__upload_stage_batch_valid_01").exists()
    assert (unmanaged / "precious.txt").is_file()
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/Users/chenxiangyu/Documents/ChatGPT/淘宝电商工具箱/taobao-toolbox-mac-debug/.venv/bin/python -m pytest tests/toolbox/test_pack_d_catalog_and_workspace.py -k "clear_module or replace_same_filename or sanitizes_windows or bomb_header or managed_stage" -q`
Expected: FAIL（`AttributeError: 'MaterialWorkspace' object has no attribute 'clear_module'`）

- [ ] **Step 3: 在 `toolbox/organizer/workspace.py` 实现 `clear_module`、`upload_files` 与受管暂存原语**

- `CLEARABLE_MODULES = ('images_34', 'images_11', 'detail', 'sku_images', 'long_image', 'size_chart')`（显式拒绝 `video`）。
- `clear_module(folder_name, module)`：移动前先全量扫描目标位置——对子目录模块遍历全部非 `system_file` 项（`.order.json` 除外），若发现子目录、符号链接、`st_nlink > 1` 或后缀不在 `IMAGE_EXTENSIONS` 的未知文件立即抛 `ValueError`；对 `long_image`/`size_chart` 检查候选文件合法性。通过后在单 `_Transaction` 内将模块图片及 `.order.json`（或 `CHART_NAMES` + `尺码表.json`）逐一 `tx.backup()`。
- `sanitize_upload_stem(filename)`：将 `\` 转为 `/` 取末尾段再去扩展名，非法字符替换为 `_`，剥离首尾点与空格（空串回退 `'image'`），若命中 Windows 保留设备名（`CON`/`PRN`/`AUX`/`NUL`/`COM1..9`/`LPT1..9`）前置 `_`，截断为 `<= 80` 字符。
- `prepare_upload_files(raw_files, module)`：校验 `1 <= len(raw_files) <= 50`；逐张 `b64decode(validate=True)`，校验 `0 < len(raw) <= settings.max_image_bytes`；`Image.open(BytesIO(raw))` 读头后先查 `format in ('JPEG', 'PNG', 'WEBP')`、`width * height <= 64_000_000`、非动图/单帧，再 `verify()`，重开后 `load()`，处理完立即关闭图像释放像素缓冲；`size_chart` 输出白底 RGB PNG（固定名 `尺码表.png`），其余模块对 `format == 'JPEG'` 且方向 `in (None, 1)` 保原字节，否则转白底 95 质量 `subsampling=0` JPEG（后缀 `.jpg`）；校验单张输出 `<= settings.max_image_bytes` 且累计输出 `<= 20 * 1024 * 1024`。
- `_apply_prepared_uploads(item, module, prepared, *, mode, target_file, before_file, color_name, staged_paths=None)`：处理有序模块（拦截 `untracked_files` 或清单损坏；`replace` 保持原槽位索引；`insert` 核验 `before_file in ordered` 否则抛 `UploadAnchorConflict(before_file)`；`append` 在已有清单或自然序不排末尾时自动写 `.order.json`）、`sku_images`（带 `color_name` 时校验 `_color_name` 并归档同色任意扩展名旧图后写 `<color_name>.jpg`）、`long_image`（归档全部 `LONG_NAMES` 后写 `长图.jpg`）、`size_chart`（归档全部 `CHART_NAMES` + `尺码表.json` 后写 `尺码表.png`）。当传入 `staged_paths` 时用 `tx.move(staged_path, target)` 零拷贝同盘移入，否则 `tx.write(target, content)`。
- 受管暂存目录：校验 `batch_id` 匹配 `^[A-Za-z0-9_-]{8,64}$`，排他 `mkdir(exist_ok=False)` 建立 `.__upload_stage_<batch_id>` 并原子写入 `manifest.json`（含 `"owner": "taobao-toolbox-organizer"`、`batch_id`、`meta`、`batches: {}`）；`cleanup_upload_stage` 与 `__init__` 启动过期清理（`mtime` 超过 `300s`）必须先读并验证 `manifest.json` 的 `owner == "taobao-toolbox-organizer"`，仅逐个 `unlink` 清单登记且经 `checked_path` 校验的普通文件、删除 `manifest.json` 后 `rmdir()`，绝不调用 `shutil.rmtree` 删除非受管目录。

- [ ] **Step 4: 运行测试确认通过**

Run: `/Users/chenxiangyu/Documents/ChatGPT/淘宝电商工具箱/taobao-toolbox-mac-debug/.venv/bin/python -m pytest tests/toolbox/test_pack_d_catalog_and_workspace.py -q`
Expected: PASS

- [ ] **Step 5: 提交本任务（若环境允许写 `.git`）**

Run: `git add toolbox/organizer/workspace.py tests/toolbox/test_pack_d_catalog_and_workspace.py && git commit -m "feat(organizer): add clear_module, safe image upload, and managed multi-batch staging"`

---

### Task 3: HTTP 强制版本链、`op_id` 幂等、跨批五态会话与回滚冲突锁存

**Files:**
- Modify: `toolbox/organizer/server.py`
- Modify: `tests/toolbox/test_pack_d_organizer_server.py`

**Interfaces:**
- Consumes: Task 1 `OrganizerRollbackError`、`inspect_item['revision']`；Task 2 `clear_module`、`upload_files`、`UploadAnchorConflict`、受管暂存原语
- Produces:
  - `WRITE_ACTIONS = {'bind', 'convert', 'route', 'order', 'renumber', 'sku', 'extract', 'clear', 'upload', 'upload_abort', 'clear_conflict', 'catalog_import', 'catalog_sync', 'sync_tasks'}`
  - `SINGLE_ITEM_WRITE_ACTIONS = {'bind', 'convert', 'route', 'order', 'renumber', 'sku', 'extract', 'clear', 'upload'}`（HTTP POST 入口强制非空 `expected_revision`）
  - `OrganizerServer.has_active_uploads() -> bool`
  - `OrganizerServer.has_rollback_conflicts() -> bool`
  - 新增路由：`POST /api/clear`、`POST /api/upload`、`POST /api/upload_abort`、`POST /api/clear_conflict`，`GET /image?path=...&v=...`，`GET /api/state` 增加 `catalog_count`、`active_uploads`、`rollback_conflicts`

- [ ] **Step 1: 更新 `tests/toolbox/test_pack_d_organizer_server.py` 既有载荷并新增并发/幂等/跨批五态测试**

```python
# 更新 test_pack_d_organizer_server.py 中既有 POST /api/order 载荷附带 expected_revision，并新增：
def test_http_requires_expected_revision_and_op_id_idempotency_precedes_revision(server):
    state = json.loads(request(server)[2])
    rev = state["items"][0]["revision"]
    # 缺失 expected_revision 在 HTTP 边界返 400
    assert request(server, "POST", "/api/order",
                   {"folder_name": "1234567890123", "module": "images_11", "ordered_files": ["a.jpg"]})[0] == 400
    payload = {"folder_name": "1234567890123", "module": "images_11", "ordered_files": ["a.jpg"],
               "expected_revision": rev, "op_id": "op-order-1", "scope": state["scope"]}
    status1, _, body1 = request(server, "POST", "/api/order", payload)
    assert status1 == 200
    # 同一 op_id + 相同载荷超时重传（仍带旧 rev）命中幂等返 200，不误报 409
    status2, _, body2 = request(server, "POST", "/api/order", payload)
    assert status2 == 200 and json.loads(body1)["revision"] == json.loads(body2)["revision"]
    # 同一 op_id 篡改载荷返 400
    bad = dict(payload, ordered_files=[])
    assert request(server, "POST", "/api/order", bad)[0] == 400
    # 新 op_id 仍带旧 rev 返 409
    stale = dict(payload, op_id="op-order-2")
    assert request(server, "POST", "/api/order", stale)[0] == 409

def test_multibatch_upload_zero_halfset_abort_and_rollback_conflict_latch(server, monkeypatch):
    import io
    from toolbox.materials.order_manifest import OrganizerRollbackError
    state = json.loads(request(server)[2])
    rev, scope = state["items"][0]["revision"], state["scope"]
    buf = io.BytesIO()
    Image.new("RGB", (800, 800), "blue").save(buf, format="JPEG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    b0 = {"scope": scope, "folder_name": "1234567890123", "module": "images_11", "expected_revision": rev,
          "op_id": "up-0", "batch_id": "batch_test_0001", "batch_index": 0, "batch_total": 2,
          "mode": "append", "files": [{"filename": "x1.jpg", "content_base64": b64}]}
    s0, _, body0 = request(server, "POST", "/api/upload", b0)
    assert s0 == 200 and json.loads(body0)["staged"] is True
    assert server.has_active_uploads() is True
    assert [p.name for p in (server.workspace.root / "1234567890123/主图1x1").iterdir()] == ["a.jpg"]
    # 同索引异参重传拒绝 400，且正式目录仍未改动
    b0_tamper = dict(b0, op_id="up-0-tamper", mode="replace", target_file="a.jpg")
    assert request(server, "POST", "/api/upload", b0_tamper)[0] == 400
    # 主动 abort 后清理暂存并释放会话
    assert request(server, "POST", "/api/upload_abort",
                   {"scope": scope, "folder_name": "1234567890123", "batch_id": "batch_test_0001"})[0] == 200
    assert server.has_active_uploads() is False
    assert not (server.workspace.root / "1234567890123/.__upload_stage_batch_test_0001").exists()
    # 模拟回滚不完整锁存，必须通过 clear_conflict 显式解除
    def fail_incomplete(*args, **kwargs):
        raise OrganizerRollbackError("磁盘故障", ["主图1x1/a.jpg"])
    monkeypatch.setattr(server.workspace, "clear_module", fail_incomplete)
    assert request(server, "POST", "/api/clear",
                   {"scope": scope, "folder_name": "1234567890123", "module": "images_11",
                    "expected_revision": rev, "op_id": "clr-1"})[0] == 409
    assert server.has_rollback_conflicts() is True
    assert request(server)[0] == 200 and server.has_rollback_conflicts() is True
    assert request(server, "POST", "/api/clear_conflict",
                   {"scope": scope, "folder_name": "1234567890123"})[0] == 200
    assert server.has_rollback_conflicts() is False
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/Users/chenxiangyu/Documents/ChatGPT/淘宝电商工具箱/taobao-toolbox-mac-debug/.venv/bin/python -m pytest tests/toolbox/test_pack_d_organizer_server.py -q`
Expected: FAIL

- [ ] **Step 3: 在 `toolbox/organizer/server.py` 实现版本校验、幂等缓存、跨批会话与冲突锁存**

- `Handler._handle`：
  - `GET /image` 允许 `set(parameters) <= {'path', 'v'}` 且 `'path' in parameters`、各参数长度为 `1`。
  - `POST /api/<action>` 规范化路由名（`size-chart/candidates` -> `candidates`，`size-chart/extract` -> `extract`）；当 `action in SINGLE_ITEM_WRITE_ACTIONS` 时强制校验 `isinstance(data.get('expected_revision'), str) and bool(data['expected_revision'].strip())`，否则抛 `ValueError('单款写请求必须携带 expected_revision')`。
- `OrganizerServer` 锁内状态：
  - `self._idempotency = OrderedDict()`（键 `(scope, op_id)` -> `(action, payload_sha256, response_or_committed_marker)`，容量 64，`configure()` 清空）。进入 `perform` 并通过 `scope` 与 `_write_reason` 校验后，若携带 `op_id` 先查缓存：载荷哈希一致直接重放（若标记为 `"committed_refresh_required"` 则抛 `OrganizerConflict('操作已提交落盘，请刷新页面同步最新状态')`），载荷不一致抛 `ValueError`。
  - `self._upload_sessions = {}`（键 `batch_id`，保存冻结参数 `{scope, folder_name, module, batch_id, base_revision, batch_total, mode, target_file, before_file, color_name, received: set, updated_at: monotonic(), committing: bool}`）：每次进入 `perform` 或调用 `has_active_uploads()` 时在 `self._lock` 内先扫描 `not s['committing'] and monotonic() - s['updated_at'] > 60` 的过期会话，调用 `ws.cleanup_upload_stage` 并移除。同款若有活动会话，非本 `batch_id` 的单款写请求抛 `OrganizerConflict('该款正在分批导入图片，请等待完成或取消')`。当 `set(s['received']) == set(range(batch_total))` 时置 `s['committing'] = True`，再次核对当前 `inspect_item(folder)['revision'] == s['base_revision']`，调用 `ws.commit_upload_stage`：成功则释放会话；抛普通异常（完整回滚成功）则清理暂存并释放会话；抛 `OrganizerRollbackError` 则保留暂存并将冲突登记到 `self._rollback_conflicts[folder]`，转抛 `OrganizerConflict`。
  - `self._rollback_conflicts = {}`：任一写操作捕获 `UploadAnchorConflict` 直接转抛 `OrganizerConflict`（返 `409`）；捕获 `OrganizerRollbackError` 时写入 `self._rollback_conflicts[folder] = {'folder_name': folder, 'conflicts': exc.conflicts, 'message': str(exc)}` 并转抛 `OrganizerConflict`；`has_rollback_conflicts()` 返回 `bool(self._rollback_conflicts)`；`clear_conflict` 按 `folder_name`（省略则清空全部已核对项）解除锁存。

- [ ] **Step 4: 运行测试确认通过**

Run: `/Users/chenxiangyu/Documents/ChatGPT/淘宝电商工具箱/taobao-toolbox-mac-debug/.venv/bin/python -m pytest tests/toolbox/test_pack_d_organizer_server.py -q`
Expected: PASS

- [ ] **Step 5: 提交本任务（若环境允许写 `.git`）**

Run: `git add toolbox/organizer/server.py tests/toolbox/test_pack_d_organizer_server.py && git commit -m "feat(organizer): enforce expected_revision, op_id idempotency, and multi-batch upload sessions"`

---

### Task 4: 服务层工作线程写盘与会话续传防自锁

**Files:**
- Modify: `toolbox/gui/service.py:64-68,328-356,477-506`
- Modify: `tests/toolbox/test_pack_d_service.py`
- Modify: `tests/toolbox/test_h1_organizer_concurrency.py`

**Interfaces:**
- Consumes: Task 3 `OrganizerServer.has_active_uploads()`、`OrganizerServer.has_rollback_conflicts()`、`SINGLE_ITEM_WRITE_ACTIONS`
- Produces:
  - `ToolboxService._idle(*, allow_organizer_writes: bool = False) -> None`
  - 非 `sync_tasks` 整理台写操作在工作线程持 `SingleInstanceLock` + `_organizer._lock` 执行，不阻塞 `asyncio` 事件循环，且跨批第 2..N 批 `upload`、`upload_abort`、`clear_conflict` 不被自身活动会话自锁

- [ ] **Step 1: 更新 `tests/toolbox/test_pack_d_service.py` 既有载荷并在 `test_pack_d_service.py`、`test_h1_organizer_concurrency.py` 编写失败测试**

```python
# tests/toolbox/test_pack_d_service.py 新增（并给既有 HTTP /api/order、/api/convert、/api/size-chart/extract 补上 expected_revision）：
def test_multibatch_session_blocks_desktop_precheck_but_allows_second_batch_and_abort(service_factory, tmp_path):
    import base64, io, json
    service = service_factory(browser_opener=Mock())
    cmd(service, "open_organizer", root=str(root(tmp_path)))
    server = service._organizer
    state = json.loads(request(server)[2])
    rev, scope = state["items"][0]["revision"], server.scope
    buf = io.BytesIO()
    Image.new("RGB", (800, 800), "green").save(buf, format="JPEG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    b0 = {"scope": scope, "folder_name": "1234567890123", "module": "images_11", "expected_revision": rev,
          "op_id": "svc-up-0", "batch_id": "svc_batch_0001", "batch_index": 0, "batch_total": 2,
          "mode": "append", "files": [{"filename": "p1.jpg", "content_base64": b64}]}
    assert request(server, "POST", "/api/upload", b0)[0] == 200
    # 桌面同步任务与预检被活动导入会话阻止
    with pytest.raises(RuntimeError, match="分批导入"):
        cmd(service, "organizer_sync_tasks")
    # 但同会话第 2 批续传不被 _organizer_write_guard 自锁，顺利收齐提交！
    b1 = dict(b0, op_id="svc-up-1", batch_index=1, files=[{"filename": "p2.jpg", "content_base64": b64}])
    status1, _, body1 = request(server, "POST", "/api/upload", b1)
    assert status1 == 200 and "p2.jpg" in json.loads(body1)["modules"]["images_11"]["ordered_files"]
    assert cmd(service, "organizer_sync_tasks")["imported"] >= 0

# tests/toolbox/test_h1_organizer_concurrency.py 新增：
@pytest.mark.asyncio
async def test_organizer_write_runs_in_worker_thread_without_blocking_event_loop(tmp_path, monkeypatch):
    import base64, io
    from toolbox.gui.data_layout import SingleInstanceLock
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
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/Users/chenxiangyu/Documents/ChatGPT/淘宝电商工具箱/taobao-toolbox-mac-debug/.venv/bin/python -m pytest tests/toolbox/test_pack_d_service.py tests/toolbox/test_h1_organizer_concurrency.py -q`
Expected: FAIL

- [ ] **Step 3: 在 `toolbox/gui/service.py` 实现 `_organizer_write_jobs` 工作线程分发与 `_idle(allow_organizer_writes=...)`**

- `__init__` 增加 `self._organizer_write_jobs = 0`。
- `_idle(self, *, allow_organizer_writes=False)`：保留原有检查；当 `not allow_organizer_writes` 时：
  - 若 `self._organizer_write_jobs`：抛 `RuntimeError("素材整理台正在写入素材，请稍候再操作")`；
  - 若 `self._organizer is not None and self._organizer.has_rollback_conflicts()`：抛 `RuntimeError("素材整理台存在回滚冲突待人工核对，请先在整理台确认解除")`；
  - 若 `self._organizer is not None and self._organizer.has_active_uploads()`：抛 `RuntimeError("素材整理台正在分批导入图片，请等待完成或取消")`；
- `_organizer_write_guard(self)` 改为调用 `self._idle(allow_organizer_writes=True)`。
- `_dispatch("organizer_request")` 中：当 `action in WRITE_ACTIONS` 时，校验守卫与 `scope` 后，若 `action == "sync_tasks"` 仍在当前服务线程持 `SingleInstanceLock` 执行（保证 SQLite 单线程约束）；其余写操作将 `with SingleInstanceLock(self._engine.lock_path): return self._organizer.perform(...)` 包装为同步函数通过 `await asyncio.to_thread(...)` 执行，并在 `try/finally` 中维护 `self._organizer_write_jobs += 1 / -= 1`，将 `LockOccupied` 转为 `OrganizerConflict`。

- [ ] **Step 4: 运行测试确认通过**

Run: `/Users/chenxiangyu/Documents/ChatGPT/淘宝电商工具箱/taobao-toolbox-mac-debug/.venv/bin/python -m pytest tests/toolbox/test_pack_d_service.py tests/toolbox/test_h1_organizer_concurrency.py -q`
Expected: PASS

- [ ] **Step 5: 提交本任务（若环境允许写 `.git`）**

Run: `git add toolbox/gui/service.py tests/toolbox/test_pack_d_service.py tests/toolbox/test_h1_organizer_concurrency.py && git commit -m "feat(service): run organizer file writes in worker thread and separate session idle guard"`

---

### Task 5: 前端全景槽位看板、系统拖入换图、版本链自动保存与可视化裁切

**Files:**
- Modify: `toolbox/organizer/static/index.html`
- Modify: `toolbox/organizer/static/app.css`
- Modify: `toolbox/organizer/static/app.js`
- Modify: `tests/toolbox/organizer_dom.cjs`
- Test: `tests/toolbox/test_pack_d_organizer_server.py`

**Interfaces:**
- Consumes: Task 3 & 4 全部 `/api/*` 与 `/image?path=...&v=...` 契约
- Produces:
  - 满足零 `innerHTML`、零内联脚本/事件、保留 `.phone{width:375px` 与尺码三态的 `index.html`、`app.css`、`app.js`，并通过扩充后的 `organizer_dom.cjs`

- [ ] **Step 1: 改写并扩充 `tests/toolbox/organizer_dom.cjs` 覆盖新交互契约**

在 `tests/toolbox/organizer_dom.cjs` 保留 XSS `innerHTML` 抛错陷阱、`.phone{width:375px`、零 Web OCR 审核及尺码三态断言，改写并新增：
1. **自动保存与前驱版本链 + 切款隔离**：在 `款A`（`revision: 'rev-1'`）连续触发两次调序（Shift 多选拖拽 + 设为首图）并在中途切换到 `款B`（`revision: 'rev-b1'`）——断言发出的两个 `/api/order` 请求均冻结 `folder_name === 款A`、均携带 `X-Organizer-Token` 与 `scope`、第 1 个携带 `expected_revision: 'rev-1'`，第 2 个继承第 1 个响应返回的 `'rev-2'`，完成后 `state.items` 中 `款A` 更新为 `'rev-3'` 而当前展示仍为 `款B`；切回 `款A` 点击 `撤销` 自动发 `/api/order` 恢复上一顺序。
2. **模块一键清空**：点击详情或主图模块的 `清空本模块素材`，断言确认后调用 `POST /api/clear` 携带 `expected_revision` 与 `op_id`。
3. **系统文件夹拖入（替换 / 追加 / 超 15MB 自动拆批）**：模拟 `dataTransfer = {types: ['Files'], files: [...]}` 拖单张图到卡片触发 `POST /api/upload`（`mode: 'replace'`, `target_file`）；拖总计 `> 15MB` 的两张伪 File 到模块追加区自动拆为 `batch_total: 2`（同一 `batch_id`，`batch_index: 0, 1`）依次调用 `/api/upload`；模拟某次写返回 `409` 时自动清空后续待发队列并拉取最新单款状态刷新。
4. **375px 预览双态与非法 SKU 色名只读警示**：当 `detail` 含 `too_tall: true` 切片且 `accepted_files` 排除该切片时，断言「纯无缝终态」下 `.phone` 仅渲染 `accepted_files`；当 `catalog_match.colors` 含 `'黑/白'` 与 `'黑色'` 时，`'黑/白'` 色槽带只读警示且无文件投放交互，`'黑色'` 空槽支持投放生成 `color_name: '黑色'` 上传请求。

- [ ] **Step 2: 运行 `test_pack_d_frontend.py`（`organizer_dom.cjs`）确认失败**

Run: `PATH="/Users/chenxiangyu/opt/node/bin:$PATH" /Users/chenxiangyu/Documents/ChatGPT/淘宝电商工具箱/taobao-toolbox-mac-debug/.venv/bin/python -m pytest tests/toolbox/test_pack_d_frontend.py -q`
Expected: FAIL（注意 `organizer_dom.cjs` 成功时必须保留输出包含 `'DOM contract passed'` 以匹配 `test_pack_d_frontend.py` 第 18 行断言）

- [ ] **Step 3: 实现 `index.html`、`app.css` 与 `app.js`**

1. `toolbox/organizer/static/index.html`：保留全部既有顶层 ID（`space`、`root`、`write-state`、`message`、`items`、`workspace`、`search`、`filter`、`refresh`、`catalog-file`、`catalog-sync`、`sync-tasks`），新增顶栏索引计数 `#catalog-count`、`#next-pending`（「下一待处理款」按钮）、冲突解锁按钮 `#clear-conflict`（默认 `hidden`），以及底部原生 `<dialog id="crop-dialog">`（展示待裁切原图与拖拽选框层、`[确认提取尺码图]`、`[取消]`）与 `<dialog id="lightbox-dialog">` 灯箱预览。无任何 `onclick=` 或外链。
2. `toolbox/organizer/static/app.css`：双栏 `100vh` 独立滚动布局（窄屏 `<1100px` 自适应降级）；吸顶状态栏（`.error` 态高亮常驻）；上半区紧凑槽位看板（7 模块齐套胶囊条、5 槽容量网格、三联单槽卡、`max-height: 210px; overflow-y: auto` 的 SKU 色槽栏）；下半区详情分屏网格（插入竖线 `.drop-before`/`.drop-after`、原位替换高亮 `.drop-replace`、多选浮动栏）与保留 `.phone{width:375px;...}` 及 `.phone img{display:block;width:100%;height:auto;margin:0;padding:0;border:0}` 的手机预览栏。
3. `toolbox/organizer/static/app.js`（纯 `document.createElement` + `textContent`）：
   - **串行写队列与版本链**：`enqueueWrite({folderName, module, action, buildBody, onSuccess})` 入队即冻结 `scope`、`folderName`、`opId`；同款队列串行发送，首次发送若未锁定 `expectedRevision` 则取该款最新已知 `revision` 并锁定在该任务对象上；`fetch` 收到 `409` 时清空该款后续待发队列，自动调 `/api/item`（或切店时调 `/api/state`）同步界面并在吸顶通知栏常驻提示。
   - **局部状态协调与模块撤销栈**：单款写返回最新 `item` 对象后原位替换 `state.items` 中对应项（若 `bind` 改了 `folder_name` 同步更新选中键），保持左右滚动位置与多选集合；每个有序模块维护深度 20 的顺序快照撤销栈（仅文件集合不变时有效，增删改名或全局刷新自动清空）。
   - **外部文件读取与 `15MB` 合批**：`FileReader`（兼容测试桩 `file.arrayBuffer` / `file._base64`）读取字节转 base64，拦截文件夹（`size === 0 && !type`）与非 `jpg/jpeg/png/webp` 文件；单次多图按原始字节 `<= 15 * 1024 * 1024` 且 `<= 50` 张切分批次，多批共享随机安全 `batch_id`，任一批失败立即调 `/api/upload_abort`。每个可写图片模块均配隐藏 `<input type="file">` 供 `[导入图片]` 按钮触发。
   - **折叠开荒条、全景看板、详情双态预览与 `<dialog>` 鼠标框选裁切**：严格按设计文档第五节实现，尺码框选待图片 `onload` 后按 `naturalWidth / clientWidth` 换算并取整约束宽高 `>= 8px`。

- [ ] **Step 4: 运行 Node DOM 契约与服务端静态安全回归测试确认通过**

Run: `PATH="/Users/chenxiangyu/opt/node/bin:$PATH" /Users/chenxiangyu/Documents/ChatGPT/淘宝电商工具箱/taobao-toolbox-mac-debug/.venv/bin/python -m pytest tests/toolbox/test_pack_d_frontend.py tests/toolbox/test_pack_d_organizer_server.py -q`
Expected: PASS（含 `organizer_dom.cjs` 与前端无 HTML 注入宿断言全部通过）

- [ ] **Step 5: 提交本任务（若环境允许写 `.git`）**

Run: `git add toolbox/organizer/static/index.html toolbox/organizer/static/app.css toolbox/organizer/static/app.js tests/toolbox/organizer_dom.cjs && git commit -m "feat(organizer-ui): redesign workbench as panorama slot board with file drag-drop and visual crop"`

---

### Task 6: 活文档第 12 节同步与全仓门禁验收

**Files:**
- Modify: `docs/toolbox/使用说明.md:264-276`
- Test: `tests/toolbox/test_pack_e_env_and_bundle.py`

**Interfaces:**
- Consumes: Task 1–5 全部最终行为
- Produces: 同步后的 `docs/toolbox/使用说明.md` 及通过全量门禁的可交付分支

- [ ] **Step 1: 更新 `docs/toolbox/使用说明.md` 第 12 节操作说明**

将第 12 节更新为定稿后的真实操作流：顶部 7 模块齐套摘要与折叠开荒条；散落图支持勾选跳过、WebP 转白底真 JPG 及归入 `SKU图`；主图/详情拖拽调序自动保存 `.order.json` 并支持撤销（无需逐模块手点保存）；支持从系统文件夹直接拖入图片或点「导入图片」完成单张原位替换、间隙插入、尾部追加与 SKU 色槽直投；六个图片模块支持「清空本模块素材」（旧图与清单移入 `.originals/` 留底，清空后跑批跳过该模块、不删线上内容）；尺码截图支持鼠标拖拽框选提取 `尺码表.png`，OCR 识别与表格审核仍在桌面端「审核尺码」完成。

- [ ] **Step 2: 运行全仓 Pytest 回归门禁**

Run: `/Users/chenxiangyu/Documents/ChatGPT/淘宝电商工具箱/taobao-toolbox-mac-debug/.venv/bin/python -m pytest -q`
Expected: 全仓测试退出码 `0`

- [ ] **Step 3: 运行全仓 Python 3.9 AST 语法兼容与绿色包/活文档体积校验**

Run: `/Users/chenxiangyu/Documents/ChatGPT/淘宝电商工具箱/taobao-toolbox-mac-debug/.venv/bin/python -c "import ast, pathlib; [ast.parse(p.read_text(encoding='utf-8'), filename=str(p), feature_version=(3, 9)) for p in pathlib.Path('.').rglob('*.py') if '.venv' not in p.parts]; print('py39-ast-ok')"`
Expected: 输出 `py39-ast-ok` 且退出码 `0`

- [ ] **Step 4: 提交文档改动（若环境允许写 `.git`）**

Run: `git add docs/toolbox/使用说明.md && git commit -m "docs(organizer): update section 12 user guide for panorama board and drag-drop workflow"`
