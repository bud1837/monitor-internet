"""Monitoramento periódico do Wi-Fi: grava amostras e detecta eventos."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

from .config import Settings
from .db import Database, WifiRow
from .wifi import WifiAccessDenied, WifiError, WifiInfo, WifiReader, create_wifi_reader

log = logging.getLogger(__name__)

RETRY_S = 10.0
FLUSH_INTERVAL_S = 2.0

WIFI_EVENT_LABELS = {
    "connected": "Wi-Fi conectado",
    "disconnected": "Wi-Fi desconectado",
    "roam": "Troca de ponto de acesso",
    "network_change": "Troca de rede",
}


def wifi_event_label(kind: str) -> str:
    return WIFI_EVENT_LABELS.get(kind, kind)


@dataclass
class WifiEventMsg:
    kind: str
    ts: float
    detail: str = ""


def detect_events(prev: WifiInfo | None, cur: WifiInfo, ts: float) -> list[WifiEventMsg]:
    """Compara duas leituras consecutivas e devolve os eventos ocorridos entre elas."""
    if prev is None:
        return []
    if prev.connected and not cur.connected:
        return [WifiEventMsg("disconnected", ts, prev.ssid or "")]
    if not prev.connected and cur.connected:
        return [WifiEventMsg("connected", ts, f"{cur.ssid or '?'} ({cur.bssid or '?'})")]
    if prev.connected and cur.connected:
        if prev.ssid != cur.ssid:
            return [WifiEventMsg("network_change", ts, f"{prev.ssid or '?'} → {cur.ssid or '?'}")]
        if prev.bssid != cur.bssid:
            return [WifiEventMsg(
                "roam", ts, f"{cur.ssid or '?'}: {prev.bssid or '?'} → {cur.bssid or '?'}"
            )]
    return []


class WifiMonitor:
    """Lê o Wi-Fi em intervalo próprio. status: ok | no_adapter | access_denied | unavailable | stopped."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        reader: WifiReader | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self.db = db
        self.settings = settings.copy()
        self._reader = reader
        self._own_reader = reader is None
        self._clock = clock
        self.listeners: list[Callable[[WifiEventMsg], None]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._latest: WifiInfo | None = None
        self._latest_ts: float | None = None
        self._prev: WifiInfo | None = None
        self._buffer: list[WifiRow] = []
        self.status = "stopped"
        self.status_detail = ""

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self.status = "starting"
        self._thread = threading.Thread(target=self._loop, name="netmon-wifi", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)
            self._thread = None
        self.flush()
        if self._own_reader and self._reader:
            try:
                self._reader.close()
            except Exception:
                pass
            self._reader = None
        self.status = "stopped"

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def latest(self) -> WifiInfo | None:
        """Última leitura, ou None se não houver leitura recente."""
        with self._lock:
            if self._latest is None or self._latest_ts is None:
                return None
            if self._clock() - self._latest_ts > max(15.0, 5 * self.settings.wifi_interval_s):
                return None
            return self._latest

    def connected(self) -> bool | None:
        """True/False se o Wi-Fi está conectado; None se não há adaptador ou leitura."""
        info = self.latest()
        return None if info is None else info.connected

    def flush(self) -> None:
        with self._lock:
            rows, self._buffer = self._buffer, []
        if rows:
            try:
                self.db.add_wifi_samples(rows)
            except Exception:
                log.exception("erro ao gravar amostras de Wi-Fi")

    # ------------------------------------------------------------------ laço
    def _loop(self) -> None:
        interval = self.settings.wifi_interval_s
        last_flush = time.monotonic()
        next_read = time.monotonic()
        while not self._stop.is_set():
            wait = interval
            try:
                if self._reader is None:
                    self._reader = create_wifi_reader()
                info = self._reader.read()
                if info is None:
                    self._set_status("no_adapter")
                    self._clear_latest()
                    wait = RETRY_S
                else:
                    self._set_status("ok")
                    self._handle(info)
            except WifiAccessDenied as e:
                self._set_status("access_denied", str(e))
                self._clear_latest()
                wait = RETRY_S
            except WifiError as e:
                self._set_status("unavailable", str(e))
                self._clear_latest()
                wait = RETRY_S
            except Exception as e:  # nunca derruba a thread
                log.exception("erro inesperado ao ler o Wi-Fi")
                self._set_status("unavailable", str(e))
                self._clear_latest()
                wait = RETRY_S

            now = time.monotonic()
            if now - last_flush >= FLUSH_INTERVAL_S:
                last_flush = now
                self.flush()
            next_read += wait
            if next_read < now:
                next_read = now + wait
            self._stop.wait(max(0.0, next_read - time.monotonic()))

    def _set_status(self, status: str, detail: str = "") -> None:
        self.status = status
        self.status_detail = detail

    def _clear_latest(self) -> None:
        with self._lock:
            self._latest = None
            self._latest_ts = None
            self._prev = None

    def _handle(self, info: WifiInfo) -> None:
        ts = self._clock()
        events = detect_events(self._prev, info, ts)
        row = WifiRow(
            ts, info.connected,
            info.ssid if info.connected else None,
            info.bssid if info.connected else None,
            info.rssi_dbm if info.connected else None,
            info.signal_pct if info.connected else None,
            info.rx_mbps if info.connected else None,
            info.tx_mbps if info.connected else None,
            info.channel if info.connected else None,
            info.band if info.connected else None,
            info.phy if info.connected else None,
        )
        with self._lock:
            self._latest = info
            self._latest_ts = ts
            self._prev = info
            self._buffer.append(row)
        for ev in events:
            try:
                self.db.add_wifi_event(ev.ts, ev.kind, ev.detail)
            except Exception:
                log.exception("erro ao gravar evento de Wi-Fi")
            for fn in list(self.listeners):
                try:
                    fn(ev)
                except Exception:
                    log.exception("erro em ouvinte de evento de Wi-Fi")
