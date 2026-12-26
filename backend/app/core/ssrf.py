"""SSRF guard for administrator-configured service endpoints."""
from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.core.errors import AppError

BLOCKED_HOSTNAMES: frozenset[str] = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "metadata",
        "instance-data",
    }
)

BLOCKED_IPS: frozenset[ipaddress.IPv4Address | ipaddress.IPv6Address] = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("169.254.170.2"),
        ipaddress.ip_address("100.100.100.200"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)

_SIIT_TRANSLATED_NET = ipaddress.IPv6Network("::ffff:0:0:0/96")
_NAT64_WELL_KNOWN_NET = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_NET = ipaddress.IPv6Network("64:ff9b:1::/48")
_SIXTOFOUR_NET = ipaddress.IPv6Network("2002::/16")
_TEREDO_NET = ipaddress.IPv6Network("2001:0000::/32")
_IPV4_COMPAT_NET = ipaddress.IPv6Network("::/96")
_IPV6_UNSPECIFIED = ipaddress.IPv6Address("::")
_IPV6_LOOPBACK = ipaddress.IPv6Address("::1")
_ISATAP_IIDS = (b"\x00\x00\x5e\xfe", b"\x02\x00\x5e\xfe")
_IPV6_ZONE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_HOSTNAME_RE = re.compile(
    r"^[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?(?:\.[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?)*$"
)


@dataclass(frozen=True)
class SsrfValidationResult:
    normalized_url: str
    lan_warning: bool


def _extract_embedded_ipv4(ip: ipaddress.IPv6Address) -> tuple[ipaddress.IPv4Address, ...]:
    embedded: list[ipaddress.IPv4Address] = []
    if ip.ipv4_mapped is not None:
        embedded.append(ip.ipv4_mapped)
    if ip in _SIIT_TRANSLATED_NET:
        embedded.append(ipaddress.IPv4Address(ip.packed[-4:]))
    if ip in _NAT64_WELL_KNOWN_NET or ip in _NAT64_LOCAL_NET:
        embedded.append(ipaddress.IPv4Address(ip.packed[-4:]))
    if ip in _SIXTOFOUR_NET:
        embedded.append(ipaddress.IPv4Address(ip.packed[2:6]))
    if ip in _TEREDO_NET:
        embedded.append(ipaddress.IPv4Address(bytes(b ^ 0xFF for b in ip.packed[12:16])))
        embedded.append(ipaddress.IPv4Address(ip.packed[4:8]))
    if ip in _IPV4_COMPAT_NET and ip not in (_IPV6_UNSPECIFIED, _IPV6_LOOPBACK):
        embedded.append(ipaddress.IPv4Address(ip.packed[-4:]))
    if ip.packed[8:12] in _ISATAP_IIDS:
        embedded.append(ipaddress.IPv4Address(ip.packed[12:16]))
    return tuple(embedded)


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        packed = socket.inet_aton(host)
    except (OSError, ValueError):
        return None
    return ipaddress.IPv4Address(packed)


def _check_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.scope_id:
        ip = ipaddress.IPv6Address(ip.packed)

    if ip in BLOCKED_IPS:
        raise AppError(400, "SSRF_BLOCKED", "禁止访问云元数据地址")
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        raise AppError(400, "SSRF_BLOCKED", "禁止访问链路本地或保留地址")

    embedded_lan = False
    if isinstance(ip, ipaddress.IPv6Address):
        for embedded_v4 in _extract_embedded_ipv4(ip):
            if _check_ip(embedded_v4):
                embedded_lan = True

    if ip.is_private or ip.is_loopback or embedded_lan:
        return True
    return False


