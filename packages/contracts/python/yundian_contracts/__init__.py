"""云店AI 复刻——合同常量 Python 镜像（零第三方依赖，3.9 兼容，纯常量）。

与 packages/contracts/src/index.ts 双语言一致，由 contracts.test.ts 门禁强制；
改 TS 侧必须同步改本文件。值来源：docs/original-contracts.md（A 级）。
引用方式（不 pip install，sys.path 注入）：
- 测试期：services/conftest.py 注入 packages/contracts/python；
- 运行期：local_bridge / task_runner 包 __init__ 的内联 bootstrap（implementation-plan §2.1）。
"""

# 运行合同握手〔original-contracts §6：main.cjs:23,230-263〕
RUNTIME_CONTRACT_VERSION = 'yundian-ui-backend/2026-08-01.1'

# 端口〔original-contracts §7：main.cjs:19,22,132-139〕
DEFAULT_BACKEND_PORT = 8765
BACKUP_PORTS = (18765, 28765, 38765)
PORT_MIN = 1024
PORT_MAX = 65535

# 超时与轮询〔original-contracts §4〕
HEALTH_TIMEOUT_MS = 800
HTTP_TIMEOUT_MS = 2500
TASK_POLL_MS = 4000
TRAY_REBUILD_MS = 5000
BRIDGE_START_TIMEOUT_MS = 30000
BRIDGE_START_POLL_MS = 500
PORT_PROBE_TIMEOUT_MS = 500

# 外观〔original-contracts §1：main.cjs:506〕
APP_BG_COLOR = '#111516'

# Chrome〔original-contracts §11：release_guard.cjs:6〕
MIN_CHROME_MAJOR = 140

# 任务状态枚举〔original-contracts §6/§13.10 并集 + implementation-plan §3.2 归一〕
TASK_STATUS = ('queued', 'running', 'paused', 'stopping', 'waiting_user', 'success', 'failed', 'cancelled')
ACTIVE_LOCAL_STATUSES = ('running', 'paused', 'stopping')
TASK_TERMINAL_STATUSES = ('success', 'failed', 'cancelled')
READINESS_ACTIVE = ('running', 'paused', 'stopping', 'pausing', 'resuming')
READINESS_IDLE = ('success', 'failed', 'cancelled', 'canceled', 'stopped', 'completed', 'done')

# 状态转移表与任务类型（唯一来源，implementation-plan §3.2.1；
# 桥 task_store 与 runner state.py 一律 import 此表，不得另行定义）
LEGAL_TRANSITIONS = {
    'queued': ('running', 'cancelled'),
    'running': ('paused', 'stopping', 'waiting_user', 'success', 'failed'),
    'paused': ('running', 'stopping'),
    'stopping': ('cancelled', 'failed'),
    'waiting_user': ('running', 'failed', 'cancelled'),
    'success': (),
    'failed': (),
    'cancelled': (),
}
# 任务类型（唯一来源，implementation-plan §3.2.1/§14.1/§16；M1 冒烟 + M2 起步切片 +
# M3 四平台上架编辑 + M3 表格/批量 + M3 素材五件套与详情兜底 + M4 AI 生成十类 +
# W6 平台批量操作七类与口播剪辑两类 + W7 运营增长七类，共 42 项——显式元组不拼接）
TASK_TYPES = ('noop', 'taobao_list', 'taobao_edit', 'tmall_list', 'tmall_edit', 'douyin_list', 'douyin_edit',
              'tiktok_edit', 'commodity_table', 'batch_listing',
              'material_pipeline', 'material_image_crop', 'material_folder_extract',
              'material_video_frame_select', 'material_detail_template', 'detail_fallback',
              'title_single', 'title_batch', 'copywriting_generate', 'attribute_extract',
              'sku_selection', 'detail_ai_planner', 'detail_page_generate',
              'image_generate', 'image_pose_batch', 'video_generate',
              'product_video_upload', 'douyin_video_map', 'douyin_image_replace',
              'taobao_main_image_replace', 'taobao_detail_image_replace', 'taobao_video_id_collect',
              'stall_pick', 'video_single', 'video_next',
              'taobao_search_push_material', 'taobao_trend_submit', 'taobao_business_ai_video',
              'taobao_guanghe_video', 'douyin_official_ai_video', 'douyin_video_publish',
              'douyin_trend_submit')

