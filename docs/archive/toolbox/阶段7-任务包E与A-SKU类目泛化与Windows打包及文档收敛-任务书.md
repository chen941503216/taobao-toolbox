# 阶段 7 · 任务包 E + A：SKU 类目泛化、Windows 免安装绿色打包与文档收敛 任务书

> 对应总纲：`docs/toolbox/规划书-v3.md` 第 4.5 节与第 5 节（包 E + 包 A）  
> 目标分支：`codex/sku-generalize-winbundle`（基于 `codex/material-organizer-web` 最新提交 `4b98512`，2054 项离线测试通过）

---

## 一、 背景与目标

在前置任务包 B（多店铺空间 + 无人值守挂机底座）、任务包 C（可视化对比验收画报 + 一键脱敏诊断包）、任务包 D（`.order.json` 零改名协议 + 本地 Web 素材整理台）全部落盘并通过审核后，本包完成阶段 7 最后三项离线工程闭环：

1. **包 E-1 · SKU 颜色/款式带图属性动态识别与结构化可读 Diff（`toolbox/drivers/sku_adapter.py` + 诊断留证衔接）**：
   - 解除 `COLOR_PROP = 'p-1627207'` 与 `input[placeholder="主色(必选)"]` 的单一女装类目硬编码，在严格保持“不唯一即失败（Fail-Closed）”安全前提下，支持其他使用 `p-<数字>` 销售属性承载 SKU 图片的淘宝类目（如配饰、鞋包、家居、非 `1627207` 颜色/款式属性）；
   - 当 `check_model` 拦截到任何未授权字段变化时，输出精准到行号、`skuId`、规格文本与字段前后值的**脱敏可读差异摘要**及结构化差异详情（彻底告别只报笼统“原有字段发生变化”而难以排障的问题），并无缝纳入一键脱敏诊断包。
2. **包 E-2 · 统一版本号、启动运行环境自检与 Windows 免安装绿色打包（`toolbox/version.py`、`toolbox/core/env_check.py`、`toolbox/bundle_manifest.py`、`tools/build_windows_bundle.ps1`、`启动工具箱.bat`）**：
   - 让不懂 Python 环境的运营同事在 Windows 上收到解压即用的绿色目录，双击即可启动，缺 Edge 或缺图片空间「自动上架」目录都有清晰中文自检指引；同时严格用白名单隔离构建产物，绝不把开发机 `.git`、`.venv`、`state.sqlite3`、`browser_profile` 或台账打进分发包。
3. **包 A · 全仓文档收敛与演进日志归档（`CHANGELOG.md`、`README.md`、`docs/toolbox/使用说明.md`、`docs/toolbox/交接-剩余工作.md`）**：
   - 清理 `README.md` 与 `交接-剩余工作.md` 顶部堆叠的十余条 `> 2026-11-14 ...` 临时补丁块，沉淀结构清晰的 `CHANGELOG.md`，并将《使用说明》完整升级至阶段 7（覆盖多店铺、无人值守挂机、Web 素材整理台、可视化对比验收画报、一键诊断包与环境自检），同时**如实、严格保留真实保存验证边界声明**。

---

## 二、 严守的红线与工程约束

1. **绝不触碰真实店铺与验证登记**：不启动连接外网的浏览器，不修改 `toolbox/drivers/verified_modules.json`，不修改 `scripts/` 下原命令行跑批脚本。
2. **SKU 安全底线绝不放宽**：
   - 动态属性识别必须遵循 **Fail-Closed（存疑即中止）**：属性名必须符合淘宝销售属性格式 `^p-[1-9][0-9]*$`，在所有 SKU 行中一致且每行唯一；若模型中存在多个带图属性、无法唯一判定哪个属性承载图片、或行间属性集合不一致，必须立即抛出 `DriverError` 中止，绝不猜测首个属性。
   - **保留既有异常前缀兼容**：`check_model` 在附加可读字段级差异说明时，必须保留原有错误消息主干前缀（如 `'SKU ID、规格、价格、库存或其他原有字段发生变化'` 等），确保全仓既有单测断言 100% 兼容且不削弱任何已有用例。
   - `_visible_rows` 在定位颜色输入框时，**优先检查 `row.locator(COLOR_INPUT)`**（当 `count() == 1` 时直接使用，不额外调用其他未知 selector，100% 兼容既有严格 Mock 单测如 `tests/toolbox/test_sku_empty.py`）；仅当 `row.locator(COLOR_INPUT).count() == 0` 时，才回退查找该 `.sell-color-item-wrap` 行内唯一的可见文本输入框（排除 `备注` 副输入框与非文本控件，不唯一则报错中止）。
