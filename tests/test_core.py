import socket
import sys
import threading

import numpy as np
import pytest

from netmonitor.config import Settings
from netmonitor.db import SampleRow, WifiRow
from netmonitor.fmt import fmt_duration, fmt_ms
from netmonitor.gateway import parse_proc_route
from netmonitor.monitor import Event
from netmonitor.notify import Notifier
from netmonitor.ping import resolve_ipv4
from netmonitor.ping.tcp import TcpPinger
from netmonitor.wifi import WifiInfo
from netmonitor.wifi.base import band_from_freq, channel_from_freq, pct_from_dbm
from netmonitor.wifi.linux import parse_iw_link, parse_nmcli, parse_proc_wireless
from netmonitor.wifi_monitor import WifiMonitor, detect_events

from conftest import wait_for


# ---------------------------------------------------------------- configuração
def test_settings_limits_and_roundtrip(tmp_path):
    s = Settings(interval_s=0.001, timeout_s=99, targets=[" 1.1.1.1 ", "", "1.1.1.1", "a.com"],
                 wifi_interval_s=0.1, raw_retention_days=0, ping_method="x").normalize()
    assert s.interval_s == 0.1 and s.timeout_s == 10.0
    assert s.targets == ["1.1.1.1", "a.com"]
    assert s.wifi_interval_s == 1.0 and s.raw_retention_days == 1 and s.ping_method == "auto"
    assert Settings(interval_s=99999).normalize().interval_s == 3600.0
    assert Settings(targets=[]).normalize().targets == ["1.1.1.1", "8.8.8.8"]
    p = tmp_path / "c.json"
    s.notify_weak_wifi = True
    s.save(p)
    assert Settings.load(p) == s
    p.write_text("{lixo", encoding="utf-8")
    assert Settings.load(p) == Settings().normalize()
    p.write_text('{"interval_s": "abc", "desconhecido": 1}', encoding="utf-8")
    assert Settings.load(p).interval_s == 1.0


# ---------------------------------------------------------------- banco
def _row(ts, online=True, lat=10.0, sent=2, recv=2, gw=1.0, gw_ok=True, dur=1.0, jit=0.5):
    return SampleRow(ts, online, lat, sent, recv, gw, gw_ok, dur, jit)


def test_db_minutes_and_stats(db):
    base = 1_700_000_040.0  # múltiplo de 60
    rows = [_row(base + i, lat=10.0 + i % 3) for i in range(120)]
    rows[30] = _row(base + 30, online=False, lat=None, recv=0, gw=None, gw_ok=False, jit=None)
    rows[31] = _row(base + 31, online=False, lat=None, recv=0, gw=None, gw_ok=False, jit=None)
    db.add_samples(rows[:50])
    db.add_samples(rows[50:])  # o segundo lote acumula no mesmo minuto
    oid = db.open_outage(base + 30, "local")
    db.close_outage(oid, base + 32, "local")

    st = db.stats(base, base + 120)
    assert st.ticks == 120 and st.monitored_s == 120 and st.online_s == 118
    assert st.sent == 240 and st.recv == 236
    assert st.loss_pct == pytest.approx(100 * 4 / 240)
    assert st.lat_min == 10.0 and st.lat_max == 12.0
    lats = [r.latency_ms for r in rows if r.latency_ms is not None]
    assert st.lat_avg == pytest.approx(sum(lats) / len(lats))
    assert st.jitter == pytest.approx(0.5)
    assert st.gw_sent == 120 and st.gw_recv == 118 and st.gw_lat_avg == pytest.approx(1.0)
    assert st.outage_count == 1 and st.outage_total_s == 2 and st.outage_longest_s == 2
    assert db._read("SELECT COUNT(*) FROM minutes")[0][0] == 2

    # período que corta a queda ao meio conta só a parte dentro dele
    st2 = db.stats(base + 31, base + 120)
    assert st2.outage_count == 1 and st2.outage_total_s == pytest.approx(1.0)
    assert db.stats(base + 600, base + 900).ticks == 0


def test_db_series_raw_and_minutes(db):
    base = 1_700_000_040.0
    db.add_samples([_row(base + i, lat=float(i % 10)) for i in range(600)])
    s = db.series(base, base + 600, max_points=60)  # buckets de 10 s
    assert s.source == "raw" and s.bucket == pytest.approx(10.0)
    assert len(s.t) == 60
    assert np.allclose(s.lat, 4.5) and np.allclose(s.lat_min, 0) and np.allclose(s.lat_max, 9)
    assert np.allclose(s.loss, 0) and np.allclose(s.online, 1)
    s = db.series(base, base + 600, max_points=5)  # buckets de 2 min -> resumos
    assert s.source == "minutes" and s.bucket == 120
    assert len(s.t) == 5 and np.allclose(s.lat, 4.5)
    # buraco no tempo vira NaN para a linha do gráfico não ligar os dois lados
    db.add_samples([_row(base + 2000 + i) for i in range(100)])
    s = db.series(base, base + 2100, max_points=2100)
    assert np.isnan(s.lat).sum() == 1


