# taobao-toolbox v0.7.6：淘宝链接优化工具

> **2026-11-18 v0.7.6：** 包含方案 B 单编辑页流程、连续主图选择、明确上传响应凭据、缺失素材恢复、自动创建图片空间根目录“自动上架”、店铺核对及 SKU 面板关闭动画兼容。并包含智能优惠选项（默认放弃机会）及提交前必填检查；开启优惠须本人在平台同意协议。未扩大真实保存验证范围。

> **2026-11-17 v0.7.5 新流程修复：** SKU 按每个颜色控件识别直达菜单或“主图/上身图”面板，新增面板内主图替换及准确搜索框等待。二姨 TTS 指定商品不提交替换、关闭重开核对已通过，未做真实保存。见 [新旧流程验证](docs/archive/toolbox/修复-SKU新旧面板替换-2026-11-17.md)。

> **v0.7.5 SKU 入口识别：** 结合专用图片容器、数量和 SKU 模型核对，修复缺样式类、隐藏节点和尺码行误判。指定商品读取与不提交替换复验通过，真实保存未验证。详见 [修复记录](docs/archive/toolbox/修复-SKU入口身份识别-2026-11-17.md)。

> **本机保留的长图回读修复：** 已确认保存后文件键变化而 CDN 原图内容完全相同；长图回读可补充 SHA-256 核对，一致时通过。提交前、其他模块及内容不符的拦截保留。见 [验证记录](docs/archive/toolbox/修复-长图保存后文件键变化-2026-11-14.md)。

用于已上架链接的安全局部替换：商品尺寸表、3:4/1:1 主图、宝贝长图、详情图、SKU 颜色图与单个宝贝讲解视频。阶段 7 已接入多店铺独立空间、本地素材整理台、无人值守挂机、回读验收画报和脱敏诊断包；阶段 8 H1/H2 完成离线安全加固、共享筛选/查询收敛及旧入口退役。

## 六步闭环

1. 确认模式与目标店铺空间，加载本店任务、登录档案和商品索引。
2. 加载原始素材目录，在本地 Web 整理台完成花名绑 ID、PNG 转 JPG、比例分流、拖拽排序、SKU 映射、尺码截图提取与尺码表 OCR 识别核对并保存（桌面端「一键审核待审尺码表」仍保留为可选入口）。
3. 选择启用模块与演练/逐品确认/自动方案，查看终态素材预检。
4. 确认自检店铺后运行；同一链接所有模块处理完只提交一次。
5. 按既定节奏挂机；单品业务异常安全关页，风控、掉登及回读异常停批并按配置通知。
6. 打开前后对比验收画报和 Excel 报告，处理异常，必要时导出脱敏诊断包。

## 能力与验证范围

| 能力 | 代码与运行范围 | 真实验证证据 |
|---|---|---|
| 商品尺寸表 | 审核、上传、单次提交、独立回读 | 登记仅 1 链接、1 类目，macOS 接入已登录 Chrome |
| 3:4/1:1、长图、详情图 | 演练、逐品确认、自动提交已获授权 | 已有不提交演练；真实保存回读登记待实测 |
| SKU 图与单讲解视频 | 普通行/抽屉/空槽，动态唯一属性识别，字段保护 | 已有指定链接不提交证据；新增类目与真实保存待实测 |
| 多店铺、挂机、整理台、画报和诊断包 | 阶段 7 离线实现与回归 | 原生 UI、实店连续运行待验收 |
| 环境自检与 Windows 绿色包 | 离线体检、白名单脚本、包完整性门禁 | Windows 绿色目录构建、包内依赖检查及隔离 Tk 窗口构建/退出已通过；用户实际桌面目视与实店操作仍待验收 |

[verified_modules.json](toolbox/drivers/verified_modules.json) 当前仅登记商品尺寸表。运行授权不等于真实验证；其他模块不能凭代码测试或演练登记通过。演练也会预传素材并可能留下平台草稿。

## 启动与构建