# 平台上架编辑域（M3 四平台 dry-run，implementation-plan §14.1）。
# 平台枚举对映 menus.json『AI全自动上架』七 route 的四个平台〔已知 §13.1〕；
# tiktok 无本地上架 route → 组合表仅 edit；taobao_edit 未实现（§14.13 登记后续轮次）。
LISTING_PLATFORMS = ('taobao', 'tmall', 'douyin', 'tiktok')
# platform×mode 合法组合唯一来源（UI 与执行器注册表同源判定，禁止任何一侧自行枚举）
PLATFORM_MODES = {
    'taobao': ('list', 'edit'),
    'tmall': ('list', 'edit'),
    'douyin': ('list', 'edit'),
    'tiktok': ('edit',),
}
# 本域新增 task_type 字面值（taobao_list 为 M2 既有，不在此列）
PLATFORM_LISTING_TASK_TYPES = ('taobao_edit', 'tmall_list', 'tmall_edit', 'douyin_list', 'douyin_edit', 'tiktok_edit')
PLATFORM_LISTING_MODE = 'dry_run'
# tmall/douyin/tiktok 标题上限〔推断：新实现默认，平台真实规则未获取（上架配置.toml 未读取）〕
LISTING_TITLE_MAX_LENGTH = 60

# 商品表格与批量域（M3 商品表格工具 + 批量上架框架，implementation-plan §14.1；
# 由表格批量工作包追加）。xlsx 不支持（禁新依赖，硬性约束 2）——TABLE_TOOLS_NOTE
# 是能力如实呈现的唯一文案（runner result.note / UI 页首 / capabilities 端点同源）。
TABLE_TOOL_TASK_TYPE = 'commodity_table'
BATCH_LISTING_TASK_TYPE = 'batch_listing'
# Excel 兼容 BOM；读取侧 gbk 降级为实现细节（不在合同）
CSV_ENCODING = 'utf-8-sig'
CSV_REQUIRED_COLUMNS = ('title', 'material_dir')
CSV_OPTIONAL_COLUMNS = ('attributes_json',)
CSV_MAX_ROWS = 5000
TABLE_TOOLS_NOTE = '仅支持 CSV（标准库 csv 实现）；xlsx 需新依赖，本轮不做（缺口登记 docs/gaps.md）'
# 批量域 seq 编码（executor_base 既有约定：检查点 seq = (商品序号+1)*STRIDE + 步号，
# 每商品五步 + load/export 终步全唯一、恢复安全）
BATCH_SEQ_STRIDE = 1000
BATCH_MAX_ITEMS = 200

# 素材域（M3 素材五件套 + 详情图兜底，implementation-plan §14.1；由素材工作包追加）。
# 五件套对映 menus.json『电商素材处理』五 route〔已知 §13.1〕；分类阈值/尺寸区间/
# 模板清单均为新实现默认（fields.json 只有分节数，字段语义未获取〔推断 §13.6〕）。
# 注意：值行不放行尾注释（pyInt/pyString 镜像正则以 $ 收尾，行尾注释会使 npm test 红）。
MATERIAL_TASK_TYPES = ('material_pipeline', 'material_image_crop', 'material_folder_extract',
                       'material_video_frame_select', 'material_detail_template')
