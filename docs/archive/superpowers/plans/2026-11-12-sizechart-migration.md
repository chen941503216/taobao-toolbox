# 尺码表 v1.2.0 功能迁移 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 将独立尺码表 v1.2.0 的 OCR、裁切、体重换算和审核编辑功能接入现有工具箱，保留已验证的保存核验和任意合法尺码扩展能力。

**Architecture:** 复用共享 sizechart 处理模块；识别与文件保存继续通过 ToolboxService 后台执行，ReviewDraft 管理当前人工编辑，ReviewWindow 只负责交互与展示。工具箱现有执行引擎、页面驱动、任务身份、预检和审计继续作为唯一运行入口。

**Tech Stack:** Python 3.11、Python 3.9 语法兼容、Tk/ttk、RapidOCR 1.4.4、Pillow、openpyxl、现有 pytest/unittest；不新增运行时依赖。

**Spec:** [迁移设计与范围](../specs/2026-11-12-sizechart-migration-design.md)。同时阅读根 AGENTS.md、docs/toolbox/规划书.md 第三节及真实页面探查记录。

**状态（2026-11-13）：** Task 1–7 功能代码已迁入、通过分阶段及整分支审核；最终全仓 1336 通过、10 跳过、退出码 0。目视验收因取图超时未完成。Task 8 按用户要求留待后续。详见 [尺码表迁移记录](../../toolbox/尺码表迁移记录.md)。

## Global Constraints

- Python 3.11 为统一运行与回归环境；源码保持 Python 3.9 语法兼容。不新增 OCR 引擎或运行时依赖。
- 保留 `uploader/verification.py` 忽略“操作”列的修复，以及提交后新成功证据与回读核验规则。
- 原图不改写；换算只在新 OCR 结果上执行一次；审核变更必须使旧批准和预检失效。
- 当前模板原有标签与追加规则优先；不覆盖为来源的纯数字重排算法。
- 不搬运登录档案、设置、台账、日志、虚拟环境或 EXE；不变更已验证模块登记。
- 本阶段不运行真实上传或提交。真实小样验收使用独立授权清单。
- 每个任务完成后做针对性回归；集成完成运行一次全仓回归。只有出现新变化或失败才重复扩大测试。

## 文件职责与边界

| 文件 | 职责及迁移方式 |
|---|---|
| sizechart-tool/sizechart/ocr_engine.py、table_reconstruct.py | 合并新版关闭短数字方向翻转和原图局部补读 |
| sizechart-tool/sizechart/xls_surgery.py | 保留目标追加算法，合并模板数字标签读取与文本写出 |
| sizechart-tool/sizechart/chart_edit.py | 新增：从来源迁入纯表格删除/恢复函数 |
| sizechart-tool/sizechart/weight_conversion.py | 新增：从来源迁入体重转换纯函数 |
| sizechart-tool/sizechart/image_crop.py | 新增并调整：统一 EXIF 坐标、临时图生命周期 |
| toolbox/gui/recognition.py | 新增：组合校正、裁切、OCR、可选换算；不负责批准或上传 |
| toolbox/gui/review.py | 扩展 ReviewDraft 和审核交互；不整合来源整份 gui/app.py |
| toolbox/gui/service.py | 扩展 OCR 参数、元数据保存、作废/重识别错误处理 |
| toolbox/gui/crop_dialog.py | 迁入来源框选几何与交互，接受后台准备的图像与坐标信息 |
| toolbox/materials/precheck.py | 兼容可选 processing；保留原图 hash 和审核文件指纹 |
| toolbox/gui/app.py | 会话换算开关、审核入口、任务管理缺口 |
| docs/toolbox/使用说明.md、交接-剩余工作.md | 更新新操作、恢复语义和实际验收范围 |

不改写 `toolbox/drivers/real.py` 的提交/回读规则来迎合新功能。只有测试明确证明接口适配必要时，才另列最小变更并审核。

## Task 1：锁定来源与回归基线

**Files:** 新增 `docs/toolbox/尺码表迁移记录.md`；只读来源目录和目标 Git；临时源码快照写入已忽略的 `data/`。