def test_db_purge_and_wifi(db):
    base = 1_700_000_040.0
    db.add_samples([_row(base + i) for i in range(100)])
    w = [WifiRow(base + i, True, "Casa", "aa:bb:cc:dd:ee:ff", -50.0 - i % 5, 90.0, 400.0, 300.0,
                 36, "5 GHz", "Wi-Fi 6 (802.11ax)") for i in range(100)]
    w[10] = WifiRow(base + 10, False, None, None, None, None, None, None, None, None, None)
    db.add_wifi_samples(w)
    db.add_wifi_event(base + 10, "disconnected", "Casa")
    db.add_wifi_event(base + 11, "connected", "Casa")
    db.add_wifi_event(base + 50, "roam", "x")

    ws = db.wifi_stats(base, base + 120)
    assert ws.samples == 100 and ws.connected_samples == 99
    assert ws.rssi_min == -54.0 and ws.rssi_max == -50.0
    assert ws.rx_avg == pytest.approx(400.0) and ws.tx_avg == pytest.approx(300.0)
    assert ws.networks == [("Casa", "aa:bb:cc:dd:ee:ff", "5 GHz", "Wi-Fi 6 (802.11ax)")]
    assert ws.disconnects == 1 and ws.roams == 1
    series = db.wifi_series(base, base + 100, max_points=10)
    assert len(series.t) == 10 and series.source == "raw"
    assert len(db.wifi_events(base, base + 100)) == 3

    assert db.purge_raw(base + 40) == 80
    assert db.count_raw(0, 2e10) == 60 and db.count_raw(0, 2e10, "wifi_samples") == 60
    assert db.stats(base, base + 120).ticks == 100  # resumos por minuto ficam
    lo, hi = db.data_range()
    assert lo == base and hi == base + 120


def test_dangling_outage_closed(db):
    db.add_samples([_row(1000.0 + i, online=False, lat=None, recv=0) for i in range(5)])
    db.open_outage(1000.0, "isp")
    assert db.close_dangling_outages() == 1
    assert db.outages()[0].end_ts == 1004.0


def test_db_duplicate_ts_not_double_counted(db):
    base = 1_700_000_040.0
    r1 = _row(base, lat=10.0)
    r2 = _row(base + 1.0, lat=20.0)
    db.add_samples([r1, r1, r2])
    db.add_samples([r1, r2])
    st = db.stats(base, base + 60)
    assert st.ticks == 2
    assert st.sent == 4
    assert db.count_minutes(base, base + 60) == 1

    w1 = WifiRow(base, True, "Casa", "aa:bb:cc:dd:ee:ff", -50.0, 90.0, 400.0, 300.0,
                 36, "5 GHz", "Wi-Fi 6 (802.11ax)")
    db.add_wifi_samples([w1, w1])
    db.add_wifi_samples([w1])
    assert db.has_wifi_data() is True
    assert db.wifi_stats(base, base + 60).samples == 1


# ---------------------------------------------------------------- rede
def test_parse_proc_route():
    text = (
        "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
        "wlan0\t00000000\t0101A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0\n"
        "eth0\t00000000\t010FA8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n"
        "eth0\t000FA8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\t0\t0\n"
    )
    assert parse_proc_route(text) == "192.168.15.1"  # menor métrica
    assert parse_proc_route("Iface\tDestination\n") is None


def test_resolve_ipv4():
    assert resolve_ipv4(" 8.8.8.8 ") == "8.8.8.8"
    assert resolve_ipv4("localhost") == "127.0.0.1"
    assert resolve_ipv4("nao-existe.invalid") is None


def test_tcp_pinger():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def accept():
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                c, _ = srv.accept()
                c.close()
            except OSError:
                pass

    t = threading.Thread(target=accept, daemon=True)
    t.start()
    try:
        rtt = TcpPinger._connect("127.0.0.1", port, 1.0)
        assert rtt is not None and 0 <= rtt < 500
    finally:
        stop.set()
        t.join()
        srv.close()
    # porta fechada: recusa ativa também prova que o host responde. (O Windows repete a
    # tentativa por ~2 s antes de informar a recusa, então lá o resultado é tempo esgotado.)
    if sys.platform != "win32":
        assert TcpPinger._connect("127.0.0.1", port, 1.0) is not None
    # endereço reservado para documentação: sem resposta
    assert TcpPinger().ping("192.0.2.1", 0.3) is None


