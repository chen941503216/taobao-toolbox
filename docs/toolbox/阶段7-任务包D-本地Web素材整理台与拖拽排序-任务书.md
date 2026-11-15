# 阶段 7 · 任务包 D：`.order.json` 零改名协议与本地 Web 素材整理台 任务书

> 对应总纲：`docs/toolbox/规划书-v3.md` 第 3.2 节（第 1～3 步）与第 4.4 节  
> 目标分支：`codex/material-organizer-web`（基于 `codex/visual-report-diagnostics` 最新提交 `ce19193`）

---

## 一、 背景与目标

在真实日常运营中，美工交付原始图包后，运营/助理在进入工具箱跑批前有 5 个高频手工痛点：
1. **反复改文件名调顺序**：主图和详情切片靠文件名前缀自然排序，每次调换首图或切片顺序都要手动重命名一堆文件；备选图不想要还得移走或删掉；详情切片拼在一起手机端切口对不对，不上传根本看不出来。
2. **手工翻查 13 位宝贝 ID**：美工文件夹通常叫 `肖邦_新图`、`A2305针织衫`，需要去千牛后台搜款号/标题复制 13 位数字 ID 再回来改文件夹名。
3. **PNG 转 JPG 与建子目录繁琐**：美工常混交 PNG 或未分子目录的原图，需逐张转高质量真 JPG 并按 `1:1`、`3:4`、`2:3`、详情宽图归入对应目录。
4. **SKU 颜色名容易手打错**：淘宝后台颜色名可能是 `复古深灰【现货】`，手打文件名差一个字就会被安全预检拦截。
5. **从详情长图里翻找尺码表截图**：需要在十几张详情切片里肉眼翻找哪张有尺码表再另存为 `尺码表.png`。

本任务包在不引入任何第三方前端框架/新 Python 依赖、不访问真实淘宝外网的前提下，交付：
1. **`.order.json` 零改名顺序与启停协议**（深度集成 `toolbox/materials/precheck.py` 与指纹体系，100% 向后兼容无 `.order.json` 目录，并附带可选两阶段原子物理重编号工具）；
2. **店铺离线商品索引缓存（`catalog_cache.json`）**（按空间物理隔离，支持导入千牛导出的商品 CSV/XLSX 及一键融合本店历史 `baselines` 中的标题、线上精确颜色名与首图）；
3. **本地受控 Web 素材整理台（`toolbox/organizer/`）**（仅绑定 `127.0.0.1:0` + 高熵 Token + Origin/Host 防护 + 严格路径/符号链接校验，纯原生 HTML5 拖拽排序、手机屏宽无缝拼接实时预览、PNG 转真 JPG 与比例分流、花名绑 ID、SKU 下拉点选映射、详情图识取尺码表）；
4. **桌面端 `ToolboxService` 与 `ToolboxApp` 生命周期集成**（「打开素材整理台」按钮、跑批期间写锁定保护、整理后自动失效旧预检并支持一键同步任务入库、切换模式/切换店铺/退出时安全收尾）。

---

## 二、 严守的红线与工程约束

1. **绝不触碰真实店铺与验证白名单**：不启动连接外网的浏览器，不修改 `toolbox/drivers/verified_modules.json`，不修改 `scripts/` 下旧跑批脚本。
2. **保持线上安全门禁（宽进严出）**：
   - Web 整理台允许“宽进”（展示尚未绑定宝贝 ID 的草稿文件夹、存在未排序新图或混有 PNG 的文件夹，帮助用户当场消解问题）；
   - `toolbox/materials/precheck.py` 必须保持“严出”门禁，任何断链、越界、重复、未纳入 `.order.json` 的新增散落文件或尺寸格式不合格都必须明确判为 `invalid`，绝不静默漏传或静默误传。
