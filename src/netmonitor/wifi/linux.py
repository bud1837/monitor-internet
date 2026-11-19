"""Leitura do Wi-Fi no Linux: `iw` (preferido), com `nmcli` e /proc/net/wireless como apoio."""

from __future__ import annotations

import os
import re
import shutil
import subprocess

from .base import (
    WifiInfo,
    WifiReader,
    WifiUnavailable,
    band_from_freq,
    channel_from_freq,
    dbm_from_pct,
    pct_from_dbm,
)

_ENV = {**os.environ, "LC_ALL": "C", "LANG": "C"}


def find_wireless_interfaces(sys_net: str = "/sys/class/net") -> list[str]:
    try:
        names = sorted(os.listdir(sys_net))
    except OSError:
        return []
    return [
        n for n in names
        if os.path.isdir(os.path.join(sys_net, n, "wireless"))
        or os.path.exists(os.path.join(sys_net, n, "phy80211"))
    ]


def _phy_from_bitrate(text: str) -> str | None:
    if "EHT-" in text:
        return "Wi-Fi 7 (802.11be)"
    if "HE-" in text:
        return "Wi-Fi 6 (802.11ax)"
    if "VHT-" in text:
        return "Wi-Fi 5 (802.11ac)"
    if "MCS" in text:
        return "Wi-Fi 4 (802.11n)"
    return None


def parse_iw_link(text: str, iface: str = "") -> WifiInfo:
    """Interpreta a saída de `iw dev <iface> link`."""
    info = WifiInfo(connected=False, iface=iface)
    m = re.search(r"Connected to ([0-9a-fA-F:]{17})", text)
    if not m:
        return info
    info.connected = True
    info.bssid = m.group(1).lower()
    phy = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("SSID:"):
            info.ssid = line[5:].strip()
        elif line.startswith("freq:"):
            try:
                info.freq_mhz = int(float(line[5:].strip().split()[0]))
            except (ValueError, IndexError):
                pass
        elif line.startswith("signal:"):
            m2 = re.search(r"(-?\d+(?:\.\d+)?)", line)
            if m2:
                info.rssi_dbm = float(m2.group(1))
        elif line.startswith("rx bitrate:") or line.startswith("tx bitrate:"):
            m2 = re.search(r"(\d+(?:\.\d+)?)\s*MBit/s", line)
            if m2:
                if line.startswith("rx"):
                    info.rx_mbps = float(m2.group(1))
                else:
                    info.tx_mbps = float(m2.group(1))
            phy = _phy_from_bitrate(line) or phy
    info.signal_pct = pct_from_dbm(info.rssi_dbm)
    info.band = band_from_freq(info.freq_mhz)
    info.channel = channel_from_freq(info.freq_mhz)
    info.phy = phy
    return info


def parse_nmcli(text: str, iface: str = "") -> WifiInfo:
    """Interpreta `nmcli -t -f ACTIVE,SSID,BSSID,FREQ,RATE,SIGNAL dev wifi`."""
    info = WifiInfo(connected=False, iface=iface)
    for line in text.splitlines():
        # No modo -t os ':' dentro dos campos vêm escapados como '\:'.
        parts = [p.replace("\\:", ":").replace("\\\\", "\\")
                 for p in re.split(r"(?<!\\):", line.strip())]
        if len(parts) < 6 or parts[0] != "yes":
            continue
        info.connected = True
        info.ssid = parts[1] or None
        info.bssid = parts[2].lower() or None
        m = re.search(r"(\d+)", parts[3])
        if m:
            info.freq_mhz = int(m.group(1))
        m = re.search(r"(\d+(?:\.\d+)?)", parts[4])
        if m:
            info.rx_mbps = info.tx_mbps = float(m.group(1))
        try:
            info.signal_pct = float(parts[5])
        except ValueError:
            pass
        info.rssi_dbm = dbm_from_pct(info.signal_pct)
        info.band = band_from_freq(info.freq_mhz)
        info.channel = channel_from_freq(info.freq_mhz)
        break
    return info


def parse_proc_wireless(text: str, iface: str) -> float | None:
    """Nível de sinal (dBm) da interface em /proc/net/wireless."""
    for line in text.splitlines()[2:]:
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        if name.strip() != iface:
            continue
        cols = rest.split()
        if len(cols) >= 3:
            try:
                level = float(cols[2].rstrip("."))
            except ValueError:
                return None
            return level if level < 0 else None
    return None


class LinuxWifiReader(WifiReader):
    def __init__(self) -> None:
        self._iw = shutil.which("iw") or next(
            (p for p in ("/usr/sbin/iw", "/sbin/iw") if os.path.exists(p)), None
        )
        self._nmcli = shutil.which("nmcli")

    def _run(self, args: list[str]) -> str | None:
        try:
            out = subprocess.run(
                args, capture_output=True, text=True, timeout=5, env=_ENV, check=False
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return out.stdout if out.returncode == 0 else None

    def read(self) -> WifiInfo | None:
        ifaces = find_wireless_interfaces()
        if not ifaces:
            return None
        if not self._iw and not self._nmcli:
            raise WifiUnavailable("instale o pacote 'iw' ou o NetworkManager para ler o Wi-Fi")
        first: WifiInfo | None = None
        for iface in ifaces:
            info = None
            if self._iw:
                out = self._run([self._iw, "dev", iface, "link"])
                if out is not None:
                    info = parse_iw_link(out, iface)
            if info is None and self._nmcli:
                out = self._run([
                    self._nmcli, "-t", "-f", "ACTIVE,SSID,BSSID,FREQ,RATE,SIGNAL",
                    "dev", "wifi", "list", "ifname", iface, "--rescan", "no",
                ])
                if out is not None:
                    info = parse_nmcli(out, iface)
            if info is None:
                continue
            if info.connected:
                if info.rssi_dbm is None:
                    try:
                        with open("/proc/net/wireless", encoding="ascii", errors="replace") as f:
                            info.rssi_dbm = parse_proc_wireless(f.read(), iface)
                        info.signal_pct = pct_from_dbm(info.rssi_dbm)
                    except OSError:
                        pass
                return info
            first = first or info
        if first is None:
            raise WifiUnavailable("não foi possível consultar o adaptador Wi-Fi")
        return first
