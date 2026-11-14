# taobao-toolbox：淘宝链接优化工具

> **2026-11-14 SKU 尺寸保护更新：** 已复现套装换图仅图片 pix 从 1440x1440 变为源文件 1440x1920，修复为目标图尺寸与本次素材严格对应；其他业务字段保持保护。修复后 SKU 不提交复验通过，0 重复上传、0 商品提交。见 [验证记录](docs/toolbox/修复-SKU图片尺寸误拦截-2026-11-14.md)。

**SKU 空槽更新（2026-11-14）**：已有颜色没有图片时也可添加；有图则按原路径替换，保留规格、价格、库存和非目标颜色。见 [空槽支持记录](docs/toolbox/修复-SKU空槽添加-2026-11-14.md)。

**SKU/视频更新（2026-11-14）**：已接入普通颜色行、套装规格抽屉和单个宝贝讲解视频的页面适配。按用户最新明确授权，已接入模块可演练、逐品确认或自动提交；运行授权与真实保存验证证据分开记录。见 [接入记录](docs/toolbox/接入-SKU与视频-2026-11-14.md)。

**人工验证更新（2026-11-13）**：按用户要求，已接入图片模块去除“仅演练”标签，可选择“逐品确认”，由使用者检查后点击提交并由程序回读。自动提交仍需真实验证登记。以下早期状态表为历史记录，当前操作方式见 [使用说明第 8 章](docs/toolbox/使用说明.md)。

对已上架的淘宝链接批量更换内容的桌面工具：商品尺寸表、3:4 主图、1:1 主图、宝贝长图、详情页图片（SKU 颜色图和单个宝贝讲解视频已接入演练）。由 `taobao-autolist`（批量上架）和 `taobao-sizechart-tool`（尺码表生成与上传）整合而来，两者的提交历史都保留在本仓库里。

**尺码表功能更新（2026-11-13）**：已接入裁切/重识别、行列删除与撤销、体重斤→kg、OCR 补读及数字尺码兼容；保留已有安全审核和保存回读。最终本地回归 1336 通过、10 跳过，目视及真实小样仍待验证。详见 [尺码表迁移记录](docs/toolbox/尺码表迁移记录.md)。

**当前功能状态（2026-11-14；真实保存验证范围保持不变）**

| 功能 | 状态 |
|---|---|
| 商品尺寸表 | 已在真实页面验证（1 个链接、1 个类目），可以真实提交 |
| 3:4 主图、1:1 主图、宝贝长图、详情页图片 | 已授权演练、逐品确认及自动提交，保留核对与回读 |
| SKU 颜色图、主图视频 | 已接入且获自动提交授权；真实保存验证范围仍按实际证据记录 |
| 界面 | 模拟模式和真实模式都已接入；真实模式尚未通过界面在真实页面上运行过；排版未经目视确认 |
| Windows | 首轮回归 1214 通过、10 跳过；启动脚本和 Tk 冒烟通过，目视排版与真实操作待验证，见 [验证记录](docs/toolbox/Windows验证记录.md) |

**从哪里看起**

- 规划与安全规则：[docs/toolbox/规划书.md](docs/toolbox/规划书.md)
- 给使用者的说明：[docs/toolbox/使用说明.md](docs/toolbox/使用说明.md)
- 在真实页面上确认过的事实：[docs/toolbox/真实页面探查记录.md](docs/toolbox/真实页面探查记录.md)
- 各阶段的任务书、交付说明和审核意见：`docs/toolbox/`

**启动界面**

```bash
.venv/bin/python -m toolbox.gui
```

Windows 上双击 `启动工具箱.bat`。启动后默认是模拟模式，不会操作真实店铺。环境准备见本文末尾「开发环境」。

**目录**

| 路径 | 是什么 |
|---|---|
| `toolbox/` | 本工具：素材预检、运行方案、状态库、执行引擎、真实驱动、界面 |
| `sizechart-tool/` | 并入的尺码表工具（OCR、官方模板、上传与核对），仍可单独运行 |
| `services/`、`scripts/` | 原批量上架代码。本工具调用其中的页面操作函数；跑批脚本照常可用，但不属于本工具 |
| `tests/toolbox/` | 本工具的测试 |

下面是原 `taobao-autolist` 的说明，跑批相关内容仍然有效。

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

根目录的一条 pytest 命令会收集 `services/task-runner/tests` 和 `sizechart-tool/tests`，默认测试不启动浏览器、不访问网络。`sizechart-tool/requirements.txt` 保留，尺码表工具仍可按自己的 README 单独安装、运行和测试。

全仓 Python 源码须保持 Python 3.9 语法兼容；统一回归在 Python 3.11 下运行。
