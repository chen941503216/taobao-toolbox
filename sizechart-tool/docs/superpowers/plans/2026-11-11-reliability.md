# 尺码表工具可靠性与简化实施计划

**Goal:** 保留本地识别、人工审核和官方模板兼容，让修正不丢失、上传不误报完成，所有入口共用生成规则。

**Architecture:** Task 保存唯一 Chart 与审核状态；单个常驻工作线程执行任务，所有 Playwright 对象在此线程使用。上传返回结构化结果；手动保存后显式检查成功再继续。XML 手术是唯一序列化实现。

**Tech Stack:** Python 3.11、Tkinter、RapidOCR、Playwright、标准库 unittest；不增加运行依赖。

**Spec:** 本聊天中已确认的七项审计建议，用户已授权全部落地。直接在当前干净工作目录修改，保留可审阅 diff，不提交或发布。

## Tasks

- [x] 1. 隔离 tests 内真实后台/GUI 实验到 manual_checks；保留明确入口，默认 unittest discovery 不触发外部操作。补横竖表与短表质检回归，修复 S/M/L 与逐格校验门槛。
- [x] 2. 用内存/临时输出写回归，统一 excel_writer.write_chart 到 write_surgery；校验字段、尺码唯一性与模板兼容；修正固定模板重复体重占位；验证三个 XML 以外条目不变。
- [x] 3. 上传返回 UploadResult(message, saved, page, path)；confirm_saved(result) 验证保存并返回结果，失败抛 UploadError；dry-run 不标 saved。验证填表、保存、候选唯一性，清理函数保留待保存页。
- [x] 4. GUI Task 为唯一数据源，关闭审核保留修正，修改撤销批准，重试按失败阶段恢复。一个常驻队列工作线程串行处理，手动上传等待“检查保存并继续”，停止保留待保存结果。
- [x] 5. 更新 README/使用说明/测试说明，运行全部离线回归与语法检查，独立审查最终 diff 并修复重要发现。

## Verification

每项先写失败用例并运行，再实现最小修复并重跑相应用例。默认命令 `.venv\Scripts\python.exe -B -m unittest discover -s tests -v`。
用例覆盖：审核关闭/重试/取消；两次上传批次线程归属；手动暂停/停止/保存未成功；零/一/多候选；乱序字段/重复项/模板外尺码/区间与小数/模板结构保真；S/M/L 横表和短表非法数值。
真实千牛验收不在本轮自动执行范围，不能将假页面通过报告为平台实测成功。

## Results (2026-11-11)

- 完整 unittest：42 项通过；读取官方模板时 openpyxl 提示其缺少默认样式，这是保留原始模板结构的已知提示。
- `manual_checks/check_gui_offline.py`：真实 Tk 审核控件 → XML 文件 → 模拟上传保存通过，未改用户设置。
- `manual_checks/check_verification_dom.py`：全新无登录态 headless Edge，本地 HTML、网络请求全部拦截，7 项真实 DOM/保存提示检查通过。
- 31 个 Python 文件语法检查通过，git diff --check 通过。
- 独立审查发现的失败阶段残留、取消任务复活、队列结果晚到覆盖修改已补失败回归并修复；最终审查无阻断项。
- 保留阶段耗时日志，以后再根据实际批量数据评估等待优化；不声称本轮获得可量化的线上提速。