3. **原图零损保护（`.originals/`）**：整理台内所有转换（PNG→JPG）、改名覆盖（SKU 图映射、提取替换 `尺码表.png`）不得直接销毁用户原文件，须先将原文件原子移入当前款目录下的 `.originals/<timestamp>_<filename>` 备份目录（`.` 开头隐藏目录天然被 `precheck._system_file` 忽略）。
4. **严格路径边界与防跨站安全**：
   - 所有文件读写必须在用户显式选定的 `material_root`（或当前空间 `catalog_cache.json`）内部，逐级校验父目录与目标均非符号链接（不得用 `resolve()` 掩盖符号链接越界），拒绝硬链接（`st_nlink > 1`）篡改外部资产；
   - Web 服务仅监听 `127.0.0.1:0`，校验高熵会话凭证、校验 `Host` 与 `Origin`/`Referer`，拒绝任何跨源请求；
   - 前端所有动态渲染文本（目录名、文件名、商品标题、款号、颜色名、错误提示）必须转义或使用 `textContent`，响应携带严格 CSP，不引用任何外网 CDN 资源；
   - 日志、事件与错误信息中必须屏蔽整理台 URL 的 `token` 参数（如 `token=***`）。
5. **兼容性与回归要求**：
   - 全仓所有 `.py` 文件必须通过 **Python 3.9 语法兼容检查**（`ast.parse(..., feature_version=(3, 9))`）；
   - 统一使用 `.venv/bin/python -m pytest -q` 跑全量离线测试且退出码为 `0`，不得删除或削弱既有测试用例。

---

## 三、 模块设计与技术规范

### 3.1 `.order.json` 零改名顺序协议（`toolbox/materials/order_manifest.py` + `toolbox/materials/precheck.py`）

1. **适用模块与文件位置**：
   - 仅有序图片模块支持 `.order.json`：`images_11`（`主图1x1` / `1:1主图`）、`images_34`（`主图3x4` / `3:4主图`）、`detail`（`详情图`）。
   - 若无序按名匹配的 `SKU图/` 下存在 `.order.json`，`precheck` 应明确报错 `invalid`（`"SKU图 按颜色文件名匹配，不支持 .order.json 排序文件"`）。