3. **脱敏与隐私红线**：
   - `check_model` 产生的可读差异摘要与结构化诊断 JSON 必须对字符串值做安全裁剪与 `sanitize` / 公开图片键清洗，不泄露敏感 URL 查询参数或凭证；
   - Windows 打包白名单工具必须 100% 拒绝打包 `.git`、`.venv`、`data/`、`runs/`、`reports/`、`baselines/`、`uploads/`、`browser_profile/`、`*.sqlite3*`、`*.jsonl`、`settings.json`、`__pycache__`、`.pytest_cache` 及任何符号链接/硬链接外部文件。
4. **语法与测试红线**：
   - 全仓所有 `.py` 文件必须通过 **Python 3.9 AST 语法兼容检查**（`ast.parse(..., feature_version=(3, 9))`）；
   - 在根目录 `.venv` 执行 `.venv/bin/python -m pytest -q` 全量通过且退出码为 `0`；不得引入新第三方 Python 依赖。

---

## 三、 模块设计与技术规范

### 3.1 SKU 带图销售属性动态识别与可读字段级 Diff（`toolbox/drivers/sku_adapter.py` + `toolbox/drivers/real.py` / `diagnostics.py`）

1. **动态识别唯一带图销售属性（`resolve_color_prop(model, *, prop_name=None, visible_names=None)`）**：
   - 校验 `model` 为非空列表，每行 `props` 为字典列表，且每个 `p.get('name')` 均为非空字符串、行内无重复 `name`。
   - 合法销售属性名正则：`SALE_PROP_RE = re.compile(r'^p-[1-9][0-9]*$')`（非 `p-<正整数>` 的未知属性名如 `'unknown-color-id'` 直接拒绝）。
   - 提取在**每一行**都恰好出现 1 次的公共合法销售属性集合 `common_props`。若为空，立即 `fail('SKU 颜色属性身份缺失或不唯一')`。
   - 判定唯一目标属性优先级（严格无歧义）：
     1. 若显式传入 `prop_name`：校验 `prop_name in common_props`，且没有其他属性携带 `'img'` 键或非空图片；否则报错。
     2. 检查 `model` 中携带 `'img'` 键（即任意一行该属性字典中 `'img' in p`）或 `pix` 键的属性集合 `img_props`：
        - 若 `img_props` 包含不在 `common_props` 中的属性（例如某行属性名被篡改导致不一致），立即 `fail('SKU 颜色属性身份缺失或不唯一')`；
        - 若 `len(img_props) > 1`，立即 `fail('SKU 模型存在多个带图销售属性，停止换图：' + '、'.join(sorted(img_props)))`；
        - 若 `len(img_props) == 1`，唯一确定为该属性（例如非 `p-1627207` 的 `p-1627208`、`p-20549` 等带图属性均可自然识别！）。
     3. 若所有行所有属性均未出现 `'img'` 键（全空槽场景）：
        - 若传入了来自页面真实带图编辑行（`.sell-color-item-wrap`）的 `visible_names`（非空集合）：在 `common_props` 中筛选所有行 `text` 去重集合恰好等于 `set(visible_names)` 的属性；若**恰好唯一命中 1 个属性**，选定该属性；若命中 0 个或多个（如颜色和尺码文本恰好同名等歧义），立即 `fail('SKU 颜色属性身份缺失或不唯一')`；
        - 若未传 `visible_names`：仅当默认 `COLOR_PROP`（`'p-1627207'`）在 `common_props` 中时选定 `COLOR_PROP`，否则 `fail('SKU 颜色属性身份缺失或不唯一')`。
   - `model_colors(model, *, prop_name=None, visible_names=None)`：按选定的目标属性归并同色多尺码行（保持全部既有校验：非空文本、有效 `O1CN` 图片键或空槽 `None`/`''`、同色各尺码行 `key` 与 `value` 严格一致）。
   - `SkuImageAdapter` 在 `read()` / `prepare()` / `replace()` / `verify()` 中：
     - 先读取主页面或抽屉内的 `_visible_rows`（若主页面已有可见颜色行，把 `visible_names=set(rows)` 传给 `model_colors` 以支持非 `1627207` 的全空槽商品；抽屉模式下打开抽屉拿到 `rows` 后同样完成 `prop_name` 锁定与 `_check_rows` 交叉核验），并在 `baseline` 中记录本次锁定的 `color_prop`（默认兼容旧 snapshot 缺省回退 `resolve_color_prop(model)`）。