Windows 使用绿色目录内的 [启动工具箱.bat](启动工具箱.bat)，优先内置 Python，回退开发 `.venv`。先运行离线体检；缺依赖、模型、浏览器或权限时显示中文指引。多店须逐店人工确认图片空间根目录有「自动上架」文件夹。双击 [环境自检.bat](环境自检.bat) 可截图排障。

macOS/开发环境：

```bash
.venv/bin/python -m toolbox.gui
.venv/bin/python -m toolbox.core.env_check
.venv/bin/python -m toolbox --version
```

本地 Web 素材整理台通过桌面「任务 → 打开素材整理台」启动，仅监听本机环回地址；先整理再同步任务，不自动运行商品操作。程序记住上次模式，启动后请核对横幅与店铺。

维护者在 Windows 使用带 Tk 的独立 Python 3.11 x64 及已安装根依赖的环境，构建免安装目录：

```powershell
powershell -ExecutionPolicy Bypass -File tools/build_windows_bundle.ps1 -PythonDir C:\Python311 -Version 0.7.6 -Zip
```

默认从根 `.venv\Lib\site-packages` 取运行依赖；可指定 `-SitePackagesDir`。`-EmbedZip` 可叠加本地 3.11 x64 Embeddable ZIP，仍需完整 PythonDir 提供 Tk/标准库。没有网络下载或自动安装步骤。输出默认 `dist/taobao-toolbox-win64-v0.7.6/`，拒绝覆盖旧产物；自校验通过才交付。构建方法与边界见 [交付说明](docs/archive/toolbox/阶段7-任务包E与A-交付说明.md)。

## 文档导航

- [图文操作指南（全按钮图解）](docs/toolbox/图文操作指南.md)、[完整使用说明](docs/toolbox/使用说明.md)、[当前交接与待办](docs/toolbox/交接-剩余工作.md)
- [v3 规划](docs/toolbox/规划书-v3.md)、[线上安全规则](docs/toolbox/规划书.md)
- [演进日志与专题证据索引](CHANGELOG.md)、[真实页面探查记录](docs/toolbox/真实页面探查记录.md)
- [Windows 历史验证](docs/archive/toolbox/Windows验证记录.md)、[阶段 7 E 与 A 交付](docs/archive/toolbox/阶段7-任务包E与A-交付说明.md)

`toolbox/` 是工具箱；`sizechart-tool/` 仅保留尺码 OCR/表格/模板及纯校验内核，独立 GUI、命令行生成器和同步上传入口已退役；`services/`、`packages/`、`scripts/` 保留旧页面函数及新品跑批；`tests/toolbox/` 为离线回归。更新时替换程序目录，保留数据根目录、各店登录档案与台账。原命令行跑批及开发环境说明如下。

CLI 默认状态库为 `fake/state.sqlite3`；真实模式必须显式指定 `real/shops/<shop_id>/state.sqlite3` 与非空 `--expected-shop-name`（若店铺空间已登记或已绑定，还须匹配注册表与绑定店铺名），不能使用旧根库或模拟库。Web 候选扫描、Web 页内尺码 OCR 与桌面 OCR 共用一个后台线程，识别期间禁止开跑、切店或改素材。过程文档已归档到 `docs/archive/`，当前页面事实与历史证据分区阅读。交付见 [H1](docs/archive/阶段8-任务包H1-交付说明.md)、[H2](docs/archive/阶段8-任务包H2-交付说明.md)。

---

# taobao-autolist：淘宝自有店铺批量上架（命令行跑批）

从 `yundian-replica`（`~/电商工具箱`）里把**命令行跑批真正用到的部分**单独拆出来（2026-11-09）。
流程：hlg 导出表 → 采集素材 → 预传图到图片空间 → 发布到仓库（不上架）→ 编辑页补齐 SKU → 回读核对 → 台账。
每个链接上架前都要人工检查。

## 目录

