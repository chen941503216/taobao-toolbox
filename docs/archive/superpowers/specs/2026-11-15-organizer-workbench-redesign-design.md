# 本地 Web 素材整理台（全景槽位看板与拖入换图）重设计文档（v3 · 联审定稿版）

- **日期**：2026-11-15
- **适用范围**：`toolbox/organizer/`（`server.py`、`workspace.py`、`static/index.html`、`static/app.css`、`static/app.js`）、`toolbox/materials/order_manifest.py`（重编号回滚加固）、`toolbox/gui/service.py`（整理台写任务工作线程与导入会话互斥）、`docs/toolbox/使用说明.md`（第 12 节同步）及离线回归测试 `tests/toolbox/test_pack_d_*`、`tests/toolbox/test_h1_organizer_concurrency.py`、`tests/toolbox/organizer_dom.cjs`

---

## 一、 意图与背景（Why）

当前素材整理台虽然具备离线安全底座与 `.order.json` 零改名协议，但界面采用 8 个面板垂直长瀑布堆叠，在实际淘宝多款素材准备中存在三个核心痛点与一个次级痛点：

1. **无法一眼判断图片是否齐全（首要痛点）**：单款纵向高度超过 3000px，必须反复上下滚动才能看清主图有几张、有没有长图/视频/尺码表、本店缓存的 SKU 颜色是否配齐；页面底部的操作提示与报错刷新在页面最顶端的 `#message`，滚屏后不可见。
2. **调序摩擦大、预览与实际预检脱节（首要痛点）**：任一模块改动顺序未点保存即锁死全页其他操作（`dirty` 全局拦截）；每次保存全量重拉 `/api/state` 导致丢失滚动条与选中态；缺乏拖拽落点指示线、多选批量栏与撤销；`detail` 超长切片判定在 `workspace._info`（按 EXIF 转正后宽高）与实际跑批 `legacy_images.detail_too_tall`（按文件头尺寸）之间存在分歧，且 375px 手机预览把将被跳过的切片照常拼入，造成“所见非所得”。
3. **缺少从系统文件夹直接拖入图片更换/补齐与模块清空（首要痛点）**：日常换图常需从 Finder / Windows 资源管理器拖入单张修图原位替换某槽位，或先一键清空本模块旧素材再整批拖入新图；当前仅支持目录内已有文件名拖拽调序，不支持外部文件导入。
4. **新图包开荒与尺码提取体验粗糙（次要痛点）**：散落图归档会把 `800×800`（`1:1`）的散落 SKU 图误推荐并移入 `主图1x1`，且不支持真实 WebP 转码归档；SKU `<datalist>` 因预填原文件名导致点开看不到其他候选颜色；尺码表提取需手填 `[左,上,右,下]` 像素数组与手敲相对路径。

---

## 二、 目标、非目标与反目标

### 1. 目标（Goals）
- **单款全景槽位看板（方案 A）**：首屏顶部固定 7 模块齐套摘要条，上半区呈现 `3:4 主图（5 槽容量）`、`1:1 主图（5 槽容量）`、`宝贝长图 / 尺码表 / 主图视频（三联单槽）` 及 `SKU 颜色对位栏（按本店缓存颜色建槽，多色时支持区内独立滚动）`；下半区呈现 `详情图切片网格 + 375px 真实上传预览`（支持一键收起上半区看板）。
- **模块级「清空本模块素材」**：`3:4 主图`、`1:1 主图`、`宝贝长图`、`详情图`、`SKU 颜色图`、`尺码表` 六个图片模块均提供「清空本模块素材」（附选文件导入按钮做键盘/远程桌面兜底），事前全量校验目录合法性后将现有图片及关联清单（`.order.json` 或 `尺码表.json`）移入该款 `.originals/` 备份目录，并明确提示“本地无素材后跑批将跳过该模块，不删线上已有内容”。
- **系统文件夹直接拖入图片（替换 / 插入 / 追加 / 色槽直投）**：
  - 拖单张图到已有卡片上 = **原位替换**（旧图备份至 `.originals/`，保持原槽位序号）；
  - 拖单张或多张图到空槽、卡片间隙或模块追加区 = **按序定点插入或尾部追加**；
  - 拖单张图到某个合法 SKU 颜色槽 = **直接生成 `SKU图/<颜色名>.jpg`**（同色旧图任意扩展名先备份至 `.originals/`）。
