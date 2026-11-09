"""凭证存储接口（implementation-plan §9；硬性约束 6：凭证只落本地）。

- ``CredentialStore`` Protocol：put/get/delete 三方法接口。
- ``DPAPIStore``：Windows DPAPI（ctypes 调 crypt32 的 CryptProtectData/CryptUnprotectData）。
  代码就位但**未在 Windows 验证**〔缺口，implementation-plan §12/§9〕——非 Windows 平台
  构造即抛 NotImplementedError（显式不可用，不做假成功）；Windows 真机验证属 M6 验收。
- ``DevPlaintextStore``：macOS 开发降级实现（0600 单文件 JSON + 首次使用警告日志）。
  **禁用于打包形态**：YUNDIAN_DESKTOP_PACKAGED='1'（取值表 implementation-plan §3.3）
  时构造即抛 RuntimeError；环境变量名取合同包 ENV_NAMES，不另行硬编码（硬性约束 1）。
"""
import base64
import ctypes
import json
import logging
import os
import sys
from pathlib import Path
from typing import Dict, Optional, Protocol

from yundian_contracts import ENV_NAMES

logger = logging.getLogger(__name__)

_PACKAGED_VALUES = ('1', 'true', 'yes')  # §3.3：打包='1'；宽容同义值，方向是拒绝而非放行


class CredentialStore(Protocol):
    """本地凭证存储接口：明文只存在于调用方内存，落盘必须经实现方保护。"""

    def put(self, key: str, secret: bytes) -> None: ...

    def get(self, key: str) -> Optional[bytes]: ...

    def delete(self, key: str) -> None: ...


def _read_map(path: Path) -> Dict[str, str]:
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f'凭证文件损坏（顶层不是 JSON 对象）: {path}')
    return data


def _write_map(path: Path, data: Dict[str, str]) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, sort_keys=True)
    os.chmod(path, 0o600)  # 已存在文件可能带宽松权限，写后强制收敛


def _check_key(key: str) -> str:
    if not key or not isinstance(key, str):
        raise ValueError('凭证 key 必须是非空字符串')
    return key


def _reject_packaged() -> None:
    if os.environ.get(ENV_NAMES['DESKTOP_PACKAGED'], '').strip().lower() in _PACKAGED_VALUES:
        raise RuntimeError(
            'DevPlaintextStore 禁用于打包形态（%s=1）：请使用 DPAPIStore' % ENV_NAMES['DESKTOP_PACKAGED']
        )


class DevPlaintextStore:
    """macOS 开发降级：0600 单文件 JSON，值为 base64。仅限开发，禁用于打包形态。"""

    def __init__(self, path: Path):
        _reject_packaged()
        self._path = Path(path)
        self._warned = False

    def _warn_dev_fallback(self) -> None:
        if not self._warned:
            self._warned = True
            logger.warning(
                'DevPlaintextStore 为开发降级实现（明文落盘 %s），仅限 macOS 开发环境，禁用于打包形态',
                self._path,
            )

    def put(self, key: str, secret: bytes) -> None:
        _check_key(key)
        self._warn_dev_fallback()
        data = _read_map(self._path)
        data[key] = base64.b64encode(secret).decode('ascii')
        _write_map(self._path, data)

    def get(self, key: str) -> Optional[bytes]:
        _check_key(key)
        self._warn_dev_fallback()
        data = _read_map(self._path)
        value = data.get(key)
        return None if value is None else base64.b64decode(value.encode('ascii'))

    def delete(self, key: str) -> None:
        _check_key(key)
        self._warn_dev_fallback()
        data = _read_map(self._path)
        if key in data:
            del data[key]
            _write_map(self._path, data)


# ── Windows DPAPI（ctypes）────────────────────────────────────────────────────
# 未在 Windows 验证〔缺口〕：结构与调用序列按 MSDN CryptProtectData/CryptUnprotectData
# 编写，macOS 上仅能验证“构造即抛 NotImplementedError”，真实加解密待 Windows 真机验收（M6）。

if sys.platform == 'win32':  # pragma: no cover - Windows 分支未在真机验证
    import ctypes.wintypes as wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]

    def _make_blob(data: bytes) -> '_DATA_BLOB':
        buf = ctypes.create_string_buffer(data, max(len(data), 1))
        return _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    def _crypt_call(func, data: bytes, entropy: bytes) -> bytes:
        in_blob = _make_blob(data)
        ent_blob = _make_blob(entropy)
        out_blob = _DATA_BLOB()
        ok = func(ctypes.byref(in_blob), ctypes.byref(ent_blob), None, None, None, 0, ctypes.byref(out_blob))
        if not ok:
            raise OSError(ctypes.GetLastError(), 'DPAPI 调用失败')
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)

    _crypt32 = ctypes.WinDLL('crypt32')
    _protect = _crypt32.CryptProtectData
    _unprotect = _crypt32.CryptUnprotectData


class DPAPIStore:
    """Windows DPAPI 凭证存储：CryptProtectData/CryptUnprotectData（用户级保护），
    受保护 blob 以 base64 落 0600 单文件 JSON。

    未在 Windows 验证〔缺口〕——非 Windows 平台构造即抛 NotImplementedError。
    """

    def __init__(self, path: Path, entropy: bytes = b''):
        if sys.platform != 'win32':
            raise NotImplementedError(
                'DPAPIStore 仅在 Windows 可用（未在 Windows 验证〔缺口〕）；macOS 开发请用 DevPlaintextStore'
            )
        self._path = Path(path)
        self._entropy = entropy

    def put(self, key: str, secret: bytes) -> None:
        _check_key(key)
        data = _read_map(self._path)
        data[key] = base64.b64encode(_protect(secret, self._entropy)).decode('ascii')
        _write_map(self._path, data)

    def get(self, key: str) -> Optional[bytes]:
        _check_key(key)
        value = _read_map(self._path).get(key)
        return None if value is None else _unprotect(base64.b64decode(value.encode('ascii')), self._entropy)

    def delete(self, key: str) -> None:
        _check_key(key)
        data = _read_map(self._path)
        if key in data:
            del data[key]
            _write_map(self._path, data)