2. **DOM 颜色行输入框兼容（`_visible_rows`）**：
   - 在每个 `.sell-color-item-wrap` 行内：
     - 第一优先：`color = row.locator(COLOR_INPUT)`。若 `await color.count() == 1`：若不可见则 `continue`，可见则直接读取（完全不触发其他 locator 调用，保证既有单测 100% 兼容）；若 `await color.count() > 1` 则 `fail(...)`。
     - 第二优先（仅当 `await color.count() == 0` 时，适配占位符不是 `"主色(必选)"` 的类目，如 `"颜色分类"` / `"款式"`）：查询该颜色行内的主规格文本输入框（例如 `row.locator(FALLBACK_COLOR_INPUT)`，排除备注框 `input:not([type="hidden"]):not([type="file"]):not([type="checkbox"]):not([type="radio"]):not([placeholder*="备注"])`）。仅当可见匹配数严格等于 `1` 且该行具备图片/空槽节点（`COLOR_IMAGE` 或 `COLOR_EMPTY`）时采用；若匹配数 `> 1` 则 `fail('页面颜色行输入框不唯一，停止换图')`，匹配数为 `0` 则跳过非编辑包装行。

3. **结构化可读字段级 Diff（`explain_model_diff` & `check_model`）**：
   - 新增纯函数 `explain_model_diff(before, after, replacements, *, drawer=False, expected_pix=None, prop_name=None)`，返回结构化字典列表（每项包含 `row_index`、`sku_id`、`spec_label`（如 `黑色 / M`）、`kind`、`field`、`before`、`after`、`summary`，所有值经过脱敏与长度截断，绝不包含未脱敏查询串）。
   - `check_model(...)` 在校验不通过时：
     - 保持原有错误消息前缀完全不变，并在冒号/括号后附上简洁可读的首条（或前 3 条）字段级差异说明，例如：
       `SKU ID、规格、价格、库存或其他原有字段发生变化（第 1 行 skuId=100 [黑色/M] skuPrice: '241.43' -> '1.00'）`；
     - 在抛出的 `DriverError` 实例上挂载脱敏后的结构化属性 `err.details = {"module": "sku_images", "diffs": diffs}`；
   - 在 `RealDriver` / `runner.py` 异常处理与 `diagnostics.py` 中：若 `DriverError` 带有结构化 `details`（如 SKU 模型字段级 Diff），将其脱敏写入运行目录 `runs/<run_id>/diagnostics/<item_id>_sku_diff.json`（并在事件日志记录可读摘要），`export_diagnostic_bundle` 自动将该脱敏 `diagnostics/*.json` 纳入 `.zip` 诊断包！

---

### 3.2 版本号、启动环境自检与 Windows 免安装绿色打包