2. **Schema 定义（`schema_version = 1`）**：
   ```json
   {
     "schema_version": 1,
     "ordered_files": ["街拍半身.jpg", "正面全身.jpg", "领口细节.jpg"],
     "disabled_files": ["备选废片.jpg"]
   }
   ```
   - 仅允许顶层键 `schema_version`、`ordered_files`、`disabled_files`（`disabled_files` 可省略，默认为空列表 `[]`）。
   - `type(data.get("schema_version")) is int and data["schema_version"] == 1`。
   - `ordered_files` 与 `disabled_files` 均须为字符串列表；每个元素必须是非空纯文件名：
     - 不得含 `/`、`\`、`..` 或控制字符，不得为 `.` 或 `..`；
     - 不得为系统/隐藏文件（即不得命中 `_system_file`）；
     - `ordered_files` 内部、`disabled_files` 内部以及二者之间均不得重复（同时按精确字符串与 `casefold()` 检查，防止大小写不敏感文件系统冲突）。

3. **与磁盘目录的对账规则**：
   - **无 `.order.json` 时**：100% 保持现有 `sorted((p for p in source.iterdir() if not _system_file(p)), key=_natural_key)` 行为，确保既有任务指纹一字不变。
   - **有 `.order.json` 时**：
     - 拒绝符号链接 `.order.json` 或符号链接图片文件；
     - 枚举当前模块目录下所有非 `_system_file` 条目（注意 `.order.json` 与 `.originals` 均以 `.` 开头，天然被 `_system_file` 排除）：
       - 若存在非点开头的子目录，报明确 `ValueError`；
       - 若 `ordered_files` 或 `disabled_files` 中引用的文件名在目录中不存在，报明确 `ValueError`（指出缺失文件名）；
       - 若目录中存在既不在 `ordered_files` 也不在 `disabled_files` 中的新增文件：
         - 在 **`precheck.py`（严格模式）** 中：报明确 `ValueError("发现未排入 .order.json 顺序的新增文件：{}，请在素材整理台确认顺序或禁用后再预检".format(...))`；
         - 在 **整理台读取接口 `inspect_module_order(folder)`（宽进检视模式）** 中：不抛异常中断整理，而是返回 `ordered_files`、`disabled_files`、`untracked_files`（按 `_natural_key` 排序）与校验告警，供前端高亮提示用户拖拽归位或一键保存确认。
     - 若校验通过但 `ordered_files` 为空（例如全部图片均在 `disabled_files` 中）：`precheck` 返回 `status="no_material"`，`reasons=["全部图片已在 .order.json 中禁用，跳过"]`，`files=[]`，`fingerprint=None`。
     - 若校验通过且 `ordered_files` 非空：按 `ordered_files` 顺序生成 `files` 列表送入现有 `_images()` 后续流程：
       - 主图 1～5 张校验针对启用后的 `files`（即允许目录内放 7 张原图、在 `.order.json` 禁用 2 张、启用 5 张直接通过预检！）；
       - `result.fingerprint = _files_fingerprint(files, cache)` 自动将新顺序编码进指纹，且 `image_space_name(..., index, ...)` 按新顺序生成 `01..N` 上传名，下游引擎与 `ImagePublisherAdapter` 零改动生效。

4. **原子写入与可选两阶段物理重编号（`order_manifest.py`）**：
   - `write_order_manifest(folder, ordered_files, disabled_files=())`：校验目录无符号链接与文件名合法性后，用同目录临时文件 + `os.replace` 原子写入 `.order.json`。
   - `renumber_ordered_files(folder)`（可选物理序号前缀工具）：
     - 按当前有效顺序（有 `.order.json` 取 `ordered_files`，无则取自然序），先剥离旧的 `^\d{2,3}[_-]` 序号前缀再生成 `01_<stem><ext>`, `02_<stem><ext>`（若剥离后重名则自动追加 `_2` 等消歧，且不与 `disabled_files` 冲突）；
     - **两阶段原子重命名**：第一阶段将待改名文件全部移至同目录唯一隐藏临时名 `.__renumber_<uuid>_<idx><ext>`；第二阶段移至目标名，并同步原子更新 `.order.json` 中的 `ordered_files`（若原本无 `.order.json` 且无 `disabled_files` 则不额外生成多余 `.order.json`）；任何一步失败必须按逆序完整回滚，绝不覆盖或丢失文件。

---

### 3.2 店铺离线商品索引缓存（`toolbox/organizer/catalog.py`）

1. **存储位置与多店隔离**：
   - 存储在当前激活空间目录下：`<data_path>/catalog_cache.json`（模拟模式为 `fake/catalog_cache.json`，真实模式为 `real/shops/<shop_id>/catalog_cache.json`），使用 `checked_path` 与 `atomic_json` 读写，严格按店铺物理隔离。
2. **数据结构（`schema_version = 1`）**：
   - 以 `item_id` 为主键保存字典列表：`item_id`、`title`、`outer_id`（商家编码/款号）、`colors`（去重保序的精确颜色名列表）、`main_image_url`（脱敏后的首图 URL 或空串）、`updated_at`。
3. **双通道离线数据源**：
   - **导入商品表格（`import_catalog_table(path, *, min_item_id_digits=...)`）**：
     - 支持 `.csv`（`utf-8-sig` / `gb18030`）与 `.xlsx`（`openpyxl` `read_only=True`）；
     - 识别表头同义词：
       - 宝贝 ID 列（必选）：`宝贝ID`、`商品ID`、`宝贝id`、`商品id`、`num_iid`、`item_id`（同样拦截 Excel `>15` 位数字精度丢失并调用 `validate_item_id`）；
       - 标题列（可选）：`宝贝标题`、`商品标题`、`标题`、`宝贝名称`、`商品名称`、`title`；
       - 商家编码列（可选）：`商家编码`、`外部编码`、`货号`、`款号`、`outer_id`；
       - 颜色列（可选）：`颜色`、`颜色分类`、`销售属性`、`sku颜色`、`colors`（支持按 `;`、`；`、`,`、`、`、`|`、换行拆分去重；若形如 `1627207:28341:黑色;...` 淘宝导出串也能提取冒号末尾可读颜色名或直接按纯文本颜色拆分）；
       - 首图列（可选）：`主图`、`首图`、`主图链接`、`pic_url`（仅保留安全 `http(s)://` 或清洗查询串后的公开图片地址）。
   - **从当前空间历史留底同步（`sync_catalog_from_space(space_path, store=None)`）**：
     - 扫描当前空间 `<space_path>/runs/*/baselines/*.json`（及可选 `StateStore` 中的任务 `note`），自动提取曾读取过的 `item_id`、`title`、`sku_images` 线上精确颜色名列表、原首图 URL，与现有 `catalog_cache.json` 非破坏性合并（新非空字段更新，已有手工导入的 `outer_id` 不被空值冲掉）。