- **乐观并发校验的自动保存调序 + 局部状态协调 + 撤销**：有序模块（`3:4`、`1:1`、`详情`）调序/启停在无未确认新图冲突时自动写入 `.order.json`，通过单款 `revision` 版本摘要防止多标签页或过期请求静默覆盖，直接用写响应局部更新当前款（不触发全工作区重刷丢滚动条），并维护模块内顺序撤销栈。
- **折叠式新图包开荒与可视化尺码裁切**：仅当该款「未绑 ID / 含散落图 / 含待转 PNG」时默认展开顶部开荒面板；散落图分流支持归入 `SKU 颜色图`、支持真实 WebP 自动转白底真 JPG、支持勾选跳过；尺码截图提取改用原生 `<dialog>` 鼠标拖拽框选裁切。

### 2. 非目标（Non-Goals）
- **不支持网页端拖入或清空 `视频.mp4`**：`主图视频` 模块保持只读检视本地目录内 `视频.mp4`。
- **不在 Web 端恢复尺码 OCR 表格编辑与审核保存**：严格维持阶段 8 H2 边界——Web 只负责扫描候选与裁切生成 `尺码表.png`，桌面端 Tk「审核尺码」负责 OCR、逐格确认、删行列/撤销与斤转 kg。
- **不请求淘宝外网图片，不做跨进程崩溃 WAL 恢复引擎**：`catalog_cache.json` 中的 `main_image_url` 不在浏览器渲染；本地写盘限定为“单文件临时写入 `os.replace` 原子发布 + 进程内异常尽力全量逆序回滚 + `.originals/` 带来源前缀备份留底”（若进程在多文件移动中途被强制杀死，可能留下新旧素材或清单混合的状态——“原图有留底”不等于整包业务语义自动一致，重新运行前须人工核对，不引入持久化 WAL 锁死目录）。

### 3. 反目标（Anti-Goals）
- 绝不绕过 `.originals/` 直接覆盖或销毁用户原图；回滚某一步报错不得中断后续回滚步骤，且回滚不得删除或覆盖已被外部并发修改的文件。
- 绝不引入第三方前端库、构建工具、内联事件属性（`onclick=`）、HTML 字符串注入点（`innerHTML` / `outerHTML` / `insertAdjacentHTML` / `eval`）或放宽 CSP。
- 绝不在多张大图分批上传中途把“半套素材”写入正式模块目录或放行桌面开跑。

---

## 三、 工程、并发与安全契约

1. **运行、语法与打包边界**：
   - 全仓 Python 文件保持 Python 3.9 AST 语法兼容，在根 `.venv`（Python 3.11）通过全量离线 `pytest -q`。
   - 前端静态资源严格维持 `toolbox/organizer/static/{index.html,app.css,app.js}` 三文件，不改 `toolbox/bundle_manifest.py` 白名单；严禁修改 `scripts/`、`taobao_list_real.py`、`verified_modules.json`；活文档 `docs/toolbox/*.md` 保持既有 5 份且总字节 `< 200KB`（同步更新 `使用说明.md` 第 12 节操作文案）。

