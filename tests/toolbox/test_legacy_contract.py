"""旧代码动态适配的静态契约；只解析源码/检查字节码，不执行页面动作。"""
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


def test_every_image_functiontype_target_still_uses_both_upload_guards():
    tree = source_tree(image_adapter)
    wrappers = {n.name for n in ast.walk(tree) if isinstance(n, FUNCTIONS) and calls(n, 'FunctionType')}
    assert wrappers == {'pick_only_method'}, '新增动态包装器须纳入契约追踪'
    targets = set()
    for wrapper in wrappers:
        for call in calls(tree, wrapper):
            target = call.args[0]
            assert isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == 'self'
            targets.add(target.attr)
            require_global_names(getattr(image_adapter.RealPublisher, target.attr),
                                 {'find_preuploaded_in_selector', 'all_preuploaded'})
    assert targets == {'fill_detail', '_upload_card_images'}


def test_adapter_initializes_every_read_attribute_in_reachable_legacy_methods(tmp_path):
    tree = ast.parse(LISTING.read_text(encoding='utf-8'))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'RealPublisher')
    methods = {n.name: n for n in cls.body if isinstance(n, FUNCTIONS)}
    adapter_tree = source_tree(image_adapter)
    adapter_cls = next(n for n in adapter_tree.body if isinstance(n, ast.ClassDef) and n.name == 'ImagePublisherAdapter')
    # 从适配器及 RealDriver 实际引用的旧入口出发，包含绑定方法传参。
    caller_trees = [adapter_cls, ast.parse((ROOT / 'toolbox/drivers/real.py').read_text(encoding='utf-8'))]
    entries = {n.attr for caller in caller_trees for n in ast.walk(caller)
               if isinstance(n, ast.Attribute) and n.attr in methods and n.attr != '__init__'}
    assert {'fill_detail', '_upload_card_images', '_clear_card', '_card_tile_srcs'} <= entries
    pending, reached, attributes = list(entries), set(), set()
    while pending:
        name = pending.pop()
        if name in reached:
            continue
        reached.add(name)
        for node in ast.walk(methods[name]):
            if (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
                    and isinstance(node.value, ast.Name) and node.value.id == 'self'):
                if node.attr in methods:
                    pending.append(node.attr)
                else:
                    attributes.add(node.attr)
    # 计时装饰器是运行时额外调用链，同样检查其 self 属性。
    timed = next(n for n in tree.body if isinstance(n, FUNCTIONS) and n.name == '_timed')
    attributes.update(n.attr for n in ast.walk(timed) if isinstance(n, ast.Attribute)
                      and isinstance(n.ctx, ast.Load) and isinstance(n.value, ast.Name) and n.value.id == 'self')
    adapter = image_adapter.ImagePublisherAdapter(object(), '123456789', 'images_11', output_dir=tmp_path)
    available = set(vars(adapter)) | set(dir(image_adapter.RealPublisher))
    assert not attributes - available, '绕过 __init__ 后未初始化属性: ' + str(sorted(attributes - available))
    assert {'_pick_failed', 'note', 'log', 'shot'} <= reached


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


def test_preupload_captcha_evaluate_hook_and_error_classification_contract():
    source = PREUPLOAD.read_text(encoding='utf-8')
    tree = ast.parse(source)
    uploader = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Uploader')
    guard = next(n for n in uploader.body if isinstance(n, FUNCTIONS) and n.name == 'guard')
    assert any(call.args and isinstance(call.args[0], ast.Name) and call.args[0].id == 'CAPTCHA_JS'
               for call in calls(guard, 'evaluate'))
    captcha = next(n.value for n in tree.body if isinstance(n, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == 'CAPTCHA_JS' for t in n.targets))
    expression = ast.literal_eval(captcha)
    assert isinstance(expression, str) and expression.strip()
    adapter_tree = source_tree(preupload_adapter)
    substrings = {node.left.value for node in ast.walk(adapter_tree) if isinstance(node, ast.Compare)
                  and isinstance(node.left, ast.Constant) and isinstance(node.left.value, str)
                  and any(isinstance(op, ast.In) for op in node.ops)
                  and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == 'str'
                          for c in node.comparators)}
    assert substrings == {'素材中心连续 3 次打不开', '「上传至」下拉里没有文件夹「自动上架」'}
    constants = {target.id: node.value.value for node in tree.body if isinstance(node, ast.Assign)
                 and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
                 for target in node.targets if isinstance(target, ast.Name)}
    messages = [source]
    # 旧异常使用 f-string + FOLDER_NAME，静态拼出常量，绝不 exec 旧脚本。
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            parts = []
            for value in node.values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    parts.append(value.value)
                elif (isinstance(value, ast.FormattedValue) and isinstance(value.value, ast.Name)
                      and value.value.id in constants and value.format_spec is None and value.conversion == -1):
                    parts.append(constants[value.value.id])
                else:
                    break
            else:
                messages.append(''.join(parts))
    assert all(any(text in message for message in messages) for text in substrings)