4. **检索与推荐（`search_catalog(entries, query, limit=20)`）**：
   - 支持按款号文件夹名（自动剥离 `_新图`、`升级`、日期数字等噪音词后分词）或用户输入关键词，对 `item_id`、`outer_id`、`title` 做匹配打分排序：精确 `item_id`/`outer_id` > 前缀/完整词命中 > 标题子串/多字重合命中。

---

### 3.3 素材整理工作区核心操作（`toolbox/organizer/workspace.py`）

针对用户选定的 `material_root` 提供纯 Python 可独立单测的工作区服务类 `MaterialWorkspace(material_root, *, settings=None)`：

1. **安全基石**：
   - 校验 `material_root` 存在、是普通目录、各级祖先及自身均非符号链接；
   - 提供内部路径守卫：任何访问或写入的子路径必须在 `material_root` 内、不含 `..`、中间目录与目标文件均非符号链接，修改/替换已有文件时拒绝 `st_nlink > 1` 硬链接；
   - 提供 `backup_to_originals(item_dir, file_path)`：将原文件安全移入 `item_dir / ".originals"` 下带时间戳与防重名后缀的路径，返回备份路径。

2. **全量款目录扫描与单款深度检视**：
   - `list_items(catalog_entries=())`：枚举 `material_root` 下一级子目录（忽略 `.` 开头目录）：
     - 若目录名匹配 `<item_id>` 或 `<item_id>_<note>` 且通过 `validate_item_id`：`bound=True`，运行 `MaterialPrechecker` 汇总 7 模块状态灯（`ready` / `no_material` / `invalid`）、散落未归档图片数、含 PNG 待转数、`.order.json` 未跟踪新图数，并关联 `catalog_entries` 中的线上商品标题与颜色列表；
     - 若目录名未绑定合法 ID：`bound=False`（草稿目录），同样统计内部散落图/子目录概况，并用目录名向 `catalog_entries` 请求 Top 3 候选宝贝供一键绑定。
   - `inspect_item(folder_name, catalog_entries=())`：返回该款完整结构：
     - 绑定信息（`folder_name`, `bound`, `item_id`, `note`, `catalog_match`, `candidates`）；
     - 各模块详情：
       - `images_34`、`images_11`、`detail`：返回启用顺序文件列表（含缩略 URL 路径、宽高、字节数、格式、比例是否合格、详情图是否 `高/宽 > 2` 超长提示）、`disabled_files`、`untracked_files`、模块预检状态与原因；
       - `long_image`：文件信息与 `2:3` 预检状态；
       - `sku_images`：当前 `SKU图/` 内文件列表（主干颜色名、尺寸、是否命中该品 `catalog_entries` 线上颜色集合提示）+ 线上可用颜色候选列表；
       - `size_chart`：当前 `尺码表.png/.jpg` 及 `尺码表.json` 审核状态（`ready` / 未审核 / 无截图）；
       - `video`：`视频.mp4` 预检状态；
     - 款根目录散落未归档图片列表（`loose_files`）：每张图附带尺寸、真实格式及**按宽高比自动推荐的目标归档位置**（`1:1`→`主图1x1` 或已有 `1:1主图`，`3:4`→`主图3x4` 或已有 `3:4主图`，`2:3`→`长图.jpg`，其余→`详情图`）。

