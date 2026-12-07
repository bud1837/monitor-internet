import time

import pytest

from conftest import FakePinger, wait_for
from netmonitor.monitor import ConnectionMonitor

GW = "192.168.0.1"


def make(db, settings, pinger, interval=0.02, **kw):
    kw.setdefault("gateway_fn", lambda: GW)
    kw.setdefault("confirm_fn", lambda ips: False)  # sem internet por TCP também
    m = ConnectionMonitor(db, settings, pinger=pinger, **kw)
    m.settings.interval_s = interval  # abaixo do mínimo da interface, só para os testes rodarem rápido
    events = []
    m.listeners.append(events.append)
    return m, events


def rows(db):
    return db._read("SELECT ts, online, latency_ms, sent, recv, gw_latency_ms, gw_ok FROM samples ORDER BY ts")


def test_online_steady(db, settings, fake_pinger):
    m, events = make(db, settings, fake_pinger)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 20)
    snap = m.snapshot()
    m.stop()
    assert snap.state == "online"
    assert snap.loss_pct == 0
    assert snap.avg_latency == pytest.approx(15.0)  # média dos dois alvos
    assert snap.gw_ip == GW and snap.gw_latency == pytest.approx(1.0)
    assert snap.gw_responsive is True
    assert snap.online_since is not None
    assert events == []
    data = rows(db)
    assert len(data) >= 20
    assert all(r[1] == 1 and r[3] == 2 and r[4] == 2 and r[6] == 1 for r in data)
    # jitter zero com latência constante
    assert snap.jitter == pytest.approx(0.0)
    st = db.stats(0, time.time() + 60)
    assert st.ticks == len(data) and st.loss_pct == 0 and st.online_pct == pytest.approx(100.0)


def test_partial_loss_is_still_online(db, settings, fake_pinger):
    fake_pinger.down.add("10.0.0.2")
    m, events = make(db, settings, fake_pinger)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 15)
    snap = m.snapshot()
    m.stop()
    assert snap.loss_pct == pytest.approx(50.0)
    assert snap.state == "unstable"  # online, mas com perda alta
    assert snap.avg_latency == pytest.approx(10.0)
    assert events == []
    assert all(r[1] == 1 and r[4] == 1 for r in rows(db))


def test_outage_cause_isp(db, settings, fake_pinger):
    m, events = make(db, settings, fake_pinger)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 10)
    fake_pinger.down.update({"10.0.0.1", "10.0.0.2"})  # internet cai, roteador responde
    assert wait_for(lambda: any(e.kind == "outage_start" for e in events))
    snap = m.snapshot()
    assert snap.state == "offline" and snap.cause == "isp" and snap.online_since is None
    assert db.outages()[0].end_ts is None
    time.sleep(0.2)
    fake_pinger.down.clear()
    assert wait_for(lambda: any(e.kind == "outage_end" for e in events))
    assert wait_for(lambda: m.snapshot().state != "offline")
    snap = m.snapshot()
    m.stop()
    start, end = events[0], events[1]
    assert start.cause == "isp" and end.cause == "isp"
    assert end.duration == pytest.approx(end.ts - start.ts)
    assert end.duration >= 0.3
    out = db.outages()
    assert len(out) == 1 and out[0].cause == "isp"
    assert out[0].start_ts == pytest.approx(start.ts) and out[0].end_ts == pytest.approx(end.ts)
    assert snap.online_since == pytest.approx(end.ts)
    # a queda começa na primeira medição sem resposta
    first_fail = next(r[0] for r in rows(db) if r[1] == 0)
    assert out[0].start_ts == pytest.approx(first_fail)
    st = db.stats(0, time.time() + 60)
    assert st.outage_count == 1 and st.outage_total_s == pytest.approx(end.duration)
    assert st.online_pct < 100


def test_outage_cause_local(db, settings, fake_pinger):
    m, events = make(db, settings, fake_pinger)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 10)
    fake_pinger.down.update({"10.0.0.1", "10.0.0.2", GW})
    assert wait_for(lambda: any(e.kind == "outage_start" for e in events))
    fake_pinger.down.clear()
    assert wait_for(lambda: any(e.kind == "outage_end" for e in events))
    m.stop()
    assert events[0].cause == "local" and events[1].cause == "local"
    assert db.outages()[0].cause == "local"


def test_outage_cause_unknown_when_gateway_never_answers(db, settings, fake_pinger):
    fake_pinger.down.add(GW)  # roteador que não responde a ping
    m, events = make(db, settings, fake_pinger)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 10)
    assert m.snapshot().gw_responsive is False
    fake_pinger.down.update({"10.0.0.1", "10.0.0.2"})
    assert wait_for(lambda: any(e.kind == "outage_start" for e in events))
    m.stop()
    assert events[0].cause == "unknown"