# workflows.json detail.local.basic_fallback 的独立重写〔已知 §13.2 行 284：
# provider=local、enabled；不声称与原版输出一致〕
DETAIL_FALLBACK_TASK_TYPE = 'detail_fallback'
# 主图判定阈值（与 TAOBAO_IMAGE_MIN_SIDE_PX 同值独立定义，M2 常量不动）
IMAGE_MIN_SIDE_PX = 400
# 全链路/文件夹提取递归深度上限
MATERIAL_SCAN_MAX_DEPTH = 3
# 单任务扫描文件数上限（防检查点膨胀）
MATERIAL_SCAN_MAX_FILES = 20000
# 裁剪默认目标（正方形主图规格，新实现默认）
IMAGE_CROP_DEFAULT_W_PX = 800
IMAGE_CROP_DEFAULT_H_PX = 800
# 目标边长合法区间
IMAGE_CROP_MIN_PX = 50
IMAGE_CROP_MAX_PX = 5000
# 抽帧间隔（每 N 秒 1 帧）/ 候选帧数 / 单视频 ffmpeg 子进程超时
VIDEO_FRAME_INTERVAL_S = 1
VIDEO_FRAME_CANDIDATES = 6
VIDEO_FRAME_TIMEOUT_S = 120
# ffmpeg 路径覆盖 env〔新实现名字，不入 ENV_NAMES——ENV_NAMES 逐项是 original-contracts §5.1 实名〕
FFMPEG_PATH_ENV = 'YUNDIAN_FFMPEG_PATH'
# 本地模板引擎模板清单
DETAIL_TEMPLATE_IDS = ('plain_v1', 'html_v1')
# 本地详情长图兜底统一宽度（新实现默认，电商详情常规宽；非原版实测值）
DETAIL_IMAGE_WIDTH_PX = 790

# taobao_list dry-run 切片合同（implementation-plan §10.1 校验规则默认值；
# 〔新实现默认，可配置，不声称平台真实规则〕——TS/Python 双侧共用，防规则漂移）
TAOBAO_LIST_TASK_TYPE = 'taobao_list'
TAOBAO_TITLE_MAX_LENGTH = 60
TAOBAO_IMAGE_MIN_SIDE_PX = 400

# A/B 浏览器只读基线（2026-10-25 授权轮，implementation-plan §15）。
# [browser] 节奏/超时/登录等待取自原包 上架配置.toml（A 级）；在售列表入口取自 [publish_entry]。
BROWSER_CHANNEL = 'chrome'
BROWSER_SLOW_MO_MS = 500
BROWSER_DEFAULT_TIMEOUT_MS = 30000
BROWSER_LOGIN_WAIT_S = 600
TAOBAO_SELLER_ON_SALE_URL = 'https://qn.taobao.com/home.htm/SellManage/on_sale'

# 安全与权限枚举（services/security 消费，implementation-plan §9；
# 分级事实 original-contracts §13.4 A 级：免确认/按上下文/强确认/禁止）
RISK_LEVELS = ('browser_read', 'browser_interact', 'confirm_platform_action', 'forbidden')
# 人工介入类型（验证码/风控/登录过期 → 任务 waiting_user，禁止绕过，执行计划 4.3）
ATTENTION_KINDS = ('captcha', 'risk_control', 'login_expired')
# 人工介入映射到的任务状态（waiting_user ⇔ needs_attention，implementation-plan §3.2/§6）
ATTENTION_TASK_STATUS = 'waiting_user'

# CORS 合同（implementation-plan §5.1；Origin 只作 CORS 应答，不作鉴权）
CORS_ALLOWED_ORIGINS = ('null', 'http://localhost:5173', 'http://127.0.0.1:5173')
CORS_ALLOW_HEADERS = 'Content-Type, X-Session-Token'

