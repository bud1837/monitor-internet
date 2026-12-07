import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from netmonitor.config import Settings  # noqa: E402
from netmonitor.db import Database  # noqa: E402
from netmonitor.ping.base import Pinger  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Nenhum teste toca na configuração ou nos dados reais do usuário."""
    monkeypatch.setenv("NETMONITOR_HOME", str(tmp_path / "home"))


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    yield d
    d.close()


@pytest.fixture
def settings():
    return Settings(targets=["10.0.0.1", "10.0.0.2"], interval_s=0.1, timeout_s=0.5,
                    outage_threshold_s=0.15, monitor_gateway=True, stats_window_s=60,
                    dns_check_enabled=False, captive_check_enabled=False,
                    ipv6_enabled=False).normalize()


class FakePinger(Pinger):
    """Pinger controlado pelos testes: latência fixa por IP, com hosts que podem 'cair'."""

    name = "fake"

    def __init__(self, latencies=None, delay=0.0):
        self.latencies = dict(latencies or {})
        self.down: set[str] = set()
        self.delay = delay
        self.calls = 0

    def ping(self, ip, timeout):
        self.calls += 1
        d = self.delay(ip) if callable(self.delay) else self.delay
        if d:
            time.sleep(d)
        if ip in self.down:
            return None
        return self.latencies.get(ip, 10.0)


@pytest.fixture
def fake_pinger():
    return FakePinger({"10.0.0.1": 10.0, "10.0.0.2": 20.0, "192.168.0.1": 1.0})


def wait_for(cond, timeout=5.0, step=0.01):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())