1. **统一版本号（`toolbox/version.py` + `toolbox/__init__.py`）**：
   - 定义 ` VERSION = "0.7.0"` 并在 `toolbox/__init__.py` 导出 `__version__ = VERSION`（同时更新过时的阶段 2 模块文档字符串）。
   - 在 `ToolboxApp`「设置」页顶部或底部信息区显示当前版本号 `v0.7.0`；`toolbox/cli.py` 支持 `--version`；`diagnostics.py` 的 `manifest.json` 包含 `toolbox_version`。

2. **离线运行环境自检（`toolbox/core/env_check.py` + GUI/CLI 入口）**：
   - 提供纯离线函数 `collect_env_checks(root_path=None, *, platform_name=None, browser_candidates=None)` 与 `format_env_report(report)`，绝不联网、绝不启动浏览器进程：
     - `python_runtime`：检查 Python 版本（源码兼容 `>=3.9`，推荐运行环境 `3.11`）；
     - `dependencies`：检查 `tkinter`、`PIL`、`openpyxl`、`playwright`、`rapidocr_onnxruntime` 导入及 RapidOCR 本地 `.onnx` 模型文件是否存在（只检查包内路径，不触发推理加载或网络下载）；
     - `system_browser`：按平台检查本机浏览器可执行文件是否存在（Windows 检查 Program Files / Program Files (x86) / LocalAppData 下的 `Microsoft\Edge\Application\msedge.exe` 与 Chrome，macOS 检查 `/Applications/Google Chrome.app` 与 Microsoft Edge，支持测试注入候选路径列表）；
     - `data_and_lock_paths`：检查数据目录（`root_path` 或 `data_dir()`）与单实例锁父目录是否非符号链接且可写；
     - `qianniu_prerequisite`：静态检查清单提醒（真实模式预传要求目标店铺千牛「图片空间」根目录下已建有 `自动上架` 文件夹；多店铺需逐店确认一次）。
   - 支持命令行直接运行：`python -m toolbox.core.env_check`（输出清晰中文体检表，存在 `error` 级缺失时返回非零退出码，`warn` 仅提示返回 `0`）。
   - `ToolboxService` 增加只读命令 `env_check`，`ToolboxApp` 在「设置」页提供 **「运行环境自检」** 按钮，弹窗或文本框展示体检结果。