# 环境变量名映射〔名字逐项取自 original-contracts §5.1/§15.3；取值表见 implementation-plan §3.3〕
ENV_NAMES = {
    'BACKEND_PORT': 'TAOBAO_UI_BACKEND_PORT',
    'DESKTOP_HOST': 'YUNDIAN_DESKTOP_HOST',
    'APP_VERSION': 'YUNDIAN_APP_VERSION',
    'APP_ROOT': 'YUNDIAN_APP_ROOT',
    'APP_CODE_ROOT': 'YUNDIAN_APP_CODE_ROOT',
    'INTEGRATION_ROOT': 'YUNDIAN_INTEGRATION_ROOT',
    'DESKTOP_PACKAGED': 'YUNDIAN_DESKTOP_PACKAGED',
    'CORE_BRIDGE_MODE': 'YUNDIAN_CORE_BRIDGE_MODE',
    'DESKTOP_DATA_DIR': 'YUNDIAN_DESKTOP_DATA_DIR',
    'USER_STORE': 'TAOBAO_UI_USER_STORE',
    'USER_SQLITE_PATH': 'TAOBAO_UI_USER_SQLITE_PATH',
    'TASK_RUNNER_EXE': 'YUNDIAN_TASK_RUNNER_EXE',
    'BUNDLED_PYTHON': 'YUNDIAN_BUNDLED_PYTHON',
    'PYTHON': 'YUNDIAN_PYTHON',
    'PYTHON_DONT_WRITE_BYTECODE': 'PYTHONDONTWRITEBYTECODE',
    'PRIVATE_CREDENTIAL_DIR': 'YUNDIAN_PRIVATE_CREDENTIAL_DIR',
    'CAPTCHA_SETTINGS': 'YUNDIAN_CAPTCHA_SETTINGS',
    'CAPTCHA_CREDENTIAL_VAULT': 'YUNDIAN_CAPTCHA_CREDENTIAL_VAULT',
    'SHOP_CREDENTIAL_VAULT': 'YUNDIAN_SHOP_CREDENTIAL_VAULT',
    'CLOUD_SCHEDULER_DB': 'YUNDIAN_CLOUD_SCHEDULER_DB',
    'LOCAL_COMPONENT_CACHE': 'YUNDIAN_LOCAL_COMPONENT_CACHE',
    'SELF_WORKFLOW_PACKAGE_ROOT': 'YUNDIAN_SELF_WORKFLOW_PACKAGE_ROOT',
    'SELF_WORKFLOW_SERVICE_URL': 'YUNDIAN_SELF_WORKFLOW_SERVICE_URL',
    'AUTOMATION_PATCH_ROOT': 'YUNDIAN_AUTOMATION_PATCH_ROOT',
    'CONFIG_BACKUP_ROOT': 'YUNDIAN_CONFIG_BACKUP_ROOT',
    'PLAYWRIGHT_BROWSERS_PATH': 'PLAYWRIGHT_BROWSERS_PATH',
    'BROWSER_PROFILE_DIR': 'YUNDIAN_BROWSER_PROFILE_DIR',
    'TASK_PROVIDER_LOOPBACK_URL': 'YUNDIAN_TASK_PROVIDER_LOOPBACK_URL',
    'CHROME_EXECUTABLE_PATH': 'YUNDIAN_CHROME_EXECUTABLE_PATH',
    'DESKTOP_SESSION_TOKEN': 'YUNDIAN_DESKTOP_SESSION_TOKEN',
}

# ── AI 网关域（M4 W1a，docs/completion-plan.md §3）。原版 24 个云端工作流归并为 10 个
#    capability（已按 original-contracts §13.2 逐项核对——gaps.md §13 W0①）。
# 注意：值行不放行尾注释（pyInt/pyString 镜像正则以 $ 收尾，行尾注释会使 npm test 红）。
AI_CAPABILITIES = ('title.generate', 'copywriting.generate', 'attribute.extract',
                   'image.sku_selection', 'image.generate', 'image.pose_batch', 'detail.plan',
                   'detail.page_generate', 'detail.auto', 'video.generate', 'agent.chat')
