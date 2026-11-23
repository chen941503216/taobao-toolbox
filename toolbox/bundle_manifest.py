"""绿色包显式白名单、链接拒绝和离线完整性验证；不读取运行数据。"""
import argparse
from datetime import datetime, timezone
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import zipfile

from toolbox.gui.data_layout import checked_path
from toolbox.version import VERSION


ALLOWED_DIRECTORIES = ('toolbox', 'sizechart-tool')
ALLOWED_FILES = ('README.md', 'CHANGELOG.md', 'docs/toolbox/使用说明.md', 'docs/toolbox/规划书-v3.md',
                 '启动工具箱.bat', '环境自检.bat')
FORBIDDEN_NAMES = frozenset(('.git', '.venv', 'tests', 'data', 'runs', 'reports', 'baselines',
    'uploads', 'browser_profile', '__pycache__', '.pytest_cache', 'settings.json', '.ds_store',
    'thumbs.db', '.order.json', '.originals', '.env', 'cookies', 'storage_state.json', 'taobao_state.json'))
FORBIDDEN_PATTERNS = ('*.pyc', '*.pyo', '*.sqlite3*', '*.jsonl')
SOURCE_SUFFIXES = frozenset(('.py', '.json', '.md', '.txt', '.bat', '.xls', '.html', '.css', '.js'))
RUNTIME_TEST_NAMES = frozenset(('test', 'testing', '_pytest', 'pytest', 'pytest_asyncio', 'idlelib',
                              'pip', 'ensurepip', 'scripts'))
REQUIRED_FILES = ('toolbox/__init__.py', 'toolbox/version.py', 'toolbox/gui/__main__.py',
    'toolbox/gui/web_console.py', 'toolbox/gui/static/console.html',
    'toolbox/gui/static/console.css', 'toolbox/gui/static/console.js',
    'toolbox/drivers/real.py', 'toolbox/drivers/verified_modules.json', 'toolbox/core/env_check.py',
    'toolbox/organizer/static/index.html', 'toolbox/organizer/static/app.js', 'toolbox/organizer/static/app.css',
    'toolbox/assets/尺码模板.xls', 'sizechart-tool/template/崔婶儿尺码表模板.xls',
    'sizechart-tool/sizechart/parse_chart.py', 'sizechart-tool/uploader/states.py', 'sizechart-tool/uploader/verification.py',
    'toolbox/core/sanitizer.py', 'toolbox/materials/media_meta.py', 'toolbox/drivers/page_ops.py',
    'toolbox/drivers/canary.py', 'toolbox/drivers/sucai_cleanup.py') + ALLOWED_FILES
RUNTIME_FILES = ('runtime/python/python.exe', 'runtime/python/pythonw.exe', 'runtime/python/python311.dll')


def forbidden(relative):
    return any(p.lower() in FORBIDDEN_NAMES or any(fnmatch.fnmatch(p.lower(), pattern) for pattern in FORBIDDEN_PATTERNS)
               for p in Path(relative).parts)


def _normal(path):
    if path.is_symlink() or path.stat().st_nlink > 1 or not stat.S_ISREG(path.stat().st_mode):
        raise ValueError('分发文件不能为符号链接、硬链接或特殊文件：' + str(path))


def _root(path):
    path = Path(path).expanduser().absolute()
    checked_path(path, path, directory=True)
    return path


def collect_bundle_files(repo_root):
    root = _root(repo_root)
    result = []
    def visit(path):
        relative = path.relative_to(root)
        # 黑名单树从不遍历；白名单内的任何链接即使指向内部也拒绝。
        if path.is_symlink():
            raise ValueError('分发源码含符号链接：' + str(relative))
        if forbidden(relative):
            return
        checked_path(root, path, directory=path.is_dir())
        if path.is_dir():
            for entry in sorted(path.iterdir()):
                visit(entry)
        else:
            _normal(path)
            if path.suffix.lower() in SOURCE_SUFFIXES:
                result.append(relative)
    for name in ALLOWED_DIRECTORIES + ALLOWED_FILES:
        path = root / name
        if path.exists() or path.is_symlink():
            visit(path)
    return sorted(result)