- [x] 检查 PR #1 与当前 HEAD。新建 `codex/sizechart-migration` 分支；基于含已验证 Windows 修复的文件树，保留用户已有变更。
- [x] 对实际迁移的源码、测试、fixture 和模板记录来源相对路径、SHA256、来源 HEAD 与“工作区未提交”状态。不要把“v1.2.0”标签当成完整来源证明。
- [x] 基线证据记录目标 1214/10 和来源 105 的历史结果，实施时各跑一次新基线；测试使用独立新临时目录，不能重用业务目录。
- [x] 固定保留测试：`sizechart-tool/tests/test_append_size_rows.py`、`test_verification_operation_column.py`、现有 `test_gui.py`（特别是取消任务不能重新批准、改名不能激活取消任务），以及 `tests/toolbox/test_size_chart_template.py`、`test_size_chart_template_paths.py`、`test_gui_review.py`、`test_gui_service.py`。
- [x] 将“来源操作列 7 失败”和扩展尺码拒绝记录为合并约束，而非要接受的新行为。提交本任务的来源清单和记录。

通用 Windows 回归命令（每次生成新的临时目录）：

```powershell
$env:PYTHONUTF8 = '1'
$testBase = Join-Path (Get-Location) ('data/sizechart-migration/pytest-' + [guid]::NewGuid().ToString('N'))
.venv/Scripts/python.exe -m pytest -q -rs --basetemp=$testBase
```

## Task 2：合并 OCR 与模板生成

**Files:** 修改上述三个 sizechart 核心文件；迁入来源 `tests/test_ocr_recovery.py`、`tests/fixtures/reported-upright.png`；合并 `sizechart-tool/tests/test_excel.py`，扩充 `test_append_size_rows.py`。

**Interfaces:** 保持 `parse_image(image_path) -> Chart`、`write_surgery(chart, product_name, out_dir, template_path, allow_extra_columns=True)` 的现有签名和返回三元组。

- [x] 先迁入 OCR 真图回归，复现 90 被识别为 06、身高表头/L 漏读；核实 fixture 为测试截图而非含账号信息的业务界面。
- [x] 为纯数字、前导零和数字类型模板标签补测试；保留现有扩展尺码测试。核心行为用例：

```python
def test_new_labels_preserve_text_and_existing_support(tmp_path):
    chart = Chart(["尺寸", "身高"], [
        ["036", "160"], ["3XL", "175"], ["均码", "160-175"],
        ["175/96A", "175"],
    ])
    path, dropped, unmatched = write_surgery(
        chart, "迁移验证", tmp_path, TEMPLATE_PATH)
    assert dropped == unmatched == []
    assert chart_from_file(path).rows == chart.rows
```

- [x] 运行新增用例，确认失败原因是旧 OCR 或模板数字读取缺口；已经通过的现有功能保持为回归保护，不伪造失败。
- [x] 合并 `run_ocr` 和 `recognize_regions`；局部补读只读取真实像素，不从邻行推造值。将来源默认关闭方向分类的假设限制为正向尺码截图，补横表与 EXIF 图片回归。
- [x] 在目标追加算法中改造 `_parse_template`：兼容 shared-string 和 numeric 标签；新增 A 列始终写文本，保持前导零。保留对已有非尺码内容的覆盖保护。特别测试数字模板原型追加行：新增 A 列不能残留 t="n"，必须成为文本；既有 t="s" 标签 XML 尽量不变。文本 036/00 与数值 36/0 不混同，不推断数字显示格式中的前导零。
- [x] 运行 OCR、Excel、追加尺码、操作列和工具箱模板路径测试。全部通过后提交 `feat: migrate size chart OCR and template compatibility`。

## Task 3：统一处理信息与后台识别接口

**Files:** 新增 `sizechart-tool/sizechart/image_crop.py`、`weight_conversion.py`、`toolbox/gui/recognition.py`；修改 `toolbox/gui/service.py`、`toolbox/materials/precheck.py`；新增 `tests/toolbox/test_review_processing.py`，迁入来源换算测试。

