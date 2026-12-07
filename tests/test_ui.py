import sys
import time

import pytest
from PySide6.QtWidgets import QApplication

import netmonitor.app as appmod
from conftest import FakePinger
from netmonitor import autostart
from netmonitor.config import Settings
from netmonitor.db import Database, SpeedRow
from netmonitor.export_excel import export_excel
from netmonitor.monitor import ConnectionMonitor
from netmonitor.ui.export_dialog import ExportDialog
from netmonitor.ui.settings_dialog import SettingsDialog
from netmonitor.ui.theme import apply_theme, app_icon, state_icon
from netmonitor.wifi import WifiInfo
from netmonitor.wifi_monitor import WifiMonitor

import sample_data

GW = "192.168.0.1"


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app, "light")
    return app


def pump(qapp, cond, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return bool(cond())


class Reader:
    def __init__(self):
        self.info = WifiInfo(connected=True, iface="wlan", ssid="Casa", bssid="aa:bb", rssi_dbm=-60.0,
                             signal_pct=80.0, rx_mbps=300.0, tx_mbps=200.0, channel=36,
                             band="5 GHz", phy="Wi-Fi 6 (802.11ax)")

    def read(self):
        return self.info

    def close(self):
        pass


@pytest.fixture
def ctl(qapp, tmp_path, monkeypatch):
    """Controlador completo, com ping e Wi-Fi simulados e intervalos curtos."""
    pinger = FakePinger({"1.1.1.1": 10.0, "8.8.8.8": 20.0, GW: 1.0})
    reader = Reader()
    tcp = {"ok": False}

    def make_monitor(db, settings, **kw):
        m = ConnectionMonitor(db, settings, pinger=pinger, gateway_fn=lambda: GW,
                              confirm_fn=lambda ips: tcp["ok"],
                              dns_fn=lambda d: (True, 8.0),
                              captive_fn=lambda: False, **kw)
        m.settings.interval_s = 0.03
        m.settings.outage_threshold_s = 0.1
        m.settings.ipv6_enabled = False
        return m

    def make_wifi(db, settings, **kw):
        w = WifiMonitor(db, settings, reader=reader, **kw)
        w.settings.wifi_interval_s = 0.05
        return w

    monkeypatch.setattr(appmod, "ConnectionMonitor", make_monitor)
    monkeypatch.setattr(appmod, "WifiMonitor", make_wifi)
    monkeypatch.setattr(appmod.autostart, "is_enabled", lambda: False)
    calls = []
    monkeypatch.setattr(appmod.autostart, "set_enabled", lambda on: calls.append(on))
    db = Database(tmp_path / "ui.db")
    c = appmod.AppController(qapp, Settings(notify_after_s=0.2), db)
    c.tray.available = True
    sent = []
    c.tray.notify = lambda title, msg, level="info", sound=False: sent.append((title, level))
    c.pinger, c.reader, c.sent, c.autostart_calls, c.tcp = pinger, reader, sent, calls, tcp
    c.start()
    yield c
    c._status_timer.stop()
    c._tables_timer.stop()
    c.stop_monitoring()
    c.window.quit_for_real()
    db.close()


def test_icons_render(qapp):
    for state in ("online", "unstable", "offline", "starting", "stopped"):
        img = state_icon(state).pixmap(32, 32).toImage()
        assert not img.isNull() and img.pixelColor(16, 6).alpha() > 0
    assert not app_icon().isNull()


def test_main_window_shows_live_state(qapp, ctl):
    w = ctl.window
    assert w.isVisible()
    assert pump(qapp, lambda: ctl.snapshot().ticks >= 10 and ctl.wifi_status() == "ok")
    ctl.tick()
    assert w.c_state.value.text() == "Online"
    assert w.c_state.sub.text().startswith("há ")
    assert w.c_lat.value.text() == "15,0 ms"
    assert w.c_loss.value.text() == "0,0 %"
    assert w.c_gw.value.text() == "1,00 ms" and GW in w.c_gw.sub.text()
    assert w.c_ssid.value.text() == "Casa" and w.c_sig.value.text() == "-60 dBm"
    assert "Bom" in w.c_sig.sub.text()
    assert w.c_rx.value.text() == "300 Mbps" and w.c_chan.value.text() == "36"
    assert w.btn_pause.text() == "Pausar" and w.wifi_cards.isVisible()
    assert "ICMP" not in w.status_line.text()  # o ping simulado não é ICMP
    ctl.monitor.flush()
    ctl.wifi_monitor.flush()
    ctl.refresh_charts()
    assert len(w.charts._series.t) > 0 and len(w.charts._wseries.t) > 0
    text = w.charts.readout_text(time.time() - 0.2)
    assert "Latência" in text and "Sinal -60 dBm" in text
    assert "sem medição" in w.charts.readout_text(time.time() - 4000)
    assert "Online" in ctl.tray.tooltip_text(ctl.snapshot(), time.time())


def test_outage_notifies_and_fills_table(qapp, ctl):
    w = ctl.window
    assert pump(qapp, lambda: ctl.snapshot().ticks >= 5)
    ctl.pinger.down.update({"1.1.1.1", "8.8.8.8"})
    assert pump(qapp, lambda: ("Conexão caiu", "critical") in ctl.sent)
    ctl.tick()
    assert w.c_state.value.text() == "Sem conexão"
    assert "Operadora / internet" in w.c_state.sub.text()
    assert w.tbl_outages.rowCount() == 1
    assert w.tbl_outages.item(0, 1).text() == "em andamento"
    assert w.tabs.tabText(0) == "Quedas de conexão (1)"
    ctl.pinger.down.clear()
    assert pump(qapp, lambda: ("Conexão restabelecida", "info") in ctl.sent)
    ctl.tick()
    assert w.c_state.value.text() in ("Online", "Instável")
    assert w.tbl_outages.item(0, 1).text() != "em andamento"
    assert w.tbl_outages.item(0, 3).text() == "Operadora / internet"
    assert len(ctl.sent) == 2


def test_wifi_event_and_weak_signal(qapp, ctl):
    ctl.apply_settings(Settings.from_dict({**ctl.settings.__dict__, "notify_weak_wifi": True,
                                           "weak_wifi_after_s": 1.0}))
    assert pump(qapp, lambda: ctl.wifi_status() == "ok")
    ctl.reader.info = WifiInfo(connected=True, iface="wlan", ssid="Casa", bssid="cc:dd",
                               rssi_dbm=-85.0, signal_pct=30.0, rx_mbps=50.0, tx_mbps=50.0,
                               channel=1, band="2,4 GHz", phy="Wi-Fi 4 (802.11n)")
    assert pump(qapp, lambda: ctl.window.tbl_wifi.rowCount() == 1)
    assert ctl.window.tbl_wifi.item(0, 1).text() == "Troca de ponto de acesso"
    assert pump(qapp, lambda: ("Sinal de Wi-Fi fraco", "warning") in ctl.sent, timeout=8)
    ctl.tick()
    assert "Fraco" in ctl.window.c_sig.sub.text()


def test_pause_resume_and_settings_restart(qapp, ctl):
    w = ctl.window
    assert pump(qapp, lambda: ctl.snapshot().ticks >= 5)
    since = ctl.snapshot().online_since
    ctl.toggle_pause()
    assert ctl.paused and ctl.snapshot().state == "stopped"
    assert w.c_state.value.text() == "Pausado" and w.btn_pause.text() == "Retomar"
    assert not w.wifi_cards.isVisible() and w.wifi_notice.isVisible()
    n = ctl.db.count_raw(0, 2e10)
    time.sleep(0.2)
    qapp.processEvents()
    assert ctl.db.count_raw(0, 2e10) == n  # parado de verdade
    ctl.toggle_pause()
    assert pump(qapp, lambda: ctl.snapshot().state == "online")
    ctl.tick()
    assert w.c_state.value.text() == "Online" and w.btn_pause.text() == "Pausar"

    # mudar o intervalo reinicia o motor sem zerar o tempo online
    since = ctl.snapshot().online_since
    old_monitor = ctl.monitor
    new = ctl.settings.copy()
    new.interval_s = 0.5
    new.start_with_system = True
    ctl.apply_settings(new)
    assert ctl.monitor is not old_monitor and not old_monitor.running
    assert ctl.monitor.online_since == since
    assert ctl.autostart_calls == [True]
    assert Settings.load().interval_s == 0.5 and Settings.load().start_with_system is True
    # mudar só uma opção de aviso não reinicia
    again = ctl.settings.copy()
    again.notify_sound = True
    current = ctl.monitor
    ctl.apply_settings(again)
    assert ctl.monitor is current and ctl.notifier.settings.notify_sound is True

    # desligar o Wi-Fi nas configurações
    off = ctl.settings.copy()
    off.wifi_enabled = False
    ctl.apply_settings(off)
    assert ctl.wifi_monitor is None and ctl.wifi_status() == "disabled"
    ctl.tick()
    assert "desligado" in w.wifi_notice.text()


def test_close_goes_to_tray_or_quits(qapp, ctl):
    w = ctl.window
    quits = []
    w.closed_for_real.connect(lambda: quits.append(1))
    w.close()
    qapp.processEvents()
    assert not w.isVisible() and quits == []
    assert ctl.sent and ctl.sent[-1][1] == "info"  # aviso de que segue em segundo plano
    ticks = ctl.snapshot().ticks
    assert pump(qapp, lambda: ctl.snapshot().ticks > ticks + 3)  # continua monitorando
    w.show_and_raise()
    assert w.isVisible()
    ctl.settings.close_to_tray = False
    w.close()
    qapp.processEvents()
    assert quits == [1]


def test_export_through_controller(qapp, ctl, tmp_path):
    assert pump(qapp, lambda: ctl.snapshot().ticks >= 10)
    path = str(tmp_path / "saida.xlsx")
    now = time.time()
    worker = ctl.run_export("excel", path, lambda p, c: export_excel(
        ctl.db, path, now - 60, now + 60, level="raw", progress=p, cancelled=c),
        interactive=False)
    results = []
    worker.succeeded.connect(results.append)
    assert pump(qapp, lambda: bool(results))
    assert results[0]["rows"] >= 10  # inclui as medições que estavam só em memória
    worker.wait()


def test_settings_dialog_roundtrip(qapp, monkeypatch):
    monkeypatch.setattr(autostart, "is_enabled", lambda: True)
    s = Settings(interval_s=0.1, targets=["a.com", "9.9.9.9"], ping_method="tcp",
                 notify_weak_wifi=True, weak_wifi_dbm=-70, raw_retention_days=30,
                 wifi_interval_s=5, start_with_system=True).normalize()
    dlg = SettingsDialog(s)
    assert dlg.result_settings() == s
    assert "8.640.000" not in dlg.interval_hint.text() and "864.000" in dlg.interval_hint.text()
    assert "abaixo de 1 s" in dlg.interval_hint.text()
    dlg.interval.setValue(0.01)  # abaixo do mínimo: a caixa não aceita
    dlg.targets.setPlainText("1.1.1.1, 8.8.4.4\n\n1.1.1.1")
    dlg.autostart.setChecked(False)
    out = dlg.result_settings()
    assert out.interval_s == 0.1 and out.targets == ["1.1.1.1", "8.8.4.4"]
    assert out.start_with_system is False
    dlg.interval.setValue(5000)
    assert dlg.result_settings().interval_s == 3600.0


def test_export_dialog(qapp, db):
    start = int(time.time() // 60) * 60 - 7200
    sample_data.fill(db, start, hours=2.0, interval=1.0)
    d = ExportDialog("excel", db)
    a, b = d.period()
    assert b - a == pytest.approx(86400, abs=2)
    assert d.excel_options() == ("minute", True)
    assert "120 linhas" in d.info.text()
    d.level.setCurrentIndex(2)
    assert d.excel_options()[0] == "raw" and "7.200 linhas" in d.info.text()
    assert "detalhadas existem a partir de" in d.info.text()
    d.preset.setCurrentIndex(4)  # todo o histórico
    a, b = d.period()
    assert a == start and b >= start + 7200
    d.preset.setCurrentIndex(5)  # personalizado
    assert d.dt_from.isEnabled()

    p = ExportDialog("pdf", db, has_wifi=False)
    o = p.pdf_options()
    assert (o.internet_data, o.internet_charts, o.wifi_data, o.wifi_charts) == (
        True, True, False, False)
    p.cb_net_data.setChecked(False)
    p.cb_net_charts.setChecked(False)
    from PySide6.QtWidgets import QDialogButtonBox

    assert not p.buttons.button(QDialogButtonBox.Ok).isEnabled()
    assert "Marque ao menos um" in p.info.text()
    p.cb_wifi_charts.setChecked(True)
    assert p.buttons.button(QDialogButtonBox.Ok).isEnabled()

    p.cb_wifi_charts.setChecked(False)
    assert not p.cb_log_ok.isEnabled() and not p.pdf_options().log
    p.cb_log.setChecked(True)  # só o log técnico já basta para gerar o relatório
    assert p.buttons.button(QDialogButtonBox.Ok).isEnabled()
    assert p.cb_log_ok.isEnabled() and p.cb_log_file.isEnabled()
    p.cb_log_file.setChecked(True)
    o = p.pdf_options()
    assert o.log and o.log_file and not o.log_success
    p.cb_log.setChecked(False)
    assert not p.pdf_options().log_file


def test_clear_data_from_settings(qapp, ctl, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    assert pump(qapp, lambda: ctl.snapshot().ticks >= 5)
    ctl.db.add_speedtest(SpeedRow(time.time(), 1.0, 1.0, 1.0, None))
    ctl.monitor.flush()
    assert ctl.db.count_raw(0, time.time() + 5) > 0
    # sem confirmação nada muda
    dlg = SettingsDialog(ctl.settings, clear_fn=ctl.clear_data)
    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda self: self.escapeButton())
    dlg._clear_data()
    assert ctl.db.count_raw(0, time.time() + 5) > 0
    # confirmando, apaga tudo e o monitoramento recomeça do zero
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda self: next(
        b for b in self.buttons() if b.text() == "Apagar tudo"))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: 0)
    old_monitor = ctl.monitor
    dlg._clear_data()
    assert ctl.monitor is not old_monitor and ctl.monitor.running and not ctl.paused
    assert ctl.db.speedtests() == [] and ctl.db.outages() == []
    assert pump(qapp, lambda: ctl.snapshot().ticks >= 3)
    # estando pausado, continua pausado
    ctl.toggle_pause()
    assert ctl.paused and ctl.clear_data() is None and ctl.paused