AI_ADAPTERS = ('openai_compatible', 'coze_compatible', 'comfyui_compatible', 'stub')
# capability × adapter 兼容矩阵（值 = 允许的 adapter 集；detail.auto 原版即禁用 → 空元组）
AI_CAPABILITY_ADAPTER_MATRIX = {
    'title.generate': ('openai_compatible', 'coze_compatible', 'stub'),
    'copywriting.generate': ('openai_compatible', 'coze_compatible', 'stub'),
    'attribute.extract': ('openai_compatible', 'coze_compatible', 'stub'),
    'image.sku_selection': ('openai_compatible', 'coze_compatible', 'stub'),
    'image.generate': ('openai_compatible', 'coze_compatible', 'comfyui_compatible', 'stub'),
    'image.pose_batch': ('comfyui_compatible', 'stub'),
    'detail.plan': ('openai_compatible', 'coze_compatible', 'stub'),
    'detail.page_generate': ('openai_compatible', 'coze_compatible', 'comfyui_compatible', 'stub'),
    'detail.auto': (),
    'video.generate': ('coze_compatible', 'comfyui_compatible', 'stub'),
    'agent.chat': ('openai_compatible', 'coze_compatible', 'stub'),
}
AI_SYNC_CAPABILITIES = ('title.generate', 'copywriting.generate', 'agent.chat')
AI_VISION_CAPABILITIES = ('attribute.extract', 'image.sku_selection')
AI_DISABLED_CAPABILITIES = ('detail.auto',)
AI_CAPABILITY_STATES = ('available', 'stub', 'unconfigured', 'misconfigured', 'disabled')
AI_INVOCATION_STATES = ('in_flight', 'succeeded', 'failed', 'cancelled')
# 网关层错误码全集（completion-plan §3.6 + §3.9 + §3.7 产物超限）；任务层见 AI_TASK_ERROR_CODES
AI_ERROR_CODES = ('provider_timeout', 'provider_unreachable', 'provider_rate_limited',
                  'provider_error', 'provider_rejected', 'provider_bad_response', 'outbound_blocked',
                  'unknown_capability', 'invalid_params', 'scope_denied', 'capability_disabled', 'in_flight',
                  'no_provider_configured', 'misconfigured', 'credential_store_unavailable', 'sync_timeout',
                  'artifact_too_large')
# 任务层错误码（runner 消费：503→ai_unavailable / 502,504→ai_failed / 400,403→ai_rejected）
AI_TASK_ERROR_CODES = ('ai_unavailable', 'ai_failed', 'ai_rejected')
AI_PROVIDERS_ENDPOINT = '/api/v1/ai/providers'
AI_INVOKE_ENDPOINT = '/api/v1/ai/invoke'
# 超时/重试默认：前两项原包 A 级参考〔上架配置.toml [ai]，§15.7〕，其余新实现设定
AI_REQUEST_TIMEOUT_MS = 180000
AI_RETRY_TIMES = 3
AI_RETRY_INTERVAL_MS = 2000
AI_SYNC_MAX_MS = 30000
AI_POLL_INTERVAL_MS = 3000
AI_ARTIFACT_MAX_BYTES = 524288000
AI_DEFAULT_MAX_CONCURRENCY = 2
# AI 网关配置路径覆盖 env〔新实现名字，不入 ENV_NAMES〕
AI_GATEWAY_SETTINGS_ENV = 'YUNDIAN_AI_GATEWAY_SETTINGS'
# runner 侧 AI invoke 作用域令牌 env〔新实现名字，不入 ENV_NAMES〕
AI_INVOKE_TOKEN_ENV = 'YUNDIAN_AI_INVOKE_TOKEN'
# 生成类任务类型（原版无实名可考〔gaps.md §13 W0②〕，命名均为新实现）
AI_TASK_TYPES = ('title_single', 'title_batch', 'copywriting_generate', 'attribute_extract',
                 'sku_selection', 'detail_ai_planner', 'detail_page_generate',
                 'image_generate', 'image_pose_batch', 'video_generate')
AI_TASK_CAPABILITY = {
    'title_single': 'title.generate',
    'title_batch': 'title.generate',
    'copywriting_generate': 'copywriting.generate',
    'attribute_extract': 'attribute.extract',
    'sku_selection': 'image.sku_selection',
    'detail_ai_planner': 'detail.plan',
    'detail_page_generate': 'detail.page_generate',
    'image_generate': 'image.generate',
    'image_pose_batch': 'image.pose_batch',
    'video_generate': 'video.generate',
}

