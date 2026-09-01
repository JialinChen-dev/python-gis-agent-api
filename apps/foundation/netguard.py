"""SSRF 防护：校验对外请求 URL 只指向公网地址（回调 URL 与 Lead HTTP 工具共用）。

拒绝：非 http/https 协议、localhost 等内网主机名、解析结果为私网/环回/链路本地/
保留/组播地址的目标（含云元数据地址 169.254.169.254）。解析失败视为非法。
"""
import ipaddress
import socket
from urllib.parse import urlparse

_BLOCKED_HOSTNAMES = {"localhost", "metadata", "metadata.google.internal"}
_BLOCKED_SUFFIXES = (".local", ".internal", ".localhost")


def _ip_allowed(ip_text):
    try:
        addr = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    return not (
        addr.is_private or addr.is_loopback or addr.is_link_local
        or addr.is_reserved or addr.is_multicast or addr.is_unspecified
    )


def validate_public_url(url, *, schemes=("http", "https")):
    """校验 URL 可安全外发（仅公网目标）；非法抛 ValueError，合法返回原 URL。"""
    if not url or not isinstance(url, str):
        raise ValueError("URL 为空")
    parsed = urlparse(url)
    if parsed.scheme not in schemes:
        raise ValueError(f"仅允许 {'/'.join(schemes)} 协议")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("URL 缺少主机名")
    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_SUFFIXES):
        raise ValueError(f"禁止访问内网主机: {host}")
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError as exc:
        raise ValueError(f"主机无法解析: {host}") from exc
    for info in infos:
        ip = info[4][0]
        if not _ip_allowed(ip):
            raise ValueError(f"禁止访问非公网地址: {host} → {ip}")
    return url


def is_public_url(url, *, schemes=("http", "https")):
    """validate_public_url 的布尔包装（不抛异常）。"""
    try:
        validate_public_url(url, schemes=schemes)
        return True
    except ValueError:
        return False