def test_autostart_entry():
    text = autostart.desktop_entry(["/opt/Monitor Internet/monitor", "--minimized"])
    assert 'Exec="/opt/Monitor Internet/monitor" --minimized' in text
    assert text.startswith("[Desktop Entry]") and "Type=Application" in text
    cmd = autostart.launch_command()
    assert cmd[-1] == "--minimized" and cmd[1:3] == ["-m", "netmonitor"]


@pytest.mark.skipif(sys.platform != "win32", reason="registro do Windows")
def test_autostart_registry_roundtrip(monkeypatch):
    import types

    store: dict[tuple[str, str], str] = {}

    class FakeKey:
        def __init__(self, path: str):
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def open_key(root, subkey, reserved=0, access=0):
        return FakeKey(subkey)

    def create_key_ex(root, subkey, reserved=0, access=0):
        return FakeKey(subkey)

    def query_value_ex(key: FakeKey, name: str):
        val = store.get((key.path, name))
        if val is None:
            raise FileNotFoundError(name)
        return (val, 1)

    def set_value_ex(key: FakeKey, name: str, reserved: int, typ: int, val: str):
        store[(key.path, name)] = val

    def delete_value(key: FakeKey, name: str):
        if (key.path, name) not in store:
            raise FileNotFoundError(name)
        del store[(key.path, name)]

    fake_winreg = types.SimpleNamespace(
        HKEY_CURRENT_USER=object(),
        KEY_SET_VALUE=2,
        REG_SZ=1,
        OpenKey=open_key,
        CreateKeyEx=create_key_ex,
        QueryValueEx=query_value_ex,
        SetValueEx=set_value_ex,
        DeleteValue=delete_value,
    )
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

    key = r"Software\MonitorInternetTeste\Run"
    assert autostart.is_enabled(key, "Teste") is False
    autostart.set_enabled(True, key, "Teste", [r"C:\Pasta com espaço\app.exe", "--minimized"])
    assert autostart.is_enabled(key, "Teste") is True
    assert store[(key, "Teste")] == r'"C:\Pasta com espaço\app.exe" --minimized'
    autostart.set_enabled(False, key, "Teste")
    assert autostart.is_enabled(key, "Teste") is False
    autostart.set_enabled(False, key, "Teste")  # desligar duas vezes não dá erro


