"""Métodos de ping: ICMP nativo (Windows/Linux) e TCP como alternativa."""

from __future__ import annotations

import ipaddress
import socket
import sys

from .base import Pinger, PingUnavailable
from .tcp import TcpPinger

__all__ = [
    "Pinger", "PingUnavailable", "TcpPinger", "create_pinger", "create_pinger6",
    "resolve_ipv4", "resolve_ipv6",
]


def create_pinger(method: str = "auto") -> Pinger:
    """Cria o pinger conforme o método pedido.

    auto: tenta ICMP e cai para TCP se o ICMP não estiver disponível.
    """
    if method == "tcp":
        return TcpPinger()
    try:
        if sys.platform == "win32":
            from .windows import WindowsIcmpPinger

            return WindowsIcmpPinger()
        from .linux import LinuxIcmpPinger

        return LinuxIcmpPinger()
    except PingUnavailable:
        if method == "icmp":
            raise
        return TcpPinger()


def create_pinger6(method: str = "auto") -> Pinger:
    """Cria o pinger IPv6 (ICMPv6 nativo, com TCP como alternativa)."""
    if method == "tcp":
        return TcpPinger()
    try:
        if sys.platform == "win32":
            from .windows import WindowsIcmp6Pinger

            return WindowsIcmp6Pinger()
        from .linux import LinuxIcmp6Pinger

        return LinuxIcmp6Pinger()
    except PingUnavailable:
        if method == "icmp":
            raise
        return TcpPinger()


def resolve_ipv4(host: str) -> str | None:
    """Resolve um nome ou endereço para IPv4. Retorna None se não for possível."""
    host = host.strip()
    try:
        return str(ipaddress.IPv4Address(host))
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return None
    return infos[0][4][0] if infos else None


def resolve_ipv6(host: str) -> str | None:
    """Resolve um nome ou endereço para IPv6. Retorna None se não for possível."""
    host = host.strip()
    try:
        return str(ipaddress.IPv6Address(host))
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET6, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return None
    return infos[0][4][0] if infos else None
