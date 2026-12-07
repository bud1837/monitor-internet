"""Controlador do aplicativo: liga os motores de monitoramento à interface."""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox, QProgressDialog

from . import APP_NAME, autostart
from .config import Settings
from .db import Database
from .export_excel import export_excel
from .export_pdf import export_pdf
from .monitor import ConnectionMonitor, Event, Snapshot
from .notify import Notifier
from .speed_monitor import SpeedMonitor
from .ping import PingUnavailable
from .ui.export_dialog import ExportDialog, ExportWorker
from .ui.main_window import MainWindow
from .ui.settings_dialog import SettingsDialog
from .ui.theme import apply_theme as apply_app_theme
from .ui.theme import is_dark
from .ui.tray import Tray
from .wifi_monitor import WifiEventMsg, WifiMonitor

log = logging.getLogger(__name__)

STATUS_MS = 500
TABLES_MS = 30_000
_RESTART_FIELDS = (
    "interval_s", "timeout_s", "targets", "ping_method", "monitor_gateway",
    "outage_threshold_s", "stats_window_s", "wifi_enabled", "wifi_interval_s",
    "raw_retention_days", "dns_check_enabled", "dns_interval_s", "dns_domain",
    "captive_check_enabled", "ipv6_enabled",
)


class AppController(QObject):
    conn_event = Signal(object)  # emitido pelas threads dos motores
    wifi_event = Signal(object)
    speed_event = Signal(object)

    def __init__(self, app: QApplication, settings: Settings, db: Database, parent=None):
        super().__init__(parent)
        self.app = app
        self.settings = settings
        self.db = db
        self.monitor: ConnectionMonitor | None = None
        self.wifi_monitor: WifiMonitor | None = None
        self.speed_monitor: SpeedMonitor | None = None
        self.paused = False
        self._last_chart = 0.0
        self._chart_dirty = True
        self._export_worker: ExportWorker | None = None
        self._tray_hint_shown = False

        self.tray = Tray(self)
        self.window = MainWindow(
            close_to_tray=lambda: self.settings.close_to_tray and self.tray.available)
        self.notifier = Notifier(self.settings, self._send_notification)

        w, t = self.window, self.tray
        w.pause_toggled.connect(self.toggle_pause)
        w.settings_requested.connect(self.open_settings)
        w.speed_requested.connect(self.speed_now)
        w.excel_requested.connect(lambda: self.export("excel"))
        w.pdf_requested.connect(lambda: self.export("pdf"))
        w.period_changed.connect(self._mark_chart_dirty)
        w.hidden_to_tray.connect(self._hidden_to_tray)
        w.closed_for_real.connect(app.quit)
        t.show_requested.connect(w.show_and_raise)
        t.pause_toggled.connect(self.toggle_pause)
        t.excel_requested.connect(lambda: self.export("excel"))
        t.pdf_requested.connect(lambda: self.export("pdf"))
        t.settings_requested.connect(self.open_settings)
        t.quit_requested.connect(self.quit)
        self.conn_event.connect(self._on_conn_event)
        self.wifi_event.connect(self._on_wifi_event)
        self.speed_event.connect(self._on_speed_event)
        try:
            QGuiApplication.styleHints().colorSchemeChanged.connect(self._system_scheme_changed)
        except AttributeError:
            pass  # Qt antigo: sem aviso de mudança do tema do sistema
        app.aboutToQuit.connect(self.shutdown)

        self._status_timer = QTimer(self)
        self._status_timer.timeout.connect(self.tick)
        self._tables_timer = QTimer(self)
        self._tables_timer.timeout.connect(self.refresh_tables)

    # ------------------------------------------------------------------ início e fim
    def start(self, minimized: bool = False) -> None:
        try:
            self.db.close_dangling_outages()
        except Exception:
            log.exception("erro ao fechar quedas pendentes")
        self.tray.show()
        self.start_monitoring()
        self._status_timer.start(STATUS_MS)
        self._tables_timer.start(TABLES_MS)
        self.refresh_tables()
        self.tick()
        if not (minimized and self.tray.available):
            self.window.show()
        elif not self.tray.available:
            self.window.showMinimized()

    def start_monitoring(self, online_since: float | None = None) -> None:
        s = self.settings
        if s.wifi_enabled:
            self.wifi_monitor = WifiMonitor(self.db, s)
            self.wifi_monitor.listeners.append(self.wifi_event.emit)
            self.wifi_monitor.start()
        else:
            self.wifi_monitor = None
        wifi_fn = self.wifi_monitor.connected if self.wifi_monitor else None
        self.monitor = ConnectionMonitor(self.db, s, wifi_connected_fn=wifi_fn,
                                         online_since=online_since)
        self.monitor.listeners.append(self.conn_event.emit)
        try:
            self.monitor.start()
        except PingUnavailable as e:
            log.warning("ICMP indisponível: %s", e)
            QMessageBox.warning(
                self.window, APP_NAME,
                "O ping ICMP não está disponível neste sistema. O monitoramento vai usar o "
                f"tempo de conexão TCP no lugar.\n\nDetalhe: {e}")
            self.monitor = ConnectionMonitor(
                self.db, Settings.from_dict({**s.__dict__, "ping_method": "tcp"}),
                wifi_connected_fn=wifi_fn, online_since=online_since)
            self.monitor.listeners.append(self.conn_event.emit)
            self.monitor.start()
        self.speed_monitor = SpeedMonitor(
            self.db, s, is_online=lambda: self.monitor is None
            or self.monitor.snapshot().state != "offline")
        self.speed_monitor.listeners.append(self.speed_event.emit)
        self.speed_monitor.start()
        self.paused = False
        self._mark_chart_dirty()

    def stop_monitoring(self) -> float | None:
        """Para os motores e devolve desde quando a conexão estava online."""
        online_since = None
        if self.monitor:
            online_since = self.monitor.online_since
            self.monitor.stop()
        if self.wifi_monitor:
            self.wifi_monitor.stop()
        if self.speed_monitor:
            self.speed_monitor.stop()
        return online_since

    def toggle_pause(self) -> None:
        if self.paused:
            self.start_monitoring()
        else:
            self.stop_monitoring()
            self.paused = True
        self.refresh_tables()
        self.tick()

    def quit(self) -> None:
        self.window.quit_for_real()
        self.app.quit()

    def shutdown(self) -> None:
        self._status_timer.stop()
        self._tables_timer.stop()
        if self._export_worker and self._export_worker.isRunning():
            self._export_worker.cancel()
            self._export_worker.wait(15000)
        try:
            self.stop_monitoring()
        finally:
            self.tray.hide()
            self.db.close()

    # ------------------------------------------------------------------ atualização periódica
    def snapshot(self) -> Snapshot:
        if self.monitor is None or self.paused:
            return Snapshot(state="stopped")
        return self.monitor.snapshot()

    def wifi_status(self) -> str:
        if not self.settings.wifi_enabled:
            return "disabled"
        if self.paused or self.wifi_monitor is None:
            return "stopped"
        return self.wifi_monitor.status

    def tick(self) -> None:
        now = time.time()
        snap = self.snapshot()
        wifi = self.wifi_monitor.latest() if self.wifi_monitor and not self.paused else None
        self.tray.update(snap, now)
        self.notifier.update_cause(snap.cause)
        self.notifier.poll(now)
        self.notifier.on_wifi(wifi, now)
        if not self.window.isVisible() or self.window.isMinimized():
            return
        self.window.update_status(snap, wifi, self.wifi_status(), now)
        sm = self.speed_monitor
        self.window.update_speed(
            sm.last if sm else self.db.last_speedtest(),
            "stopped" if (self.paused or sm is None) else sm.status,
            sm.next_ts if sm and not self.paused else None,
            self.settings.speedtest_enabled, can_run=sm is not None and not self.paused, now=now)
        if self._chart_due(now):
            self.refresh_charts()

    def _mark_chart_dirty(self) -> None:
        self._chart_dirty = True
        if self.window.isVisible():
            self.refresh_charts()

    def _chart_due(self, now: float) -> bool:
        if self._chart_dirty:
            return True
        if not self.window.is_live() or self.paused:
            return False
        start, end = self.window.current_range()
        every = min(60.0, max(1.0, (end - start) / 600.0))
        return now - self._last_chart >= every

    def refresh_charts(self) -> None:
        start, end = self.window.current_range()
        try:
            series = self.db.series(start, end)
            wseries = self.db.wifi_series(start, end)
            outages = self.db.outages(start, end, limit=200)
        except Exception:
            log.exception("erro ao consultar dados dos gráficos")
            return
        show_wifi = len(wseries.t) > 0 or self.wifi_status() in ("ok", "starting")
        try:
            speed = self.db.speedtests(start, end, limit=2000)
        except Exception:
            speed = []
        self.window.set_chart_data(series, wseries, outages, start, end, show_wifi, speed,
                                   show_speed=bool(speed) or self.settings.speedtest_enabled)
        self._last_chart = time.time()
        self._chart_dirty = False

    def refresh_tables(self) -> None:
        try:
            self.window.set_outages(self.db.outages(limit=500))
            self.window.set_wifi_events(self.db.wifi_events(limit=500))
            self.window.set_speed_tests(self.db.speedtests(limit=500))
        except Exception:
            log.exception("erro ao consultar histórico")

    # ------------------------------------------------------------------ eventos dos motores
    def _on_conn_event(self, ev: Event) -> None:
        self.notifier.on_event(ev)
        self.refresh_tables()
        self._chart_dirty = True

    def _on_wifi_event(self, ev: WifiEventMsg) -> None:
        if ev.kind in ("connected", "network_change") and self.monitor is not None:
            self.monitor.trigger_captive_check()
        self.refresh_tables()

    def _on_speed_event(self, row) -> None:
        self.refresh_tables()
        self._chart_dirty = True
        self.tick()

    def speed_now(self) -> None:
        if self.speed_monitor and not self.paused:
            self.speed_monitor.run_now()
            self.tick()

    # ------------------------------------------------------------------ tema
    def apply_theme(self) -> None:
        force = None if self.settings.theme == "system" else self.settings.theme
        apply_app_theme(self.app, force)
        self.window.retheme()
        self.tray.refresh()
        self._chart_dirty = True
        self.tick()

    def _system_scheme_changed(self, scheme=None) -> None:
        if self.settings.theme != "system":
            return
        dark = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        if dark != is_dark():
            self.apply_theme()

    def _send_notification(self, title: str, message: str, level: str) -> None:
        log.info("notificação: %s - %s", title, message.replace("\n", " "))
        self.tray.notify(title, message, level, sound=self.settings.notify_sound)

    def _hidden_to_tray(self) -> None:
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self.tray.notify(APP_NAME, "O monitoramento continua em segundo plano. Clique no "
                             "ícone da bandeja para abrir a janela de novo.", "info")

    # ------------------------------------------------------------------ configurações
    def open_settings(self) -> None:
        dlg = SettingsDialog(self.settings, self.window if self.window.isVisible() else None,
                             tray_available=self.tray.available, clear_fn=self.clear_data)
        dlg.test_notification.connect(lambda: self.tray.notify(
            APP_NAME, "Este é um aviso de teste. É assim que as quedas serão avisadas.",
            "info", sound=dlg.n_sound.isChecked()))
        if dlg.exec() == QDialog.Accepted:
            self.apply_settings(dlg.result_settings())

    def clear_data(self) -> str | None:
        """Apaga todos os dados coletados. Devolve uma mensagem de erro, ou None se deu certo."""
        if self._export_worker and self._export_worker.isRunning():
            return "Há uma exportação em andamento. Aguarde terminar e tente de novo."
        was_paused = self.paused
        self.stop_monitoring()
        error = None
        try:
            self.db.clear_all()
            self.db.vacuum()
        except Exception as e:
            log.exception("erro ao apagar os dados")
            error = f"Não foi possível apagar os dados: {e}"
        if was_paused:
            self.paused = True
        else:
            self.start_monitoring()
        self._mark_chart_dirty()
        self.refresh_tables()
        self.tick()
        return error

    def apply_settings(self, new: Settings) -> None:
        old = self.settings
        restart = any(getattr(old, f) != getattr(new, f) for f in _RESTART_FIELDS)
        try:
            if autostart.is_enabled() != new.start_with_system:
                autostart.set_enabled(new.start_with_system)
        except Exception as e:
            log.exception("erro ao configurar início automático")
            QMessageBox.warning(self.window, APP_NAME,
                                f"Não foi possível alterar o início automático:\n{e}")
            new.start_with_system = old.start_with_system
        theme_changed = old.theme != new.theme
        self.settings = new
        self.notifier.settings = new
        if self.speed_monitor:
            self.speed_monitor.configure(new)
        try:
            new.save()
        except OSError as e:
            QMessageBox.warning(self.window, APP_NAME,
                                f"Não foi possível salvar as configurações:\n{e}")
        if theme_changed:
            self.apply_theme()
        if restart and not self.paused:
            online_since = self.stop_monitoring()
            self.start_monitoring(online_since=online_since)
        self.tick()

    # ------------------------------------------------------------------ exportação
    def export(self, kind: str) -> None:
        if self._export_worker and self._export_worker.isRunning():
            return
        parent = self.window if self.window.isVisible() else None
        has_wifi = self.db.data_range() != (None, None) and self.db.has_wifi_data()
        dlg = ExportDialog(kind, self.db, parent, has_wifi=has_wifi)
        if dlg.exec() != QDialog.Accepted:
            return
        start, end = dlg.period()
        ext, flt = ("xlsx", "Planilha do Excel (*.xlsx)") if kind == "excel" else (
            "pdf", "Documento PDF (*.pdf)")
        docs = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or str(Path.home())
        name = f"monitor-internet_{datetime.now():%Y-%m-%d_%H%M}.{ext}"
        path, _ = QFileDialog.getSaveFileName(parent, "Salvar como", os.path.join(docs, name), flt)
        if not path:
            return
        if not path.lower().endswith("." + ext):
            path += "." + ext
        if kind == "excel":
            level, wifi_cols = dlg.excel_options()
            self.run_export(kind, path, lambda p, c: export_excel(
                self.db, path, start, end, level=level, include_wifi=wifi_cols,
                settings=self.settings, progress=p, cancelled=c))
        else:
            options = dlg.pdf_options()
            self.run_export(kind, path, lambda p, c: export_pdf(
                self.db, path, start, end, options, self.settings, progress=p, cancelled=c))

    def run_export(self, kind: str, path: str, fn, interactive: bool = True) -> ExportWorker:
        # Grava as medições ainda em memória para o arquivo sair completo.
        if self.monitor:
            self.monitor.flush()
        if self.wifi_monitor:
            self.wifi_monitor.flush()
        parent = self.window if self.window.isVisible() else None
        worker = ExportWorker(fn, self)
        self._export_worker = worker
        progress = None
        if interactive:
            progress = QProgressDialog(
                "Gerando planilha…" if kind == "excel" else "Gerando relatório…",
                "Cancelar", 0, 0, parent)
            progress.setWindowTitle(APP_NAME)
            progress.setMinimumDuration(400)
            progress.setAutoClose(False)
            progress.setAutoReset(False)
            progress.canceled.connect(worker.cancel)

            def on_progress(done: int, total: int) -> None:
                progress.setMaximum(max(total, 1))
                progress.setValue(min(done, max(total, 1)))

            worker.progressed.connect(on_progress)
            worker.finished.connect(progress.close)
            worker.succeeded.connect(lambda res: self._export_done(path, parent, res))
            worker.failed.connect(lambda msg: QMessageBox.critical(
                parent, APP_NAME, f"Não foi possível gerar o arquivo.\n\n{msg}"))
        worker.start()
        return worker

    def _export_done(self, path: str, parent, result: dict | None = None) -> None:
        text = f"Arquivo gerado:\n{path}"
        if result and result.get("log_file"):
            text += f"\n\nLog completo ({result.get('log_lines', 0)} linhas):\n{result['log_file']}"
        box = QMessageBox(QMessageBox.Information, APP_NAME, text, QMessageBox.NoButton, parent)
        b_open = box.addButton("Abrir arquivo", QMessageBox.AcceptRole)
        b_folder = box.addButton("Abrir pasta", QMessageBox.ActionRole)
        box.addButton("Fechar", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is b_open:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        elif box.clickedButton() is b_folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))
