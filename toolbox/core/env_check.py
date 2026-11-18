"""只读离线体检：不创建数据、不获取锁、不启动浏览器或 OCR 推理。"""
import importlib
import os
from pathlib import Path
import shutil
import sys

from toolbox.compat import sanitize
from toolbox.core.paths import data_dir, default_lock_path


DEPENDENCIES = ('tkinter', 'PIL', 'openpyxl', 'playwright', 'rapidocr_onnxruntime')


def _browser_paths(platform_name):
    if platform_name == 'win32':
        return [Path(base) / suffix for base in (
            os.environ.get('ProgramFiles', 'C:/Program Files'),
            os.environ.get('ProgramFiles(x86)', 'C:/Program Files (x86)'),
            os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData/Local')))
            for suffix in ('Microsoft/Edge/Application/msedge.exe', 'Google/Chrome/Application/chrome.exe')]
    if platform_name == 'darwin':
        return [Path('/Applications') / app / 'Contents/MacOS' / binary for app, binary in (
            ('Google Chrome.app', 'Google Chrome'), ('Microsoft Edge.app', 'Microsoft Edge'))]
    return [Path(p) for p in (shutil.which('google-chrome'), shutil.which('microsoft-edge')) if p]


def _directory_error(path):
    path = Path(path).expanduser().absolute()
    for parent in (path,) + tuple(path.parents):
        if parent.is_symlink():
            return '路径包含符号链接，请改用独立普通目录：' + str(path)
        if parent.exists():
            if not parent.is_dir():
                return '路径不是普通目录：' + str(parent)
            # 仍继续向上检查是否存在链接祖先。
    existing = path
    while not existing.exists():
        existing = existing.parent
    if not os.access(str(existing), os.W_OK | os.X_OK) or not existing.stat().st_mode & 0o222:
        return '目录不可写，请检查目录权限：' + str(existing)
    return ''


def collect_env_checks(root_path=None, *, platform_name=None, browser_candidates=None):
    checks = []
    def add(name, status, message):
        checks.append(dict(name=name, status=status, message=sanitize(message)))
    version = sys.version_info[:2]
    add('python_runtime', 'error' if version < (3, 9) else 'ok' if version == (3, 11) else 'warn',
        'Python {}.{}；源码支持 3.9 及以上，推荐 Python 3.11。'.format(*version))
    errors = []
    for name in DEPENDENCIES:
        try:
            module = importlib.import_module(name)
            if name == 'rapidocr_onnxruntime':
                package = Path(module.__file__).parent
                models = list(package.rglob('*.onnx'))
                if any(not any(kind in p.name.lower() for p in models) for kind in ('det', 'rec', 'cls')):
                    errors.append('RapidOCR 本地 .onnx 模型缺失，请重新解压完整绿色包（开发环境重新安装 requirements.txt）')
        except Exception as exc:
            errors.append('{} 无法导入：{}'.format(name, sanitize(exc)))
    add('dependencies', 'error' if errors else 'ok', '；'.join(errors) if errors else 'Tk、Pillow、openpyxl、Playwright、RapidOCR 及本地模型齐全。')
    candidates = _browser_paths(platform_name or sys.platform) if browser_candidates is None else [Path(p) for p in browser_candidates]
    found = [p for p in candidates if p.is_file()]
    add('system_browser', 'ok' if found else 'error',
        '系统浏览器已找到：' + str(found[0]) if found else '未找到系统 Edge / Chrome；请安装 Microsoft Edge（推荐）或 Google Chrome，再运行自检。')
    root = Path(root_path) if root_path is not None else data_dir()
    lock_parent = default_lock_path().parent
    # macOS /tmp 是系统固定别名；仅规范化此内置默认位置，不放行用户目录链接。
    if (platform_name or sys.platform) == 'darwin' and lock_parent == Path('/tmp'):
        lock_parent = Path('/private/tmp')
    errors = [message for message in (_directory_error(root), _directory_error(lock_parent)) if message]
    add('data_and_lock_paths', 'error' if errors else 'ok', '；'.join(errors) if errors else '数据目录及单实例锁父目录可写且无符号链接。')
    add('qianniu_prerequisite', 'warn', '请逐店人工确认千牛登录正常（缺失根目录「自动上架」文件夹时预传会自动新建）；本离线自检不能验证店铺、登录或远程目录。')
    return dict(checks=checks, ok=not any(c['status'] == 'error' for c in checks),
                exit_code=int(any(c['status'] == 'error' for c in checks)))


def format_env_report(report):
    labels = dict(ok='通过', warn='提醒', error='缺失')
    names = dict(python_runtime='Python 运行时', dependencies='依赖与 OCR 模型', system_browser='系统浏览器',
                 data_and_lock_paths='数据及运行锁目录', qianniu_prerequisite='千牛准备清单')
    return '运行环境自检（离线）\n' + '\n'.join('[{}] {}：{}'.format(
        labels[c['status']], names[c['name']], c['message']) for c in report['checks'])


def main():
    report = collect_env_checks()
    print(format_env_report(report))
    return report['exit_code']


if __name__ == '__main__':
    raise SystemExit(main())
