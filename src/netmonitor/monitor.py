"""Motor de monitoramento da conexão: agenda pings, calcula métricas e detecta quedas."""

from __future__ import annotations

import http.client
import logging
import math
import socket
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

from .config import Settings
from .db import Database, SampleRow
from .gateway import default_gateway
from .ping import Pinger, create_pinger, create_pinger6, resolve_ipv4
from .ping.tcp import TcpPinger

log = logging.getLogger(__name__)

UNSTABLE_LOSS_PCT = 5.0
GATEWAY_REFRESH_S = 30.0
DNS_REFRESH_S = 300.0
DNS_RETRY_S = 10.0
FLUSH_INTERVAL_S = 1.0
PURGE_INTERVAL_S = 3600.0
CONFIRM_EVERY_S = 2.0
CONFIRM_TIMEOUT_S = 1.5
CAPTIVE_EVERY_S = 60.0
IPV6_EVERY_S = 30.0
IPV6_TARGET = "2606:4700:4700::1111"
_GW = "__gateway__"

CAUSE_LABELS = {
    "wifi": "Wi-Fi desconectado",
    "local": "Rede local / roteador",
    "isp": "Operadora / internet",
    "unknown": "Indeterminada",
}


def cause_label(cause: str) -> str:
    return CAUSE_LABELS.get(cause, CAUSE_LABELS["unknown"])


@dataclass
class Event:
    kind: str  # outage_start | outage_end
    ts: float
    cause: str = "unknown"
    start_ts: float | None = None
    duration: float | None = None


@dataclass
class Snapshot:
    """Retrato do estado atual, para a interface."""

    running: bool = False
    state: str = "stopped"  # stopped | starting | online | unstable | offline
    online_since: float | None = None
    offline_since: float | None = None
    cause: str | None = None
    last_latency: float | None = None
    avg_latency: float | None = None
    min_latency: float | None = None
    max_latency: float | None = None
    jitter: float | None = None
    loss_pct: float | None = None
    gw_ip: str | None = None
    gw_latency: float | None = None
    gw_loss_pct: float | None = None
    gw_responsive: bool | None = None
    ping_method: str = ""
    last_tick_ts: float | None = None
    window_s: float = 60.0
    ticks: int = 0
    pings_blocked: bool = False  # pings sem resposta, mas a conexão foi confirmada por TCP
    dns_ok: bool | None = None
    dns_latency: float | None = None
    dns_domain: str = ""
    captive_portal: bool | None = None
    ipv6_ok: bool | None = None
    ipv6_latency: float | None = None


def check_dns(domain: str, timeout: float = 2.5) -> tuple[bool, float | None]:
    """Testa se a resolução de nomes (DNS) está funcionando e mede o tempo em ms."""
    t0 = time.perf_counter()
    old_timeout = socket.getdefaulttimeout()
    try:
        # getaddrinfo não tem argumento de timeout próprio; usamos thread ou fallback simples.
        infos = socket.getaddrinfo(domain, None, socket.AF_INET, socket.SOCK_STREAM)
        rtt = (time.perf_counter() - t0) * 1000.0
        return (bool(infos), rtt if infos else None)
    except (OSError, UnicodeError):
        return False, None
    finally:
        if socket.getdefaulttimeout() != old_timeout:
            socket.setdefaulttimeout(old_timeout)


def check_captive_portal(timeout: float = 2.5) -> bool | None:
    """Detecta portal cativo via HTTP 204. Retorna True se houver portal, False se livre, None se sem resposta."""
    conn = http.client.HTTPConnection("cp.cloudflare.com", 80, timeout=timeout)
    try:
        conn.request("GET", "/generate_204", headers={"Connection": "close"})
        resp = conn.getresponse()
        resp.read()
        return resp.status != 204
    except Exception:
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def tcp_confirm(ips: list[str]) -> bool:
    """Confirma por conexão TCP se há internet, quando nenhum ping respondeu.

    Alguns roteadores e servidores bloqueiam ou limitam pings; sem esta confirmação,
    isso apareceria como uma queda que não existe.
    """
    deadline = time.monotonic() + CONFIRM_TIMEOUT_S
    for port in (443, 53):
        for ip in ips:
            remaining = deadline - time.monotonic()
            if remaining <= 0.05:
                return False
            if TcpPinger._connect(ip, port, min(remaining, 0.7)) is not None:
                return True
    return False


