import http.server
import threading
import time

import pytest

from conftest import wait_for
from netmonitor.config import Settings
from netmonitor.db import SpeedRow
from netmonitor.speed_monitor import SpeedMonitor
from netmonitor.speedtest import SpeedResult, SpeedTester, SpeedTestCancelled
from netmonitor.summary import speed_summary_rows


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    block = b"x" * 65536

    def log_message(self, *a):
        pass

    def do_GET(self):
        n = int(self.path.split("bytes=")[1])
        self.send_response(200)
        self.send_header("Content-Length", str(n))
        self.end_headers()
        sent = 0
        try:
            while sent < n:
                chunk = self.block[: min(len(self.block), n - sent)]
                self.wfile.write(chunk)
                sent += len(chunk)
        except OSError:
            pass

    def do_POST(self):
        n = int(self.headers["Content-Length"])
        try:
            while n > 0:
                data = self.rfile.read(min(65536, n))
                if not data:
                    return
                n -= len(data)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
        except OSError:
            pass


@pytest.fixture
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.handle_error = lambda *a: None
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def make_tester(port, **kw):
    kw.setdefault("duration", 1.5)
    kw.setdefault("warmup", 0.2)
    return SpeedTester("127.0.0.1", port, tls=False, **kw)


def test_full_run_against_local_server(server):
    r = make_tester(server, max_bytes=300_000_000).run()
    assert r.error is None
    assert r.ping_ms is not None and 0 < r.ping_ms < 500
    assert r.down_mbps > 50 and r.up_mbps > 50  # localhost é muito rápido
    lines = r.detail.splitlines()
    assert len(lines) == 3 and "HTTP 200" in lines[0] and "__down?bytes=0" in lines[0]
    assert lines[1].startswith("download: GET") and lines[2].startswith("upload: POST")
    assert "4 conexões paralelas" in lines[1] and "Mbps" in lines[2]


def test_byte_cap_ends_test_early(server):
    t0 = time.perf_counter()
    r = make_tester(server, duration=20.0, warmup=0.0, max_bytes=60_000_000).run()
    assert time.perf_counter() - t0 < 10
    assert r.down_mbps is not None and r.up_mbps is not None


def test_failure_keeps_partial_results():
    r = SpeedTester("127.0.0.1", 9, tls=False, duration=0.5, timeout=0.5).run()
    assert r.down_mbps is None and r.up_mbps is None and r.ping_ms is None
    assert r.error and len(r.error) < 200
    assert r.detail.count("FALHOU") == 3


def test_cancel(server):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(SpeedTestCancelled):
        make_tester(server).run(cancel)


class FakeTester:
    def __init__(self, delay=0.0):
        self.runs = []
        self.delay = delay

    def run(self, cancel=None, clock=time.time):
        if self.delay:
            cancel.wait(self.delay)
            if cancel.is_set():
                raise SpeedTestCancelled()
        self.runs.append(clock())
        return SpeedResult(clock(), 100.0, 20.0, 9.0, None)


def monitor(db, tester, enabled=True, minutes=1.0, online=None):
    s = Settings(speedtest_enabled=enabled).normalize()
    m = SpeedMonitor(db, s, tester=tester, is_online=online)
    m.settings.speedtest_interval_min = minutes / 600.0  # 0,1 s; a cópia acima limitaria a 1 min
    return m


def test_scheduling_and_storage(db, monkeypatch):
    import netmonitor.speed_monitor as sm

    monkeypatch.setattr(sm, "FIRST_RUN_DELAY_S", 0.05)
    ft = FakeTester()
    m = monitor(db, ft)
    got = []
    m.listeners.append(got.append)
    m.start()
    assert wait_for(lambda: len(ft.runs) >= 3, timeout=5)
    m.stop()
    rows = db.speedtests()
    assert len(rows) >= 3 and rows[0].down_mbps == 100.0 and got
    assert m.last.ts == rows[0].ts
    st = db.speed_stats(0, time.time() + 10)
    assert st.count == len(rows) and st.down_avg == 100.0 and st.up_max == 20.0
    assert "Download médio" in dict(speed_summary_rows(st))


def test_disabled_runs_only_on_demand(db):
    ft = FakeTester()
    m = monitor(db, ft, enabled=False)
    m.start()
    time.sleep(0.3)
    assert ft.runs == [] and m.status == "idle" and m.next_ts is None
    m.run_now()
    assert wait_for(lambda: len(ft.runs) == 1)
    time.sleep(0.3)
    assert len(ft.runs) == 1  # sem agenda, não repete
    m.stop()


def test_waits_while_offline(db, monkeypatch):
    import netmonitor.speed_monitor as sm

    monkeypatch.setattr(sm, "FIRST_RUN_DELAY_S", 0.05)
    monkeypatch.setattr(sm, "OFFLINE_RETRY_S", 0.1)
    state = {"online": False}
    ft = FakeTester()
    m = monitor(db, ft, online=lambda: state["online"])
    m.start()
    time.sleep(0.5)
    assert ft.runs == []  # offline: não testa
    state["online"] = True
    assert wait_for(lambda: len(ft.runs) >= 1, timeout=3)
    m.stop()


def test_resumes_schedule_from_last_test(db, monkeypatch):
    import netmonitor.speed_monitor as sm

    monkeypatch.setattr(sm, "FIRST_RUN_DELAY_S", 0.05)
    db.add_speedtest(SpeedRow(time.time(), 1.0, 1.0, 1.0, None))
    s = Settings(speedtest_enabled=True, speedtest_interval_min=60).normalize()
    ft = FakeTester()
    m = SpeedMonitor(db, s, tester=ft)
    m.start()
    time.sleep(0.4)
    m.stop()
    assert ft.runs == []  # o último teste foi agora; o próximo só daqui a uma hora


def test_stop_cancels_running_test(db):
    ft = FakeTester(delay=30)
    m = monitor(db, ft, enabled=False)
    m.start()
    m.run_now()
    assert wait_for(lambda: m.status == "running")
    t0 = time.perf_counter()
    m.stop()
    assert time.perf_counter() - t0 < 5 and db.speedtests() == []


def test_settings_limits():
    assert Settings(speedtest_interval_min=0.1).normalize().speedtest_interval_min == 1.0
    assert Settings(speedtest_interval_min=99999).normalize().speedtest_interval_min == 1440.0
    assert Settings(theme="neon").normalize().theme == "system"
    assert Settings(theme="dark").normalize().theme == "dark"