**Interfaces:** 新函数 `recognize_chart(screenshot, parser, *, crop_box=None, weight_jin_to_kg=False) -> dict`。返回键为 `chart`、`preview_png`、`source_preview_png`、`image_size`、`processing`；image_size 是 EXIF 校正后原图尺寸，预览可缩小，crop_box 永远用原尺寸坐标。服务继续使用 `submit("ocr", item_id=item_id, force_ocr=True, crop_box=None, weight_jin_to_kg=False)` 这一命令形式，实施时 item_id 必须是当前任务的实际宝贝 ID。OCR 返回保留原有身份、原图 hash、表格、疑点及 approved 字段，并增加上述预览、尺寸与 processing。

- [x] 先写测试：整图/裁切得到不同 parser 输入；source 文件字节不变；EXIF 旋转后坐标一致；越界/零面积/小于 8 像素裁切拒绝；异常时临时图被清理。
- [x] 迁入 `convert_weight_to_kg(chart) -> Chart` 并验证深拷贝、精确小数、区间、异常值原样标红：

```python
def test_conversion_only_changes_fresh_weight():
    source = Chart(["尺寸", "体重", "胸围"],
                   [["S", "100-120", "90"], ["M", "无法识别", "94"]])
    actual = convert_weight_to_kg(source)
    assert actual.rows == [["S", "50-60", "90"], ["M", "无法识别", "94"]]
    assert (1, 1) in actual.suspects
    assert source.rows[0][1] == "100-120"
```

- [x] 实现处理顺序：ImageOps.exif_transpose → crop 边界验证 → 临时 PNG → parser → 可选转换一次 → 返回结果与实际 processing。预览与裁切共用校正后的图；显示缩放不改语义坐标。
- [x] `_recognize` 在处理前后核对原图 hash；只在没有可用旧审核或显式 force_ocr 时调用管线。加载旧审核不应用界面开关，不二次换算。
- [x] 为 `save_reviewed_chart` 增加关键字参数 `processing=None`；为 `save_review` 命令透传。schema_version 继续为 1。旧文件无字段时 processing=None，照常读取；再次保存而未重识别时省略该字段，不把未知处理历史伪装成未换算。存在字段时校验 version=1、严格 bool、整数四元组或 null、图像范围。
- [x] 验证保存前后 hash 保护、JSON 原子替换、整份审核文件指纹、旧预检令牌失效继续有效。测试失败后再实现，定向回归通过后提交。

## Task 4：先修复重识别的状态交接

**Files:** 修改 `toolbox/gui/review.py`、`service.py`；扩展 `tests/toolbox/test_gui_review.py`、`test_gui_service.py`。

**Interfaces:** `ReviewDraft` 增加 `processing: Optional[Dict] = None` 和 `undo_stack`（field(default_factory=list)）；`from_result` 与 `approval_payload` 保留 metadata；沿用 `ocr_generations[item_id]` 和 `revision`。

- [x] 写失败测试证明当前 `reload_current` 提前删除草稿的问题；通过延迟 Future 模拟 OCR 成功、异常、关闭窗口和用户继续编辑。
- [x] 改为两段处理：保留旧 draft/results；请求时记录 item_id、generation、revision；该宝贝识别期间禁用改格、批准及重复发起，允许切换其他宝贝；只有成功且三者仍匹配才接受候选。
- [x] 重识别确认前不改数据；确认后先作废旧批准，等作废成功再请求 OCR。source hash 已变的情况通过服务明确错误分类重新读取；锁/写入失败停止，不清除 invalidate_errors。
- [x] 失败或取消恢复旧显示和撤销栈；已作废批准不恢复。不要通过 `_loaded` 成功时无条件清除错误来解锁批准。
- [x] 成功替换后设置 approved=False、modified=True，清空旧撤销栈，要求再次审核；保存回调只允许批准同一 revision。
- [x] 覆盖两个交错请求 A/B、关闭后返回、切换宝贝后返回、旧审核作废失败、原图被替换、保存期间原图变化。
- [x] 确认 _review_jobs、运行互斥、关闭等待 OCR 线程的现有测试仍通过，提交状态修复。

