"""Abre o app com dados de demonstração e salva capturas de tela das janelas.

Uso: python tests/ui_snapshot.py <pasta de saída> [light|dark] [segundos]
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

out = Path(sys.argv[1])
theme = sys.argv[2] if len(sys.argv) > 2 else "light"
seconds = float(sys.argv[3]) if len(sys.argv) > 3 else 6.0
out.mkdir(parents=True, exist_ok=True)
os.environ["NETMONITOR_HOME"] = str(out / "home")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import sample_data  # noqa: E402
from netmonitor.app import AppController  # noqa: E402
from netmonitor.config import Settings, db_path  # noqa: E402
from netmonitor.db import Database  # noqa: E402
from netmonitor.ui.export_dialog import ExportDialog  # noqa: E402
from netmonitor.ui.settings_dialog import SettingsDialog  # noqa: E402
from netmonitor.ui.theme import apply_theme  # noqa: E402

for f in (out / "home").glob("dados.db*"):
    f.unlink()
db = Database(db_path())
end = time.time() - 2
sample_data.fill(db, end - 3 * 3600, hours=3.0, interval=1.0)

from netmonitor.db import SpeedRow  # noqa: E402
import random  # noqa: E402

for i in range(12):
    db.add_speedtest(SpeedRow(end - 3 * 3600 + 900 * (i + 1), 280 + random.uniform(-40, 40), 45 + random.uniform(-6, 6), 11 + random.uniform(-2, 2), None))

app = QApplication(sys.argv[:1])
app.setQuitOnLastWindowClosed(False)
apply_theme(app, theme)

# Dados de Wi-Fi e roteador fictícios: as capturas não mostram a rede de quem as gera.
import netmonitor.app as appmod  # noqa: E402
from netmonitor.monitor import ConnectionMonitor  # noqa: E402
from netmonitor.wifi import WifiInfo  # noqa: E402
from netmonitor.wifi_monitor import WifiMonitor  # noqa: E402


class DemoReader:
    def read(self):
        return WifiInfo(connected=True, iface="wlan0", ssid="MinhaRede", bssid="aa:bb:cc:dd:ee:01",
                        rssi_dbm=-52 + random.uniform(-2, 2), signal_pct=86, rx_mbps=866.0,
                        tx_mbps=866.0, channel=149, freq_mhz=5745, band="5 GHz", phy="Wi-Fi 5 (802.11ac)")

    def close(self):
        pass


appmod.WifiMonitor = lambda d, s, **kw: WifiMonitor(d, s, reader=DemoReader(), **kw)
appmod.ConnectionMonitor = lambda d, s, **kw: ConnectionMonitor(
    d, s, gateway_fn=lambda: "192.168.0.1", **kw)
ctl = AppController(app, Settings(), db)
ctl.start()
ctl.window.period.setCurrentIndex(2)  # última hora


def shots():
    ctl.tick()
    ctl.refresh_charts()
    app.processEvents()
    ctl.window.grab().save(str(out / f"main_{theme}.png"))
    ctl.charts_text = ctl.window.charts.readout_text(time.time() - 600)
    print("leitura sob o cursor:", ctl.charts_text)
    snap = ctl.snapshot()
    print("estado:", snap.state, "latencia:", snap.avg_latency, "perda:", snap.loss_pct,
          "gw:", snap.gw_ip, snap.gw_latency, "wifi:", ctl.wifi_status())
    print("tooltip:", ctl.tray.tooltip_text(snap, time.time()).replace("\n", " | "))
    ctl.window.period.setCurrentIndex(0)  # últimos 5 minutos: só dados reais
    ctl.refresh_charts()
    app.processEvents()
    ctl.window.grab().save(str(out / f"main_{theme}_5min.png"))
    dlg = SettingsDialog(ctl.settings, ctl.window)
    dlg.show()
    for i in range(dlg.tabs.count()):
        dlg.tabs.setCurrentIndex(i)
        app.processEvents()
        dlg.grab().save(str(out / f"settings_{i}_{theme}.png"))
    dlg.close()
    for kind in ("excel", "pdf"):
        d = ExportDialog(kind, db, ctl.window)
        d.show()
        app.processEvents()
        d.grab().save(str(out / f"export_{kind}_{theme}.png"))
        print(kind, "info:", d.info.text())
        d.close()
    ctl.quit()


QTimer.singleShot(int(seconds * 1000), shots)
app.exec()
print("ok")