3. **五大整理写操作（每次操作后返回最新单款检视结果）**：
   - **动作 1：花名绑定/修改宝贝 ID（`bind_item_id(folder_name, item_id, note=None)`）**：
     - 校验 `validate_item_id`；若 `note` 未传且原目录名非纯数字，默认保留原目录名作为 `<note>`（过滤路径非法字符）；校验 `material_root` 下不存在其他同 `item_id` 目录（防重复 ID 冲突）且目标目录名不存在，原子 `rename` 目录。
   - **动作 2：PNG 离线转高质量真 JPG 与比例分流（`convert_pngs(...)` & `route_loose_files(...)`）**：
     - **PNG 转真 JPG**：支持指定文件列表或一键转换款内主图/详情/长图/SKU/散落图中的 `.png`（默认跳过 `尺码表.png`）：
       - 用 Pillow 读取完整像素并执行 `ImageOps.exif_transpose`；
       - 含透明通道（`RGBA`/`LA` 或带透明 `P`）时合成在纯白 `(255, 255, 255)` 背景上，转 `RGB`，以真实 JPEG（`quality=95, subsampling=0`）写入同目录 `.jpg`（若同名 `.jpg` 已存在则安全消歧或报错拒绝覆盖）；
       - 原 `.png` 移入 `.originals/` 备份；
       - 若所在模块存在 `.order.json`，同步将 `ordered_files` / `disabled_files` 中的原 `.png` 文件名替换为新 `.jpg` 文件名，保持原有排序位置不变！
     - **按比例归档散落图（`route_loose_files(folder_name, assignments)`）**：
       - 接收前端确认的 `[{file, target_module, target_name?}]`（或一键应用推荐分流），自动选用款内已存在的同义目录名（例如已有 `3:4主图` 就归入 `3:4主图`，否则新建 `主图3x4`），防止制造新旧目录并存冲突；若目标目录已有 `.order.json`，归入的新图自动追加到 `ordered_files` 末尾（避免变成 `untracked` 红灯）。
   - **动作 3：主图/详情图保存拖拽顺序与启停（`save_order(folder_name, module, ordered_files, disabled_files=())` & `renumber_files(folder_name, module)`）**：
     - 写入 `.order.json`（支持一键设首图、多选拖拽后的新顺序、单张开关启停，自动消解 `untracked_files`）；
     - 可选调用 `renumber_ordered_files` 执行物理序号重命名。
   - **动作 4：SKU 颜色可视化映射（`apply_sku_mapping(folder_name, mappings)`）**：
     - 接收 `[{source_relpath, color_name}]`（`source_relpath` 可来自 `SKU图/` 或款内散落图）：
     - 校验 `color_name` 非空、无路径分隔符/Windows 保留名或非法文件名字符、本次映射无重复颜色（`casefold()`）；
     - 若源图为 PNG 自动按上述高质量白底 RGB 转 `.jpg`，若已是真 JPG 则保留字节（移动到目标名），在 `SKU图/<color_name>.jpg` 生成目标文件；被替换的旧同名 SKU 图及原非同名源文件安全移入 `.originals/` 备份（两阶段防自覆盖）。
   - **动作 5：详情图自动识取尺码表与审核衔接（`scan_size_chart_candidates(...)` & `extract_size_chart(...)`）**：
     - `scan_size_chart_candidates(folder_name, *, ocr_runner=None)`：扫描 `详情图/` 及散落图片，调用可注入的 `ocr_runner`（未传时延迟导入 `sizechart.ocr_engine.run_ocr`），统计命中的尺码表高频词（`尺码`、`尺寸`、`号型`、`身高`、`体重`、`胸围`、`腰围`、`臀围`、`肩宽`、`衣长`、`袖长`、`裙长`、`裤长`、`摆围`、`均码` 等）与数字密度，返回候选排序列表（含命中词预览和建议纵向裁剪框 `suggested_crop_box`，也可整图提取）；
     - `extract_size_chart(folder_name, source_relpath, *, crop_box=None)`：读取源图（`corrected_image`），若提供合法 `crop_box` 则裁剪，原子保存为款根目录下的 `尺码表.png`；若此前已存在 `尺码表.png` / `尺码表.jpg` 则先备份至 `.originals/`；若存在旧 `尺码表.json`，将其 `approved` 置为 `False`（或移入 `.originals/`），确保必须经过人工核对确认；
     - 同时提供整理台内可选的尺码表 OCR 预览与人工审核保存接口（复用 `toolbox.gui.recognition.recognize_chart` 与 `toolbox.materials.precheck.save_reviewed_chart` 全部强校验规则），与桌面端「批量审核所选尺码表」100% 互通。

---

### 3.4 本地安全 Web 整理台服务与前端界面（`toolbox/organizer/server.py` + 静态前端资源）