2. **事务全动作回滚加固与身份校验（覆盖 `_Transaction` 与 `renumber_ordered_files`）**：
   - **异常不中断剩余回滚与不完整回滚锁存（`OrganizerRollbackError`）**：`_Transaction.rollback()` 与 `order_manifest.renumber_ordered_files()` 的回滚循环均逐项捕获 `(OSError, ValueError)`（覆盖文件系统错误与 `checked_path` 符号链接/硬链接校验异常），确保全部剩余恢复动作均被尝试；若存在未恢复项或身份冲突，抛出携带冲突路径清单的 `OrganizerRollbackError`，并在 `OrganizerServer` 登记进程内 `rollback_conflicts` 锁存态——保留现场、暂存与备份目录，在当前进程内阻止桌面 `precheck`、`start`、`organizer_sync_tasks`（不能靠超时或普通刷新自动解除，须人工核对磁盘后调用 `POST /api/clear_conflict` 显式解除）。
   - **全恢复动作文件身份核验（防止误删/误覆盖外部并发改动）**：
     - 辅助签名函数记录文件 `(st_size, st_mtime_ns, st_ino)`。
     - `_Transaction.move(source, target)` 与 `renumber_ordered_files()` 的每一步 `rename`：移动后记录目标文件签名；回滚移回原位前先走 `checked_path` 并核验目标文件签名未变且原位未被外部新建文件占用，否则保留现场与临时/备份文件并记入回滚冲突。
     - `_Transaction.write(path, content)` 与统一的 `write_json(path, data)`（替换 `_rewrite_order` 中裸调 `tx.snapshot` + `atomic_json`）以及 `renumber_ordered_files()` 的清单写盘：写盘前记录原文件签名与字节（若存在），原子替换落盘后立即记录本次写入的新文件签名；回滚执行 `unlink`（原不存在）或恢复旧内容（原存在）前，必须核对当前磁盘上的 `path` 仍等于本次落盘签名（若在落盘前抛错则无需改写），一旦身份变化说明期间被外部程序改写，立即保留现场与 `.originals/` 备份并记入回滚冲突，**绝不无条件 `unlink` 或覆盖外部修改**。
   - **备份可追溯命名**：`_backup_target(item, path)` 生成 `{stamp}_{parent_tag}_{uuid8}_{path.name}`（根目录用 `root`，子目录用安全化目录名），方便人工区分不同模块的同名图与 `.order.json`。

3. **乐观并发版本链（`expected_revision`）与请求幂等（`op_id`）**：
   - **版本计算**：`ws.inspect_item(...)` 输出确定性单款 `revision`（SHA-256 覆盖款目录名、各模块及根散落文件的 `(relpath, size, mtime_ns, ino)` 及各模块 `.order.json` / `尺码表.json` 原始字节）。
   - **HTTP 边界强制校验**：HTTP 层（`Handler` POST 入口）对**全部单款写路由**（`bind`、`convert`、`route`、`order`、`renumber`、`sku`、`size-chart/extract`、`clear`、`upload`）一律强制要求非空字符串 `expected_revision`（缺失返 `400`，不匹配返 `409 OrganizerConflict`），同步更新 `test_pack_d_organizer_server.py` 与 `test_pack_d_service.py` 中的少量 HTTP 测试载荷；底层 Python 方法（`server.perform` / `MaterialWorkspace.*`）允许在直接单测调用时省略 `expected_revision`，一旦传入仍严格校验。
   - **前端队列版本链传递**：写任务入队时立即冻结目标身份 `{scope, folder_name, module, op_id}`（绝不在发送时读取全局 `state.scope` 或 `current.folder_name`）；同款连续排队操作在**首次实际发送时**若未锁定 `expected_revision`，继承同队列前驱任务刚成功响应返回的最新 `revision` 并锁定在该任务上（网络超时重试保持该锁定值不变，不在 `409` 外部冲突后自动重基；一旦某任务失败或 `409`，立即清空该款后续待发队列并以最新状态同步界面）。
   - **幂等执行顺序与提交点**：`WRITE_ACTIONS` 包含 `'clear'`、`'upload'`、`'upload_abort'`、`'clear_conflict'`。服务端完成鉴权与 `scope` 校验进入锁后，**先查 `(scope, op_id)` 幂等缓存，再做 `expected_revision` 比对**：
     - 缓存键绑定 `(action, request_payload_sha256)`：若同一 `(scope, op_id)` 命中且请求摘要一致，直接返回已缓存响应（避免成功请求因网络超时重传撞上新 `revision` 误报 `409` 或重复生成 `_2`）；若同一 `op_id` 携带不同动作或载荷，立即返 `400 ValueError`。
     - 幂等记录在磁盘事务与 `inspect_item` 完成后写入（若磁盘事务已成功但后续暂存收尾、`on_mutated` 或检视抛异常，仍记录“已提交需刷新”状态，阻止重传再次改写磁盘）。保留最近 64 条，切空间 `configure()` 时清空。