# ── 导航域（M4 W1b；menus.json 47 叶子〔original-contracts §13.1〕与前端路由面〔§2.1〕。
#    菜单树 label 属 UI 层，仅 TS 侧（MENU_TREE）；此处只镜像跨进程枚举。）
MENU_LEAF_ROUTES = ('workbench-home', 'agent-workbench',
                    'material-pipeline', 'image-batch-crop', 'folder-smart-extract', 'video-frame-select',
                    'detail-template-batch', 'local-listing', 'taobao-edit', 'tmall-local-listing', 'tmall-edit',
                    'douyin-local-listing', 'douyin-edit', 'tiktok-fully-managed-edit', 'title-single',
                    'title-batch', 'title-trend', 'detail-online', 'detail-batch', 'video-single', 'video-next',
                    'image-online-workbench', 'image-open-model-batch', 'image-video-womenswear-show',
                    'image-video-dance', 'image-video-selfie', 'image-video-couple', 'image-video-back-street',
                    'taobao-search-push-material', 'taobao-trend-submit', 'taobao-business-ai-video',
                    'taobao-guanghe-video', 'douyin-official-ai-video', 'douyin-video-publish',
                    'douyin-trend-submit', 'product-video-upload', 'douyin-video-map', 'douyin-image-replace',
                    'taobao-main-image-replace', 'taobao-detail-image-replace', 'taobao-video-id-collect',
                    'pick', 'table-tools', 'settings-center', 'config-admin', 'task-center', 'doc-center')
# 前端页面全集 51 = 47 叶 − config-admin + upload + 4 追加（§2.1）
PAGE_IDS = ('workbench-home', 'agent-workbench',
            'material-pipeline', 'image-batch-crop', 'folder-smart-extract', 'video-frame-select',
            'detail-template-batch', 'local-listing', 'taobao-edit', 'tmall-local-listing', 'tmall-edit',
            'douyin-local-listing', 'douyin-edit', 'tiktok-fully-managed-edit', 'title-single',
            'title-batch', 'title-trend', 'detail-online', 'detail-batch', 'video-single', 'video-next',
            'image-online-workbench', 'image-open-model-batch', 'image-video-womenswear-show',
            'image-video-dance', 'image-video-selfie', 'image-video-couple', 'image-video-back-street',
            'taobao-search-push-material', 'taobao-trend-submit', 'taobao-business-ai-video',
            'taobao-guanghe-video', 'douyin-official-ai-video', 'douyin-video-publish',
            'douyin-trend-submit', 'product-video-upload', 'douyin-video-map', 'douyin-image-replace',
            'taobao-main-image-replace', 'taobao-detail-image-replace', 'taobao-video-id-collect',
            'pick', 'table-tools', 'settings-center', 'task-center', 'doc-center',
            'upload', 'account-center', 'generation-history', 'title-trend-taobao', 'title-trend-douyin')
# 旧路由归一 10 条（§2.1 PAGE_ALIASES）
PAGE_ALIASES = {
    'data': 'task-center',
    'douyin-table-tools': 'table-tools',
    'settings-agent': 'agent-workbench',
    'store-accounts': 'settings-center',
    'settings-file-paths': 'settings-center',
    'settings-task-notice': 'settings-center',
    'settings-ai-model': 'settings-center',
    'settings-captcha': 'settings-center',
    'settings-comfy-cloud': 'settings-center',
    'settings-other': 'settings-center',
}
STANDALONE_PAGE_IDS = ('account-center', 'generation-history', 'settings-center')
PUBLIC_BROWSE_PAGE_IDS = ('workbench-home', 'detail-online', 'video-single',
                          'video-next', 'image-online-workbench', 'image-open-model-batch',
                          'image-video-womenswear-show', 'image-video-dance', 'image-video-selfie',
                          'image-video-couple', 'image-video-back-street', 'title-single', 'title-batch')

# ── Agent 能力注册表（M4 W1b；original-contracts §13.3 A 级：37 项 / 15 类，36 ready + 1 planned）
AGENT_CAPABILITY_CATEGORIES = ('任务中心', '问路', '文件整理', '基础执行', '表格',
                               '电商数据', '电商运营', '联网搜索', '浏览器', '任务启动', '云端生成',
                               '店铺账号', '技能扩展', '配置模板', '排障报告')