1. **HTTP 服务与安全防线（`OrganizerServer`）**：
   - 使用标准库 `ThreadingHTTPServer(("127.0.0.1", 0), ...)`，启动在独立后台守护/受控线程，支持干净 `close()`（`shutdown()` + `server_close()` + `thread.join(timeout=...)`）。
   - 每次实例启动生成 `secrets.token_urlsafe(32)`。
   - **请求鉴权与防重绑/CSRF**：
     - 校验 `Host` 请求头必须严格为 `127.0.0.1:<port>`；
     - 对所有请求，若携带 `Origin` 或 `Referer`，其 origin 必须严格为 `http://127.0.0.1:<port>`；
     - 浏览器首次访问 `GET /?token=<token>` 时，`hmac.compare_digest` 验证通过后设置 `HttpOnly; SameSite=Strict; Path=/` 会话 Cookie，并通过 `302` 重定向到不带 query token 的 `GET /`（避免地址栏和历史记录长期暴露 token，或通过同源引导接口下发内存 CSRF token），后续所有 `POST /api/*` 必须同时携带有效会话 Cookie 与匹配的 `X-Organizer-Token` 请求头（测试与 API 调用亦支持直接传 `X-Organizer-Token: <token>` 头，方便无 Cookie 自动化单测）！
     - 所有响应附加安全头：`Content-Security-Policy`（禁止外联资源与内联脚本事件属性）、`X-Content-Type-Options: nosniff`、`Cache-Control: no-store`、`Referrer-Policy: no-referrer`。
   - **写锁定钩子（`write_guard`）**：支持注入 `write_guard()` 回调——当 `ToolboxService.is_running`（引擎正在挂机跑批）或正在切换模式/店铺时，所有修改磁盘的 `POST /api/*` 请求立即拒绝并返回 `409 Conflict` 及清晰中文原因，只读浏览不受影响；每次写操作成功后触发 `on_mutated()` 回调使 `ToolboxService._precheck = None` 自动失效。

2. **前端交互体验设计（纯原生 HTML5 + CSS Grid + Vanilla JS，全中文直观布局）**：
   - **顶部工具栏**：显示当前店铺空间名称、当前素材根目录路径、「导入商品索引表（CSV/XLSX）」、「从本店历史留底同步商品/颜色」、「一键同步已绑目录到工具箱任务列表」、「全部刷新预检」。
   - **左侧栏：款文件夹导航列表**：
     - 搜索/状态筛选（「全部 / 待绑ID / 有红灯异常 / 可运行绿灯」）；
     - 每款显示目录名、宝贝 ID（或「待绑定」黄标）、7 模块微型信号灯圆点。
   - **主工作区（选中某款后分清晰功能卡片/页签）**：
     1. **宝贝 ID 绑定与散落图快整栏**：未绑 ID 时醒目展示本店匹配候选（点击即绑）或手输 ID 绑定；若有 PNG 或散落未归档图，提供「一键 PNG 转高清真 JPG」与「按比例智能归入子目录」预览与执行按钮。
     2. **主图拖拽调序区（`主图3x4` / `主图1x1` / `长图`）**：
        - 横向卡片条，标明 `1 首图`、`2`、`3`、`4`、`5` 角标与图片像素尺寸；
        - 支持鼠标直接拖拽卡片调序、点击卡片上 **「设为首图」** 置顶、点击 **「启用/禁用」** 开关（禁用图半透明归入下方备选栏，不删原图）、以及「保存顺序（零改名）」/「物理重编号（01_...）」。
     3. **详情图分屏工作台（左：多选拖拽网格 ｜ 右：375px 手机屏宽无缝拼接实时预览）**：
        - 左侧网格支持点击/Shift 多选切片并整体拖拽换位、单张启用/禁用开关，对 `高/宽 > 2` 超长切片标橙提醒，并提供「设为尺码表」快捷按钮；
        - 右侧模拟手机详情视口（宽 `375px`，独立纵向滚动，所有启用切片 `display:block; width:100%; margin:0; padding:0` 零间隙紧贴渲染），左侧一拖拽或开关某张图，右侧手机长图立即无缝重排，肉眼直接验收切口衔接！
     4. **SKU 颜色映射区**：每张 SKU 缩略图配下拉选择框（自动填入该宝贝线上精确颜色列表 + 支持手输），已命中线上颜色标绿勾，未命中标黄提醒，点击「应用 SKU 颜色命名」一键生成标准 `SKU图/<颜色名>.jpg`。
     5. **尺码表识取与核对区**：支持「自动扫描详情图中的尺码表」列出候选切片，或任意指定图片提取为 `尺码表.png`，并可在页面内触发 OCR 识别、编辑核对表格（标红可疑格）后点击「人工确认通过并保存 `尺码表.json`」。

