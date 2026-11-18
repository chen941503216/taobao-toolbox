# 阶段 7 · 任务包 E 与 A 交付说明

日期：2026-11-15。分支：`codex/sku-generalize-winbundle`。版本：`0.7.0`。

本次完成 SKU 带图属性泛化、可读差异诊断、统一版本与离线环境体检、Windows 绿色包工程和阶段 7 文档收敛。没有连接真实店铺或启动浏览器，没有改动 `scripts/` 或 `toolbox/drivers/verified_modules.json`。不执行 commit、推送或 PR，保留文件变更供审核。

## 1. SKU 属性与守卫

`toolbox/drivers/sku_adapter.py` 增加 `SALE_PROP_RE`、`resolve_color_prop`、`explain_model_diff`，`model_colors` / `check_model` 支持锁定 `prop_name`。

- 每行必须是非空已知 SKU 结构，销售属性名称符合 `^p-[1-9][0-9]*$`、行内唯一且各行集合一致。先选唯一带 `img`/`pix` 键属性，多个带图属性立即中止。
- 全空槽使用真实带图编辑行的精确名称集合唯一匹配属性；有歧义、不匹配、非法属性都拒绝。没有 DOM 提示时仅保留原 `p-1627207` 兼容回退，不猜其他属性。
- 普通行先读取页面行；非默认全空槽抽屉商品在只读识别时打开规格抽屉取证并取消，核对主模型/输入未变。操作准备重新打开抽屉，交叉核对模型与图片槽，将 `color_prop` 写入快照并全程锁定。旧快照缺省按模型解析。
- `主色(必选)` 精确输入框优先且不触发回退选择器；仅精确输入框不存在时回退到行内唯一可见文本输入，排除备注与其他类型，图片/空槽节点仍须唯一。
- 只允许目标图片及与源素材严格一致的尺寸元数据改变；SKU ID、规格、价格、库存、独立搜索主图、其他颜色及原字段保护保留，抽屉新增元数据沿用原严格许可。

`check_model` 仍抛 `DriverError` 并保留原消息主干前缀，追加最多三条行级字段说明；`details` 含 `module=sku_images` 与 `diffs`，每条包括 `row_index`（从 1 开始）、`sku_id`、`spec_label`、`kind`、`field`、`before`、`after`、`summary`。凭证字段遮蔽、URL 用户信息/查询/片段清洗后再裁剪，公开图片键可保留。

## 2. 差异留证与版本

RealDriver 原异常映射保留同一 DriverError 实例，结构化属性随错误传至引擎。引擎在提交前故障和提交后回读故障中，将脱敏详情原子写入：

```text
runs/<run_id>/diagnostics/<item_id>_sku_diff.json
```

多次失败保留先前证据，事件日志记录 `sku_diff` 可读摘要与路径；留证失败仅记提示，不覆盖原失败判定。诊断导出只收指定数字 ID 的 SKU JSON，重新脱敏后纳入 ZIP，不递归复制任意文件，路径沿用 `checked_path` 拒绝符号/硬链接。

`toolbox/version.py` 为唯一应用版本来源；包导出 `__version__`、CLI `--version`、GUI 设置页及诊断 `manifest.json.toolbox_version` 一致为 `0.7.0`。

## 3. 离线运行环境自检

`toolbox/core/env_check.py` 提供 `collect_env_checks`、`format_env_report` 和模块入口；服务新增只读 `env_check`，GUI 在工作线程采集并在设置页显示。CLI 也支持 `python -m toolbox env-check`。

检查 Python（最低 3.9，推荐 3.11）、Tk/Pillow/openpyxl/Playwright/RapidOCR 导入、本地 det/rec/cls ONNX 权重、系统 Edge/Chrome、数据与单实例锁父目录权限及链接风险。不会创建数据、获取锁、启动浏览器、运行推理或下载权重。macOS 内置 `/tmp` 锁父目录仅按系统固定别名映射 `/private/tmp`，用户数据路径不放行链接。

`error` 返回非零，`warn` 返回 0。千牛图片空间根目录的「自动上架」文件夹为逐店人工清单，离线体检不伪称已经验证远程目录、账号或登录有效。

## 4. Windows 绿色包

新增 `toolbox/bundle_manifest.py`、`tools/build_windows_bundle.ps1`、`环境自检.bat`，升级 `启动工具箱.bat`；没有新增第三方依赖。

白名单限定工具源码目录、旧页面依赖、两份使用/规划文档、README/CHANGELOG 和两个批处理入口。递归排除开发环境、Git、测试、缓存、数据库及 sidecar、JSONL、设置、登录档案、顺序清单和原件备份，拒绝所有源码/运行时符号链接和硬链接。运行时只取独立 Python 核心目录与所选 site-packages，剔除 pytest/pip 等纯构建工具和 direct_url 元数据。

`BUILD_INFO.json` 记录版本、Python 3.11、构建时间和所有发布文件 SHA-256。`verify_bundle_directory` 校验核心模块、前端三件资源、两份尺码模板、入口、Tk/Tcl、本地 OCR 模型与运行时文件齐全，核对哈希且零黑名单资产。源码白名单收集、复制后清单与包内 Python 自检都通过才报告成功，不覆盖历史目录或 ZIP。

在 Windows 准备带 Tk 的独立 Python 3.11 x64（不是 `.venv`），根虚拟环境安装根 `requirements.txt` 后：