def test_speed_card_and_manual_test(qapp, ctl):
    from netmonitor.db import SpeedRow
    from netmonitor.speedtest import SpeedResult

    w = ctl.window
    ctl.tick()
    assert w.c_down.value.text() == "-" and w.c_sp_next.value.text() == "Desligado"
    assert w.btn_speed.isEnabled()

    class Quick:
        def run(self, cancel=None, clock=time.time):
            return SpeedResult(clock(), 312.5, 48.2, 11.0, None)

    ctl.speed_monitor._tester = Quick()
    ctl.speed_now()
    assert pump(qapp, lambda: ctl.db.last_speedtest() is not None)
    assert pump(qapp, lambda: w.c_down.value.text() == "312,5 Mbps")
    assert w.c_up.value.text() == "48,2 Mbps" and w.c_sp_ping.value.text() == "11,0 ms"
    assert w.tbl_speed.rowCount() == 1 and w.tbl_speed.item(0, 1).text() == "312,5 Mbps"
    ctl.refresh_charts()
    assert len(ctl.window.charts._speed) == 1 and ctl.window.charts.speed.isVisible()

    # ligar o agendamento nas configurações mostra o próximo teste
    new = ctl.settings.copy()
    new.speedtest_enabled = True
    new.speedtest_interval_min = 30
    ctl.apply_settings(new)
    ctl.tick()
    assert w.c_sp_next.value.text().startswith("em ")
    # em pausa o botão fica desligado
    ctl.toggle_pause()
    assert not w.btn_speed.isEnabled() and w.c_sp_next.value.text() == "Pausado"
    ctl.toggle_pause()