---

### 3.5 `ToolboxService` 与 `ToolboxApp` 集成（`toolbox/gui/service.py` + `toolbox/gui/app.py`）

1. **`ToolboxService` 新增命令**：
   - `open_organizer`：接收可选 `root`（未传则取 `settings["material_root"]`，仍为空则报错提示先选素材根目录），校验路径存在且为普通目录后更新 `settings["material_root"]`；启动或更新 `OrganizerServer`（绑定当前空间 `self.data_path` 的 `catalog_cache.json`，首次启动自动执行一次非破坏性 `sync_catalog_from_space` 把本店已有留底标题/颜色同步进缓存），调用 `self._browser_opener(bootstrap_url)` 打开浏览器，返回 `{"url": safe_base_url, "root": str(root), "port": port}`（注意返回值与事件日志不暴露明文 token，或仅在内部传给 `_browser_opener`！测试可通过内部属性或受控 opener 拿到 bootstrap URL）。
   - `catalog_import`：接收 `path`（CSV/XLSX），在当前激活空间导入更新 `catalog_cache.json`，返回导入条数与警告列表。
   - `organizer_sync_tasks`（亦可在整理台前端一键调用对应内部方法）：扫描当前 `material_root` 下所有已合法绑定宝贝 ID 的目录，调用 `register_tasks(self._store, scan.tasks)` 注册进当前空间任务库（需校验 `self._idle()` 且持有 `SingleInstanceLock`），并使 `self._precheck = None`。
2. **生命周期收尾**：
   - 在 `shop_switch` / `mode_switch` 成功后：若 `OrganizerServer` 正在运行，将其关联的店铺空间与 `catalog_cache` 切换到新空间（使前端刷新即看到新店铺名称与本店商品索引）；
   - 在 `ToolboxService.close()` 的 `finally` 中：确保 `OrganizerServer.close()` 被干净调用，释放 `127.0.0.1` 监听端口与后台线程。
3. **`ToolboxApp` 界面入口（`toolbox/gui/app.py`）**：
   - 在「任务」页顶部按钮栏增加 **「打开素材整理台」** 按钮（若 `self.last_root` 或设置中已有有效目录可直接打开或允许重选；若尚未选择目录则先弹出 `askdirectory` 选择素材根目录再打开整理台）以及 **「导入商品索引」** 按钮（导入千牛商品 CSV/XLSX 到当前店铺空间 `catalog_cache.json`），在整理台同步任务后点击刷新即可看到新任务与预检状态。

---

## 四、 建议文件清单与测试要求

### 新增模块建议
- `toolbox/materials/order_manifest.py`：`.order.json` 读写校验、目录对账、两阶段原子物理重编号与异常回滚
- `toolbox/organizer/__init__.py`
- `toolbox/organizer/catalog.py`：店铺空间 `catalog_cache.json` 存取、CSV/XLSX 弹性导入、历史 `baselines` 融合、花名/款号搜索推荐
- `toolbox/organizer/workspace.py`：`MaterialWorkspace` 路径安全守卫、`.originals/` 零损备份、全款扫描检视、花名绑 ID、PNG 转真 JPG、宽高比分流、SKU 映射、尺码表候选扫描与提取
- `toolbox/organizer/server.py`：`127.0.0.1:0` 安全 HTTP 服务、Token/Cookie/CSRF/Origin/Host 鉴权、跑批写锁钩子、REST API 路由
- `toolbox/organizer/ui_assets.py`（或 `toolbox/organizer/static/{index.html,app.css,app.js}`）：纯原生离线前端界面资源

