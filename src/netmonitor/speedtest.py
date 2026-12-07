"""Teste de velocidade da internet (download, upload e latência HTTP).

Usa os servidores públicos de teste da Cloudflare (speed.cloudflare.com). Só dados aleatórios
trafegam; nada sobre o usuário é enviado.
"""

from __future__ import annotations

import http.client
import os
import socket
import statistics
import threading
import time
from typing import NamedTuple

HOST = "speed.cloudflare.com"
DOWN_CHUNK = 25_000_000
UP_CHUNK = 8_000_000
MAX_BYTES_PER_DIRECTION = 100_000_000  # limita o consumo de dados de cada medição


class SpeedResult(NamedTuple):
    ts: float
    down_mbps: float | None
    up_mbps: float | None
    ping_ms: float | None
    error: str | None
    detail: str | None = None  # passos do teste: requisições HTTP, códigos e resultados
    loaded_ping_ms: float | None = None  # latência sob carga (bufferbloat)


class SpeedTestCancelled(Exception):
    pass


class _Counter:
    """Soma bytes recebidos/enviados depois do período de aquecimento."""

    def __init__(self, t_start: float, t_measure: float, limit: int):
        self.t_start = t_start
        self.t_measure = t_measure
        self.last_any = t_start
        self.limit = limit
        self.total = 0
        self.counted = 0
        self.last = t_measure
        self.lock = threading.Lock()
        self.done = threading.Event()

    def add(self, n: int, now: float) -> None:
        with self.lock:
            self.total += n
            self.last_any = max(self.last_any, now)
            if now >= self.t_measure:
                self.counted += n
                self.last = max(self.last, now)
            if self.total >= self.limit:
                self.done.set()

    def mbps(self) -> float | None:
        elapsed = self.last - self.t_measure
        if self.counted > 0 and elapsed >= 0.3:
            return self.counted * 8.0 / elapsed / 1e6
        # Conexão tão rápida que o limite de dados acabou antes do fim do aquecimento.
        total_elapsed = self.last_any - self.t_start
        if self.total > 0 and total_elapsed >= 0.005:
            return self.total * 8.0 / total_elapsed / 1e6
        return None


def friendly_error(e: BaseException) -> str:
    if isinstance(e, socket.gaierror):
        return "sem conexão com o servidor de teste (nome não resolvido)"
    if isinstance(e, (TimeoutError, socket.timeout)):
        return "tempo esgotado ao falar com o servidor de teste"
    if isinstance(e, ConnectionError):
        return "conexão com o servidor de teste interrompida"
    return f"{type(e).__name__}: {e}"[:200]