| 路径 | 是什么 |
|---|---|
| `scripts/collect_from_hlg.py` | 从 hlg 导出表下载主图/1:1/SKU 图（纯 CDN，不开浏览器）；新表用 `HLG_XLSX=路径` 指定 |
| `scripts/collect_detail.py` | 采集详情图 + 竖图（要已登录的 Chrome，CDP 19222） |
| `scripts/preupload.py` | 预传图到图片空间「自动上架」文件夹 |
| `scripts/publish_real.py` | 新品发布 / 已在仓库的品编辑补齐（`ONLY=片段`） |
| `scripts/pipeline.py` | 状态表、素材检查、结果不明对账（`reconcile`） |
| `scripts/category_matrix.json` | 类目矩阵（必填字段、候选值、SKU 变体） |
| `services/task-runner/task_runner/executors/taobao_list_real.py` | 填表、选图、SKU、回读的全部页面逻辑 |
| `services/task-runner/task_runner/{protocol,executor_base,state,browser/}` | 执行器依赖的基础模块（原样带过来） |
| `services/security/`、`packages/contracts/python/` | 日志脱敏、外发地址白名单、常量（原样带过来） |
| `docs/跑批说明.md` | 给 ZCode 的跑批说明（含 11-07 起的问题记录和改动记录） |
| `tools/cutover_from_old_repo.sh` | 从旧仓库切过来时复制台账 |
| `tools/failure_report.py` | 从本机台账汇总失败的品（按错误归类、附截图路径），`--issue` 发到 GitHub Issues |

**不在仓库里的**（`.gitignore` 已排除）：台账和状态表 `scripts/*.jsonl`、`.venv/`。
素材在 `~/Downloads/素材412`（`MATERIAL_ROOT` 可改），截图在系统临时目录 `publish-real/shots/`。

## 安装

```bash
cd ~/taobao-autolist
/usr/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q        # 看退出码是 0，不要只看最后一行
```

浏览器：用已登录店铺的 Chrome，开着远程调试端口 19222（与旧仓库相同）。

## 常用命令

```bash
# 预传 → 发布（每批 ≤5 品；第一品先单跑确认 DONE）
.venv/bin/python scripts/preupload.py --names 【片段1】 【片段2】
ONLY=【片段1】,【片段2】 SHIP_REGION=浙江/湖州 .venv/bin/python scripts/publish_real.py

# 跑完一批：把失败的品汇总成一条 GitHub Issue（两台电脑的问题都集中在本仓库的 Issues 里）
MACHINE=一号机 .venv/bin/python tools/failure_report.py --issue

# 结果不明（台账 submitting/unknown）：先去千牛仓库查，再对账
.venv/bin/python scripts/pipeline.py reconcile 【片段】 <宝贝ID|absent>
```

更多见 `docs/跑批说明.md`。

## 规矩（ZCode 也看 AGENTS.md）

- **跑批不改代码**。要改代码：开分支 → 跑测试（退出码 0）→ 提 PR，审过再合进 main。
- 台账永远不提交、不手删行；结果不明的品先对账再重跑。
- 一次只跑一个程序（预传/发布/采集不要并行）。
- 出现「人工介入」（验证码、风控滑块、登录过期）就停下等人，不要绕过、不要接着试下一品。
- 图片选择器、素材中心的搜索节奏不能压缩（压过就触发了风控滑块）。
- 发货地必须设置并回读核验；3:4 主图至少 1 张，源表没有就不发。

## 来历

代码取自 `~/电商工具箱` 2026-11-09 晚的工作区（提交 `d081e8c` + 当天未提交的修复：发货地限定、
选图失败留证、必填字段对行、WebP 识别）。旧仓库的其他功能（界面、桥、别的执行器）不在这里。

## 开发环境

统一开发环境使用 Python 3.11。在仓库根目录创建虚拟环境并安装根 `requirements.txt`，其中已合并上架侧和尺码表工具的依赖，无需再安装第二份。以下安装命令供新环境使用；已有配置好的 `.venv` 可直接跑测试。

macOS：

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

Windows（PowerShell，已安装 Python 3.11）：

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pytest -q
```

根目录的一条 pytest 命令会收集 `services/task-runner/tests` 和 `sizechart-tool/tests`，默认测试不启动浏览器、不访问网络。尺码内核随工具箱统一安装、运行与测试，不再提供独立安装或启动入口。

全仓 Python 源码须保持 Python 3.9 语法兼容；统一回归在 Python 3.11 下运行。