4. **多图跨批隐藏暂存提交（零半套落盘）+ 工作线程与忙态分离**：
   - **单批直提交 vs 跨批隐藏暂存（彻底消除半套素材风险）**：
     - 前端将一次拖入的多张图片按原始字节累计 `<= 15MB`（最多 50 张）合批调用 `POST /api/upload`。若一次拖入总大小 `<= 15MB`（单批，`batch_total == 1`），直接在单个 `_Transaction` 内校验转码并提交到目标模块目录。
     - 若总大小 `> 15MB` 需拆为多个批次（`batch_total > 1`，携带统一 `batch_id`、`batch_index`、`batch_total`）：
       1. **排他建暂存与所有权清单**：严格校验 `batch_id` 匹配 `^[A-Za-z0-9_-]{8,64}$` 且 `0 <= batch_index < batch_total`。首批发来时在锁内校验 `expected_revision`，通过 `checked_path` + `mkdir(exist_ok=False)` 排他创建 `.__upload_stage_<batch_id>/` 并写入所有权清单 `manifest.json`（含 `owner: "taobao-toolbox-organizer"`、`batch_id` 及受管文件名列表，被 `system_file()` 严格忽略，**正式模块目录与 `.order.json` 零改动**），同时在 `OrganizerServer` 冻结会话参数 `(scope, folder_name, module, batch_id, base_revision, batch_total, mode, target_file, before_file, color_name)`。
       2. **按唯一批次索引收齐**：后续批次必须完全匹配冻结的会话参数；服务端以 `{batch_index: (payload_sha256, staged_files)}` 记录已收批次——同索引同载荷视作幂等重传不重复计数，同索引异载荷或参数漂移直接返 `400 ValueError`。
       3. **收齐原子提交**：当且仅当 `set(received_batches) == set(range(batch_total))` 时，在 `OrganizerServer._lock` 锁内（阻塞并发超时/取消/切空间清理）核验正式款目录仍处于 `base_revision`，用一个 `_Transaction` 将暂存文件同盘 `rename` 移入正式模块并更新 `.order.json`，成功后按清单清理空暂存目录并释放会话。
       4. **五态收尾契约（区分暂存中止、完整回滚与不完整回滚）**：
          - *尚未进入正式提交*：任一批校验失败、`POST /api/upload_abort`、切空间或会话超过 `60s` 无进展超时，仅按受管 `manifest.json` 清理对应暂存文件与空目录并释放会话（启动清理同样只清理验证过 `manifest.json` 所有权且经 `checked_path` 校验的文件，绝不凭前缀 `rmtree` 非受管目录），正式目录零改动；
          - *正式提交失败但完整回滚成功*：正式目录已恢复至 `base_revision`，安全清理受管暂存目录并释放会话；
          - *正式提交失败且回滚不完整（`OrganizerRollbackError`）*：保留暂存、备份与冲突现场，转入 `rollback_conflicts` 锁存态阻止预检/开跑/同步，直至人工核对后显式调用 `clear_conflict` 解除；
          - *正式提交已成功但后续清理/检视失败*：按“已提交需刷新”记录幂等并释放导入会话。
   - **服务事件循环不阻塞且会话续传不自锁**：
     - 在 `ToolboxService._dispatch('organizer_request')` 中，仅访问 SQLite 的 `sync_tasks` 留在唯一服务线程执行；其余整理台写操作改走 `await asyncio.to_thread(...)` 在工作线程内获取 `SingleInstanceLock(self._engine.lock_path)` 与 `self._organizer._lock` 执行，计入 `self._organizer_write_jobs`。
     - `ToolboxService._idle(*, allow_organizer_writes=False)` 区分桌面动作与整理台续传：桌面 `precheck`、`start`、`organizer_sync_tasks`、切店调用默认 `_idle()`，只要 `_organizer_write_jobs > 0`、存在活动导入会话或存在 `rollback_conflicts` 一律拒绝；而 `_organizer_write_guard()` 调用 `_idle(allow_organizer_writes=True)`（保留 `is_running`、`_mode_changing`、`_diagnostic_jobs`、`_organizer_jobs`、`_review_jobs`、`_closing` 拦截），确保匹配会话的第 2..N 批 `upload`、`upload_abort` 与 `clear_conflict` 不会被自身活动会话忙态挡住（同款非本会话并发写仍在 `OrganizerServer` 锁内返 `409`）。

