"""上架执行器包（从 yundian-replica 精简拆出，2026-11-09）。

只保留命令行跑批用到的模块：taobao_list_real（发布/编辑补齐/SKU）+ 它依赖的
protocol / executor_base / state / browser.config / browser.login。
不再 import 全部执行器（原包 import 即注册十几个执行器，与跑批无关）。
"""
import sys
from pathlib import Path

# sys.path bootstrap：parents[3] 即仓库根（与原仓库同布局，路径逻辑不用改）。
_REPO_ROOT = Path(__file__).resolve().parents[3]
for _extra in (
    _REPO_ROOT / 'packages' / 'contracts' / 'python',
    _REPO_ROOT / 'services' / 'security',
):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))