```powershell
powershell -ExecutionPolicy Bypass -File tools/build_windows_bundle.ps1 -PythonDir C:\Python311 -Version 0.7.0 -Zip
```

- `-OutputDir` 默认根 `dist`，产物 `taobao-toolbox-win64-v0.7.0`；已忽略 `dist/`，不混入源码审核。
- `-SitePackagesDir` 可显式指定已安装运行依赖目录；默认用根 `.venv\Lib\site-packages`，不存在则取 PythonDir 的 site-packages。
- `-EmbedZip` 支持本地 Python 3.11 x64 Embeddable ZIP，路径安全检查后叠加并修正 `python311._pth`：标准库、site-packages、应用根和 `import site`。仍需完整 PythonDir 提供 Tk/Tcl 与标准库；不联网自动补依赖。
- `-Zip` 可生成同名 ZIP。脚本验证包内 Python 3.11 x64，离线自检、完整性校验失败均返回失败。
- 两个 BAT 采用 UTF-8 中文输出，优先内置 Python，回退开发 `.venv`。GUI 启动前自检，缺环境/自检失败打印排障提示并暂停；使用 `-B` 防止启动生成缓存污染安装包。

收包同事解压后双击启动；更新时退出全部实例，将新版放新目录，保留 `%LOCALAPPDATA%\taobao-toolbox` 的各店任务、浏览器档案和台账。不要分发开发机数据目录。

本机是 macOS，未生成或声称验证 Windows 原生发行包；PowerShell 5.1 实际执行、Tcl/Tk DLL、ONNX 推理、解压中文路径和无 Python 机器双击启动仍须 Windows 实机按此流程验收。离线使用模拟运行时文件验证打包流程，不冒充可运行 Windows 二进制。

## 5. 文档收敛

新增 [CHANGELOG](../../../CHANGELOG.md)，按日期归档全部阶段 7 能力、SKU/视频、尺寸/空槽及主图修复、尺码迁入和拆仓记录，保留专题证据链接。[README](../../../README.md) 顶部更新版本总览和六步流程，下半部原新品命令行跑批及开发环境说明逐字保留。[使用说明](../../toolbox/使用说明.md) 完整覆盖多店、整理台、审核、挂机、通知、画报、诊断与自检。[交接](../../toolbox/交接-剩余工作.md) 区分已完成代码、真正实机/实店待办及后续包 F。

真实保存验证登记仍仅商品尺寸表 1 链接、1 类目；其他模块已有运行授权但真实保存回读登记待实测。本次没有扩大验证范围。演练仍可能上传并留下平台草稿。

## 6. 离线验收

专项回归命令：

```bash
.venv/bin/python -m pytest -q tests/toolbox/test_pack_e_sku_generalize.py tests/toolbox/test_pack_e_env_and_bundle.py
.venv/bin/python -m pytest -q
```

测试覆盖动态带图/全空槽属性、非法及歧义模型、DOM 优先/回退、普通/抽屉替换及空槽确认、价格/库存/ID/非目标图/pix/新增字段差异、RealDriver 错误传播和引擎留证入 ZIP；环境正常/缺浏览器/依赖/模型/权限/符号链接；白名单污染、硬/符号链接、资源缺失、哈希篡改、ZIP 路径穿越、Embeddable 路径修正及构建异常清理；四份文档相对链接与原 README 下半部摘要。

本机实测（macOS，根 `.venv` Python 3.11.16）：

| 检查 | 结果 |
|---|---|
| 包 E 新增专项套件 | **119 passed，退出码 0** |
| `.venv/bin/python -m pytest -q` | **2173 passed, 23 skipped, 28 warnings，19.14s，退出码 0** |
| 全仓 Python 3.9 AST | **236 个源文件通过，退出码 0** |
| `git diff --check` | **退出码 0**；新文件另行做同等空白检查 |
| 禁止改动路径 | `git diff --exit-code -- scripts/ toolbox/drivers/verified_modules.json` **退出码 0** |
| 文档相对链接、README 原下半部摘要 | 新增离线测试通过 |

23 项跳过与 28 条模板样式警告均为既有环境状态；新增专项套件无跳过，没有删除或放宽已有断言。默认测试没有启动浏览器或外网。Python 3.9 AST 证明语法兼容，执行回归使用 Python 3.11。

AST 可复现检查（包含已跟踪与未忽略的新源码）：

```python
import ast
import subprocess
import tokenize
from pathlib import Path

paths = subprocess.check_output([
    "git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"
]).decode().split("\0")
files = sorted({p for p in paths if p.endswith(".py") and Path(p).is_file()})
for path in files:
    with tokenize.open(path) as stream:
        ast.parse(stream.read(), filename=path, feature_version=(3, 9))
print(len(files), "passed")
```

另行实际执行 CLI 版本、当前仓库白名单收集和离线体检。版本输出 `0.7.0`，白名单收集成功；体检中 Python、依赖/三份本地模型、系统 Chrome 通过，但本机默认数据目录父级 `/Users/chenxiangyu/.local/share` 不可写，因此按设计返回 **1** 并显示权限指引。没有借此宣称本机具备真实运行条件，也没有修改数据目录权限或访问店铺。当前环境未安装 PowerShell，脚本只完成离线契约、模拟运行时构建与安全回归，Windows 原生执行边界见第 4 节。

交付文件均为源码、脚本、测试、用户文档和本文，无临时构建目录或业务数据；未执行 Git 提交。