def test_theme_switching(qapp, ctl):
    from netmonitor.ui import theme

    assert ctl.settings.theme == "system"
    for choice, dark in (("dark", True), ("light", False), ("dark", True)):
        new = ctl.settings.copy()
        new.theme = choice
        old_charts = ctl.window.charts
        ctl.apply_settings(new)
        assert theme.is_dark() is dark
        assert ctl.window.charts is not old_charts  # gráficos recriados com as cores novas
        assert ctl.window.split.widget(0) is ctl.window.charts
        pal = qapp.palette().color(qapp.palette().ColorRole.Window).name()
        assert pal == theme.colors()["page"]
        assert Settings.load().theme == choice
    ctl.refresh_charts()
    assert len(ctl.window.charts._series.t) > 0

    # "seguir o sistema": a mudança do sistema só vale nesse modo
    seen = []
    ctl.apply_theme = lambda: seen.append(1)
    ctl._system_scheme_changed()
    assert seen == []  # tema fixo em escuro: ignora o sistema
    ctl.settings.theme = "system"
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication

    sys_dark = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    ctl._system_scheme_changed()
    assert seen == ([] if sys_dark else [1])  # só reaplica se o sistema difere do tema atual
    theme.apply_theme(qapp, "light")


def test_ui_educational_tooltips_and_diag_card(qapp, ctl):
    from netmonitor.monitor import Snapshot

    w = ctl.window
    for card in (w.c_state, w.c_lat, w.c_loss, w.c_jit, w.c_gw, w.c_diag,
                 w.c_ssid, w.c_sig, w.c_rx, w.c_tx, w.c_chan,
                 w.c_down, w.c_up, w.c_sp_ping, w.c_sp_next):
        assert card.toolTip()
    for plot in (w.charts.p_lat.plot, w.charts.p_loss.plot, w.charts.p_sig.plot,
                 w.charts.p_speed.plot, w.charts.p_spd.plot):
        assert plot.toolTip()

    snap = Snapshot(
        running=True, state="unstable", online_since=time.time() - 30,
        last_latency=12.0, avg_latency=12.0, min_latency=10.0, max_latency=15.0,
        jitter=1.0, loss_pct=0.0, gw_ip="192.168.1.1", gw_latency=2.0,
        gw_loss_pct=0.0, gw_responsive=True, ping_method="icmp",
        dns_ok=False, dns_domain="cloudflare.com",
        captive_portal=False, ipv6_ok=True, ipv6_latency=14.0,
    )
    w.update_status(snap, None, "no_adapter")
    assert w.c_diag.value.text() == "Sem DNS"
    assert "IPv6 14,0 ms" in w.c_diag.sub.text()