---

## 四、 详细接口与图像/路径规则

### 1. 后端接口明细（`server.py` & `workspace.py`）

1. **`GET /api/state` 与 `GET /image`**：
   - `/api/state` 新增返回 `'catalog_count': len(entries)`。
   - `/image` 允许可选单值参数 `v`（`set(parameters) <= {'path', 'v'}` 且 `'path' in parameters`），`workspace._info` 生成的 `url` 附带 `&v=<mtime_ns>_<size>`，确保同名文件替换后浏览器立即刷新图像。

2. **`workspace.inspect_item` 权威预检对齐**：
   - `workspace._info` 中 `too_tall` 改为仅在 `module == 'detail'` 时调用 `legacy_images.detail_too_tall(path)`，消除 EXIF 方向导致的超长判定分歧。
   - 每个 `modules[m]` 输出：
     - `'accepted_files': [p.name for p in check.files]`（仅当 `check.status == 'ready'` 时为预检通过的实际上传序列）；
     - `'over_99_limit'`：按命名前该模块有效候选图片数（有序模块为排除 `too_tall` 后的启用图片数，`sku_images` 为目录图片数）`> 99` 计算，修正 `precheck` 抛错清空 `check.files` 后无法识别超 99 张的问题。
   - 单款顶层输出确定性 `'revision'` 字符串。

3. **`POST /api/clear`（`ws.clear_module(folder_name, module)`）**：
   - 支持模块：`images_34`、`images_11`、`detail`、`sku_images`、`long_image`、`size_chart`；HTTP 层强制要求 `expected_revision`。
   - **事前全量校验**：移动任何文件前先遍历检查——若存在非点开头子目录、符号链接、硬链接（`st_nlink > 1`）或除允许图片扩展名与 `.order.json` 外的未知非系统文件，直接抛 `ValueError` 拒绝，绝不清到一半报错或留下未知文件。
   - 校验通过后在单一 `_Transaction` 内将模块内全部图片及 `.order.json`（或 `CHART_NAMES` + `尺码表.json`）备份移入 `.originals/`。