### 修改现有模块（最小侵入）
- `toolbox/materials/precheck.py`（及 `toolbox/materials/__init__.py`）：接入 `.order.json` 严格读取与排序校验，保持无 `.order.json` 时 100% 原行为
- `toolbox/gui/service.py`：集成 `OrganizerServer` 生命周期、`open_organizer` / `catalog_import` / 任务同步命令与跑批写锁保护
- `toolbox/gui/app.py`：「任务」页新增「打开素材整理台」与「导入商品索引」入口

### 必测离线测试套件（新增 `tests/toolbox/test_pack_d_*.py`）
1. **`test_pack_d_order_manifest.py`**：
   - 无 `.order.json` 时预检排序与模块指纹与旧版逐字节一致；
   - `.order.json` 调换顺序后，`Precheck.files`、`Precheck.fingerprint` 与 `payload["names"]` 序号自动随之更新；
   - 主图目录放 7 张图、`.order.json` 禁用 2 张启用 5 张时预检 `ready`；全部禁用时返回 `no_material`；
   - 异常拦截：损坏 JSON、未知字段、路径穿越（`../a.jpg`）、重复文件名（含大小写冲突）、引用不存在文件、目录内出现未登记新增图片（`precheck` 严判 `invalid`，而 `inspect` 宽进返回 `untracked_files`）、`SKU图` 下放 `.order.json` 拦截、符号链接拒绝；
   - `renumber_ordered_files` 两阶段重命名、剥离旧序号前缀防叠加、模拟中途失败完整回滚不丢文件。
2. **`test_pack_d_catalog_and_workspace.py`**：
   - CSV（UTF-8 BOM / GB18030）与 XLSX 商品表弹性表头导入、超 15 位数字型 ID 拦截、从空间 `runs/*/baselines/*.json` 提取标题与 SKU 颜色合并、多店铺空间 `catalog_cache.json` 物理隔离；
   - 花名/款号搜索匹配与 `bind_item_id` 目录重命名（含重复 ID 冲突拦截）；
   - PNG（含 RGBA 透明底）转高质量真 JPG（校验文件头为真实 JPEG、RGB 模式、原图进入 `.originals/`、`.order.json` 引用同步更新为 `.jpg`）；
   - 散落图按 `1:1` / `3:4` / `2:3` / 详情图比例推荐与归档（兼容已有 `3:4主图` 目录不制造新旧冲突）；
   - SKU 映射改名与备份、重复颜色与非法字符拦截；
   - 详情图尺码表候选扫描（注入假 `ocr_runner` 离线测试）、提取 `尺码表.png` 并使旧 `尺码表.json` 失效、符号链接与路径越界拦截。
3. **`test_pack_d_organizer_server.py` & `test_pack_d_service.py`**：
   - `OrganizerServer` 严格绑定 `127.0.0.1`、无 Token / 错 Token / 跨源 `Origin` / 伪造 `Host` 请求全部返回 `403`、尝试请求 `../../etc/passwd` 或外部图片全部拒绝、响应头包含严格 CSP 与 `nosniff`；
   - 页面 HTML/API 对恶意目录名/商品名 `<img src=x onerror=alert(1)>` 的防 XSS 验证（可配合 Node 脚本做真实 DOM + 拖拽排序/手机无缝预览交互测试）；
   - `ToolboxService` 的 `open_organizer`（URL 脱敏不漏 token）、跑批期间 `write_guard` 拒绝写盘（`409`）、修改后 `_precheck` 自动失效、一键同步已绑目录入任务库、`shop_switch` 切换店铺索引及 `service.close()` 干净停止 HTTP 线程与端口。

---

## 五、 交付验收清单

1. 新增交付说明文档：`docs/toolbox/阶段7-任务包D-交付说明.md`（概述架构设计、安全边界、验证结果与使用路径）。
2. 在根目录 `.venv` 执行 `.venv/bin/python -m pytest -q`，**全量测试 100% 通过（退出码 0）**。
3. 执行全仓 Python 3.9 AST 语法检查通过，执行 `git diff --check` 无空白格式问题。
4. 确认 `toolbox/drivers/verified_modules.json` 与 `scripts/` 未被修改，工作区无残留临时测试文件。
