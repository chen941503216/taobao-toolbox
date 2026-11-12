# Windows 首轮验证记录（2026-11-12）

## 环境与结果

- Windows，本地中文仓库路径；Python 3.11.15（uv 管理），Tk 8.6。
- 已在仓库创建 `.venv`，安装根 `requirements.txt`；`pip check` 退出码 0。
- RapidOCR 1.4.4 可以导入并创建 `RapidOCR()` 实例；尚未用真实尺码表图片检查识别质量。
- 全仓回归：**1214 passed、10 skipped、19 warnings，退出码 0**，耗时 68.50 秒。
- 19 条警告来自官方模板缺少默认样式，openpyxl 使用默认样式。
- 10 项跳过：3 项旧冒号目录测试（Windows 文件名不支持冒号）；7 项符号链接测试（本机 WinError 1314，无创建符号链接权限）。这些路径仍需在支持的环境验证。
- Windows 跨进程锁测试通过，包括持有者信息、正常释放、崩溃回收、阻止第二进程。
- 真实 Tk 冒烟测试通过：构建界面，切换六个页面，检查提示显示，安全退出。
- `启动工具箱.bat` 退出码 0；桌面窗口清单确认出现「淘宝链接优化工具 · 模拟模式」。
- 默认路径解析正确：数据位于 `%LOCALAPPDATA%\taobao-toolbox`，运行锁位于 `%PUBLIC%\taobao-toolbox\run.lock`。锁测试使用临时目录，尚未验证普通用户运行时对公共锁目录的权限。
- 未连接真实店铺，未执行上传、演练或提交；没有修改模块验证登记。

## 发现与修复

1. `py -0p` 能列出 uv 管理的 Python 3.11，但本机 `py -3.11` 不能选中它。用列出的完整解释器路径执行 `-m venv .venv` 完成环境创建。
2. pytest 默认临时目录 `%TEMP%\pytest-of-YYMY` 权限不足。改用仓库 `data/windows-validation/` 下独立的新目录，无需改系统权限。
3. 原共享页面执行器的素材清单、扫描器和发布器只读含冒号的旧目录，无法读取 Windows 使用的 `主图1x1`、`主图3x4`。增加共用目录选择函数，同时兼容旧名称；两套同类目录同时存在时拒绝猜选。
4. 测试中的路径分隔符断言改为 Path 比较；锁测试对子进程明确使用 UTF-8。
5. 符号链接测试仅在 WinError 1314 时报告跳过，其他错误继续失败；直接 scripts 路径保护测试独立保留执行。

针对性回归：193 passed、10 skipped。已观察到素材清单、扫描计数、发布器图片列表的修复前失败，再验证修复后通过。独立代码审核未发现阻塞问题。

本次未证明整个旧命令行跑批链路都兼容 Windows：原采集脚本和 pipeline.py 仍有旧目录名硬编码。页面操作、搜索等待、提交节奏未改变。

## 可复现命令

在仓库根目录 PowerShell 中，使用已准备的虚拟环境：

```powershell
$env:PYTHONUTF8 = '1'
.venv\Scripts\python.exe -m pip check
$testBase = Join-Path (Get-Location) ('data\windows-validation\pytest-' + [guid]::NewGuid().ToString('N'))
.venv\Scripts\python.exe -m pytest -q -rs --basetemp=$testBase
```

使用独立的新目录是因为 pytest 会清理指定的 basetemp；不要指向已有业务数据。完整本地日志在 `data/windows-validation/pytest-full.log`，该目录已被 Git 忽略。

## 仍待完成

- **界面目视检查未完成。** 当前屏幕 2560×1440，取图第一次返回「Computer Use app approval timed out」，重新获取窗口后返回「FrameArrived timed out: timed out waiting on channel」。不能据此宣称排版合格，也没有通过鼠标完成模拟任务流程。
- 高分屏、缩放、小窗口排版，以及普通用户的公共锁目录权限。
- 原交接中的自启 Edge、真实界面流程、四个图片模块真实提交、SKU 图/视频、打包与试点仍待完成。