4. **`POST /api/upload` 与 `POST /api/upload_abort`**：
   - HTTP 层强制要求 `expected_revision`（跨批时对标 `base_revision`）。
   - **图像安全解码与内存预算（写盘/备份前逐张完成并即时释放像素缓冲）**：
     - `base64.b64decode(..., validate=True)`，校验单张原始字节 `0 < len(raw) <= settings.max_image_bytes`；单次请求最多 50 张，单次请求累计输出字节上限 `<= 20 * 1024 * 1024`。
     - 用 `Image.open` 读取文件头后、**调用 `load()` 解码像素前**先校验 `width * height <= 64_000_000` 及真实格式属于 `('JPEG', 'PNG', 'WEBP')`、非动图/多帧（`not getattr(img, 'is_animated', False)` 且 `getattr(img, 'n_frames', 1) == 1`），再执行完整 `verify()` 与重开 `load()`（直通 JPEG 同样完整执行 `verify()` + `load()` 防截断坏图），处理完单张立即关闭图像对象释放像素内存，再处理下一张。
     - **转码与白底规则**：
       - `size_chart`（及同步修正既有 `extract_size_chart`）：`exif_transpose` 后若含透明通道（`RGBA`/`LA`/`transparency`）统一在白底 `(255, 255, 255)` 合成 RGB，再编码为 PNG 写入 `尺码表.png`；上传或提取均将已有全部 `CHART_NAMES`（`尺码表.png`、`尺码表.jpg`）及 `尺码表.json` 先 `tx.backup()` 移入 `.originals/`，强制回桌面重新审核。
       - 其余 5 个图片模块：真实 `'JPEG'` 且 EXIF Orientation 为空或 `1` 时保留原字节；否则 `exif_transpose` + 白底合成编码为 95 质量、`subsampling=0` 的真 JPEG。
     - **输出大小复检**：每张最终输出字节必须 `<= settings.max_image_bytes`（`10MB`），超限立即报错拒绝。
   - **跨平台文件名清洗与槽位规则**：
     - 剥离路径取纯基名，替换 `<>:"/\\|?*` 与控制字符、去除前导点与尾随空格/点、避开 Windows 保留设备名（`CON`/`PRN`/`AUX`/`NUL`/`COM1..9`/`LPT1..9`），词干截断至 `<= 80` 字符。
     - `mode == 'replace'`：要求总张数 `== 1`；有序模块校验 `target_file` 存在于当前模块，原位替换并写出 `.order.json`。
     - `mode == 'insert'`：必须提供位于当前 `ordered` 中的 `before_file`（缺失抛 `OrganizerConflict` `409`，不静默退化为追加），多张按传入顺序依次插在 `before_file` 之前并写出 `.order.json`。
     - `mode == 'append'`：按传入顺序追加至 `ordered` 末尾；若已有 `.order.json` 或新文件名自然序不排在最后，自动写出 `.order.json`。
     - 有序模块存在 `untracked_files` 或清单损坏告警时拒绝 `upload`；`long_image`、`size_chart` 或指定 `color_name` 的 `sku_images` 要求总张数 `== 1`。

5. **散落图归档 `route_loose_files` 完善**：
   - 不传 `assignments` 时默认推荐逻辑保持不变；
   - 传入 `assignments` 时支持真实 `'JPEG'`、`'PNG'`、`'WEBP'`：源为 `'WEBP'`（或归入 `sku_images` 的 `'PNG'`/`'WEBP'`）时先备份原图至 `.originals/` 再写入白底真 `.jpg`；归入 `sku_images` 时校验 `_color_name` 并拦截 `SKU图/` 下同色任意扩展名冲突。

---

## 五、 前端界面布局与交互规范（`index.html`、`app.css`、`app.js`）

1. **双栏锁高骨架与局部协调**：
   - 紧凑顶栏展示空间名、索引条数、写锁状态、`全部刷新预检`、`同步已绑目录到工具箱任务列表`；吸顶通知栏保持错误提示常驻可见，不被进度文案静默覆盖。
   - 左侧导航支持搜索、带计数筛选（`全部` / `待绑 ID` / `需处理` / `本地检查通过`）与 `下一待处理款`；`↑`/`↓` 切款排除输入、下拉、裁切与灯箱态，关弹窗恢复焦点。
   - 单款写成功用返回的单款对象局部更新当前款，保留滚动位置、多选态与未失效撤销栈（文件增删改名或主动点全局刷新时清空对应撤销栈）。

2. **折叠式「款信息与新图包开荒条」**：
   - 未绑 ID、有待转 PNG 或有散落图时默认展开，平时收合为单行款头并保留改绑搜索开关；散落图支持勾选跳过与归入 `SKU 颜色图`。

