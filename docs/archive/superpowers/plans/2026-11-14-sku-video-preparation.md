# SKU 图与主图视频：离线准备 Implementation Plan

> **For agentic workers:** 使用 subagent-driven-development 执行独立任务；所有页面探查由主代理串行处理，禁止并行操作店铺。

**Goal:** 完成 SKU 图的精确素材映射与预传复用、视频的本地素材适配和上传身份凭据，为后续真实替换接入提供可测试基础。

**Architecture:** 复用现有 ImagePreuploader 和视频解析函数。新增准备能力与 RealDriver 的已实现模块集合分开，准备完成不等于编辑页可用。SKU 按原始颜色名映射；视频用工具箱短名与内容指纹，不伪造原采集流程的来源 URL。

**Tech Stack:** Python 3.11、Python 3.9 兼容语法、现有 pytest/Pillow/Playwright；不新增依赖。

**Spec:** 用户 2026-11-14 要求开始接入 SKU 图和主图视频；总体要求为复用上传、确认 SKU 覆盖行为、补齐视频删除、接入统一提交和回读。本文只执行已知且不依赖新页面选择器的准备阶段，完整功能还受下面的页面证据条件约束。

## Global Constraints

- 不调用原 SkuFiller.run、原新品发布 runner 或 scripts/preupload_video.run/main；不修改规格、价格、库存。
- 台账和暂存沿用工具箱独立目录；不读写 scripts/*.jsonl。
- 本阶段保持 RealDriver.implemented_modules、IMAGE_MODULES、逐品确认白名单、验证登记不变；SKU 和视频仍显示尚未接入。
- 不按标题、数量或“有图”推断替换成功；未知文件键、缺 contentId 不产生成功身份。
- 源素材保持原样；同名不同内容、源文件变动均停止。
- 2026-11-14 用户已授权“大写小Q”1099824357325 不提交探查，并在原目录提供白色 SKU 图与视频，两者本地校验通过。Windows 现场探查被控制通道阻断，后续页面事实和 Mac 接续以 [最新交接](../../toolbox/交接-Mac-SKU与视频探查-2026-11-14.md) 为准。

## Task 1: SKU 精确映射和图片预传复用

**Files:** 修改 `toolbox/drivers/image_adapter.py`、`toolbox/drivers/preupload_adapter.py`；新增 `tests/toolbox/test_sku_preparation.py`。

**Interfaces:** `validate_image_names(item_id, 'sku_images', material)` 返回按 material.files 排列的原 image_name(info, 'sku', index) 名称；`ImagePreuploader.prepare(page, item_id, {'sku_images': material})` 返回有序 keys。另用准备专属模块集合，不能扩充编辑页 IMAGE_MODULES。

- [x] RED：复用现有假素材中心页面，验证 SKU 真 JPEG 的预传/续传、中文颜色顺序、错误颜色/重复名称/PNG/错误模块状态开页前拒绝、search-only 身份仍为 None。
- [x] 实现：payload.colors 必须为等长非空字符串列表，每项精确等于对应文件 stem，不做 strip、前缀清理或子串匹配；拒绝 casefold 重复。确认指纹与当前文件匹配；校验 JPEG 内容、完整可读性和名称上限后，才调用原上传器。原四模块路径保持兼容。
- [x] GREEN：`.venv/Scripts/python.exe -m pytest -q tests/toolbox/test_sku_preparation.py tests/toolbox/test_preupload_adapter.py tests/toolbox/test_image_adapter.py`；不打开浏览器。
- [x] 检查：RealDriver 仍拒绝 sku_images，新增能力只存在于准备层；未知 key 必须显式保留。

## Task 2: 视频本地适配与上传凭据

**Files:** 新增 `toolbox/drivers/video_material.py`、`tests/toolbox/test_video_material.py`。

**Interfaces:**

```python
prepare_video_material(task, material)
# -> {item_id, source: Path, name, fingerprint, md5, size, metadata}

video_upload_record(prepared, response)
# -> {type: 'video', status: 'ok', via: 'upload_response', item_id,
#     name, fingerprint, md5, size, contentId}
```

- [x] RED：复用 `tests.toolbox.test_materials.video` 创建有效 MP4，验证无需商品信息.json；修改素材/伪造预检短名或字段/错误路径/损坏视频均拒绝；`ok=True` 但无 contentId、search-only 回执不得形成成功记录。
- [x] 实现：绑定 task.material_dir/视频.mp4，复用 precheck_module 的真实解析和短名，校验当前指纹与预检一致；MD5 计算后再次检查源文件身份。上传凭据仅接受明确成功且有非空合法 contentId 的上传回执，拒绝无身份结果，不将旧台账的搜索命中升级为成功。
- [x] GREEN：`.venv/Scripts/python.exe -m pytest -q tests/toolbox/test_video_material.py tests/toolbox/test_materials.py`。
- [x] 本阶段不写视频台账、不调用页面、不改 legacy.fill_video；凭据生成是后续独立预传台账的输入。

## 后续接入必须取得的证据

1. **SKU：**页面精确颜色与唯一主图入口的对应关系；已有图时新图覆盖、追加或无效；主图与上身图区分；弹窗内及主表单完整文件键；取消是否保留原内容。现有 `has_text=color` 和 img 数量成功判据不能沿用为身份核对。
2. **视频：**已存在视频的删除菜单、确认框及副作用范围；选择器条目、上传 contentId、回填和重开编辑页之间的可验证身份对应。标题相同或视频数量为 1 均不足以证明身份。
3. **保持范围：**仅处理有素材的 SKU 颜色，其余颜色保留；视频一个素材对应一个目标视频。视频类型沿用什么值须依据页面现状和用户要求明确，不猜默认值。
4. **顺序：**核对店铺及目标 → 留底 → 素材全部准备成功 → 仅处理目标区域 → 逐模块核对 → 所有模块最终复核 → 逐品人工确认 → 提交一次 → 回读。任何提交前异常不提交。

取得上述证据后，再形成具体页面适配任务和选择器测试，接入 RealDriver 的 read_current/delete/add/verify/readback。不得用离线假页面或只完成预传来宣布 SKU/视频已经可真实运行。

## 阶段验收

- [x] 两项准备任务完成；相关测试通过；独立审核。
- [x] 全仓 `.venv/Scripts/python.exe -m pytest -q` 退出码 0；系统临时目录受限时使用工作区新建临时目录。
- [x] 文档列明阶段成果和页面探查阻塞，不更改已验证登记，不提交用户素材、运行记录或登录信息。

## 阶段一完成记录（2026-11-14）

- SKU 准备新增 34 项回归，相关测试 90 passed / 1 skipped；视频准备新增 54 项回归，相关测试 84 passed / 2 skipped。均已先观察 RED 再实现 GREEN。
- 独立审核未发现必须修正项，新增用例独立复跑 88 passed。
- Windows / Python 3.11 全仓 1508 passed、10 skipped、28 个既有模板样式警告，209.68 秒，退出码 0。日志保留于本地 data/sku-video-full-1.log。
- 三个变动业务文件通过 Python 3.9 AST 语法检查。
- 本次未访问真实店铺、修改用户素材或台账。编辑页覆盖/删除、身份回读与完整功能接入仍待上述页面探查条件，不能将准备阶段完成视为 SKU/视频已可运行。
