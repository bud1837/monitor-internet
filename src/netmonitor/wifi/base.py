from __future__ import annotations

from dataclasses import dataclass


class WifiError(Exception):
    """Falha ao ler o estado do Wi-Fi."""


class WifiAccessDenied(WifiError):
    """O sistema negou acesso aos dados de Wi-Fi (no Windows: localização desligada)."""


class WifiUnavailable(WifiError):
    """Não há como ler o Wi-Fi neste sistema (serviço ou ferramenta ausente)."""


@dataclass
class WifiInfo:
    """Leitura do estado do Wi-Fi em um instante."""

    connected: bool = False
    iface: str = ""
    ssid: str | None = None
    bssid: str | None = None
    rssi_dbm: float | None = None
    signal_pct: float | None = None
    rx_mbps: float | None = None
    tx_mbps: float | None = None
    channel: int | None = None
    freq_mhz: int | None = None
    band: str | None = None
    phy: str | None = None


class WifiReader:
    def read(self) -> WifiInfo | None:
        """Devolve o estado atual, ou None se não houver adaptador Wi-Fi."""
        raise NotImplementedError

    def close(self) -> None:
        pass


def band_from_freq(freq_mhz: int | None) -> str | None:
    if not freq_mhz:
        return None
    if 2400 <= freq_mhz < 2500:
        return "2,4 GHz"
    if 4900 <= freq_mhz < 5925:
        return "5 GHz"
    if 5925 <= freq_mhz <= 7125:
        return "6 GHz"
    return None


def channel_from_freq(freq_mhz: int | None) -> int | None:
    if not freq_mhz:
        return None
    if freq_mhz == 2484:
        return 14
    if 2412 <= freq_mhz <= 2472:
        return (freq_mhz - 2407) // 5
    if 5000 <= freq_mhz < 5925:
        return (freq_mhz - 5000) // 5
    if 5955 <= freq_mhz <= 7115:
        return (freq_mhz - 5950) // 5
    return None


def pct_from_dbm(dbm: float | None) -> float | None:
    """Converte dBm para a escala de 0 a 100% (-100 dBm = 0%, -50 dBm = 100%)."""
    if dbm is None:
        return None
    return float(max(0.0, min(100.0, 2.0 * (dbm + 100.0))))


def dbm_from_pct(pct: float | None) -> float | None:
    if pct is None:
        return None
    return pct / 2.0 - 100.0


def signal_quality_label(dbm: float | None) -> str:
    if dbm is None:
        return "-"
    if dbm >= -55:
        return "Excelente"
    if dbm >= -67:
        return "Bom"
    if dbm >= -75:
        return "Regular"
    return "Fraco"