3. **上半屏「全景槽位看板」**：
   - 顶部固定 7 模块齐套摘要胶囊；
   - `3:4 主图` 与 `1:1 主图` 展示 5 槽容量轨（`1～5` 张均为绿色可用并提示空槽可补图，超 5 张标红提示禁用），配 `[导入图片]`、`[撤销]`、`[清空本模块素材]`（确认框列出文件数并说明跑批将跳过该模块）及折叠更多操作；
   - 三联单槽并排展示 `宝贝长图`、`尺码表`（含三态文案与 `[框选提取]`）、`主图视频`（只读）；
   - `SKU 颜色对位栏`（设最大高度独立滚动）：标明“本店缓存颜色（供核对）”，非法文件名字符或大小写重名缓存色标为只读警示，合法缺色槽支持拖入/选文件直投 `<颜色名>.jpg`，超 99 张预警。

4. **下半屏「详情图分屏工作台 + 375px 上传预览」**：
   - 严格区分模块 `status == 'invalid'`（存在坏图/未确认图导致整模块不可用，醒目置顶报错）与 `status == 'ready'` 下的超长单张跳过（显示 `启用 X 张 · 预检通过 Y 张 · 跳过超长 Z 张` 及超 99 张预警）；选中切片浮现批量操作栏，支持一键收起上方看板。
   - 右侧 `375px` 手机预览保留 `.phone{width:375px}` 无缝契约，支持「跳过位置示意（标注非上传内容）」与「纯无缝终态（仅拼 `accepted_files`）」切换，支持与左侧卡片点击互跳。

5. **HTML5 拖拽与可视化裁切契约**：
   - `dragenter`/`dragover` 仅检查 `types` 含 `'Files'`（外部文件）或 `'application/x-organizer-cards'`（同款同模块内部卡片），`drop` 时校验实际 `files` 并拦截文件夹/非图片；
   - 可视化尺码裁切 `<dialog>` 待图片 `onload` 后启用，基于转正后尺寸换算并归一化 `[left, top, right, bottom]` 整数且宽高 `>= 8px`。

---

## 六、 测试迁移与验收范围

1. **改写并扩充 `tests/toolbox/organizer_dom.cjs`**：保留零 `innerHTML` XSS 防护、`.phone{width:375px}`、Web 审核退役与尺码三态断言；改写手动保存断言为拖拽/启停自动调用 `/api/order`（校验 `scope`、`X-Organizer-Token`、`expected_revision` 及链式更新）、撤销恢复、外部 `Files` 悬停/拖入替换与多图分批入队、`409` 版本冲突刷新。
2. **扩充后端与并发回归（`test_pack_d_*` & `test_h1_organizer_concurrency.py`）**：
   - `_Transaction` 与 `renumber` 回滚遇 `OSError`/`ValueError` 不中断后续恢复，`move`/`write`/`write_json` 不误删或覆盖外部并发修改文件；回滚不完整时触发 `rollback_conflicts` 锁存阻止桌面开跑，直至 `clear_conflict` 显式解除；
   - 跨批隐藏暂存目录 `.__upload_stage_*` 排他创建与 `manifest.json` 所有权校验（绝不误删非受管目录）、按唯一 `batch_index` 与冻结参数收齐、同会话第 2..N 批续传与 `upload_abort` 不被 `_organizer_write_guard` 自锁，中途失败/取消/超时后正式目录零改动，活动期间阻塞桌面 `precheck`/`start`/`sync_tasks`；
   - HTTP 入口强制要求单款写携带 `expected_revision`；`op_id` 幂等先于 `expected_revision` 命中、异参复用 `op_id` 报 `400`；`over_99_limit` 在 100 张图（`precheck` 清空 `files`）下仍准确为 `True`；大图工作线程上传不阻塞事件循环心跳。
3. **全量门禁**：`.venv/bin/python -m pytest -q` 退出码 `0`、全仓 Python 3.9 AST 通过、`toolbox.bundle_manifest collect` 与活文档链接/体积门禁全部通过。
