import sqlite3
import time

import pytest
from pypdf import PdfReader

import sample_data
from conftest import FakePinger, wait_for
from netmonitor.config import Settings
from netmonitor.db import Database, SampleRow, SpeedRow
from netmonitor.export_pdf import PdfOptions, export_pdf
from netmonitor.log_export import header_lines, is_failure, iter_log_lines, wrap_line, write_log_file
from netmonitor.monitor import ConnectionMonitor
from netmonitor.ping.base import PingReply
from netmonitor.ping.tcp import TcpPinger

START = 1_760_000_040.0


def test_default_ping_ex_wraps_ping():
    ok = FakePinger({"1.1.1.1": 5.0})
    assert ok.ping_ex("1.1.1.1", 1) == PingReply(5.0, "OK")
    ok.down.add("1.1.1.1")
    assert ok.ping_ex("1.1.1.1", 1) == PingReply(None, "TIMEOUT")


def test_tcp_ping_ex_codes(monkeypatch):
    p = TcpPinger()
    monkeypatch.setattr(TcpPinger, "_connect", staticmethod(lambda ip, port, t: 4.0))
    assert p.ping_ex("1.2.3.4", 1) == PingReply(4.0, "OK")
    monkeypatch.setattr(TcpPinger, "_connect", staticmethod(lambda ip, port, t: None))
    assert p.ping_ex("1.2.3.4", 1) == PingReply(None, "TCP_TIMEOUT")


