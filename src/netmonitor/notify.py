"""Regras de notificação: queda, retorno da conexão e sinal de Wi-Fi fraco."""

from __future__ import annotations

import time
from typing import Callable

from .config import Settings
from .fmt import fmt_dt, fmt_duration
from .monitor import Event, cause_label
from .wifi import WifiInfo

WEAK_HYSTERESIS_DB = 3.0


class Notifier:
    """Decide quando avisar. O envio em si é feito pela função `send(título, texto, nível)`,
    com nível 'critical', 'info' ou 'warning'."""

    def __init__(
        self,
        settings: Settings,
        send: Callable[[str, str, str], None],
        clock: Callable[[], float] = time.time,
    ):
        self.settings = settings
        self._send = send
        self._clock = clock
        self._outage_start: float | None = None
        self._outage_cause = "unknown"
        self._outage_notified = False
        self._weak_since: float | None = None
        self._weak_notified = False

    def on_event(self, ev: Event) -> None:
        s = self.settings
        if ev.kind == "outage_start":
            self._outage_start = ev.ts
            self._outage_cause = ev.cause
            self._outage_notified = False
            self.poll()
        elif ev.kind == "outage_end":
            duration = ev.duration or 0.0
            if self._outage_notified:
                if s.notify_restore:
                    self._send(
                        "Conexão restabelecida",
                        f"A internet voltou às {fmt_dt(ev.ts, False)}, após "
                        f"{fmt_duration(duration)} fora.\nCausa provável: {cause_label(ev.cause)}.",
                        "info",
                    )
            elif s.notify_outage and self._outage_start is not None and duration >= s.notify_after_s:
                # A queda terminou antes de dar tempo de avisar: um único aviso resume as duas coisas.
                self._send(
                    "Queda de conexão",
                    f"A internet ficou fora por {fmt_duration(duration)} "
                    f"({fmt_dt(ev.start_ts, False)} – {fmt_dt(ev.ts, False)}).\n"
                    f"Causa provável: {cause_label(ev.cause)}.",
                    "warning",
                )
            self._outage_start = None
            self._outage_notified = False

    def poll(self, now: float | None = None) -> None:
        """Chamado periodicamente: dispara o aviso de queda quando o tempo mínimo é atingido."""
        s = self.settings
        if self._outage_start is None or self._outage_notified or not s.notify_outage:
            return
        now = self._clock() if now is None else now
        if now - self._outage_start >= s.notify_after_s:
            self._outage_notified = True
            self._send(
                "Conexão caiu",
                f"Sem internet desde {fmt_dt(self._outage_start, False)}.\n"
                f"Causa provável: {cause_label(self._outage_cause)}.",
                "critical",
            )

    def update_cause(self, cause: str | None) -> None:
        if cause and self._outage_start is not None and not self._outage_notified:
            self._outage_cause = cause

    def on_wifi(self, info: WifiInfo | None, now: float | None = None) -> None:
        """Chamado a cada leitura do Wi-Fi: avisa se o sinal ficar fraco por tempo demais."""
        s = self.settings
        if not s.notify_weak_wifi:
            self._weak_since = None
            self._weak_notified = False
            return
        now = self._clock() if now is None else now
        rssi = info.rssi_dbm if info is not None and info.connected else None
        if rssi is None or rssi >= s.weak_wifi_dbm + WEAK_HYSTERESIS_DB:
            self._weak_since = None
            self._weak_notified = False
            return
        if rssi < s.weak_wifi_dbm:
            if self._weak_since is None:
                self._weak_since = now
            elif not self._weak_notified and now - self._weak_since >= s.weak_wifi_after_s:
                self._weak_notified = True
                self._send(
                    "Sinal de Wi-Fi fraco",
                    f"Sinal em {rssi:.0f} dBm na rede {info.ssid or '?'} "
                    f"há {fmt_duration(now - self._weak_since)}.",
                    "warning",
                )