def _bundle_files(root):
    result = []
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root)
        if path.is_symlink() or forbidden(relative):
            raise ValueError('绿色包混入违规资产：' + str(relative))
        checked_path(root, path, directory=path.is_dir())
        if not path.is_dir():
            _normal(path)
            allowed = (relative.as_posix() in ALLOWED_FILES or relative.name == 'BUILD_INFO.json' and len(relative.parts) == 1
                       or relative.parts[0] in ALLOWED_DIRECTORIES and path.suffix.lower() in SOURCE_SUFFIXES
                       or relative.parts[:2] == ('runtime', 'python'))
            if not allowed:
                raise ValueError('绿色包包含白名单外文件：' + str(relative))
            result.append(relative)
    return result


def _runtime_checks(root):
    runtime = root / 'runtime/python'
    required = list(RUNTIME_FILES)
    for name in ('tkinter', 'PIL', 'openpyxl', 'playwright', 'rapidocr_onnxruntime'):
        required.append('runtime/python/Lib/site-packages/' + name + '/__init__.py' if name != 'tkinter'
                        else 'runtime/python/Lib/tkinter/__init__.py')
    missing = [name for name in required if not (root / name).is_file()]
    if not any(runtime.glob('**/_tkinter.pyd')):
        missing.append('_tkinter.pyd')
    if not any(runtime.glob('**/init.tcl')) or not any(runtime.glob('**/tk.tcl')):
        missing.append('Tcl/Tk 本地资源')
    models = list((runtime / 'Lib/site-packages/rapidocr_onnxruntime').glob('**/*.onnx'))
    if any(not any(kind in p.name.lower() for p in models) for kind in ('det', 'rec', 'cls')):
        missing.append('RapidOCR 本地 det/rec/cls .onnx 模型')
    pth = runtime / 'python311._pth'
    if pth.exists():
        lines = pth.read_text(encoding='utf-8-sig').splitlines()
        if not {'import site', '../..', 'Lib', 'DLLs', 'Lib/site-packages'} <= set(lines):
            missing.append('python311._pth 应用路径/import site')
    return missing


def verify_bundle_directory(bundle_dir):
    root = _root(bundle_dir)
    paths = _bundle_files(root)
    missing = [name for name in REQUIRED_FILES + ('BUILD_INFO.json',) if not (root / name).is_file()]
    missing += _runtime_checks(root)
    if missing:
        raise ValueError('绿色包缺少必需文件：' + '、'.join(missing))
    info = json.loads((root / 'BUILD_INFO.json').read_text(encoding='utf-8'))
    if not isinstance(info, dict) or info.get('toolbox_version') != VERSION or info.get('python_version') != '3.11':
        raise ValueError('BUILD_INFO.json 版本不一致')
    actual = {p.as_posix(): hashlib.sha256((root / p).read_bytes()).hexdigest()
              for p in paths if p.as_posix() != 'BUILD_INFO.json'}
    if info.get('files') != actual:
        raise ValueError('绿色包完整性清单与文件不一致')
    return dict(ok=True, toolbox_version=VERSION, file_count=len(actual))