def test_db_migrates_old_schema(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE samples (ts REAL PRIMARY KEY, online INTEGER NOT NULL,
            latency_ms REAL, sent INTEGER NOT NULL, recv INTEGER NOT NULL,
            gw_latency_ms REAL, gw_ok INTEGER) WITHOUT ROWID;
        CREATE TABLE speedtests (ts REAL PRIMARY KEY, down_mbps REAL, up_mbps REAL,
            ping_ms REAL, error TEXT) WITHOUT ROWID;
        INSERT INTO samples VALUES (1.0, 1, 10.0, 1, 1, NULL, NULL);
        INSERT INTO speedtests VALUES (2.0, 1.0, 2.0, 3.0, NULL);
    """)
    con.commit()
    con.close()
    db = Database(path)
    try:
        db.add_samples([SampleRow(5.0, True, 9.0, 1, 1, None, None, 1.0, None, "1.1.1.1=9.0")])
        db.add_speedtest(SpeedRow(6.0, 1.0, 1.0, 1.0, None, "passo"))
        rows = list(db.iter_samples_raw(0, 10))
        assert [r[0] for r in rows] == [1.0, 5.0] and rows[0][-1] is None
        assert rows[1][-1] == "1.1.1.1=9.0"
        assert db.speedtests(0, 10)[0].detail == "passo"
    finally:
        db.close()


def test_monitor_records_target_detail_and_system_log(db, settings):
    pinger = FakePinger({"10.0.0.1": 10.0, "10.0.0.2": 20.0, "192.168.0.1": 1.0})
    pinger.down.add("10.0.0.2")
    m = ConnectionMonitor(db, settings, pinger=pinger, gateway_fn=lambda: "192.168.0.1",
                          confirm_fn=None)
    m.start()
    assert wait_for(lambda: m.snapshot().ticks >= 5)
    m.stop()
    row = list(db.iter_samples_raw(0, time.time() + 10))[-1]
    detail = row[-1]
    assert "10.0.0.1=10.0" in detail and "10.0.0.2!TIMEOUT" in detail
    assert "*192.168.0.1=1.0" in detail
    kinds = [r[1] for r in db.iter_logs(0, time.time() + 10)]
    assert kinds[0] == "monitor_start" and kinds[-1] == "monitor_stop"
    assert "gateway" in kinds


def make_log_db(db):
    db.add_samples([
        SampleRow(START + 1, True, 10.0, 2, 2, 1.0, True, 1.0, None,
                  "8.8.8.8=10.0 1.1.1.1=10.0 *192.168.0.1=1.0"),
        SampleRow(START + 2, False, None, 2, 0, None, False, 1.0, None,
                  "8.8.8.8!11010 1.1.1.1!11010 *192.168.0.1!11010"),
    ])
    db.add_log(START + 0.5, "monitor_start", "método=icmp")
    oid = db.open_outage(START + 2, "isp")
    db.close_outage(oid, START + 9, "isp")
    db.add_speedtest(SpeedRow(START + 5, 100.0, 20.0, 9.0, None,
                              "latência: 6x GET https://x/__down?bytes=0 -> HTTP 200\n"
                              "download: GET ... -> HTTP 200"))


def test_log_lines_filter_and_codes(db):
    make_log_db(db)
    full = list(iter_log_lines(db, START, START + 60, include_ok=True))
    short = list(iter_log_lines(db, START, START + 60, include_ok=False))
    assert len(full) > len(short)
    text = "\n".join(full)
    assert "FALHOU(11010 REQ_TIMED_OUT)" in text
    assert "roteador 192.168.0.1 1.0 ms" in text
    assert "início da queda" in text and "fim da queda" in text
    assert "HTTP 200" in text and "Monitoramento iniciado" in text
    assert "8.8.8.8 10.0 ms" in text and "8.8.8.8 10.0 ms" not in "\n".join(short)
    assert full == sorted(full)  # ordem cronológica (data primeiro em cada linha)


def test_pdf_with_log_and_companion_file(db, tmp_path):
    info = sample_data.fill(db, START, hours=0.2, interval=1.0)
    make_log_db(db)
    path = str(tmp_path / "r.pdf")
    opt = PdfOptions(False, False, False, False, log=True, log_success=True, log_file=True)
    assert opt.any()
    res = export_pdf(db, path, START, info["end"], opt, Settings())
    assert "log" in res["sections"] and res["log_lines"] > 100
    text = "".join(p.extract_text() for p in PdfReader(path).pages)
    assert "Log técnico dos testes" in text and "REQ_TIMED_OUT" in text
    content = open(res["log_file"], encoding="utf-8").read()
    assert "Comandos equivalentes" in content and content.count("\n") > res["log_lines"]

    res2 = export_pdf(db, path, START, info["end"],
                      PdfOptions(False, False, False, False, log=True), Settings())
    assert "log_file" not in res2
    assert not PdfOptions(False, False, False, False).any()


def test_failures_are_red_in_pdf(db, tmp_path):
    make_log_db(db)
    lines = list(iter_log_lines(db, START, START + 60, True))
    bad = [ln for ln in lines if is_failure(ln)]
    assert bad and all(("FALHOU" in b or "queda" in b) for b in bad)
    assert not any(is_failure(ln) for ln in lines if "Monitoramento" in ln or " 10.0 ms" in ln)
    path = str(tmp_path / "v.pdf")
    export_pdf(db, path, START, START + 60,
               PdfOptions(False, False, False, False, log=True, log_success=True), Settings())
    fills = []

    def visit(op, args, cm, tm):
        if op == b"rg":
            fills.append(tuple(round(float(a), 2) for a in args))

    for p in PdfReader(path).pages:
        p.extract_text(visitor_operand_before=visit)
    assert (0.82, 0.17, 0.17) in fills  # vermelho #d12c2c usado nas linhas com falha


def test_header_and_wrap():
    head = "\n".join(header_lines(Settings(), START, START + 60, False))
    assert "ping" in head and "speed.cloudflare.com" in head and "omitidos" in head
    parts = wrap_line("x" * 300 + "\n    y")
    assert all(len(p) <= 130 for p in parts) and parts[-1] == "    y"


def test_write_log_file(db, tmp_path):
    make_log_db(db)
    p = str(tmp_path / "l.txt")
    n = write_log_file(db, p, START, START + 60, Settings())
    assert n >= 6 and "FALHOU" in open(p, encoding="utf-8").read()


def test_clear_all_and_vacuum(db):
    make_log_db(db)
    db.clear_all()
    db.vacuum()
    assert list(db.iter_logs(0, START + 99)) == []
    assert db.speedtests() == [] and db.outages() == []
    assert list(db.iter_samples_raw(0, START + 99)) == []
