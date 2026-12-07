"""Configurações do aplicativo e caminhos de dados."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import APP_ID

MIN_INTERVAL = 0.1
MAX_INTERVAL = 3600.0
MIN_WIFI_INTERVAL = 1.0
MAX_WIFI_INTERVAL = 600.0
MIN_DNS_INTERVAL = 5.0
MAX_DNS_INTERVAL = 300.0
MAX_TARGETS = 8
MIN_SPEED_INTERVAL = 1.0  # minutos
MAX_SPEED_INTERVAL = 1440.0
THEMES = ("system", "light", "dark")


def _base_dirs() -> tuple[Path, Path]:
    """Retorna (pasta de configuração, pasta de dados)."""
    override = os.environ.get("NETMONITOR_HOME")
    if override:
        p = Path(override)
        return p, p
    if sys.platform == "win32":
        cfg = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return cfg / APP_ID, data / APP_ID
    cfg = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return cfg / "monitor-internet", data / "monitor-internet"


def config_path() -> Path:
    return _base_dirs()[0] / "config.json"


def data_dir() -> Path:
    return _base_dirs()[1]


def db_path() -> Path:
    return data_dir() / "dados.db"


def log_path() -> Path:
    return data_dir() / "monitor.log"


@dataclass
class Settings:
    # --- conexão ---
    interval_s: float = 1.0
    timeout_s: float = 1.0
    targets: list[str] = field(default_factory=lambda: ["1.1.1.1", "8.8.8.8"])
    ping_method: str = "auto"  # auto | icmp | tcp
    monitor_gateway: bool = True
    outage_threshold_s: float = 2.0
    stats_window_s: float = 60.0
    # --- diagnóstico avançado ---
    dns_check_enabled: bool = True
    dns_interval_s: float = 15.0
    dns_domain: str = "cloudflare.com"
    captive_check_enabled: bool = True
    ipv6_enabled: bool = True
    # --- Wi-Fi ---
    wifi_enabled: bool = True
    wifi_interval_s: float = 1.0
    # --- teste de velocidade ---
    speedtest_enabled: bool = False
    speedtest_interval_min: float = 60.0
    # --- aparência ---
    theme: str = "system"  # system | light | dark
    # --- dados ---
    raw_retention_days: int = 7
    # --- sistema ---
    start_with_system: bool = False
    start_minimized: bool = True
    close_to_tray: bool = True
    # --- notificações ---
    notify_outage: bool = True
    notify_after_s: float = 5.0
    notify_restore: bool = True
    notify_sound: bool = False
    notify_weak_wifi: bool = False
    weak_wifi_dbm: int = -75
    weak_wifi_after_s: float = 30.0

    def normalize(self) -> "Settings":
        """Garante que todos os valores estão dentro dos limites válidos."""
        self.interval_s = _clamp(_num(self.interval_s, 1.0), MIN_INTERVAL, MAX_INTERVAL)
        self.interval_s = round(self.interval_s, 3)
        self.timeout_s = _clamp(_num(self.timeout_s, 1.0), 0.05, 10.0)
        targets: list[str] = []
        for t in self.targets if isinstance(self.targets, list) else []:
            t = str(t).strip()
            if t and t not in targets:
                targets.append(t)
        self.targets = targets[:MAX_TARGETS] or ["1.1.1.1", "8.8.8.8"]
        if self.ping_method not in ("auto", "icmp", "tcp"):
            self.ping_method = "auto"
        self.outage_threshold_s = _clamp(_num(self.outage_threshold_s, 2.0), 0.0, 600.0)
        self.stats_window_s = _clamp(_num(self.stats_window_s, 60.0), 5.0, 3600.0)
        self.wifi_interval_s = _clamp(
            _num(self.wifi_interval_s, 1.0), MIN_WIFI_INTERVAL, MAX_WIFI_INTERVAL
        )
        self.speedtest_interval_min = _clamp(
            _num(self.speedtest_interval_min, 60.0), MIN_SPEED_INTERVAL, MAX_SPEED_INTERVAL)
        if self.theme not in THEMES:
            self.theme = "system"
        self.raw_retention_days = int(_clamp(_num(self.raw_retention_days, 7), 1, 3650))
        self.dns_interval_s = _clamp(
            _num(self.dns_interval_s, 15.0), MIN_DNS_INTERVAL, MAX_DNS_INTERVAL
        )
        dom = str(self.dns_domain).strip() if self.dns_domain else ""
        self.dns_domain = dom or "cloudflare.com"
        self.notify_after_s = _clamp(_num(self.notify_after_s, 5.0), 0.0, 3600.0)
        self.weak_wifi_dbm = int(_clamp(_num(self.weak_wifi_dbm, -75), -100, -30))
        self.weak_wifi_after_s = _clamp(_num(self.weak_wifi_after_s, 30.0), 1.0, 3600.0)
        for name in (
            "monitor_gateway", "wifi_enabled", "start_with_system", "start_minimized",
            "close_to_tray", "notify_outage", "notify_restore", "notify_sound",
            "notify_weak_wifi", "speedtest_enabled", "dns_check_enabled",
            "captive_check_enabled", "ipv6_enabled",
        ):
            setattr(self, name, bool(getattr(self, name)))
        return self

    def copy(self) -> "Settings":
        return Settings.from_dict(asdict(self))

    @classmethod
    def from_dict(cls, data: dict) -> "Settings":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known}).normalize()

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or config_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return cls.from_dict(data)
        except (OSError, ValueError, TypeError):
            pass
        return cls().normalize()

    def save(self, path: Path | None = None) -> None:
        path = path or config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)


def _num(value, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if v == v else default  # descarta NaN


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))