# ---------------------------------------------------------------- Wi-Fi
IW = """Connected to c4:16:88:23:59:5C (on wlan0)
\tSSID: Minha Rede
\tfreq: 5745.0
\tRX: 123 bytes (1 packets)
\tsignal: -57 dBm
\trx bitrate: 866.7 MBit/s VHT-MCS 9 80MHz short GI VHT-NSS 2
\ttx bitrate: 1200.9 MBit/s 80MHz HE-MCS 11 HE-NSS 2 HE-GI 0 HE-DCM 0
"""


def test_parse_iw_link():
    i = parse_iw_link(IW, "wlan0")
    assert i.connected and i.ssid == "Minha Rede" and i.bssid == "c4:16:88:23:59:5c"
    assert i.rssi_dbm == -57 and i.signal_pct == 86
    assert i.rx_mbps == 866.7 and i.tx_mbps == 1200.9
    assert i.freq_mhz == 5745 and i.band == "5 GHz" and i.channel == 149
    assert i.phy == "Wi-Fi 6 (802.11ax)"
    assert parse_iw_link("Not connected.\n", "wlan0").connected is False


def test_parse_nmcli_and_proc():
    out = "no:Vizinho:AA\\:BB\\:CC\\:00\\:11\\:22:2412 MHz:54 Mbit/s:40\n" \
          "yes:Casa\\: 5G:C4\\:16\\:88\\:23\\:59\\:5C:5180 MHz:540 Mbit/s:78\n"
    i = parse_nmcli(out, "wlan0")
    assert i.connected and i.ssid == "Casa: 5G" and i.bssid == "c4:16:88:23:59:5c"
    assert i.freq_mhz == 5180 and i.channel == 36 and i.signal_pct == 78 and i.rssi_dbm == -61
    assert parse_nmcli("no:X:AA\\:BB\\:CC\\:00\\:11\\:22:2412 MHz:54 Mbit/s:40\n").connected is False
    proc = ("Inter-| sta-|   Quality        |   Discarded packets\n"
            " face | tus | link level noise |  nwid  crypt   frag\n"
            " wlan0: 0000   53.  -57.  -256        0      0      0\n")
    assert parse_proc_wireless(proc, "wlan0") == -57.0
    assert parse_proc_wireless(proc, "wlan1") is None


def test_band_channel_pct():
    assert band_from_freq(2437) == "2,4 GHz" and channel_from_freq(2437) == 6
    assert band_from_freq(5180) == "5 GHz" and channel_from_freq(5180) == 36
    assert band_from_freq(5955) == "6 GHz" and channel_from_freq(5955) == 1
    assert channel_from_freq(2484) == 14 and band_from_freq(None) is None
    assert pct_from_dbm(-50) == 100 and pct_from_dbm(-100) == 0 and pct_from_dbm(-75) == 50


def _wi(connected=True, ssid="Casa", bssid="aa", rssi=-50.0):
    return WifiInfo(connected=connected, ssid=ssid, bssid=bssid, rssi_dbm=rssi, signal_pct=90,
                    rx_mbps=100, tx_mbps=100, channel=36, band="5 GHz", phy="Wi-Fi 6")


def test_detect_events():
    assert detect_events(None, _wi(), 1) == []
    assert detect_events(_wi(), _wi(), 1) == []
    assert detect_events(_wi(), _wi(connected=False), 1)[0].kind == "disconnected"
    assert detect_events(_wi(connected=False), _wi(), 1)[0].kind == "connected"
    assert detect_events(_wi(), _wi(bssid="bb"), 1)[0].kind == "roam"
    assert detect_events(_wi(), _wi(ssid="Outra", bssid="bb"), 1)[0].kind == "network_change"


class FakeReader:
    def __init__(self, seq):
        self.seq = list(seq)
        self.i = 0

    def read(self):
        v = self.seq[min(self.i, len(self.seq) - 1)]
        self.i += 1
        if isinstance(v, Exception):
            raise v
        return v

    def close(self):
        pass


def test_wifi_monitor_records_and_emits(db, settings):
    reader = FakeReader([_wi(), _wi(), _wi(bssid="bb"), _wi(connected=False), _wi(bssid="bb")])
    wm = WifiMonitor(db, settings, reader=reader)
    wm.settings.wifi_interval_s = 0.02
    got = []
    wm.listeners.append(got.append)
    wm.start()
    assert wait_for(lambda: reader.i >= 6)
    assert wm.status == "ok" and wm.connected() is True
    wm.stop()
    assert [e.kind for e in got] == ["roam", "disconnected", "connected"]
    assert [e.kind for e in reversed(db.wifi_events())] == ["roam", "disconnected", "connected"]
    rows = db._read("SELECT connected, ssid, rssi_dbm FROM wifi_samples ORDER BY ts")
    assert len(rows) >= 5 and rows[0] == (1, "Casa", -50.0) and rows[3] == (0, None, None)


