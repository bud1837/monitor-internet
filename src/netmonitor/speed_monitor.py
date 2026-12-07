"""Agendador do teste de velocidade: roda em intervalo configurável e sob demanda."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from .config import Settings
from .db import Database, SpeedRow
from .speedtest import SpeedResult, SpeedTester, SpeedTestCancelled

log = logging.getLogger(__name__)

FIRST_RUN_DELAY_S = 15.0
OFFLINE_RETRY_S = 30.0


class SpeedMonitor:
    """status: idle (desligado), waiting (agendado), running (medindo), stopped."""

    def __init__(self, db: Database, settings: Settings, tester: SpeedTester | None = None,
                 is_online: Callable[[], bool] | None = None,
                 clock: Callable[[], float] = time.time):
        self.db = db
        self.settings = settings.copy()
        self._tester = tester or SpeedTester()
        self._is_online = is_online
        self._clock = clock
        self.listeners: list[Callable[[SpeedRow], None]] = []
        self.status = "stopped"
        self.next_ts: float | None = None
        self.last: SpeedRow | None = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._cancel = threading.Event()
        self._manual = False
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> None:
        if self.running:
            return
        try:
            last = self.db.last_speedtest()
        except Exception:
            last = None
        self._stop.clear()
        self._cancel.clear()
        with self._lock:
            self.last = last
            self.status = "idle"
            self._plan(first=True)
        self._thread = threading.Thread(target=self._loop, name="netmon-speed", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._cancel.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=20)
            self._thread = None
        with self._lock:
            self.status = "stopped"
            self.next_ts = None

    def configure(self, settings: Settings) -> None:
        """Aplica novas configurações sem interromper uma medição em andamento."""
        with self._lock:
            self.settings = settings.copy()
            self._plan(first=False)
        self._wake.set()

    def run_now(self) -> None:
        with self._lock:
            self._manual = True
        self._wake.set()

    # ------------------------------------------------------------------ agenda
    def _plan(self, first: bool) -> None:
        with self._lock:
            s = self.settings
            if not s.speedtest_enabled:
                self.next_ts = None
                if self.status != "running":
                    self.status = "idle"
                return
            now = self._clock()
            interval = s.speedtest_interval_min * 60.0
            base = self.last.ts + interval if self.last else now + FIRST_RUN_DELAY_S
            # Depois de uma pausa longa o teste atrasado roda logo, sem esperar o intervalo todo.
            self.next_ts = max(base, now + (FIRST_RUN_DELAY_S if first else 0.0))
            if self.status != "running":
                self.status = "waiting"

    def _loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                next_ts = self.next_ts
            timeout = 3600.0 if next_ts is None else max(0.0, next_ts - self._clock())
            self._wake.wait(timeout)
            self._wake.clear()
            if self._stop.is_set():
                return
            with self._lock:
                manual, self._manual = self._manual, False
                due = self.next_ts is not None and self._clock() >= self.next_ts
            if not (manual or due):
                continue
            if not manual and self._is_online is not None and not self._is_online():
                with self._lock:
                    self.next_ts = self._clock() + OFFLINE_RETRY_S  # sem internet: tenta depois
                continue
            self._run_once()
            with self._lock:
                self._plan(first=False)
                if self.settings.speedtest_enabled:
                    self.next_ts = self._clock() + self.settings.speedtest_interval_min * 60.0

    def _run_once(self) -> None:
        with self._lock:
            self.status = "running"
        try:
            result: SpeedResult = self._tester.run(self._cancel, clock=self._clock)
        except SpeedTestCancelled:
            with self._lock:
                self.status = "idle"
            return
        except Exception as e:
            log.exception("erro no teste de velocidade")
            result = SpeedResult(self._clock(), None, None, None, f"{type(e).__name__}: {e}")
        row = SpeedRow(*result)
        try:
            self.db.add_speedtest(row)
        except Exception:
            log.exception("erro ao gravar teste de velocidade")
        with self._lock:
            self.status = "idle"
            self.last = row
        for fn in list(self.listeners):
            try:
                fn(row)
            except Exception:
                log.exception("erro em ouvinte do teste de velocidade")