代表性模型验收：

```python
def test_stale_save_cannot_approve_later_edit():
    draft = ReviewDraft("1234567890123", "original-hash",
                        ["尺寸", "衣长"], [["S", "60"]])
    revision = draft.revision
    draft.set_cell(0, 1, "61")
    assert draft.mark_saved(revision) is False
    assert draft.approved is False
```

## Task 5：指定行列删除和撤销

**Files:** 新增 `sizechart-tool/sizechart/chart_edit.py`；修改 `toolbox/gui/review.py`；迁入纯函数 `test_chart_edit.py`，扩展 `tests/toolbox/test_gui_review.py`。

**Interfaces:** 复用来源 `delete_row(chart, index) -> Deletion`、`delete_column(chart, index) -> Deletion`、`restore_deletion(chart, deletion)`。给 ReviewDraft 增加 `delete_row(index)`、`delete_column(index)`、`undo_delete()`；每次成功编辑调用现有 _changed。

- [x] 先测删除指定行/列及 suspects 索引平移，保留删除后对其他单元格的修正：

```python
def test_undo_keeps_later_cell_edits():
    chart = Chart(["尺寸", "胸围", "衣长"], [["S", "90", "60"], ["M", "94", "62"]])
    deletion = delete_column(chart, 1)
    chart.rows[0][1] = "61"
    restore_deletion(chart, deletion)
    assert chart.rows == [["S", "90", "61"], ["M", "94", "62"]]
```

- [x] 使用来源增量撤销实现，不用整表快照覆盖后来修正。保护尺寸列；允许暂时删空数据行或只剩尺寸列，但审核校验必须拒绝非法草稿。
- [x] 明确选中行/列；删除前确认，取消保持原状。旧“删除末行/末列”入口统一路由到新方法，避免两套栈。
- [x] 普通改格保留栈；新增行/列清空删除栈并提示。切换宝贝时各自栈保留，关闭窗口不持久化未审核编辑。
- [x] 保存、作废和预检行为沿用 Task 4；通过纯函数和 GUI 模型测试后提交。

## Task 6：裁切、体重开关和审核界面接入

**Files:** 新增 `toolbox/gui/crop_dialog.py`；修改 `toolbox/gui/review.py`、`app.py`；新增 `tests/toolbox/test_review_crop.py`、`test_review_weight.py`；迁入源几何测试并适配接口。

**Interfaces:** `open_crop_dialog(parent, preview_png, image_size, initial_box=None, on_apply=None)`；回调传回 EXIF 校正原图坐标或 null。`ReviewWindow(root, service, item_ids, on_saved=None, include_reviewed=False, weight_option_getter=None)` 接收主界面开关的只读 getter（缺省返回 False）。构造时固定本批初次识别取值；显式重识别在 Tk 线程调用 getter 获取最新值，再把布尔值快照传给后台，工作线程不得读取 Tk 变量。

- [x] 先写缩放映射测试：窗口缩放、居中留白、反向拖动、越界夹取均产生同一原图 crop_box；图外拖动与小区域不会触发 OCR。
- [x] 从来源迁入 fit_image/crop_from_drag 的几何方法；适配为后台返回的预览和 image_size，不在 Tk 线程执行 OCR。
- [x] 添加“框选并重新识别”“按当前区域重新识别”“恢复原图并识别”，全部走 Task 4 的候选替换流程。恢复原图仅将 crop_box 设为 null，不修改原文件。
- [x] 在审核入口添加“体重斤→kg（÷2）”。程序启动默认 False、不写 settings；当前识别批次固定取值，旧审核加载显示实际元数据而非套用当前开关。
- [x] 标明“体重已换算为 kg，手工修改请填 kg”；异常值仍标红；切换开关只改变下次请求，不修改任何 draft。
- [x] 移除导致 Windows 审核窗口缺少原生最小化/最大化的约束，保留非模态窗口和关闭生命周期；宽表横向滚动、长表纵向滚动、缩放后编辑内容保持。
- [x] 替换审核页写死的“模拟模式”提示为离线审核说明，并明确当前关联的模拟/真实运行模式，避免在真实模式显示误导标识。
- [x] 做服务/GUI 联合测试：换算后保存→关闭→重开→模板生成仍为 50–60；重识别再从原图换算，不能变成 25–30。通过后提交。