@dataclass
class _Tick:
    seq: int
    ts: float
    pending: int
    results: dict = field(default_factory=dict)
    codes: dict = field(default_factory=dict)  # chave -> (ip, código da resposta)
    gw_pinged: bool = False


class ConnectionMonitor:
    """Monitora a conexão em threads próprias. Não depende de Qt."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        pinger: Pinger | None = None,
        gateway_fn: Callable[[], str | None] = default_gateway,
        wifi_connected_fn: Callable[[], bool | None] | None = None,
        resolver: Callable[[str], str | None] = resolve_ipv4,
        clock: Callable[[], float] = time.time,
        online_since: float | None = None,
        confirm_fn: Callable[[list[str]], bool] | None = tcp_confirm,
        dns_fn: Callable[[str], tuple[bool, float | None]] | None = check_dns,
        captive_fn: Callable[[], bool | None] | None = check_captive_portal,
        pinger6: Pinger | None = None,
    ):
        self.db = db
        self.settings = settings.copy()
        self._pinger = pinger
        self._own_pinger = pinger is None
        self._pinger6 = pinger6
        self._own_pinger6 = pinger6 is None
        self._gateway_fn = gateway_fn
        self._wifi_fn = wifi_connected_fn
        self._resolver = resolver
        self._clock = clock
        self._confirm_fn = confirm_fn
        self._dns_fn = dns_fn
        self._captive_fn = captive_fn
        self._confirm: tuple[float, bool] | None = None  # (instante, conexão confirmada?)
        self._confirm_pending = False
        self._confirm_asked = -1e18
        self._blocked = False
        self.listeners: list[Callable[[Event], None]] = []

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._executor: ThreadPoolExecutor | None = None
        self._running = False

        self._ips: dict[str, str | None] = {}
        self._gw_ip: str | None = None
        self._gw_seen_ok = False

        self._seq = 0
        self._next_seq = 0
        self._done: dict[int, _Tick] = {}
        self._buffer: list[SampleRow] = []
        self._window: deque = deque()
        self._ticks = 0

        self._prev_latency: float | None = None
        self._prev_target_lat: dict[str, float] = {}
        self._last_latency: float | None = None
        self._last_tick_ts: float | None = None
        self._online_since = online_since
        self._ever_online = online_since is not None
        self._wifi_before: bool | None = None

        # diagnósticos complementares (DNS, portal cativo, IPv6)
        self._dns_ok: bool | None = None
        self._dns_latency: float | None = None
        self._dns_pending = False
        self._dns_asked = -1e18
        self._captive_portal: bool | None = None
        self._captive_pending = False
        self._captive_asked = -1e18
        self._ipv6_ok: bool | None = None
        self._ipv6_latency: float | None = None
        self._ipv6_pending = False
        self._ipv6_asked = -1e18

        # sequência de falhas em andamento
        self._fail_start: float | None = None  # início da possível queda
        self._icmp_fail_start: float | None = None  # desde quando nenhum ping responde
        self._fail_gw_ok = 0
        self._fail_gw_fail = 0
        self._fail_wifi_down = False
        self._outage_id: int | None = None
        self._outage_start: float | None = None
        self._outage_cause = "unknown"

    # ------------------------------------------------------------------ ciclo de vida
    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
        s = self.settings
        if self._pinger is None:
            self._pinger = create_pinger(s.ping_method)
        if self._pinger6 is None and s.ipv6_enabled:
            try:
                self._pinger6 = create_pinger6(s.ping_method)
            except Exception:
                self._pinger6 = None
        hosts = len(s.targets) + (1 if s.monitor_gateway else 0)
        workers = hosts * (math.ceil(s.timeout_s / s.interval_s) + 1) + 4
        self._executor = ThreadPoolExecutor(
            max_workers=max(4, min(128, workers)), thread_name_prefix="ping"
        )
        self._stop.clear()
        self._log("monitor_start", (
            f"método={self._pinger.name} intervalo={s.interval_s}s timeout={s.timeout_s}s "
            f"alvos={','.join(s.targets)} roteador={'sim' if s.monitor_gateway else 'não'} "
            f"limite_queda={s.outage_threshold_s}s"))
        for name, fn in (("agendador", self._scheduler_loop), ("gravador", self._writer_loop)):
            t = threading.Thread(target=fn, name=f"netmon-{name}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        with self._lock:
            if not self._running:
                return
            self._running = False
        self._stop.set()
        for t in self._threads:
            t.join(timeout=self.settings.timeout_s + 5)
        self._threads.clear()
        if self._executor:
            self._executor.shutdown(wait=True)
            self._executor = None
        with self._lock:
            # Ciclos incompletos são descartados; uma queda em andamento é encerrada aqui.
            self._done.clear()
            if self._outage_id is not None:
                end = self._last_tick_ts or self._clock()
                self._finish_outage(end, emit=False)
            self._reset_streak()
            rows, self._buffer = self._buffer, []
        self._safe_write(rows)
        self._log("monitor_stop", "")
        if self._own_pinger and self._pinger:
            self._pinger.close()
            self._pinger = None
        if self._own_pinger6 and self._pinger6:
            self._pinger6.close()
            self._pinger6 = None

    def _log(self, kind: str, detail: str = "") -> None:
        try:
            self.db.add_log(self._clock(), kind, detail)
        except Exception:
            log.exception("erro ao gravar registro técnico")

    @property
    def running(self) -> bool:
        return self._running

    @property
    def online_since(self) -> float | None:
        return self._online_since

    # ------------------------------------------------------------------ threads
    def _scheduler_loop(self) -> None:
        s = self.settings
        interval = s.interval_s
        self._ips = {t: None for t in s.targets}
        # Primeira resolução de nomes e do roteador antes de começar a medir, para o
        # primeiro ciclo não contar como perda. Endereços IP resolvem na hora; nomes
        # esperam o DNS por no máximo 5 s.
        first = threading.Thread(target=self._resolve_targets, daemon=True)
        first.start()
        deadline = time.monotonic() + 5.0
        while first.is_alive() and not self._stop.is_set() and time.monotonic() < deadline:
            first.join(0.05)
        if s.monitor_gateway:
            self._refresh_gateway()
        last_dns = last_gw = time.monotonic()
        next_tick = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            # Resolução de nomes e descoberta do roteador em segundo plano.
            missing = any(ip is None for ip in self._ips.values())
            if not first.is_alive() and now - last_dns >= (
                DNS_RETRY_S if missing else DNS_REFRESH_S
            ):
                last_dns = now
                self._submit(self._resolve_targets)
            if s.monitor_gateway and now - last_gw >= GATEWAY_REFRESH_S:
                last_gw = now
                self._submit(self._refresh_gateway)

            self._launch_tick()
            self._maybe_launch_diagnostics()

            next_tick += interval
            now = time.monotonic()
            if next_tick < now - max(1.0, 2 * interval):
                next_tick = now  # atrasou demais (suspensão, travamento): recomeça daqui
            while not self._stop.is_set():
                remaining = next_tick - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(remaining, 0.1))

    def _submit(self, fn, *args) -> None:
        ex = self._executor
        if ex is None:
            return
        try:
            ex.submit(fn, *args)
        except RuntimeError:
            pass  # executor encerrando

    def _resolve_targets(self) -> None:
        for host in list(self._ips):
            if self._stop.is_set():
                return
            try:
                ip = self._resolver(host)
            except Exception:
                ip = None
            if ip or self._ips.get(host) is None:
                if ip != self._ips.get(host):
                    self._log("dns", f"{host} -> {ip or 'NORESOLVE'}")
                self._ips[host] = ip

    def _refresh_gateway(self) -> None:
        try:
            gw = self._gateway_fn()
        except Exception:
            gw = None
        with self._lock:
            changed = gw != self._gw_ip
            if changed:
                self._gw_ip = gw
                self._gw_seen_ok = False
        if changed:
            self._log("gateway", f"{gw or 'nenhum (sem rota padrão)'}")

    def _launch_tick(self) -> None:
        s = self.settings
        jobs: list[tuple[str, str | None]] = [(t, self._ips.get(t)) for t in s.targets]
        gw = self._gw_ip if s.monitor_gateway else None
        if gw:
            jobs.append((_GW, gw))
        with self._lock:
            tick = _Tick(seq=self._seq, ts=self._clock(), pending=len(jobs), gw_pinged=bool(gw))
            self._seq += 1
        for key, ip in jobs:
            if ip is None:
                # nome não resolvido conta como perda
                self._ping_done(tick, key, None, key if key != _GW else "gateway", "NORESOLVE")
            else:
                self._submit(self._do_ping, tick, key, ip)

    def _do_ping(self, tick: _Tick, key: str, ip: str) -> None:
        latency, code = None, "ERROR"
        try:
            pinger = self._pinger
            if pinger is not None and not self._stop.is_set():
                ex = getattr(pinger, "ping_ex", None)
                if ex is not None:
                    latency, code = ex(ip, self.settings.timeout_s)
                else:
                    latency = pinger.ping(ip, self.settings.timeout_s)
                    code = "OK" if latency is not None else "TIMEOUT"
        except Exception:
            log.exception("erro no ping para %s", ip)
        self._ping_done(tick, key, latency, ip, code)

    def _ping_done(self, tick: _Tick, key: str, latency: float | None,
                   ip: str = "", code: str = "TIMEOUT") -> None:
        events: list[Event] = []
        with self._lock:
            if self._stop.is_set():
                return  # ciclos em andamento na parada são descartados, não contam como perda
            tick.results[key] = latency
            tick.codes[key] = (ip, code)
            tick.pending -= 1
            if tick.pending > 0:
                return
            self._done[tick.seq] = tick
            # Os ciclos são processados em ordem, mesmo que terminem fora de ordem.
            while self._next_seq in self._done:
                events.extend(self._process(self._done.pop(self._next_seq)))
                self._next_seq += 1
        for ev in events:
            self._emit(ev)

    def _writer_loop(self) -> None:
        last_purge = time.monotonic() - PURGE_INTERVAL_S
        while True:
            stopped = self._stop.wait(FLUSH_INTERVAL_S)
            with self._lock:
                rows, self._buffer = self._buffer, []
            self._safe_write(rows)
            if stopped:
                return
            now = time.monotonic()
            if now - last_purge >= PURGE_INTERVAL_S:
                last_purge = now
                try:
                    cutoff = self._clock() - self.settings.raw_retention_days * 86400.0
                    self.db.purge_raw(cutoff)
                except Exception:
                    log.exception("erro ao limpar dados antigos")

    def _safe_write(self, rows: list[SampleRow]) -> None:
        if not rows:
            return
        try:
            self.db.add_samples(rows)
        except Exception:
            log.exception("erro ao gravar amostras")

    def flush(self) -> None:
        """Grava imediatamente as amostras pendentes (usado antes de exportar)."""
        with self._lock:
            rows, self._buffer = self._buffer, []
        self._safe_write(rows)

    # ------------------------------------------------------------------ processamento
    def _process(self, tick: _Tick) -> list[Event]:
        s = self.settings
        events: list[Event] = []
        ts = tick.ts

        lats = [tick.results.get(t) for t in s.targets]
        got = [v for v in lats if v is not None]
        sent, recv = len(lats), len(got)
        online = recv > 0
        latency = sum(got) / recv if got else None
        gw_lat = tick.results.get(_GW) if tick.gw_pinged else None
        gw_ok: bool | None = (gw_lat is not None) if tick.gw_pinged else None
        if gw_ok:
            self._gw_seen_ok = True

        # Intervalo grande sem medições (computador suspenso, relógio alterado).
        if self._last_tick_ts is not None:
            gap = ts - self._last_tick_ts
            if gap > max(10.0, 5 * s.interval_s) or gap < -1.0:
                if self._outage_id is not None:
                    events.append(self._finish_outage(self._last_tick_ts))
                self._reset_streak()
                self._online_since = None
                self._prev_latency = None
                self._prev_target_lat.clear()
                self._window.clear()

        # Jitter calculado por alvo para evitar oscilações artificiais quando um alvo falha.
        target_jitters: list[float] = []
        for t in s.targets:
            rtt = tick.results.get(t)
            if rtt is not None:
                prev = self._prev_target_lat.get(t)
                if prev is not None:
                    target_jitters.append(abs(rtt - prev))
                self._prev_target_lat[t] = rtt
            else:
                self._prev_target_lat.pop(t, None)
        jitter = (sum(target_jitters) / len(target_jitters)) if target_jitters else None
        self._prev_latency = latency
        if latency is not None:
            self._last_latency = latency
        self._last_tick_ts = ts
        self._ticks += 1

        # Nenhum ping respondeu, mas uma conexão TCP recente confirmou que há internet:
        # os pings estão sendo bloqueados. Conta como online, com perda de pacotes.
        if online:
            self._icmp_fail_start = None
        elif self._icmp_fail_start is None:
            self._icmp_fail_start = ts
        blocked = not online and self._confirmed(ts) is True
        self._blocked = blocked

        parts = []
        for key in [*s.targets, *([_GW] if tick.gw_pinged else [])]:
            ip, code = tick.codes.get(key, ("", "?"))
            rtt = tick.results.get(key)
            body = f"{ip}={rtt:.1f}" if rtt is not None else f"{ip}!{code}"
            parts.append(("*" if key == _GW else "") + body)
        self._buffer.append(
            SampleRow(ts, online or blocked, latency, sent, recv, gw_lat, gw_ok, s.interval_s,
                      jitter, " ".join(parts))
        )
        self._window.append((ts, sent, recv, latency, jitter, gw_lat, gw_ok))
        limit = ts - s.stats_window_s
        while self._window and self._window[0][0] < limit:
            self._window.popleft()

        wifi = self._wifi_state()
        if online:
            if self._outage_id is not None:
                events.append(self._finish_outage(ts))
            self._reset_streak()
            if self._online_since is None:
                self._online_since = ts
            self._ever_online = True
            self._wifi_before = wifi
        elif blocked:
            if self._outage_id is not None:
                events.append(self._finish_outage(ts))
            if self._online_since is None:
                self._online_since = ts
            # Se a conexão cair de verdade depois, a queda conta a partir daqui.
            self._fail_start = ts
            self._fail_gw_ok = self._fail_gw_fail = 0
            self._ask_confirm()  # continua conferindo enquanto os pings não voltam
        else:
            if self._fail_start is None:
                self._fail_start = ts
            if gw_ok is True:
                self._fail_gw_ok += 1
            elif gw_ok is False:
                self._fail_gw_fail += 1
            if self._wifi_before is True and wifi is False:
                self._fail_wifi_down = True
            if self._outage_id is not None:
                self._ask_confirm()  # a conexão pode ter voltado antes dos pings
            elif ts - self._fail_start >= s.outage_threshold_s:
                verdict = self._confirmed(ts)
                if verdict is False or self._confirm_fn is None:
                    events.append(self._open_outage())
                else:
                    self._ask_confirm()  # só registra a queda depois da confirmação
        return events

    def _open_outage(self) -> Event:
        self._outage_start = self._fail_start
        self._outage_cause = self._cause()
        self._online_since = None
        try:
            self._outage_id = self.db.open_outage(self._outage_start, self._outage_cause)
        except Exception:
            log.exception("erro ao registrar queda")
            self._outage_id = -1
        if self._outage_cause == "isp":
            ips = [ip for ip in (self._ips.get(t) for t in self.settings.targets) if ip]
            if ips:
                self._submit(self._probe_ttl, ips[0])
        return Event("outage_start", self._outage_start, self._outage_cause)

    # ------------------------------------------------------------------ diagnósticos avançados
    def trigger_captive_check(self) -> None:
        """Agenda uma verificação imediata de portal cativo (ex.: ao trocar de rede Wi-Fi)."""
        with self._lock:
            self._captive_asked = -1e18

    def _maybe_launch_diagnostics(self) -> None:
        s = self.settings
        now = time.monotonic()
        with self._lock:
            if s.dns_check_enabled and self._dns_fn is not None and not self._dns_pending:
                if now - self._dns_asked >= s.dns_interval_s:
                    self._dns_asked = now
                    self._dns_pending = True
                    self._submit(self._run_dns_check, s.dns_domain)
            if s.captive_check_enabled and self._captive_fn is not None and not self._captive_pending:
                need_captive = (self._captive_asked < 0 or self._blocked
                                or self._dns_ok is False)
                if need_captive and now - self._captive_asked >= CAPTIVE_EVERY_S:
                    self._captive_asked = now
                    self._captive_pending = True
                    self._submit(self._run_captive_check)
            if s.ipv6_enabled and self._pinger6 is not None and not self._ipv6_pending:
                if now - self._ipv6_asked >= IPV6_EVERY_S:
                    self._ipv6_asked = now
                    self._ipv6_pending = True
                    self._submit(self._run_ipv6_check)

    def _run_dns_check(self, domain: str) -> None:
        ok, rtt = False, None
        try:
            ok, rtt = self._dns_fn(domain)
        except Exception:
            ok, rtt = False, None
        with self._lock:
            self._dns_pending = False
            if self._stop.is_set():
                return
            changed = ok != self._dns_ok
            self._dns_ok = ok
            self._dns_latency = rtt
        if changed:
            detail = (f"{domain} -> {rtt:.1f} ms" if ok and rtt is not None
                      else f"{domain} -> FALHOU")
            self._log("dns_health", detail)

    def _run_captive_check(self) -> None:
        res = None
        try:
            res = self._captive_fn()
        except Exception:
            res = None
        with self._lock:
            self._captive_pending = False
            if self._stop.is_set():
                return
            changed = res is not None and res != self._captive_portal
            if res is not None:
                self._captive_portal = res
        if changed:
            self._log("captive_portal",
                      "portal cativo detectado (autenticação necessária)" if res
                      else "acesso HTTP livre (sem portal cativo)")

    def _run_ipv6_check(self) -> None:
        ok, rtt = None, None
        try:
            p6 = self._pinger6
            if p6 is not None and not self._stop.is_set():
                rep = p6.ping_ex(IPV6_TARGET, self.settings.timeout_s)
                ok = rep.rtt is not None
                rtt = rep.rtt
        except Exception:
            ok, rtt = False, None
        with self._lock:
            self._ipv6_pending = False
            if self._stop.is_set():
                return
            changed = ok is not None and ok != self._ipv6_ok
            self._ipv6_ok = ok
            self._ipv6_latency = rtt
        if changed:
            self._log("ipv6", f"{IPV6_TARGET} -> {rtt:.1f} ms" if ok and rtt is not None
                      else f"{IPV6_TARGET} -> sem resposta")

    def _probe_ttl(self, ip: str) -> None:
        pinger = self._pinger
        if pinger is None or self._stop.is_set():
            return
        fn = getattr(pinger, "ping_ttl", None)
        if fn is None:
            return
        hops: list[str] = []
        for ttl in (2, 3):
            if self._stop.is_set():
                return
            try:
                resp_ip, code = fn(ip, min(1.5, self.settings.timeout_s), ttl)
                hops.append(f"salto {ttl}={resp_ip or '-'} ({code})")
            except Exception:
                hops.append(f"salto {ttl}=erro")
        self._log("ttl_probe", f"diagnóstico {ip}: " + "; ".join(hops))

    # ------------------------------------------------------------------ confirmação por TCP
    def _confirmed(self, ts: float) -> bool | None:
        """Resultado da última confirmação, se ainda vale para a sequência de falhas atual."""
        if self._confirm is None or self._confirm_fn is None:
            return None
        when, ok = self._confirm
        if self._icmp_fail_start is None or when < self._icmp_fail_start:
            return None
        if ts - when > max(3 * CONFIRM_EVERY_S, 2.5 * self.settings.interval_s):
            return None
        return ok

    def _ask_confirm(self) -> None:
        if self._confirm_fn is None or self._confirm_pending:
            return
        now = time.monotonic()
        if now - self._confirm_asked < CONFIRM_EVERY_S:
            return
        self._confirm_asked = now
        self._confirm_pending = True
        ips = [ip for ip in (self._ips.get(t) for t in self.settings.targets) if ip]
        self._submit(self._run_confirm, ips)

    def _run_confirm(self, ips: list[str]) -> None:
        ok = False
        try:
            ok = bool(self._confirm_fn(ips)) if ips else False
        except Exception:
            log.exception("erro na confirmação por TCP")
        events: list[Event] = []
        with self._lock:
            self._confirm_pending = False
            if self._stop.is_set():
                return
            now = self._clock()
            self._confirm = (now, ok)
            self._log("tcp_confirm", f"conexão TCP 443/53 para {','.join(ips) or '-'}: "
                      f"{'respondeu' if ok else 'sem resposta'}")
            if ok and self._outage_id is not None:
                # A conexão voltou (ou só os pings seguem bloqueados): encerra a queda.
                events.append(self._finish_outage(now))
                self._online_since = now
            elif (not ok and self._outage_id is None and self._fail_start is not None
                  and not self._blocked and self._last_tick_ts is not None
                  and self._last_tick_ts - self._fail_start >= self.settings.outage_threshold_s):
                events.append(self._open_outage())
        for ev in events:
            self._emit(ev)

    def _wifi_state(self) -> bool | None:
        if self._wifi_fn is None:
            return None
        try:
            return self._wifi_fn()
        except Exception:
            return None

    def _cause(self) -> str:
        s = self.settings
        if self._fail_wifi_down:
            return "wifi"
        if not s.monitor_gateway:
            return "unknown"
        if self._gw_ip is None:
            return "local"  # sem rota padrão: a rede local caiu
        if not self._gw_seen_ok:
            return "unknown"  # este roteador não responde a ping
        if self._fail_gw_fail > self._fail_gw_ok:
            return "local"
        if self._fail_gw_ok > 0:
            return "isp"
        return "unknown"

    def _finish_outage(self, end_ts: float, emit: bool = True) -> Event:
        cause = self._cause()
        start = self._outage_start or end_ts
        try:
            if self._outage_id is not None and self._outage_id >= 0:
                self.db.close_outage(self._outage_id, end_ts, cause)
        except Exception:
            log.exception("erro ao encerrar queda")
        self._outage_id = None
        self._outage_start = None
        return Event("outage_end", end_ts, cause, start_ts=start, duration=max(0.0, end_ts - start))

    def _reset_streak(self) -> None:
        self._fail_start = None
        self._icmp_fail_start = None
        self._fail_gw_ok = self._fail_gw_fail = 0
        self._fail_wifi_down = False

    def _emit(self, ev: Event) -> None:
        for fn in list(self.listeners):
            try:
                fn(ev)
            except Exception:
                log.exception("erro em ouvinte de evento")

    # ------------------------------------------------------------------ estado
    def snapshot(self) -> Snapshot:
        with self._lock:
            snap = Snapshot(
                running=self._running,
                online_since=self._online_since,
                last_latency=self._last_latency,
                gw_ip=self._gw_ip if self.settings.monitor_gateway else None,
                ping_method=self._pinger.name if self._pinger else "",
                last_tick_ts=self._last_tick_ts,
                window_s=self.settings.stats_window_s,
                ticks=self._ticks,
                dns_ok=self._dns_ok if self.settings.dns_check_enabled else None,
                dns_latency=self._dns_latency if self.settings.dns_check_enabled else None,
                dns_domain=self.settings.dns_domain if self.settings.dns_check_enabled else "",
                captive_portal=(self._captive_portal
                                if self.settings.captive_check_enabled else None),
                ipv6_ok=self._ipv6_ok if self.settings.ipv6_enabled else None,
                ipv6_latency=self._ipv6_latency if self.settings.ipv6_enabled else None,
            )
            if not self._running:
                snap.state = "stopped"
                return snap
            if self._last_tick_ts is None:
                snap.state = "starting"
                return snap
            sent = recv = gw_sent = gw_recv = 0
            lats: list[float] = []
            jits: list[float] = []
            gw_lats: list[float] = []
            for _ts, s_, r_, lat, jit, gw_lat, gw_ok in self._window:
                sent += s_
                recv += r_
                if lat is not None:
                    lats.append(lat)
                if jit is not None:
                    jits.append(jit)
                if gw_ok is not None:
                    gw_sent += 1
                    if gw_ok:
                        gw_recv += 1
                    if gw_lat is not None:
                        gw_lats.append(gw_lat)
            if lats:
                snap.avg_latency = sum(lats) / len(lats)
                snap.min_latency, snap.max_latency = min(lats), max(lats)
            if jits:
                snap.jitter = sum(jits) / len(jits)
            if sent:
                snap.loss_pct = 100.0 * (sent - recv) / sent
            if gw_sent:
                snap.gw_loss_pct = 100.0 * (gw_sent - gw_recv) / gw_sent
            if gw_lats:
                snap.gw_latency = sum(gw_lats) / len(gw_lats)
            if snap.gw_ip:
                snap.gw_responsive = self._gw_seen_ok or (None if gw_sent < 5 else False)

            if self._outage_id is not None:
                snap.state = "offline"
                snap.offline_since = self._outage_start
                snap.cause = self._cause()
            elif self._icmp_fail_start is not None:
                snap.state = "unstable"
                snap.pings_blocked = self._blocked
            elif (snap.loss_pct is not None and sent - recv >= 3
                  and snap.loss_pct >= UNSTABLE_LOSS_PCT):
                snap.state = "unstable"
            elif snap.dns_ok is False or snap.captive_portal is True:
                snap.state = "unstable"
            else:
                snap.state = "online"
            return snap