def validate_endpoint_url(raw_url: str, *, resolve_dns: bool = False) -> SsrfValidationResult:
    cleaned = (raw_url or "").strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in cleaned):
        raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 包含非法控制字符")
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 主机名无效") from exc
    if port is not None and port == 0:
        raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 端口无效")

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise AppError(400, "SSRF_INVALID_SCHEME", "仅支持 http 或 https 协议")

    if "\\" in parsed.netloc:
        raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 主机名无效")

    hostname = parsed.hostname
    netloc_hostport = parsed.netloc.rsplit("@", 1)[-1]
    if not hostname or not netloc_hostport:
        raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 缺少有效主机名")

    is_ipv6 = False
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    if netloc_hostport.startswith("["):
        if "]" not in netloc_hostport:
            raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 主机名无效")
        _, bracket_rest = netloc_hostport.split("]", 1)
        if bracket_rest and not bracket_rest.startswith(":"):
            raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 主机名无效")
        host = hostname.lower()
        ip_obj = _parse_ip_literal(host)
        if not isinstance(ip_obj, ipaddress.IPv6Address):
            raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 主机名无效")
        is_ipv6 = True
    else:
        host_part = netloc_hostport.rsplit(":", 1)[0] if ":" in netloc_hostport else netloc_hostport
        if "[" in host_part or "]" in host_part or ":" in host_part:
            ip_obj = _parse_ip_literal(hostname.lower())
            if not isinstance(ip_obj, ipaddress.IPv6Address):
                raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 主机名无效")
            host = hostname.lower()
            is_ipv6 = True
        else:
            try:
                host = hostname.encode("idna").decode("ascii").rstrip(".").lower()
            except UnicodeError as exc:
                raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 主机名无效") from exc
            if not host:
                raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 缺少有效主机名")

    if is_ipv6 and "%" in host:
        scope_host = host.replace("%25", "%")
        _, zone_id = scope_host.split("%", 1)
        if not zone_id or not _IPV6_ZONE_RE.fullmatch(zone_id):
            raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 主机名无效")

    if host in BLOCKED_HOSTNAMES or host.endswith(".metadata.google.internal"):
        raise AppError(400, "SSRF_BLOCKED", "禁止访问云元数据地址")

    lan_warning = False
    if ip_obj is None:
        ip_obj = _parse_ip_literal(host)
    if ip_obj is not None:
        lan_warning = _check_ip(ip_obj)
        host = str(ip_obj)
    else:
        if len(host) > 253 or not _HOSTNAME_RE.fullmatch(host):
            raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 主机名无效")
        lan_warning = (
            host in {"localhost", "localhost.localdomain"}
            or host.endswith((".local", ".internal", ".lan", ".home"))
        )
        if resolve_dns:
            try:
                infos = socket.getaddrinfo(host, None)
            except socket.gaierror as exc:
                raise AppError(400, "SSRF_DNS_FAILED", f"无法解析端点域名: {host}") from exc
            for info in infos:
                addr_str = info[4][0].split("%", 1)[0]
                try:
                    resolved_ip = ipaddress.ip_address(addr_str)
                except ValueError:
                    continue
                if _check_ip(resolved_ip):
                    lan_warning = True

    if is_ipv6:
        normalized_netloc = f"[{host}]:{port}" if port is not None else f"[{host}]"
    else:
        normalized_netloc = f"{host}:{port}" if port is not None else host

    normalized_url = urlunsplit(
        (scheme, normalized_netloc, parsed.path.rstrip("/"), parsed.query, "")
    )
    try:
        hx_url = httpx.URL(normalized_url)
        hx_raw_host = hx_url.raw_host.decode("ascii", errors="strict").rstrip(".").lower()
        hx_host = (
            hx_url.host.lower()
            if is_ipv6
            else hx_url.host.encode("idna").decode("ascii").rstrip(".").lower()
        )
    except (httpx.InvalidURL, UnicodeError) as exc:
        raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 主机名无效") from exc

    if hx_raw_host != host or hx_host != host:
        raise AppError(400, "SSRF_INVALID_HOST", "端点 URL 主机名无效")

    return SsrfValidationResult(normalized_url=normalized_url, lan_warning=lan_warning)