def test_wifi_monitor_status(db, settings):
    from netmonitor.wifi import WifiAccessDenied

    wm = WifiMonitor(db, settings, reader=FakeReader([None]))
    wm.start()
    assert wait_for(lambda: wm.status == "no_adapter")
    assert wm.connected() is None
    wm.stop()
    wm = WifiMonitor(db, settings, reader=FakeReader([WifiAccessDenied("x")]))
    wm.start()
    assert wait_for(lambda: wm.status == "access_denied")
    wm.stop()
    assert db._read("SELECT COUNT(*) FROM wifi_samples")[0][0] == 0


# ---------------------------------------------------------------- notificações
def _notifier(**kw):
    s = Settings(**kw).normalize()
    sent = []
    return Notifier(s, lambda t, m, lvl: sent.append((t, lvl)), clock=lambda: 0.0), sent


def test_notify_outage_after_delay_and_restore():
    n, sent = _notifier(notify_after_s=5)
    n.on_event(Event("outage_start", 100.0, "isp"))
    n.poll(103.0)
    assert sent == []
    n.poll(105.0)
    n.poll(110.0)  # não repete
    assert sent == [("Conexão caiu", "critical")]
    n.on_event(Event("outage_end", 130.0, "isp", start_ts=100.0, duration=30.0))
    assert sent[-1] == ("Conexão restabelecida", "info") and len(sent) == 2


def test_notify_short_outage_is_silent():
    n, sent = _notifier(notify_after_s=5)
    n.on_event(Event("outage_start", 100.0, "isp"))
    n.poll(102.0)
    n.on_event(Event("outage_end", 103.0, "isp", start_ts=100.0, duration=3.0))
    n.poll(200.0)
    assert sent == []


def test_notify_outage_that_ended_before_poll():
    n, sent = _notifier(notify_after_s=5)
    n.on_event(Event("outage_start", 100.0, "isp"))
    n.on_event(Event("outage_end", 120.0, "isp", start_ts=100.0, duration=20.0))
    assert sent == [("Queda de conexão", "warning")]


def test_notify_disabled():
    n, sent = _notifier(notify_outage=False)
    n.on_event(Event("outage_start", 100.0, "isp"))
    n.poll(500.0)
    n.on_event(Event("outage_end", 600.0, "isp", start_ts=100.0, duration=500.0))
    assert sent == []
    n, sent = _notifier(notify_restore=False, notify_after_s=1)
    n.on_event(Event("outage_start", 100.0, "isp"))
    n.poll(102.0)
    n.on_event(Event("outage_end", 110.0, "isp", start_ts=100.0, duration=10.0))
    assert sent == [("Conexão caiu", "critical")]


def test_notify_weak_wifi():
    n, sent = _notifier(notify_weak_wifi=True, weak_wifi_dbm=-75, weak_wifi_after_s=30)
    n.on_wifi(_wi(rssi=-80), 0)
    n.on_wifi(_wi(rssi=-80), 20)
    assert sent == []
    n.on_wifi(_wi(rssi=-74), 25)  # dentro da histerese: não zera a contagem
    n.on_wifi(_wi(rssi=-80), 31)
    n.on_wifi(_wi(rssi=-80), 60)  # não repete
    assert sent == [("Sinal de Wi-Fi fraco", "warning")]
    n.on_wifi(_wi(rssi=-60), 70)  # recuperou: rearma
    n.on_wifi(_wi(rssi=-80), 80)
    n.on_wifi(_wi(rssi=-80), 111)
    assert len(sent) == 2
    off, sent2 = _notifier(notify_weak_wifi=False)
    off.on_wifi(_wi(rssi=-95), 0)
    off.on_wifi(_wi(rssi=-95), 999)
    assert sent2 == []


def test_fmt():
    assert fmt_duration(5) == "5 s" and fmt_duration(2.5) == "2,5 s"
    assert fmt_duration(125) == "2 min 05 s" and fmt_duration(3725) == "1 h 02 min"
    assert fmt_duration(90061) == "1 d 1 h 01 min" and fmt_duration(None) == "-"
    assert fmt_ms(1.234) == "1,23 ms" and fmt_ms(12.34) == "12,3 ms" and fmt_ms(None) == "-"
