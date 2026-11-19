"""Descobre o endereço do roteador (gateway padrão)."""

from __future__ import annotations

import socket
import struct
import sys


def default_gateway() -> str | None:
    """Retorna o IPv4 do gateway padrão, ou None se não houver rota."""
    try:
        if sys.platform == "win32":
            return _gateway_windows()
        return _gateway_linux()
    except Exception:
        return None


def _gateway_windows() -> str | None:
    import ctypes
    from ctypes import wintypes

    class MIB_IPFORWARDROW(ctypes.Structure):
        _fields_ = [(name, wintypes.DWORD) for name in (
            "dwForwardDest", "dwForwardMask", "dwForwardPolicy", "dwForwardNextHop",
            "dwForwardIfIndex", "dwForwardType", "dwForwardProto", "dwForwardAge",
            "dwForwardNextHopAS", "dwForwardMetric1", "dwForwardMetric2",
            "dwForwardMetric3", "dwForwardMetric4", "dwForwardMetric5",
        )]

    lib = ctypes.WinDLL("iphlpapi")
    lib.GetBestRoute.restype = wintypes.DWORD
    lib.GetBestRoute.argtypes = [wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(MIB_IPFORWARDROW)]
    row = MIB_IPFORWARDROW()
    dest = struct.unpack("<I", socket.inet_aton("1.1.1.1"))[0]
    if lib.GetBestRoute(dest, 0, ctypes.byref(row)) != 0:
        return None
    if row.dwForwardNextHop == 0:
        return None
    ip = socket.inet_ntoa(struct.pack("<I", row.dwForwardNextHop))
    # Rota direta (sem roteador) devolve o próprio destino.
    return None if ip in ("1.1.1.1", "0.0.0.0") else ip


def parse_proc_route(text: str) -> str | None:
    """Extrai o gateway padrão do conteúdo de /proc/net/route."""
    best: tuple[int, str] | None = None
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 8:
            continue
        dest, gw, flags, metric, mask = parts[1], parts[2], parts[3], parts[6], parts[7]
        try:
            if int(dest, 16) != 0 or int(mask, 16) != 0:
                continue
            if not int(flags, 16) & 0x2:  # RTF_GATEWAY
                continue
            ip = socket.inet_ntoa(struct.pack("<I", int(gw, 16)))
            m = int(metric)
        except (ValueError, OSError, struct.error):
            continue
        if best is None or m < best[0]:
            best = (m, ip)
    return best[1] if best else None


def _gateway_linux() -> str | None:
    with open("/proc/net/route", encoding="ascii", errors="replace") as f:
        return parse_proc_route(f.read())
