# taobao-toolbox v0.7.8 · 淘宝链接优化工具

Web 主流程为 **① 准备素材 → ② 检查并选择方案 → ③ 运行与验收**。第②步点「检查素材」，确认本次范围与模块后开跑。

v0.7.8 源码与分发清单已就绪，待用户在 Windows Python 3.11 x64 实机打包。Studio v2 在同一个本地浏览器标签页提供主控台与素材整理台。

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
| 环境自检与 Windows 绿色包 | 离线体检、白名单脚本、包完整性门禁 | v0.7.8 待 Windows 实机打包、桌面启动与实店验收 |

[verified_modules.json](toolbox/drivers/verified_modules.json) 当前仅登记商品尺寸表。运行授权不等于真实验证；其他模块不能凭代码测试或演练登记通过。演练也会预传素材并可能留下平台草稿。

## 启动与构建

Windows 使用绿色目录内的 [启动工具箱.bat](启动工具箱.bat)，优先内置 Python，回退开发 `.venv`。先运行离线体检；缺依赖、模型、浏览器或权限时显示中文指引。多店须逐店人工确认图片空间根目录有「自动上架」文件夹。双击 [环境自检.bat](环境自检.bat) 可截图排障。

macOS/开发环境：

```bash
.venv/bin/python -m toolbox.gui
.venv/bin/python -m toolbox.gui --classic
.venv/bin/python -m toolbox.core.env_check
.venv/bin/python -m toolbox --version
```

默认启动本机守护小窗，并在浏览器打开 **Web 主控台**。从顶栏切换到 **整理台**，整理完成后点「完成整理，同步到桌面」，再返回主控台核对方案与预检。两页共用一个环回端口。程序记住上次模式，启动后请核对横幅与店铺。真实批次等待只读自检或逐品确认时，刷新页面可恢复同一确认窗。守护小窗提供「切换为经典桌面窗口（备用）」和「安全退出」。也可使用 `--classic` 或 `TOOLBOX_GUI_CLASSIC=1` 启动经典窗口，`--no-browser` 启动时省略自动打开浏览器。

维护者在 Windows 使用带 Tk 的独立 Python 3.11 x64 及已安装根依赖的环境，构建免安装目录：

```powershell
powershell -ExecutionPolicy Bypass -File tools/build_windows_bundle.ps1 -PythonDir C:\Python311 -Version 0.7.8 -Zip
```

默认从根 `.venv\Lib\site-packages` 取运行依赖；可指定 `-SitePackagesDir`。`-EmbedZip` 可叠加本地 3.11 x64 Embeddable ZIP，仍需完整 PythonDir 提供 Tk/标准库。没有网络下载或自动安装步骤。输出默认 `dist/taobao-toolbox-win64-v0.7.8/`，拒绝覆盖旧产物；自校验通过才交付。详细交付记录位于源码仓库的归档说明。

## 文档导航

- 绿色包随附文档：[完整使用说明](docs/toolbox/使用说明.md)、[v3 规划](docs/toolbox/规划书-v3.md)、[演进日志](CHANGELOG.md)
- 源码仓库补充文档：`docs/toolbox/图文操作指南.md`、`docs/toolbox/交接-剩余工作.md`、`docs/toolbox/规划书.md`、`docs/toolbox/真实页面探查记录.md`、`docs/archive/toolbox/Windows验证记录.md`（绿色包不打入这些源码/归档文档）

## 维护命令

编辑页与图库操作集中在 `toolbox/drivers/`。在仓库根目录运行以下命令，将路径、店名及宝贝 ID 替换为本店实际值。

```bash
python -m toolbox --db real/shops/demo/state.sqlite3 canary 1234567890123 --expected-shop-name "店铺全名"
python -m toolbox --db real/shops/demo/state.sqlite3 cleanup-images --expected-shop-name "店铺全名"
```

`canary` 只读检查七个模块、智能优惠及图片空间。`cleanup-images` 默认离线按搜索前缀列出已过时的 6 位预传模块指纹与 8 位文件指纹历史图（严格保护当前素材、线上仍在引用或引用未知的历史版本、共享文件键及每槽最后版本）；`--verify-online` 仅统计图片空间同名可见结果，不单独构成商品解除引用证明。按清单在千牛人工删除后，用 `--mark-purged 完整文件名` 追加核销记录。六个媒体模块的真实保存和独立回读仍待授权验收。

原 taobao-autolist 新品跑批源码、运维脚本与说明已彻底退役归档于源码仓库 `docs/archive/autolist/`（绿色包不打包归档目录），仅作历史查阅；旧台账留在原数据目录，严禁直接运行归档脚本。