def test_outage_cause_wifi(db, settings, fake_pinger):
    wifi = {"connected": True}
    m, events = make(db, settings, fake_pinger, wifi_connected_fn=lambda: wifi["connected"])
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 10)
    wifi["connected"] = False
    fake_pinger.down.update({"10.0.0.1", "10.0.0.2", GW})
    assert wait_for(lambda: any(e.kind == "outage_start" for e in events))
    m.stop()
    assert events[0].cause == "wifi"
    assert db.outages()[0].cause == "wifi"


def test_no_gateway_means_local(db, settings, fake_pinger):
    m, events = make(db, settings, fake_pinger, gateway_fn=lambda: None)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 5)
    fake_pinger.down.update({"10.0.0.1", "10.0.0.2"})
    assert wait_for(lambda: any(e.kind == "outage_start" for e in events))
    m.stop()
    assert events[0].cause == "local"
    assert all(r[6] is None for r in rows(db))  # roteador não medido


def test_short_blip_is_loss_not_outage(db, settings, fake_pinger):
    settings.outage_threshold_s = 5.0
    m, events = make(db, settings, fake_pinger)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 10)
    fake_pinger.down.update({"10.0.0.1", "10.0.0.2"})
    assert wait_for(lambda: m.snapshot().state == "unstable")
    time.sleep(0.1)
    fake_pinger.down.clear()
    assert wait_for(lambda: m.snapshot().state != "unstable" or m.snapshot().loss_pct > 0)
    snap = m.snapshot()
    m.stop()
    assert events == []
    assert db.outages() == []
    assert snap.loss_pct > 0
    assert snap.online_since is not None  # blip curto não zera o tempo online


def test_stop_closes_open_outage(db, settings, fake_pinger):
    m, events = make(db, settings, fake_pinger)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 5)
    fake_pinger.down.update({"10.0.0.1", "10.0.0.2"})
    assert wait_for(lambda: any(e.kind == "outage_start" for e in events))
    m.stop()
    out = db.outages()
    assert len(out) == 1 and out[0].end_ts is not None and out[0].end_ts >= out[0].start_ts


def test_stop_does_not_record_false_losses(db, settings):
    pinger = FakePinger({"10.0.0.1": 5.0, "10.0.0.2": 5.0, GW: 1.0}, delay=0.15)
    m, events = make(db, settings, pinger)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 3)
    m.stop()  # há vários pings em andamento neste momento
    data = rows(db)
    assert data and all(r[1] == 1 and r[4] == r[3] for r in data)
    assert events == []


def test_ticks_processed_in_order_with_slow_pings(db, settings):
    n = {"i": 0}

    def delay(ip):
        n["i"] += 1
        return 0.12 if n["i"] % 7 == 0 else 0.0

    pinger = FakePinger({"10.0.0.1": 5.0, "10.0.0.2": 7.0, GW: 1.0}, delay=delay)
    m, _ = make(db, settings, pinger)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 40)
    m.stop()
    ts = [r[0] for r in rows(db)]
    assert ts == sorted(ts)
    assert len(set(ts)) == len(ts)


def test_unresolved_hostname_counts_as_loss(db, settings, fake_pinger):
    settings.targets = ["10.0.0.1", "nao-existe.invalid"]
    m, _ = make(db, settings, fake_pinger,
                resolver=lambda h: h if h[0].isdigit() else None)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 10)
    snap = m.snapshot()
    m.stop()
    assert snap.loss_pct == pytest.approx(50.0)
    assert all(r[1] == 1 for r in rows(db))


def test_online_since_carried_over(db, settings, fake_pinger):
    m, _ = make(db, settings, fake_pinger, online_since=1234.5)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 3)
    assert m.snapshot().online_since == 1234.5
    m.stop()


def test_rate_matches_interval(db, settings, fake_pinger):
    m, _ = make(db, settings, fake_pinger, interval=0.1)
    m.start()
    time.sleep(2.05)
    m.stop()
    n = len(rows(db))
    assert 18 <= n <= 22, n