3. **Windows 免安装绿色打包体系（`toolbox/bundle_manifest.py` + `tools/build_windows_bundle.ps1` + `启动工具箱.bat`）**：
   - **`toolbox/bundle_manifest.py`（跨平台可单测的打包清单与安全门禁）**：
     - 明确定义允许打入分发包的顶层目录/文件白名单（`toolbox/`、`sizechart-tool/`、`services/`、`packages/`、`scripts/`、`README.md`、`CHANGELOG.md`、`docs/toolbox/使用说明.md`、`docs/toolbox/规划书-v3.md`、`启动工具箱.bat`、`环境自检.bat`）与强制拦截黑名单模式（`.git`、`.venv`、`tests`、`data`、`runs`、`reports`、`baselines`、`uploads`、`browser_profile`、`__pycache__`、`.pytest_cache`、`*.pyc`、`*.pyo`、`*.sqlite3*`、`*.jsonl`、`settings.json`、`.DS_Store`、`Thumbs.db`、`.order.json`、`.originals`）；
     - 提供 `collect_bundle_files(repo_root)`（拒绝任何符号链接与越界文件，校验无敏感后缀混入）与 `verify_bundle_directory(bundle_dir)`（校验关键模块、静态前端资源 `toolbox/organizer/static/*`、尺码表模板、启动脚本与 `BUILD_INFO.json` 齐全，且零敏感数据残留），供 PowerShell 打包脚本调用并在 macOS/Windows `pytest` 中做 100% 离线回归测试！
   - **升级根目录 `启动工具箱.bat` 并新增 `环境自检.bat`**：
     - `启动工具箱.bat` 优先查找绿色包内置运行时 `%~dp0runtime\python\pythonw.exe`（若存在则用内置免安装 Python 启动），其次回退开发虚拟环境 `%~dp0.venv\Scripts\pythonw.exe`；若两者均不存在，或启动前快速自检失败，用 UTF-8 (`chcp 65001 >nul`) 打印清晰的中文排障提示并 `pause`。
     - `环境自检.bat` 调用内置 `runtime\python\python.exe` 或 `.venv\Scripts\python.exe` 执行 `-m toolbox.core.env_check` 并 `pause`，方便同事发截图排障。
   - **新增 `tools/build_windows_bundle.ps1`**：
     - PowerShell 脚本（支持 `-OutputDir`、`-PythonDir` / `-EmbedZip`、`-Version`），构建标准解压即用目录 `dist\taobao-toolbox-win64-v<version>\`（及可选 `.zip` 压缩包）：
       - 准备 `runtime\python\`（复制独立 Python 3.11 运行时及已安装的 `requirements.txt` 运行期 site-packages，剔除 `pytest` 等纯测试缓存，确保包含 `tkinter` 与 `rapidocr_onnxruntime` 本地 `.onnx` 权重；若使用 Embeddable 包则自动修正 `python311._pth` 开启 `import site` 与应用根目录路径）；
       - 调用 Python 执行 `toolbox.bundle_manifest` 复制白名单源码资产、生成 `BUILD_INFO.json` 并运行 `verify_bundle_directory` 自校验通过后才算打包成功。

---

### 3.3 全仓文档收敛与演进归档（包 A）

1. **新增根目录 `CHANGELOG.md`**：
   - 按日期倒序完整整理 `2026-11-15`（阶段 7 v3：多店铺独立空间与防串店强绑定、无人值守分级熔断 + Windows 防睡眠锁 + 企微/钉钉通知、回读零额外开页可视化前后对比验收画报 + 完工简报长图 + 一键脱敏 Zip 诊断包、`.order.json` 零改名拖拽协议 + 本地 Web 素材整理台、SKU 带图属性动态识别与可读字段级 Diff、环境自检与 Windows 免安装绿色打包）、`2026-11-14`（SKU 图片尺寸 `pix` 修复、SKU 空槽添加、套装规格抽屉、SKU 与单讲解视频接入及运行授权）、`2026-11-13`（阶段 6a 真实模式界面、主图跨卡片误删与选图漏槽修复、尺码表审核与模板修复、Windows 首轮回归）、`2026-11-12`（尺码表工具迁入）、`2026-11-09`（`taobao-autolist` 拆仓），保留所有专题验证记录文档的准确相对链接。
2. **重构 `README.md`**：
   - 移除顶部杂乱堆叠的多条历史引用块，换为清爽的 v0.7.0 总览：核心定位、端到端 6 步闭环、当前能力与真实验证登记对照表（严格如实写明 `verified_modules.json` 当前仅登记商品尺寸表 1 链接 1 类目，其余模块已获运行授权但真实保存回读登记仍待实测后更新）、启动与打包方式（桌面端、本地 Web 素材整理台、环境自检、Windows 绿色包构建）、文档导航索引；
   - 下半部分原封不动保留 `taobao-autolist` 命令行跑批说明与开发环境说明。
3. **升级 `docs/toolbox/使用说明.md`**：
   - 更新至阶段 7（v0.7.0）完整用户手册，清晰涵盖：多店铺空间管理与切换、本地 Web 素材整理台（宽进导入、花名绑 ID、PNG 转真 JPG、比例分流、主图/详情图拖拽调序与手机屏宽无缝拼接预览、SKU 颜色映射、详情图识取尺码表）、方案与无人值守挂机（单品异常自动跳过 vs 风控/掉登/回读异常停批、防休眠、企微/钉钉 Webhook 通知）、可视化前后对比验收画报与一键脱敏诊断包导出、环境自检与绿色包启动说明。
4. **收敛 `docs/toolbox/交接-剩余工作.md`**：
   - 将顶部堆叠的历史进展块收敛为指向 `CHANGELOG.md` 的精简导读，更新「一、现在到哪了」状态矩阵至阶段 7 代码完成状态，把已完成项（SKU/视频接入、停批通知、诊断包、素材整理台、多店铺、可视化画报、打包脚本）与**真正剩余的实机/实店待办**（授权链接真实保存回读与 `verified_modules.json` 登记、Windows 实机绿色包与多店挂机目视验收、搬迁跑批退役后的任务包 F 旧代码收编）清晰分开。

---

## 四、 必测离线测试套件（新增 `tests/toolbox/test_pack_e_*.py`）

1. **`test_pack_e_sku_generalize.py`**：
   - 非 `p-1627207` 的其他合法销售属性（如 `p-1627208`、`p-20549`）在带图槽与全空槽（配合 `visible_names`）场景下的动态唯一识别、`model_colors`、`check_model` 与 `SkuImageAdapter` 完整替换/空槽添加/抽屉确认回归；
   - Fail-Closed 边界：存在两个及以上带图属性、属性名不符合 `^p-[1-9][0-9]*$`、行间属性名不一致、全空槽且 `visible_names` 无法唯一匹配或产生多属性歧义时全部严格抛出 `DriverError`；
   - DOM 颜色行输入框回退：默认 `主色(必选)` 优先且不触发多余 selector；非 `主色(必选)` 占位符（如 `颜色分类` / `款式`）在唯一可见文本输入框（排除 `备注` 框）时正常读取，多输入框或无图槽时严格拒绝；
   - `explain_model_diff` 与 `check_model` 可读字段级 Diff：验证价格变化、库存变化、`skuId` 变化、非目标颜色图片变化、`pix` 不符、多出未知字段时，错误消息既保留原前缀又包含准确行号/`skuId`/字段名与脱敏前后值，`err.details` 结构完整，且在 `RealDriver`/`diagnostics` 故障路径下能正确落盘脱敏 `*_sku_diff.json` 并被收入 `.zip` 诊断包（同时校验凭证参数被脱敏）。
2. **`test_pack_e_env_and_bundle.py`**：
   - 版本号一致性（`toolbox.__version__`、CLI `--version`、诊断包 `manifest.json`）；
   - `collect_env_checks` 与 `ToolboxService` `env_check` 命令离线测试（模拟缺浏览器、不可写锁目录、符号链接目录、正常环境等各分支状态码与中文指引）；
   - `bundle_manifest` 白名单收集与黑名单拦截测试：在临时模拟仓库中放入 `.git/`、`.venv/`、`data/real/shops/default/state.sqlite3`、`browser_profile/Cookies`、`preupload_ledger.jsonl`、`settings.json`、符号链接等敏感文件，验证 `collect_bundle_files` 100% 排除所有敏感资产且保留全部必需运行源码与静态资源，验证 `verify_bundle_directory` 能准确检出缺失核心文件或混入违规敏感文件；
   - 校验 `启动工具箱.bat`、`环境自检.bat` 与 `tools/build_windows_bundle.ps1` 存在且关键入口/白名单校验调用完整，文档链接（`README.md`、`CHANGELOG.md`、`使用说明.md`、`交接-剩余工作.md` 中引用的仓库内相对路径）全部真实存在无断链！

---

## 五、 交付验收清单

1. 新增交付说明文档：`docs/toolbox/阶段7-任务包E与A-交付说明.md`。
2. 在根目录 `.venv` 执行 `.venv/bin/python -m pytest -q`，**全量测试 100% 通过（退出码 0）**。
3. 执行全仓 Python 3.9 AST 语法兼容检查通过，执行 `git diff --check` 无空白格式问题。
4. 确认 `toolbox/drivers/verified_modules.json` 与 `scripts/` 未被修改，工作区干净无临时残留文件。