AGENT_CAPABILITIES_BY_CATEGORY = {
    '任务中心': ('read_current', 'read_recent', 'explain_failure', 'export_diagnostic_pack', 'delete_history'),
    '问路': ('guide_feature', 'explain_module'),
    '文件整理': ('scan_folder', 'check_product_assets', 'create_category_text', 'organize_with_preview', 'move_to_pending_delete'),
    '基础执行': ('local_command.preview', 'local_command.run'),
    '表格': ('inspect_file',),
    '电商数据': ('data_analysis', 'dashboard_report', 'kpi_reporting'),
    '电商运营': ('research',),
    '联网搜索': ('basic_browser', 'tavily'),
    '浏览器': ('open_page', 'extract_page_data', 'interact_with_page', 'continuous_session'),
    '任务启动': ('start_precheck', 'start_platform_task'),
    '云端生成': ('check_readiness', 'submit_generation'),
    '店铺账号': ('check_login', 'auto_fill_login'),
    '技能扩展': ('install', 'enable_with_permissions', 'uninstall'),
    '配置模板': ('explain_template', 'delete_template'),
    '排障报告': ('create_report',),
}
# 唯一 planned（§13.3：cloud.submit_generation）
AGENT_PLANNED_CAPABILITIES = ('submit_generation',)
# Agent 风险分级 8 种（§13.3；与 security 域 RISK_LEVELS 是两套口径）
AGENT_RISK_LEVELS = ('read_only', 'safe_local', 'browser_read', 'browser_interact',
                     'confirm_local_write', 'confirm_platform_action', 'paid_cloud_action', 'forbidden_secret')

# ── 平台批量操作域（W6，docs/completion-plan.md §4）：批量上传替换六件 + 档口选款铺货——
#    全部 dry-run 计划态（真实上传/替换/采集需授权店铺，gaps.md §2 阻塞），禁止假成功。
OPS_TASK_TYPES = ('product_video_upload', 'douyin_video_map', 'douyin_image_replace',
                  'taobao_main_image_replace', 'taobao_detail_image_replace', 'taobao_video_id_collect',
                  'stall_pick')
OPS_DRY_RUN_NOTE = '平台批量操作为 dry-run 计划态：真实上传/替换/采集需授权店铺与真实页面（阻塞，gaps.md §2），不触网'

# ── 口播视频剪辑域（W6，混合能力）：文案经 AI 网关（copywriting.generate），
#    合成经本地 ffmpeg（缺失即显式失败，规则 4）；TTS 为云端能力未实现（gaps 登记）。
CLIP_TASK_TYPES = ('video_single', 'video_next')
CLIP_IMAGE_SIZE_PX = 720
CLIP_DEFAULT_PER_IMAGE_S = 2
CLIP_MAX_IMAGES = 50

# ── 运营增长域（W7，docs/completion-plan.md §4）：淘宝增长 6 执行器对映 + 抖店 3 件——
#    全部 dry-run 计划态（真实选择器未知，gaps.md §2）；原 provider 对映 A 级（original-contracts §13.2）。
GROWTH_TASK_TYPES = ('taobao_search_push_material', 'taobao_trend_submit', 'taobao_business_ai_video',
                     'taobao_guanghe_video', 'douyin_official_ai_video', 'douyin_video_publish',
                     'douyin_trend_submit')
GROWTH_DRY_RUN_NOTE = '运营增长操作为 dry-run 计划态：真实上传/报名/发布需授权店铺与真实页面选择器（阻塞，gaps.md §2）；真实执行遇验证码/风控将转 waiting_user 人工介入'

# 需要 AI 网关环境（回环 URL + 作用域令牌）的完整任务集合（评审 P2-8）：生成十类 + 口播剪辑两类
# （显式元组——pyTuple 镜像正则不识别拼接表达式）
AI_ENV_TASK_TYPES = ('title_single', 'title_batch', 'copywriting_generate', 'attribute_extract',
                     'sku_selection', 'detail_ai_planner', 'detail_page_generate',
                     'image_generate', 'image_pose_batch', 'video_generate',
                     'video_single', 'video_next')