class SpeedTester:
    def __init__(self, host: str = HOST, port: int | None = None, tls: bool = True,
                 duration: float = 6.0, connections: int = 4, warmup: float = 1.0,
                 max_bytes: int = MAX_BYTES_PER_DIRECTION, timeout: float = 8.0):
        self.host, self.port, self.tls = host, port, tls
        self.duration, self.connections, self.warmup = duration, connections, warmup
        self.max_bytes, self.timeout = max_bytes, timeout

    def _conn(self) -> http.client.HTTPConnection:
        if self.tls:
            return http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout)
        return http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)

    @staticmethod
    def _check(cancel: threading.Event | None) -> None:
        if cancel is not None and cancel.is_set():
            raise SpeedTestCancelled()

    # ------------------------------------------------------------------ latência
    def ping(self, cancel: threading.Event | None = None,
             notes: list[str] | None = None) -> float:
        conn = self._conn()
        times: list[float] = []
        status = None
        try:
            for _ in range(6):
                self._check(cancel)
                t0 = time.perf_counter()
                conn.request("GET", "/__down?bytes=0")
                resp = conn.getresponse()
                resp.read()
                status = resp.status
                times.append((time.perf_counter() - t0) * 1000.0)
        finally:
            conn.close()
        median = statistics.median(times[1:])  # a primeira inclui a abertura da conexão
        if notes is not None:
            notes.append(
                f"latência: 6x GET {self._url('/__down?bytes=0')} -> HTTP {status}; "
                f"tempos (ms) {' '.join(f'{t:.0f}' for t in times)}; mediana sem a 1ª "
                f"{median:.1f} ms")
        return median

    def _url(self, path: str) -> str:
        return f"{'https' if self.tls else 'http'}://{self.host}{path}"

    # ------------------------------------------------------------------ download / upload
    def _probe_loaded_latency(self, start: float, deadline: float,
                              cancel: threading.Event | None,
                              out: list[float], stop: threading.Event) -> None:
        """Mede a latência HTTP enquanto download/upload saturam a rede (bufferbloat)."""
        measure_at = start + self.warmup
        conn = self._conn()
        try:
            while not stop.is_set() and time.perf_counter() < deadline:
                if cancel is not None and cancel.is_set():
                    return
                now = time.perf_counter()
                if now < measure_at:
                    stop.wait(min(0.1, measure_at - now))
                    continue
                t0 = time.perf_counter()
                conn.request("GET", "/__down?bytes=0")
                resp = conn.getresponse()
                resp.read()
                out.append((time.perf_counter() - t0) * 1000.0)
                stop.wait(0.35)
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _run_parallel(self, worker, counter: _Counter, deadline: float,
                      cancel: threading.Event | None, label: str = "",
                      notes: list[str] | None = None,
                      loaded_times: list[float] | None = None,
                      start: float | None = None) -> float:
        errors: list[BaseException] = []
        t0 = time.perf_counter()
        probe_stop = threading.Event()
        probe_thread: threading.Thread | None = None
        if loaded_times is not None:
            probe_thread = threading.Thread(
                target=self._probe_loaded_latency,
                args=(start or t0, deadline, cancel, loaded_times, probe_stop),
                daemon=True,
            )
            probe_thread.start()
        threads = [threading.Thread(target=worker, args=(counter, deadline, cancel, errors),
                                    daemon=True) for _ in range(self.connections)]
        for t in threads:
            t.start()
        join_deadline = time.perf_counter() + self.duration + self.timeout + 5
        for t in threads:
            t.join(max(0.0, join_deadline - time.perf_counter()))
        probe_stop.set()
        if probe_thread is not None:
            probe_thread.join(2.0)
        self._check(cancel)
        mbps = counter.mbps()
        if notes is not None:
            line = (f"{label}: {self.connections} conexões paralelas, "
                    f"{counter.total / 1e6:.1f} MB em {time.perf_counter() - t0:.1f} s "
                    f"(aquecimento {self.warmup:g} s descartado)")
            if mbps is not None:
                line += f" -> {mbps:.1f} Mbps"
            if errors:
                line += f"; erros: {'; '.join(friendly_error(e) for e in errors[:3])}"
            notes.append(line)
        if mbps is None:
            raise errors[0] if errors else RuntimeError("nenhum dado transferido")
        return mbps

    def download(self, cancel: threading.Event | None = None,
                 notes: list[str] | None = None,
                 loaded_times: list[float] | None = None) -> float:
        start = time.perf_counter()
        counter = _Counter(start, start + self.warmup, self.max_bytes)

        def worker(c: _Counter, deadline: float, cancel, errors: list) -> None:
            conn = self._conn()
            try:
                while not c.done.is_set() and time.perf_counter() < deadline:
                    if cancel is not None and cancel.is_set():
                        return
                    conn.request("GET", f"/__down?bytes={DOWN_CHUNK}")
                    resp = conn.getresponse()
                    if resp.status != 200:
                        raise RuntimeError(f"servidor respondeu {resp.status}")
                    while True:
                        data = resp.read(65536)
                        if not data:
                            break
                        now = time.perf_counter()
                        c.add(len(data), now)
                        if now >= deadline or c.done.is_set() or (
                                cancel is not None and cancel.is_set()):
                            return
            except Exception as e:
                errors.append(e)
            finally:
                conn.close()

        label = f"download: GET {self._url(f'/__down?bytes={DOWN_CHUNK}')} -> HTTP 200"
        return self._run_parallel(worker, counter, start + self.duration, cancel, label, notes,
                                  loaded_times=loaded_times, start=start)

    def upload(self, cancel: threading.Event | None = None,
               notes: list[str] | None = None,
               loaded_times: list[float] | None = None) -> float:
        start = time.perf_counter()
        counter = _Counter(start, start + self.warmup, self.max_bytes)
        payload = os.urandom(65536)

        def worker(c: _Counter, deadline: float, cancel, errors: list) -> None:
            conn = self._conn()
            try:
                while not c.done.is_set() and time.perf_counter() < deadline:
                    if cancel is not None and cancel.is_set():
                        return
                    conn.putrequest("POST", "/__up")
                    conn.putheader("Content-Type", "application/octet-stream")
                    conn.putheader("Content-Length", str(UP_CHUNK))
                    conn.endheaders()
                    sent = 0
                    while sent < UP_CHUNK:
                        block = payload[: min(len(payload), UP_CHUNK - sent)]  # nunca passa do tamanho declarado
                        conn.send(block)
                        sent += len(block)
                        now = time.perf_counter()
                        c.add(len(block), now)
                        if now >= deadline or c.done.is_set() or (
                                cancel is not None and cancel.is_set()):
                            return
                    resp = conn.getresponse()
                    resp.read()
            except Exception as e:
                errors.append(e)
            finally:
                conn.close()

        label = f"upload: POST {self._url('/__up')} ({UP_CHUNK / 1e6:.0f} MB por requisição)"
        return self._run_parallel(worker, counter, start + self.duration, cancel, label, notes,
                                  loaded_times=loaded_times, start=start)

    # ------------------------------------------------------------------ medição completa
    def run(self, cancel: threading.Event | None = None, clock=time.time) -> SpeedResult:
        """Mede latência, download e upload. Uma etapa que falha não perde as outras."""
        ts = clock()
        ping = down = up = None
        error = None
        notes: list[str] = []
        loaded_times: list[float] = []
        for name, fn in (("ping", self.ping), ("down", self.download), ("up", self.upload)):
            try:
                if name == "ping":
                    value = fn(cancel, notes)
                else:
                    value = fn(cancel, notes, loaded_times=loaded_times)
            except SpeedTestCancelled:
                raise
            except Exception as e:
                error = error or friendly_error(e)
                notes.append(f"{ {'ping': 'latência', 'down': 'download', 'up': 'upload'}[name] }"
                             f": FALHOU ({type(e).__name__}: {e})"[:300])
                continue
            if name == "ping":
                ping = value
            elif name == "down":
                down = value
            else:
                up = value
        loaded_ping = statistics.median(loaded_times) if loaded_times else None
        if loaded_ping is not None:
            delta = (loaded_ping - ping) if ping is not None else None
            extra = f" (+{delta:.1f} ms)" if delta is not None and delta >= 0 else ""
            notes.append(f"latência sob carga (bufferbloat): {loaded_ping:.1f} ms{extra}")
        return SpeedResult(ts, down, up, ping, error, "\n".join(notes), loaded_ping)
