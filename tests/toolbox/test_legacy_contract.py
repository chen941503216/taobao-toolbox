"""原生媒体适配器契约：去除了 exec/FunctionType/RealPublisher 继承和环境变量补丁，同时保留只读资产检查。"""
import ast
import inspect
from pathlib import Path

import pytest

from toolbox.drivers import image_adapter, preupload_adapter, video_adapter


ROOT = Path(__file__).resolve().parents[2]
LISTING = ROOT / 'services/task-runner/task_runner/executors/taobao_list_real.py'
PREUPLOAD = ROOT / 'scripts/preupload.py'
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def require_global_names(function, names):
    """包装器替换 globals 的名字必须确实被底层代码使用，否则立即失败。"""
    function = inspect.unwrap(function)
    missing = set(names) - set(function.__code__.co_names)
    assert not missing, '{} 缺少全局替换点 {}'.format(function.__qualname__, sorted(missing))


def source_tree(module):
    return ast.parse(Path(module.__file__).read_text(encoding='utf-8'))


def calls(tree, name):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and isinstance(n.func, (ast.Name, ast.Attribute))
            and (n.func.id if isinstance(n.func, ast.Name) else n.func.attr) == name]


def test_contract_checker_rejects_function_without_replaced_globals():
    def unrelated():
        return 'no safety hook'
    with pytest.raises(AssertionError, match='缺少全局替换点'):
        require_global_names(unrelated, {'find_preuploaded_in_selector', 'all_preuploaded'})


def test_image_and_preupload_adapters_are_native_without_exec_or_env_patching():
    assert LISTING.is_file() and PREUPLOAD.is_file()
    for module in (image_adapter, preupload_adapter):
        tree = source_tree(module)
        assert not calls(tree, 'exec'), f'{module.__name__} 不得再使用 exec 加载旧脚本'
        builtin_compile = [c for c in calls(tree, 'compile') if isinstance(c.func, ast.Name)]
        assert not builtin_compile, f'{module.__name__} 不得再使用 compile 编译旧脚本'
        assert not calls(tree, 'FunctionType'), f'{module.__name__} 不得再构造 FunctionType 补丁'
        text = Path(module.__file__).read_text(encoding='utf-8')
        assert 'PREUPLOAD_LEDGER' not in text
    assert image_adapter.ImagePublisherAdapter.__bases__ == (object,)
    assert hasattr(image_adapter, 'MissingPreuploadedError')


def test_preupload_adapter_keeps_native_folder_and_error_guards():
    assert preupload_adapter.FOLDER_NAME == '自动上架'
    assert preupload_adapter.REJECT_CODE == 'PICTURE_NOT_SAFE'
    tree = source_tree(preupload_adapter)
    string_literals = {
        node.value for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert 'search' not in string_literals
    assert not hasattr(preupload_adapter, 'load_preupload_module')
    assert not hasattr(preupload_adapter, 'LIBRARY_REVALIDATE_JS')
    text = Path(preupload_adapter.__file__).read_text(encoding='utf-8')
    assert '自动上架' in text
    assert '素材中心连续 3 次打不开' in text


def test_every_video_functiontype_target_still_uses_injected_guards():
    tree = source_tree(video_adapter)
    targets = set()
    # 通用包装器的所有实际调用目标。
    for call in calls(tree, '_guarded_legacy'):
        target = call.args[0]
        assert isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == 'legacy'
        targets.add(target.attr)
        require_global_names(getattr(video_adapter.legacy, target.attr), {'_nap', '_risk_stop'})
    # 直接 FunctionType 包装的 opener；从 code 参数识别，避免漏掉新目标。
    for call in calls(tree, 'FunctionType'):
        code = call.args[0]
        assert isinstance(code, ast.Attribute) and code.attr == '__code__'
        target = code.value
        if isinstance(target, ast.Attribute):
            assert isinstance(target.value, ast.Name) and target.value.id == 'legacy'
            targets.add(target.attr)
            require_global_names(getattr(video_adapter.legacy, target.attr), {'_nap'})
        else:
            assert isinstance(target, ast.Name) and target.id == 'function'
    assert targets == {'open_selector', 'upload', 'search'}