def test_blocked_pings_are_not_an_outage(db, settings, fake_pinger):
    """Pings sem resposta com TCP funcionando: a rede bloqueia pings, não é queda."""
    tcp = {"ok": True, "calls": 0}

    def confirm(ips):
        tcp["calls"] += 1
        assert ips == ["10.0.0.1", "10.0.0.2"]
        return tcp["ok"]

    m, events = make(db, settings, fake_pinger, confirm_fn=confirm)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 10)
    since = m.snapshot().online_since
    fake_pinger.down.update({"10.0.0.1", "10.0.0.2", GW})
    assert wait_for(lambda: m.snapshot().pings_blocked)
    time.sleep(0.3)
    snap = m.snapshot()
    assert snap.state == "unstable" and snap.pings_blocked
    assert events == [] and db.outages() == []
    assert snap.online_since == since  # o tempo online não é zerado
    # agora a conexão cai de verdade: a queda começa aqui, não quando os pings pararam
    blocked_since = next(r[0] for r in rows_all(db, m) if r[4] == 0)
    tcp["ok"] = False
    assert wait_for(lambda: any(e.kind == "outage_start" for e in events), timeout=8)
    assert events[0].ts > blocked_since + 0.25
    # e volta: primeiro o TCP confirma, mesmo com os pings ainda sem resposta
    tcp["ok"] = True
    assert wait_for(lambda: any(e.kind == "outage_end" for e in events), timeout=8)
    assert wait_for(lambda: m.snapshot().pings_blocked)
    fake_pinger.down.clear()
    assert wait_for(lambda: m.snapshot().state == "online" or m.snapshot().loss_pct > 0)
    assert wait_for(lambda: not m.snapshot().pings_blocked)
    m.stop()
    assert len(db.outages()) == 1 and db.outages()[0].end_ts is not None
    assert tcp["calls"] >= 3
    data = rows(db)
    # medições com pings bloqueados contam como online, com perda total
    assert any(r[1] == 1 and r[4] == 0 for r in data)


def rows_all(db, m):
    m.flush()
    return rows(db)


def test_outage_waits_for_tcp_confirmation(db, settings, fake_pinger):
    gate = {"answer": None}

    def confirm(ips):
        while gate["answer"] is None:
            time.sleep(0.01)
        return gate["answer"]

    m, events = make(db, settings, fake_pinger, confirm_fn=confirm)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 5)
    fake_pinger.down.update({"10.0.0.1", "10.0.0.2"})
    time.sleep(0.6)  # bem além do limite de queda, mas a confirmação ainda não respondeu
    assert events == [] and m.snapshot().state == "unstable"
    gate["answer"] = False
    assert wait_for(lambda: any(e.kind == "outage_start" for e in events))
    m.stop()
    first_fail = next(r[0] for r in rows(db) if r[1] == 0)
    assert events[0].ts == pytest.approx(first_fail)  # a queda conta desde a primeira falha


def test_diagnostics_dns_captive_ipv6_and_ttl(db, settings, fake_pinger):
    settings.dns_check_enabled = True
    settings.dns_interval_s = 5.0
    settings.ipv6_enabled = True
    settings.captive_check_enabled = True
    fake_pinger.ping_ttl = lambda ip, timeout, ttl: (f"100.64.0.{ttl}", "11013")

    dns_state = {"ok": False, "rtt": None}
    captive_state = {"val": True}

    class FakePinger6:
        name = "icmp6"

        def ping_ex(self, ip, timeout):
            from netmonitor.ping.base import PingReply

            return PingReply(14.5, "OK")

        def close(self):
            pass

    m = ConnectionMonitor(
        db, settings, pinger=fake_pinger, gateway_fn=lambda: GW,
        wifi_connected_fn=lambda: True, resolver=lambda h: h, confirm_fn=None,
        dns_fn=lambda d: (dns_state["ok"], dns_state["rtt"]),
        captive_fn=lambda: captive_state["val"],
        pinger6=FakePinger6(),
    )
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 3)
    assert wait_for(lambda: m.snapshot().dns_ok is False and m.snapshot().ipv6_ok is True)
    snap = m.snapshot()
    assert snap.state == "unstable"  # DNS falhando deixa instável mesmo com ping ok
    assert snap.ipv6_latency == pytest.approx(14.5)

    # Dispara verificação de portal cativo
    m.trigger_captive_check()
    assert wait_for(lambda: m.snapshot().captive_portal is True)
    assert m.snapshot().state == "unstable"

    # Recupera DNS e portal cativo
    dns_state.update({"ok": True, "rtt": 9.2})
    captive_state["val"] = False
    m._dns_asked = -1e18
    m.trigger_captive_check()
    assert wait_for(lambda: m.snapshot().dns_ok is True and m.snapshot().captive_portal is False)
    assert m.snapshot().state == "online"

    # Queda ISP dispara sonda TTL=2/3 no log técnico
    fake_pinger.down.update({"10.0.0.1", "10.0.0.2"})
    assert wait_for(lambda: m.snapshot().state == "offline")
    assert wait_for(lambda: any(r[1] == "ttl_probe" for r in db.iter_logs(0, 2e10)))
    m.stop()


def test_per_target_jitter_ignores_missing_target(db, settings, fake_pinger):
    fake_pinger.latencies["10.0.0.1"] = 10.0
    fake_pinger.latencies["10.0.0.2"] = 50.0
    m, _ = make(db, settings, fake_pinger)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 5)
    assert m.snapshot().jitter == pytest.approx(0.0)
    # 10.0.0.2 cai: com jitter por alvo, 10.0.0.1 continua em 10ms -> jitter permanece 0!
    fake_pinger.down.add("10.0.0.2")
    time.sleep(0.25)
    assert m.snapshot().jitter == pytest.approx(0.0)
    m.stop()