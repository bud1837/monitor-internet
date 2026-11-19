"""Leitura da qualidade do Wi-Fi (Windows: API WLAN nativa; Linux: iw / nmcli)."""

from __future__ import annotations

import sys

from .base import (
    WifiAccessDenied,
    WifiError,
    WifiInfo,
    WifiReader,
    WifiUnavailable,
    signal_quality_label,
)

__all__ = [
    "WifiAccessDenied", "WifiError", "WifiInfo", "WifiReader", "WifiUnavailable",
    "create_wifi_reader", "signal_quality_label",
]


def create_wifi_reader() -> WifiReader:
    if sys.platform == "win32":
        from .windows import WindowsWifiReader

        return WindowsWifiReader()
    from .linux import LinuxWifiReader

    return LinuxWifiReader()
