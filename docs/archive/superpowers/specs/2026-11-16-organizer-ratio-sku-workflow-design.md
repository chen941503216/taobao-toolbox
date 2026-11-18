# 本地 Web 素材整理台 · 按尺寸特征归位与人工给名 SKU 点选匹配设计说明

- **日期**：2026-11-16
- **分支**：`codex/organizer-ratio-sku-workflow`
- **适用范围**：`toolbox/materials/precheck.py`、`toolbox/organizer/workspace.py`、`toolbox/organizer/server.py`、`toolbox/organizer/static/{index.html,app.js,app.css}` 及回归测试 `tests/toolbox/test_organizer_designer_workflow.py`、`tests/toolbox/test_pack_d_organizer_server.py`、`tests/toolbox/organizer_dom.cjs`

---

## 一、背景与痛点

实际美工交付包中，子目录命名和结构因项目而异：
- 美工产出的主图与长图可能混装在同一个子目录（如 `商品图/` 中同时包含 `1.jpg`～`5.jpg` 的 `1:1`、`1920-1.jpg`～`1920-5.jpg` 的 `3:4` 以及 `2160.jpg` 的 `2:3` 长图）；
- 详情目录可能命名为 `详情/` 或 `详情页/` 而非 `详情图/`，且其中单张切图可能恰好是 `3:4`（如 `750×1000`）；
- 款根目录与参考子目录（如 `高清/`）往往保留大量给美工的原始图、链接截图 PNG 与 CAD 尺码图，不应再将款标为「需处理」或被当成主图误归档；
- 美工包通常不包含 `SKU图/`，必须先由人工输入/核对本店 SKU 名称建槽，再从上方主图或同比例备选图中点选或拖入复制匹配。

## 二、核心设计规则（方案 A：标准槽位落盘 + 款内尺寸特征候选池）

1. **目录别名兼容（`toolbox/materials/precheck.py`）**：
   - `_FOLDERS["detail"]` 扩展为 `("详情图", "详情", "详情页")`，既有 `详情/`、`详情页/` 原地直接进入预检与排序；新建详情目录时默认仍用第一位的 `详情图`。
2. **全目录尺寸特征扫描（`candidate_pool`）**：
   - 扫描款内非隐藏、未进入正式模块目录的普通图片（深度 `<= 3`，全部经 `checked_path` 校验）。
   - **同宽详情候选组（`detail_groups`）**：非根子目录内可读图片 `>= 4` 张、全部宽度相同、存在 `>= 2` 种不同高度且超过 `30%` 切片不属于 `1:1`、`3:4`、`2:3` 标准比例时，整组保留顺序识别为详情切片组，不拆散其中的 `3:4` 单张切图。
   - **比例备选池**：其余图片按宽高比与长图命名规则（`2160`、含 `长图`/`竖图`）归入 `long_image`、`images_11`、`images_34` 池；不符合主图/长图比例的原片（`9:16`、截图等）归入折叠的 `other` 参考池，不触发错误或「需处理」状态。
3. **无歧义一键自动归位 + 点选入槽**：
   - `place_candidates` 将指定未占用图片归入 `images_11`、`images_34`、`long_image` 或 `detail`（PNG/WebP 或带旋转 EXIF 的 JPG 自动转白底真 JPG 并保留原件于 `.originals/`）。
   - `auto_organize_item` 与 `batch_auto_organize` 仅填充当前 `no_material` 模块：
     - `detail` 仅有 1 组 `detail_groups` 时整组归位；
     - `images_11` / `images_34` 当合格图 `1～5` 张时直接归位，若超 `5` 张则仅当存在唯一一个含 `1～5` 张的子目录时采用该子目录，否则保留在备选池由人工点选；
     - `long_image` 优先采用唯一 `2160`/长图命名且符合 `2:3` 比例的图，其次唯一 `2:3` 图或同源子目录唯一 `2:3` 图。
4. **SKU「先由人工给到名称，再从上面选图匹配」**：
   - 绝不从文件名猜 SKU 颜色名。
   - 新增 `.sku_targets.json` 保存人工输入或管理的本款 SKU 名称列表（通过 `save_sku_targets` 支持增删、同图改名迁移、移除色槽备份）；若存在则以 `.sku_targets.json` 为本款有效色槽列表，否则回退商品索引缓存颜色。
   - `apply_sku_mapping(..., copy_sources=True)` 支持从款内任意主图或备选图**复制**生成 `SKU图/<颜色名>.jpg`（保留源图不动、允许多个颜色共用同一张源图、覆盖同色旧图先入 `.originals/`）。
   - 前端色槽点选激活后，点击上方任意 `1:1` / `3:4` 主图或备选图上的 `配【颜色】` 或拖入色槽即完成复制并自动跳到下一缺图色槽。
5. **尺码表就近提取与批量唯一款号绑 ID**：
   - 当存在正式详情切片时，`scan_size_chart_candidates` 仅扫描详情图（跳过根目录大图与 CAD 截图）；详情卡片新增一键 `设尺码`（整图提取 `尺码表.png`）。
   - `batch_bind_catalog` 仅在未绑目录的款号/词组在商品索引中**唯一命中 1 个可用宝贝 ID** 时自动绑定，零命中或多重命中安全跳过。
