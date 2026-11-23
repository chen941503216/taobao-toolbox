"""发布源码只依赖原生实现，禁止动态代码加载。"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_native_source_dependencies():
    for path in (ROOT / 'toolbox').rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {'exec', 'compile', 'FunctionType'}, path
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [n.name for n in node.names]
                if isinstance(node, ast.ImportFrom):
                    names.append(node.module or '')
                assert all(n.split('.')[0] not in {'task_runner', 'security', 'yundian_contracts',
                                                   'FunctionType'} for n in names), path
            if isinstance(node, ast.Attribute):
                assert node.attr != 'FunctionType', path


def test_legacy_sources_are_archived():
    for folder in ('scripts', 'services', 'packages'):
        assert (ROOT / 'docs/archive/autolist' / folder).is_dir()
        assert not list((ROOT / folder).rglob('*.py'))
