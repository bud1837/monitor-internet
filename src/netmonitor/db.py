"""Armazenamento em SQLite: amostras brutas, resumos por minuto, quedas e Wi-Fi."""

from __future__ import annotations

import math
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    ts            REAL PRIMARY KEY,
    online        INTEGER NOT NULL,
    latency_ms    REAL,
    sent          INTEGER NOT NULL,
    recv          INTEGER NOT NULL,
    gw_latency_ms REAL,
    gw_ok         INTEGER,
    detail        TEXT
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS minutes (
    minute       INTEGER PRIMARY KEY,
    ticks        INTEGER NOT NULL DEFAULT 0,
    online_ticks INTEGER NOT NULL DEFAULT 0,
    dur          REAL NOT NULL DEFAULT 0,
    online_dur   REAL NOT NULL DEFAULT 0,
    sent         INTEGER NOT NULL DEFAULT 0,
    recv         INTEGER NOT NULL DEFAULT 0,
    lat_sum      REAL NOT NULL DEFAULT 0,
    lat_count    INTEGER NOT NULL DEFAULT 0,
    lat_min      REAL,
    lat_max      REAL,
    jit_sum      REAL NOT NULL DEFAULT 0,
    jit_count    INTEGER NOT NULL DEFAULT 0,
    gw_sent      INTEGER NOT NULL DEFAULT 0,
    gw_recv      INTEGER NOT NULL DEFAULT 0,
    gw_lat_sum   REAL NOT NULL DEFAULT 0,
    gw_lat_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS outages (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    start_ts REAL NOT NULL,
    end_ts   REAL,
    cause    TEXT NOT NULL DEFAULT 'unknown'
);
CREATE INDEX IF NOT EXISTS idx_outages_start ON outages(start_ts);

CREATE TABLE IF NOT EXISTS wifi_samples (
    ts         REAL PRIMARY KEY,
    connected  INTEGER NOT NULL,
    ssid       TEXT,
    bssid      TEXT,
    rssi_dbm   REAL,
    signal_pct REAL,
    rx_mbps    REAL,
    tx_mbps    REAL,
    channel    INTEGER,
    band       TEXT,
    phy        TEXT
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS wifi_minutes (
    minute      INTEGER PRIMARY KEY,
    n           INTEGER NOT NULL DEFAULT 0,
    connected_n INTEGER NOT NULL DEFAULT 0,
    rssi_sum    REAL NOT NULL DEFAULT 0,
    rssi_n      INTEGER NOT NULL DEFAULT 0,
    rssi_min    REAL,
    rssi_max    REAL,
    pct_sum     REAL NOT NULL DEFAULT 0,
    pct_n       INTEGER NOT NULL DEFAULT 0,
    rx_sum      REAL NOT NULL DEFAULT 0,
    tx_sum      REAL NOT NULL DEFAULT 0,
    rate_n      INTEGER NOT NULL DEFAULT 0,
    ssid        TEXT,
    bssid       TEXT,
    channel     INTEGER,
    band        TEXT,
    phy         TEXT
);

CREATE TABLE IF NOT EXISTS speedtests (
    ts             REAL PRIMARY KEY,
    down_mbps      REAL,
    up_mbps        REAL,
    ping_ms        REAL,
    error          TEXT,
    detail         TEXT,
    loaded_ping_ms REAL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS logs (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts     REAL NOT NULL,
    kind   TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_logs_ts ON logs(ts);

CREATE TABLE IF NOT EXISTS wifi_events (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts     REAL NOT NULL,
    kind   TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_wifi_events_ts ON wifi_events(ts);
"""


class SampleRow(NamedTuple):
    """Uma medição de conexão (um ciclo de pings a todos os alvos)."""

    ts: float
    online: bool
    latency_ms: float | None
    sent: int
    recv: int
    gw_latency_ms: float | None
    gw_ok: bool | None  # None = roteador não monitorado neste ciclo
    dur: float  # intervalo de medição em vigor (s)
    jitter_ms: float | None
    detail: str | None = None  # resultado de cada alvo: "ip=ms" ou "ip!codigo"


class WifiRow(NamedTuple):
    ts: float
    connected: bool
    ssid: str | None
    bssid: str | None
    rssi_dbm: float | None
    signal_pct: float | None
    rx_mbps: float | None
    tx_mbps: float | None
    channel: int | None
    band: str | None
    phy: str | None


class SpeedRow(NamedTuple):
    """Um teste de velocidade da internet."""

    ts: float
    down_mbps: float | None
    up_mbps: float | None
    ping_ms: float | None
    error: str | None
    detail: str | None = None  # passos do teste (requisições HTTP e códigos)
    loaded_ping_ms: float | None = None  # latência sob carga (bufferbloat)


class Outage(NamedTuple):
    id: int
    start_ts: float
    end_ts: float | None
    cause: str


class WifiEvent(NamedTuple):
    id: int
    ts: float
    kind: str
    detail: str


@dataclass
class Series:
    """Série temporal de conexão agregada em intervalos (buckets)."""

    bucket: float = 0.0
    source: str = "raw"  # raw | minutes
    t: np.ndarray = field(default_factory=lambda: np.empty(0))
    lat: np.ndarray = field(default_factory=lambda: np.empty(0))
    lat_min: np.ndarray = field(default_factory=lambda: np.empty(0))
    lat_max: np.ndarray = field(default_factory=lambda: np.empty(0))
    loss: np.ndarray = field(default_factory=lambda: np.empty(0))
    online: np.ndarray = field(default_factory=lambda: np.empty(0))
    gw_lat: np.ndarray = field(default_factory=lambda: np.empty(0))
    gw_loss: np.ndarray = field(default_factory=lambda: np.empty(0))


@dataclass
class WifiSeries:
    bucket: float = 0.0
    source: str = "raw"
    t: np.ndarray = field(default_factory=lambda: np.empty(0))
    rssi: np.ndarray = field(default_factory=lambda: np.empty(0))
    pct: np.ndarray = field(default_factory=lambda: np.empty(0))
    rx: np.ndarray = field(default_factory=lambda: np.empty(0))
    tx: np.ndarray = field(default_factory=lambda: np.empty(0))
    connected: np.ndarray = field(default_factory=lambda: np.empty(0))


@dataclass
class ConnStats:
    """Estatísticas de conexão de um período."""

    start: float = 0.0
    end: float = 0.0
    monitored_s: float = 0.0
    online_s: float = 0.0
    ticks: int = 0
    sent: int = 0
    recv: int = 0
    lat_avg: float | None = None
    lat_min: float | None = None
    lat_max: float | None = None
    jitter: float | None = None
    gw_sent: int = 0
    gw_recv: int = 0
    gw_lat_avg: float | None = None
    outage_count: int = 0
    outage_total_s: float = 0.0
    outage_longest_s: float = 0.0

    @property
    def online_pct(self) -> float | None:
        return 100.0 * self.online_s / self.monitored_s if self.monitored_s > 0 else None

    @property
    def loss_pct(self) -> float | None:
        return 100.0 * (self.sent - self.recv) / self.sent if self.sent > 0 else None

    @property
    def gw_loss_pct(self) -> float | None:
        return 100.0 * (self.gw_sent - self.gw_recv) / self.gw_sent if self.gw_sent > 0 else None


@dataclass
class SpeedStats:
    count: int = 0
    failed: int = 0  # testes em que algo falhou
    down_avg: float | None = None
    down_min: float | None = None
    down_max: float | None = None
    up_avg: float | None = None
    up_min: float | None = None
    up_max: float | None = None
    ping_avg: float | None = None
    loaded_ping_avg: float | None = None


@dataclass
class WifiStats:
    start: float = 0.0
    end: float = 0.0
    samples: int = 0
    connected_samples: int = 0
    rssi_avg: float | None = None
    rssi_min: float | None = None
    rssi_max: float | None = None
    pct_avg: float | None = None
    rx_avg: float | None = None
    tx_avg: float | None = None
    networks: list[tuple[str, str, str, str]] = field(default_factory=list)  # ssid, bssid, banda, padrão
    disconnects: int = 0
    roams: int = 0

    @property
    def connected_pct(self) -> float | None:
        return 100.0 * self.connected_samples / self.samples if self.samples > 0 else None


def _nan_array(values) -> np.ndarray:
    return np.array([math.nan if v is None else v for v in values], dtype=float)


def _break_gaps(t: np.ndarray, bucket: float, *arrays: np.ndarray) -> tuple[np.ndarray, ...]:
    """Insere pontos NaN onde há buracos no tempo, para as linhas do gráfico não os ligarem."""
    if len(t) < 2:
        return (t, *arrays)
    dt = np.diff(t)
    limit = max(2.5 * float(np.median(dt)), 2.5 * bucket)
    idx = np.nonzero(dt > limit)[0] + 1
    if len(idx) == 0:
        return (t, *arrays)
    gap_t = t[idx] - dt[idx - 1] / 2.0
    out = [np.insert(t, idx, gap_t)]
    for a in arrays:
        out.append(np.insert(a, idx, math.nan))
    return tuple(out)


class Database:
    """Acesso ao banco. Escritas passam por uma conexão única protegida por lock;
    leituras usam uma conexão por thread (o modo WAL permite ler durante escritas)."""

    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._wlock = threading.RLock()
        self._memory = self.path == ":memory:"
        self._w = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self._w.execute("PRAGMA journal_mode=WAL")
        self._w.execute("PRAGMA synchronous=NORMAL")
        with self._wlock, self._w:
            self._w.executescript(SCHEMA)
            self._migrate()
        self._local = threading.local()
        self._readers: list[sqlite3.Connection] = []
        self._closed = False

    def _migrate(self) -> None:
        """Acrescenta colunas novas a bancos criados por versões anteriores."""
        for table, column, typ in (
            ("samples", "detail", "TEXT"),
            ("speedtests", "detail", "TEXT"),
            ("speedtests", "loaded_ping_ms", "REAL"),
        ):
            cols = [r[1] for r in self._w.execute(f"PRAGMA table_info({table})")]
            if column not in cols:
                self._w.execute(f"ALTER TABLE {table} ADD COLUMN {column} {typ}")

    # ------------------------------------------------------------------ conexões
    def reader(self) -> sqlite3.Connection:
        if self._memory:
            return self._w
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
            conn.execute("PRAGMA query_only=ON")
            self._local.conn = conn
            with self._wlock:
                self._readers.append(conn)
        return conn

    def _read(self, sql: str, params=()) -> list[tuple]:
        if self._memory:
            with self._wlock:
                return self._w.execute(sql, params).fetchall()
        return self.reader().execute(sql, params).fetchall()

    def close(self) -> None:
        with self._wlock:
            if self._closed:
                return
            self._closed = True
            for c in self._readers:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
            self._readers.clear()
            try:
                self._w.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            self._w.close()

    def _existing_ts(self, table: str, timestamps: list[float]) -> set[float]:
        """Retorna os timestamps que já existem na tabela, para evitar dupla contagem nos resumos."""
        existing: set[float] = set()
        for i in range(0, len(timestamps), 500):
            chunk = timestamps[i:i + 500]
            placeholders = ",".join("?" * len(chunk))
            rows = self._w.execute(
                f"SELECT ts FROM {table} WHERE ts IN ({placeholders})", chunk
            ).fetchall()
            existing.update(r[0] for r in rows)
        return existing

    # ------------------------------------------------------------------ escrita: conexão
    def add_samples(self, rows: list[SampleRow]) -> None:
        if not rows:
            return
        # Deduplica dentro do próprio lote mantendo a primeira ocorrência de cada ts.
        seen_batch: set[float] = set()
        unique_rows: list[SampleRow] = []
        for r in rows:
            if r.ts not in seen_batch:
                seen_batch.add(r.ts)
                unique_rows.append(r)
        with self._wlock, self._w:
            existing = self._existing_ts("samples", [r.ts for r in unique_rows])
            new_rows = [r for r in unique_rows if r.ts not in existing]
            if not new_rows:
                return
            raw = [
                (
                    r.ts, int(r.online), r.latency_ms, r.sent, r.recv, r.gw_latency_ms,
                    None if r.gw_ok is None else int(r.gw_ok), r.detail,
                )
                for r in new_rows
            ]
            mins: dict[int, list] = {}
            for r in new_rows:
                m = int(r.ts // 60) * 60
                a = mins.get(m)
                if a is None:
                    # ticks, online_ticks, dur, online_dur, sent, recv, lat_sum, lat_count,
                    # lat_min, lat_max, jit_sum, jit_count, gw_sent, gw_recv, gw_lat_sum, gw_lat_count
                    a = mins[m] = [0, 0, 0.0, 0.0, 0, 0, 0.0, 0, None, None, 0.0, 0, 0, 0, 0.0, 0]
                a[0] += 1
                a[2] += r.dur
                if r.online:
                    a[1] += 1
                    a[3] += r.dur
                a[4] += r.sent
                a[5] += r.recv
                if r.latency_ms is not None:
                    a[6] += r.latency_ms
                    a[7] += 1
                    a[8] = r.latency_ms if a[8] is None else min(a[8], r.latency_ms)
                    a[9] = r.latency_ms if a[9] is None else max(a[9], r.latency_ms)
                if r.jitter_ms is not None:
                    a[10] += r.jitter_ms
                    a[11] += 1
                if r.gw_ok is not None:
                    a[12] += 1
                    if r.gw_ok:
                        a[13] += 1
                    if r.gw_latency_ms is not None:
                        a[14] += r.gw_latency_ms
                        a[15] += 1
            self._w.executemany("INSERT OR IGNORE INTO samples (ts, online, latency_ms, sent, recv, gw_latency_ms, gw_ok, "
                "detail) VALUES (?,?,?,?,?,?,?,?)", raw)
            self._w.executemany(
                """
                INSERT INTO minutes (minute, ticks, online_ticks, dur, online_dur, sent, recv,
                    lat_sum, lat_count, lat_min, lat_max, jit_sum, jit_count,
                    gw_sent, gw_recv, gw_lat_sum, gw_lat_count)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(minute) DO UPDATE SET
                    ticks = ticks + excluded.ticks,
                    online_ticks = online_ticks + excluded.online_ticks,
                    dur = dur + excluded.dur,
                    online_dur = online_dur + excluded.online_dur,
                    sent = sent + excluded.sent,
                    recv = recv + excluded.recv,
                    lat_sum = lat_sum + excluded.lat_sum,
                    lat_count = lat_count + excluded.lat_count,
                    lat_min = CASE WHEN lat_min IS NULL THEN excluded.lat_min
                                   WHEN excluded.lat_min IS NULL THEN lat_min
                                   ELSE min(lat_min, excluded.lat_min) END,
                    lat_max = CASE WHEN lat_max IS NULL THEN excluded.lat_max
                                   WHEN excluded.lat_max IS NULL THEN lat_max
                                   ELSE max(lat_max, excluded.lat_max) END,
                    jit_sum = jit_sum + excluded.jit_sum,
                    jit_count = jit_count + excluded.jit_count,
                    gw_sent = gw_sent + excluded.gw_sent,
                    gw_recv = gw_recv + excluded.gw_recv,
                    gw_lat_sum = gw_lat_sum + excluded.gw_lat_sum,
                    gw_lat_count = gw_lat_count + excluded.gw_lat_count
                """,
                [(m, *a) for m, a in mins.items()],
            )

    def open_outage(self, start_ts: float, cause: str) -> int:
        with self._wlock, self._w:
            cur = self._w.execute(
                "INSERT INTO outages (start_ts, end_ts, cause) VALUES (?, NULL, ?)",
                (start_ts, cause),
            )
            return int(cur.lastrowid)

    def close_outage(self, outage_id: int, end_ts: float, cause: str) -> None:
        with self._wlock, self._w:
            self._w.execute(
                "UPDATE outages SET end_ts = ?, cause = ? WHERE id = ?",
                (end_ts, cause, outage_id),
            )

    def close_dangling_outages(self) -> int:
        """Fecha quedas que ficaram abertas (app encerrado à força durante uma queda)."""
        with self._wlock, self._w:
            rows = self._w.execute(
                "SELECT id, start_ts FROM outages WHERE end_ts IS NULL"
            ).fetchall()
            for oid, start in rows:
                last = self._w.execute(
                    "SELECT MAX(ts) FROM samples WHERE ts >= ?", (start,)
                ).fetchone()[0]
                self._w.execute(
                    "UPDATE outages SET end_ts = ? WHERE id = ?", (last or start, oid)
                )
            return len(rows)

    # ------------------------------------------------------------------ escrita: Wi-Fi
    def add_wifi_samples(self, rows: list[WifiRow]) -> None:
        if not rows:
            return
        seen_batch: set[float] = set()
        unique_rows: list[WifiRow] = []
        for r in rows:
            if r.ts not in seen_batch:
                seen_batch.add(r.ts)
                unique_rows.append(r)
        with self._wlock, self._w:
            existing = self._existing_ts("wifi_samples", [r.ts for r in unique_rows])
            new_rows = [r for r in unique_rows if r.ts not in existing]
            if not new_rows:
                return
            raw = [(r.ts, int(r.connected), *r[2:]) for r in new_rows]
            mins = []
            for r in new_rows:
                has_rate = r.rx_mbps is not None or r.tx_mbps is not None
                mins.append((
                    int(r.ts // 60) * 60, 1, int(r.connected),
                    r.rssi_dbm or 0.0, int(r.rssi_dbm is not None), r.rssi_dbm, r.rssi_dbm,
                    r.signal_pct or 0.0, int(r.signal_pct is not None),
                    r.rx_mbps or 0.0, r.tx_mbps or 0.0, int(has_rate),
                    r.ssid, r.bssid, r.channel, r.band, r.phy,
                ))
            self._w.executemany(
                "INSERT OR IGNORE INTO wifi_samples VALUES (?,?,?,?,?,?,?,?,?,?,?)", raw
            )
            self._w.executemany(
                """
                INSERT INTO wifi_minutes (minute, n, connected_n, rssi_sum, rssi_n, rssi_min,
                    rssi_max, pct_sum, pct_n, rx_sum, tx_sum, rate_n, ssid, bssid, channel,
                    band, phy)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(minute) DO UPDATE SET
                    n = n + excluded.n,
                    connected_n = connected_n + excluded.connected_n,
                    rssi_sum = rssi_sum + excluded.rssi_sum,
                    rssi_n = rssi_n + excluded.rssi_n,
                    rssi_min = CASE WHEN rssi_min IS NULL THEN excluded.rssi_min
                                    WHEN excluded.rssi_min IS NULL THEN rssi_min
                                    ELSE min(rssi_min, excluded.rssi_min) END,
                    rssi_max = CASE WHEN rssi_max IS NULL THEN excluded.rssi_max
                                    WHEN excluded.rssi_max IS NULL THEN rssi_max
                                    ELSE max(rssi_max, excluded.rssi_max) END,
                    pct_sum = pct_sum + excluded.pct_sum,
                    pct_n = pct_n + excluded.pct_n,
                    rx_sum = rx_sum + excluded.rx_sum,
                    tx_sum = tx_sum + excluded.tx_sum,
                    rate_n = rate_n + excluded.rate_n,
                    ssid = COALESCE(excluded.ssid, ssid),
                    bssid = COALESCE(excluded.bssid, bssid),
                    channel = COALESCE(excluded.channel, channel),
                    band = COALESCE(excluded.band, band),
                    phy = COALESCE(excluded.phy, phy)
                """,
                mins,
            )

    def add_wifi_event(self, ts: float, kind: str, detail: str = "") -> None:
        with self._wlock, self._w:
            self._w.execute(
                "INSERT INTO wifi_events (ts, kind, detail) VALUES (?,?,?)", (ts, kind, detail)
            )

    def add_speedtest(self, r: SpeedRow) -> None:
        with self._wlock, self._w:
            self._w.execute(
                "INSERT OR REPLACE INTO speedtests (ts, down_mbps, up_mbps, ping_ms, error, "
                "detail, loaded_ping_ms) VALUES (?,?,?,?,?,?,?)", tuple(r))

    def add_log(self, ts: float, kind: str, detail: str = "") -> None:
        """Registro técnico (início do monitoramento, mudança de roteador, confirmações...)."""
        with self._wlock, self._w:
            self._w.execute("INSERT INTO logs (ts, kind, detail) VALUES (?,?,?)", (ts, kind, detail))

    # ------------------------------------------------------------------ limpeza
    def purge_raw(self, before_ts: float, chunk_s: float = 3600.0) -> int:
        """Apaga amostras brutas anteriores a before_ts, em fatias para não travar o banco."""
        total = 0
        for table in ("samples", "wifi_samples"):
            while True:
                with self._wlock:
                    row = self._w.execute(f"SELECT MIN(ts) FROM {table}").fetchone()
                    oldest = row[0]
                    if oldest is None or oldest >= before_ts:
                        break
                    upto = min(before_ts, oldest + chunk_s)
                    with self._w:
                        cur = self._w.execute(f"DELETE FROM {table} WHERE ts < ?", (upto,))
                        total += cur.rowcount
        with self._wlock, self._w:
            self._w.execute("DELETE FROM logs WHERE ts < ?", (before_ts,))
        return total

    def vacuum(self) -> None:
        """Devolve ao disco o espaço dos dados apagados."""
        with self._wlock:
            try:
                self._w.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                self._w.execute("VACUUM")
            except Exception:
                pass

    def clear_all(self) -> None:
        with self._wlock, self._w:
            for table in ("samples", "minutes", "outages", "wifi_samples", "wifi_minutes",
                          "wifi_events", "speedtests", "logs"):
                self._w.execute(f"DELETE FROM {table}")

    # ------------------------------------------------------------------ leitura: limites
    def data_range(self) -> tuple[float | None, float | None]:
        """Primeiro e último instante com dados (considerando os resumos por minuto)."""
        a = self._read("SELECT MIN(minute), MAX(minute) FROM minutes")[0]
        b = self._read("SELECT MIN(minute), MAX(minute) FROM wifi_minutes")[0]
        lows = [v for v in (a[0], b[0]) if v is not None]
        highs = [v + 60 for v in (a[1], b[1]) if v is not None]
        return (min(lows) if lows else None, max(highs) if highs else None)

    def raw_start(self, table: str = "samples") -> float | None:
        return self._read(f"SELECT MIN(ts) FROM {table}")[0][0]

    def count_raw(self, start: float, end: float, table: str = "samples") -> int:
        return self._read(
            f"SELECT COUNT(*) FROM {table} WHERE ts >= ? AND ts < ?", (start, end)
        )[0][0]

    def count_minutes(self, start: float, end: float) -> int:
        return self._read(
            "SELECT COUNT(*) FROM minutes WHERE minute >= ? AND minute < ?",
            (int(start // 60) * 60, end),
        )[0][0]

    def has_wifi_data(self) -> bool:
        return bool(self._read("SELECT 1 FROM wifi_minutes LIMIT 1"))

    def _use_minutes(self, start: float, bucket: float, table: str) -> bool:
        if bucket >= 60:
            return True
        oldest = self.raw_start(table)
        # Sem dados brutos cobrindo o início do período: usa os resumos por minuto.
        return oldest is None or oldest > start + 120

    # ------------------------------------------------------------------ leitura: séries
    def series(self, start: float, end: float, max_points: int = 600) -> Series:
        span = max(end - start, 1e-6)
        bucket = span / max(max_points, 1)
        if self._use_minutes(start, bucket, "samples"):
            b = int(max(60, math.ceil(bucket / 60.0) * 60))
            s0 = int(start // 60) * 60
            rows = self._read(
                """
                SELECT (minute - ?) / ? AS k,
                       SUM(lat_sum), SUM(lat_count), MIN(lat_min), MAX(lat_max),
                       SUM(sent), SUM(recv), SUM(online_ticks), SUM(ticks),
                       SUM(gw_lat_sum), SUM(gw_lat_count), SUM(gw_sent), SUM(gw_recv)
                FROM minutes WHERE minute >= ? AND minute < ?
                GROUP BY k ORDER BY k
                """,
                (s0, b, s0, end),
            )
            t = np.array([s0 + (r[0] + 0.5) * b for r in rows], dtype=float)
            lat = _nan_array([r[1] / r[2] if r[2] else None for r in rows])
            lat_min = _nan_array([r[3] for r in rows])
            lat_max = _nan_array([r[4] for r in rows])
            loss = _nan_array([100.0 * (r[5] - r[6]) / r[5] if r[5] else None for r in rows])
            online = _nan_array([r[7] / r[8] if r[8] else None for r in rows])
            gw_lat = _nan_array([r[9] / r[10] if r[10] else None for r in rows])
            gw_loss = _nan_array([100.0 * (r[11] - r[12]) / r[11] if r[11] else None for r in rows])
            src, bsize = "minutes", float(b)
        else:
            rows = self._read(
                """
                SELECT CAST((ts - ?) / ? AS INTEGER) AS k,
                       AVG(latency_ms), MIN(latency_ms), MAX(latency_ms),
                       SUM(sent), SUM(recv), SUM(online), COUNT(*),
                       AVG(gw_latency_ms), SUM(gw_ok IS NOT NULL), SUM(gw_ok)
                FROM samples WHERE ts >= ? AND ts < ?
                GROUP BY k ORDER BY k
                """,
                (start, bucket, start, end),
            )
            t = np.array([start + (r[0] + 0.5) * bucket for r in rows], dtype=float)
            lat = _nan_array([r[1] for r in rows])
            lat_min = _nan_array([r[2] for r in rows])
            lat_max = _nan_array([r[3] for r in rows])
            loss = _nan_array([100.0 * (r[4] - r[5]) / r[4] if r[4] else None for r in rows])
            online = _nan_array([r[6] / r[7] if r[7] else None for r in rows])
            gw_lat = _nan_array([r[8] for r in rows])
            gw_loss = _nan_array(
                [100.0 * (r[9] - (r[10] or 0)) / r[9] if r[9] else None for r in rows]
            )
            src, bsize = "raw", bucket
        t, lat, lat_min, lat_max, loss, online, gw_lat, gw_loss = _break_gaps(
            t, bsize, lat, lat_min, lat_max, loss, online, gw_lat, gw_loss
        )
        return Series(bsize, src, t, lat, lat_min, lat_max, loss, online, gw_lat, gw_loss)

    def wifi_series(self, start: float, end: float, max_points: int = 600) -> WifiSeries:
        span = max(end - start, 1e-6)
        bucket = span / max(max_points, 1)
        if self._use_minutes(start, bucket, "wifi_samples"):
            b = int(max(60, math.ceil(bucket / 60.0) * 60))
            s0 = int(start // 60) * 60
            rows = self._read(
                """
                SELECT (minute - ?) / ? AS k, SUM(rssi_sum), SUM(rssi_n), SUM(pct_sum),
                       SUM(pct_n), SUM(rx_sum), SUM(tx_sum), SUM(rate_n),
                       SUM(connected_n), SUM(n)
                FROM wifi_minutes WHERE minute >= ? AND minute < ?
                GROUP BY k ORDER BY k
                """,
                (s0, b, s0, end),
            )
            t = np.array([s0 + (r[0] + 0.5) * b for r in rows], dtype=float)
            rssi = _nan_array([r[1] / r[2] if r[2] else None for r in rows])
            pct = _nan_array([r[3] / r[4] if r[4] else None for r in rows])
            rx = _nan_array([r[5] / r[7] if r[7] else None for r in rows])
            tx = _nan_array([r[6] / r[7] if r[7] else None for r in rows])
            conn = _nan_array([r[8] / r[9] if r[9] else None for r in rows])
            src, bsize = "minutes", float(b)
        else:
            rows = self._read(
                """
                SELECT CAST((ts - ?) / ? AS INTEGER) AS k, AVG(rssi_dbm), AVG(signal_pct),
                       AVG(rx_mbps), AVG(tx_mbps), AVG(connected)
                FROM wifi_samples WHERE ts >= ? AND ts < ?
                GROUP BY k ORDER BY k
                """,
                (start, bucket, start, end),
            )
            t = np.array([start + (r[0] + 0.5) * bucket for r in rows], dtype=float)
            rssi = _nan_array([r[1] for r in rows])
            pct = _nan_array([r[2] for r in rows])
            rx = _nan_array([r[3] for r in rows])
            tx = _nan_array([r[4] for r in rows])
            conn = _nan_array([r[5] for r in rows])
            src, bsize = "raw", bucket
        t, rssi, pct, rx, tx, conn = _break_gaps(t, bsize, rssi, pct, rx, tx, conn)
        return WifiSeries(bsize, src, t, rssi, pct, rx, tx, conn)

    # ------------------------------------------------------------------ leitura: eventos
    def outages(self, start: float | None = None, end: float | None = None,
                limit: int | None = None) -> list[Outage]:
        sql = "SELECT id, start_ts, end_ts, cause FROM outages"
        cond, params = [], []
        if end is not None:
            cond.append("start_ts < ?")
            params.append(end)
        if start is not None:
            cond.append("(end_ts IS NULL OR end_ts > ?)")
            params.append(start)
        if cond:
            sql += " WHERE " + " AND ".join(cond)
        sql += " ORDER BY start_ts DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [Outage(*r) for r in self._read(sql, params)]

    def speedtests(self, start: float | None = None, end: float | None = None,
                   limit: int | None = None) -> list[SpeedRow]:
        """Testes de velocidade do período, do mais recente para o mais antigo."""
        sql = ("SELECT ts, down_mbps, up_mbps, ping_ms, error, detail, loaded_ping_ms "
               "FROM speedtests")
        cond, params = [], []
        if start is not None:
            cond.append("ts >= ?")
            params.append(start)
        if end is not None:
            cond.append("ts < ?")
            params.append(end)
        if cond:
            sql += " WHERE " + " AND ".join(cond)
        sql += " ORDER BY ts DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [SpeedRow(*r) for r in self._read(sql, params)]

    def last_speedtest(self) -> SpeedRow | None:
        rows = self.speedtests(limit=1)
        return rows[0] if rows else None

    def speed_stats(self, start: float, end: float) -> SpeedStats:
        r = self._read(
            "SELECT COUNT(*), SUM(error IS NOT NULL), AVG(down_mbps), MIN(down_mbps), "
            "MAX(down_mbps), AVG(up_mbps), MIN(up_mbps), MAX(up_mbps), AVG(ping_ms), "
            "AVG(loaded_ping_ms) "
            "FROM speedtests WHERE ts >= ? AND ts < ?", (start, end))[0]
        return SpeedStats(r[0], r[1] or 0, *r[2:])

    def wifi_events(self, start: float | None = None, end: float | None = None,
                    limit: int | None = None) -> list[WifiEvent]:
        sql = "SELECT id, ts, kind, detail FROM wifi_events"
        cond, params = [], []
        if start is not None:
            cond.append("ts >= ?")
            params.append(start)
        if end is not None:
            cond.append("ts < ?")
            params.append(end)
        if cond:
            sql += " WHERE " + " AND ".join(cond)
        sql += " ORDER BY ts DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [WifiEvent(*r) for r in self._read(sql, params)]

    # ------------------------------------------------------------------ leitura: log técnico
    def _iter_by_ts(self, sql: str, start: float, end: float, batch: int = 5000):
        """Percorre linhas ordenadas por ts (primeira coluna) em lotes, sem cursor longo."""
        last = start - 1e-6
        while True:
            rows = self._read(f"{sql} AND ts > ? AND ts < ? ORDER BY ts LIMIT {batch}",
                              (last, end))
            if not rows:
                return
            yield from rows
            last = rows[-1][0]
            if len(rows) < batch:
                return

    def iter_samples_raw(self, start: float, end: float):
        """(ts, online, latency_ms, sent, recv, gw_latency_ms, gw_ok, detail)"""
        return self._iter_by_ts(
            "SELECT ts, online, latency_ms, sent, recv, gw_latency_ms, gw_ok, detail "
            "FROM samples WHERE 1=1", start, end)

    def iter_wifi_raw(self, start: float, end: float):
        """(ts, connected, ssid, bssid, rssi_dbm, signal_pct, rx_mbps, tx_mbps, channel, band)"""
        return self._iter_by_ts(
            "SELECT ts, connected, ssid, bssid, rssi_dbm, signal_pct, rx_mbps, tx_mbps, "
            "channel, band FROM wifi_samples WHERE 1=1", start, end)

    def iter_logs(self, start: float, end: float):
        """(ts, kind, detail) dos registros técnicos."""
        return self._iter_by_ts("SELECT ts, kind, detail FROM logs WHERE 1=1", start, end)

    # ------------------------------------------------------------------ leitura: estatísticas
    def stats(self, start: float, end: float, now: float | None = None) -> ConnStats:
        """Estatísticas do período, a partir dos resumos por minuto."""
        s0 = int(start // 60) * 60
        r = self._read(
            """
            SELECT SUM(dur), SUM(online_dur), SUM(ticks), SUM(sent), SUM(recv),
                   SUM(lat_sum), SUM(lat_count), MIN(lat_min), MAX(lat_max),
                   SUM(jit_sum), SUM(jit_count), SUM(gw_sent), SUM(gw_recv),
                   SUM(gw_lat_sum), SUM(gw_lat_count)
            FROM minutes WHERE minute >= ? AND minute < ?
            """,
            (s0, end),
        )[0]
        st = ConnStats(start=start, end=end)
        if r[2]:
            st.monitored_s = r[0] or 0.0
            st.online_s = r[1] or 0.0
            st.ticks = r[2]
            st.sent, st.recv = r[3] or 0, r[4] or 0
            st.lat_avg = r[5] / r[6] if r[6] else None
            st.lat_min, st.lat_max = r[7], r[8]
            st.jitter = r[9] / r[10] if r[10] else None
            st.gw_sent, st.gw_recv = r[11] or 0, r[12] or 0
            st.gw_lat_avg = r[13] / r[14] if r[14] else None
        limit_end = end if now is None else min(end, now)
        for o in self.outages(start, end):
            o_end = o.end_ts if o.end_ts is not None else limit_end
            d = max(0.0, min(o_end, end) - max(o.start_ts, start))
            st.outage_count += 1
            st.outage_total_s += d
            st.outage_longest_s = max(st.outage_longest_s, d)
        return st

    def wifi_stats(self, start: float, end: float) -> WifiStats:
        s0 = int(start // 60) * 60
        r = self._read(
            """
            SELECT SUM(n), SUM(connected_n), SUM(rssi_sum), SUM(rssi_n), MIN(rssi_min),
                   MAX(rssi_max), SUM(pct_sum), SUM(pct_n), SUM(rx_sum), SUM(tx_sum),
                   SUM(rate_n)
            FROM wifi_minutes WHERE minute >= ? AND minute < ?
            """,
            (s0, end),
        )[0]
        st = WifiStats(start=start, end=end)
        if r[0]:
            st.samples, st.connected_samples = r[0], r[1] or 0
            st.rssi_avg = r[2] / r[3] if r[3] else None
            st.rssi_min, st.rssi_max = r[4], r[5]
            st.pct_avg = r[6] / r[7] if r[7] else None
            st.rx_avg = r[8] / r[10] if r[10] else None
            st.tx_avg = r[9] / r[10] if r[10] else None
        st.networks = [
            (row[0] or "", row[1] or "", row[2] or "", row[3] or "")
            for row in self._read(
                """
                SELECT ssid, bssid, band, phy FROM wifi_minutes
                WHERE minute >= ? AND minute < ? AND ssid IS NOT NULL
                GROUP BY ssid, bssid ORDER BY MIN(minute)
                """,
                (s0, end),
            )
        ]
        for ev in self.wifi_events(start, end):
            if ev.kind == "disconnected":
                st.disconnects += 1
            elif ev.kind == "roam":
                st.roams += 1
        return st