def _copy_runtime(source, target):
    source = _root(source)
    if (source / 'pyvenv.cfg').exists() or not (source / 'python311.dll').is_file():
        raise ValueError('PythonDir 必须是独立 Python 3.11 安装目录，不能是 .venv')
    def visit(directory, relative=Path()):
        for path in sorted(directory.iterdir()):
            rel = relative / path.name
            if path.is_symlink():
                raise ValueError('运行时不能包含符号链接：' + str(rel))
            low = path.name.lower()
            if not relative.parts and not (low in ('dlls', 'lib', 'tcl', 'license.txt')
                    or re.fullmatch(r'python(?:w|3|311)?\.(?:exe|dll|zip|_pth)', low)
                    or re.fullmatch(r'(?:vcruntime|msvcp)[a-z0-9_]*\.dll', low)):
                continue
            if low == 'site-packages':
                continue
            if forbidden(rel) or low in RUNTIME_TEST_NAMES or low.startswith(('pytest-', 'pytest_asyncio-', 'pip-')) or low == 'direct_url.json':
                continue
            checked_path(source, path, directory=path.is_dir())
            if path.is_dir():
                visit(path, rel)
            else:
                _normal(path)
                dest = checked_path(target, target / rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
    visit(source)


def build_bundle(repo_root, bundle_dir, python_dir, *, site_packages=None, embed_zip=None, version=VERSION):
    if version != VERSION or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version):
        raise ValueError('Version 必须与 toolbox.version.VERSION 一致')
    root, target = _root(repo_root), _root(bundle_dir)
    if target == root or root in target.parents and target.parts[len(root.parts)] in ALLOWED_DIRECTORIES:
        raise ValueError('输出目录不能覆盖源码')
    if target.exists():
        raise ValueError('输出目录已存在，请选择新目录；不覆盖历史产物')
    for source in (python_dir, site_packages):
        if source is not None:
            directory = _root(source)
            if target == directory or directory in target.parents:
                raise ValueError('输出目录不能位于运行时或依赖源目录内')
    files = collect_bundle_files(root)
    target.mkdir(parents=True)
    try:
        for relative in files:
            source = checked_path(root, root / relative)
            _normal(source)
            destination = checked_path(target, target / relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        runtime = target / 'runtime/python'
        _copy_runtime(python_dir, runtime)
        if site_packages is None:
            site_packages = Path(python_dir) / 'Lib/site-packages'
        if site_packages is not None:
            # 复用相同门禁，但 site-packages 本身不是完整 PythonDir。
            source = _root(site_packages)
            destination = runtime / 'Lib/site-packages'
            _copy_packages(source, destination)
        if embed_zip:
            archive_path = Path(embed_zip).absolute()
            checked_path(archive_path.parent, archive_path)
            with zipfile.ZipFile(archive_path) as archive:
                for entry in archive.infolist():
                    # ZipInfo.filename 在 Windows 已规范化反斜杠，先校验 ZIP 原始名字。
                    name = entry.orig_filename
                    rel = Path(name)
                    if (name.startswith('/') or rel.is_absolute() or '..' in rel.parts or '\\' in name or ':' in name
                            or forbidden(rel) or stat.S_ISLNK(entry.external_attr >> 16)):
                        raise ValueError('Embeddable ZIP 包含危险路径')
                    dest = checked_path(runtime, runtime / rel, directory=entry.is_dir())
                    if entry.is_dir():
                        dest.mkdir(parents=True, exist_ok=True)
                    else:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(archive.read(entry))
            (runtime / 'python311._pth').write_text(
                'python311.zip\n.\nLib\nDLLs\nLib/site-packages\n../..\nimport site\n', encoding='utf-8')
        paths = _bundle_files(target)
        info = dict(toolbox_version=version, python_version='3.11',
                    built_at=datetime.now(timezone.utc).isoformat(),
                    files={p.as_posix(): hashlib.sha256((target / p).read_bytes()).hexdigest() for p in paths})
        (target / 'BUILD_INFO.json').write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding='utf-8')
        verify_bundle_directory(target)
    except BaseException:
        # 仅删除本调用新建且仍通过链接检查的构建目录。
        checked_path(target, target, directory=True, recursive=True)
        shutil.rmtree(target)
        raise
    return target


def _copy_packages(source, destination):
    for path in sorted(source.rglob('*')):
        rel = path.relative_to(source)
        if path.is_symlink():
            raise ValueError('依赖不能包含符号链接：' + str(rel))
        if (forbidden(rel) or any(part.lower() in RUNTIME_TEST_NAMES or part.lower().startswith(
                ('pytest-', 'pytest_asyncio-', 'pip-')) for part in rel.parts) or path.name == 'direct_url.json'):
            continue
        checked_path(source, path, directory=path.is_dir())
        if path.is_file():
            _normal(path)
            dest = checked_path(destination, destination / rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)


def main(argv=None):
    parser = argparse.ArgumentParser(description='绿色包白名单复制与安全校验')
    parser.add_argument('command', choices=('build', 'verify', 'collect'))
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--bundle', type=Path)
    parser.add_argument('--python-dir', type=Path)
    parser.add_argument('--site-packages', type=Path)
    parser.add_argument('--embed-zip', type=Path)
    parser.add_argument('--version', default=VERSION)
    args = parser.parse_args(argv)
    if args.command == 'collect':
        print('\n'.join(p.as_posix() for p in collect_bundle_files(args.repo)))
    elif args.command == 'verify':
        if args.bundle is None:
            parser.error('--bundle 必填')
        print(json.dumps(verify_bundle_directory(args.bundle), ensure_ascii=False))
    else:
        if args.bundle is None or args.python_dir is None:
            parser.error('--bundle 与 --python-dir 必填')
        print(build_bundle(args.repo, args.bundle, args.python_dir, site_packages=args.site_packages,
                           embed_zip=args.embed_zip, version=args.version))


if __name__ == '__main__':
    main()