## Task 7：复用任务管理并完成离线验收

**Files:** 修改 `toolbox/gui/app.py`、`review.py`；扩展 `tests/toolbox/test_gui_service.py`、`test_gui_controls.py`、`test_gui_smoke.py`；更新使用说明、迁移记录及交接文档。

- [x] 盘点现有多选和 delete 命令；已有行为通过即可，不重新开发另一套任务列表。
- [x] 补“全选”“清空任务”“审核页删除当前任务”中缺少的入口；均显示影响数量并确认，调用现有 delete 服务。取消时任务和文件原样保留。
- [x] 保留未解决提交意图禁止删除、归档历史保留、原图/输出文件不删除的测试；完成中的 OCR 返回不能重新插入已删除任务。
- [x] 商品显示标题可用文件名建议，但宝贝 ID 校验和素材目录绑定保持不变；禁止退回独立工具的标题模糊匹配上传路径。
- [x] 执行完整模拟链路：导入→识别→裁切→换算→行列删除/撤销→审核→预检→模拟运行→重开读取审核数据。补充失败/取消/源图变化案例。
- [x] 全仓 pytest 通过并记录退出码；说明跳过用例和警告，不追求旧数量一字不差。
- [ ] Windows 目视检查六页和审核弹窗：最小化/最大化/还原、窄窗口、长宽表、可疑格提示、中文路径；记录实际屏幕与缩放。取图失败时只记录阻塞，不标通过。
- [x] 独立代码审核；更新文档中“迁入/已测试/已线上验证”三类状态；代码已本地提交；草稿 PR 链接与远程状态以本轮交付消息为准。

## Task 8：真实小样与统一打包的后续交付

此任务是后续验收门槛，M1–M4 可在没有店铺的情况下完成。

- [ ] 提交明确的真实小样清单：店铺、宝贝 ID、类目、原图、人工确认表格、是否需要换算、演练/提交模式。先复用已验证类目，再覆盖数字尺码和扩展尺码；实际操作按用户授权范围执行。
- [ ] 每个样本先离线审核和预检，再演练；提交前逐格核对，单次提交后重新打开回读。任何异常保留证据并按原安全规则中止。
- [ ] 合格后记录具体验证范围；不能因一个样本成功而登记所有类目或所有尺码已验证。
- [ ] 统一工具箱打包另写发布计划：从来源 spec 复用 PyInstaller 资源收集方法，打包 toolbox 入口、嵌入 sizechart 包与两份必要模板、OCR 模型、Tk/Playwright 资源。
- [ ] 打包必须显式包含 `toolbox/drivers/verified_modules.json`，并处理 `toolbox/compat.py` 引入的 services/task-runner、services/security、packages/contracts/python 与 sizechart-tool。特别包含运行时被 read_text+compile 的 `scripts/preupload.py`，不能只依赖静态导入扫描。
- [ ] 使用工具箱自己的版本、数据目录和公共运行锁；不搬来源 DATA_DIR=源码根目录 的分支，不打入账号会话，不混入业务日志。
- [ ] 离线成品自检只使用本地假页面和合成素材；测试中文路径、无 Python 环境启动、资源定位、正常退出、升级前后审核/历史数据保留。生产发布还须完成真实小样验收。

## 并行安排、审核与回退

Task 2 的 OCR 和模板合并可以分给不同代理，避免同时修改同一文件。Task 3 的纯函数和 Task 5 的表格编辑可以并行准备；service.py/review.py 的集成按 Task 3→4→5→6 顺序执行。Task 7 负责统一验收，不能只汇总子任务口头通过。

回退按独立代码提交进行；不删除审核 JSON、原图、台账、预传记录或运行报告。schema_version=1 的可选 processing 字段保证旧数据仍可读取，但旧程序不了解新功能；发布回退必须保留已经人工审核的数值，不能重新换算。
