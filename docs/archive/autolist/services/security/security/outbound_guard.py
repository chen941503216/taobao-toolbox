"""出站请求防护（implementation-plan §9；硬性约束 8）。

- 仅允许 http/https，其余 scheme 一律拒绝；
- 请求前校验 host：拒绝 localhost、环回、私有、保留、链路本地、组播、未指定地址
  （标准库 ipaddress；CGNAT 100.64.0.0/10 在 Python 3.9 的 is_private 不含该段，显式加拒）；
- IPv4-mapped IPv6（::ffff:a.b.c.d）先解包按 IPv4 判定，防跨版本行为差异绕过；
- 域名字面量（非 IP）：本地域名清单（original-contracts §13.4 blocked_domains 含
  localhost/127.0.0.1，后者走 IP 分支）拒绝，其余放行。本函数不做 DNS 解析——
  保持确定性与零网络 IO；DNS rebinding 防护由调用方在连接层对实际对端 IP 复检本函数；
- dry_run 模式对一切网络请求抛 NetworkDisabledInDryRun（M2 双保险，禁止假成功路径）。
"""
import ipaddress
from typing import Any, Set
from urllib.parse import urlsplit

ALLOWED_SCHEMES = ('http', 'https')

# 显式加拒的特殊段：Python 3.9 的 is_private 不含 CGNAT 共享地址空间；
# NAT64 前缀 64:ff9b::/96 与文档段 2001:db8::/32 已被 is_private 覆盖（3.9 实测）。
_EXTRA_DENIED_V4 = (ipaddress.ip_network('100.64.0.0/10'),)

# 域名字面量黑名单（original-contracts §13.4 blocked_domains 的域名部分；127.0.0.1 走 IP 分支）
BLOCKED_HOSTNAMES: Set[str] = {'localhost', 'localhost.localdomain', 'ip6-localhost', 'ip6-loopback'}


class OutboundGuardError(ValueError):
    """出站请求被防护策略拒绝的基类。"""


class UnsafeSchemeError(OutboundGuardError):
    pass


class BlockedHostError(OutboundGuardError):
    pass


class NetworkDisabledInDryRun(OutboundGuardError):
    """dry-run 模式禁网：真实网络请求不可用，必须显式失败而非假成功。"""


def _flags_or_extra_denied(addr: Any) -> bool:
    if (
        addr.is_loopback
        or addr.is_private
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    ):
        return True
    if addr.version == 4:
        return any(addr in net for net in _EXTRA_DENIED_V4)
    return False


def _split_host_port(host: str) -> str:
    """剥离端口与 IPv6 方括号：'127.0.0.1:8765'→'127.0.0.1'，'[::1]:80'→'::1'。"""
    host = host.strip()
    if host.startswith('['):
        return host[1 : host.find(']')] if ']' in host else host[1:]
    if host.count(':') == 1:  # 恰一个冒号 = v4:port；裸 IPv6 冒号更多
        return host.rsplit(':', 1)[0]
    return host


def is_host_allowed(host: str) -> bool:
    """host 是否允许出站：IP 字面量按地址类别判定；域名按本地域名黑名单判定。"""
    if not isinstance(host, str):
        return False
    literal = _split_host_port(host).rstrip('.').lower()
    if not literal or any(ch.isspace() or ch in '/\\?' for ch in literal):
        return False
    if literal in BLOCKED_HOSTNAMES:
        return False
    try:
        addr = ipaddress.ip_address(literal)
    except ValueError:
        return True  # 普通域名（无 DNS 解析，见模块 docstring）
    mapped = getattr(addr, 'ipv4_mapped', None)  # ::ffff:a.b.c.d → 按 IPv4 复检
    if mapped is not None:
        return not _flags_or_extra_denied(mapped)
    return not _flags_or_extra_denied(addr)


def assert_url_allowed(url: str, *, mode: str = 'normal') -> None:
    """断言 URL 可出站（不通过即抛对应 OutboundGuardError 子类）。

    判定顺序：scheme → dry_run → host。mode='dry_run' 对一切网络请求抛
    NetworkDisabledInDryRun（M2 明确不触网的双保险）。
    """
    parts = urlsplit(url)
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise UnsafeSchemeError(f'仅允许 http/https 出站请求，拒绝 scheme={parts.scheme!r}: {url!r}')
    if mode == 'dry_run':
        raise NetworkDisabledInDryRun(f'dry-run 模式禁止真实网络请求: {url!r}')
    hostname = parts.hostname
    if not hostname:
        raise BlockedHostError(f'URL 缺少 host: {url!r}')
    if not is_host_allowed(hostname):
        raise BlockedHostError(f'host 被出站防护拒绝（localhost/环回/私有/保留地址）: {hostname!r}')
