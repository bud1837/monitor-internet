"""Ícone na bandeja do sistema, com menu e notificações."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .. import APP_NAME
from ..fmt import fmt_duration, fmt_ms, fmt_num
from ..monitor import Snapshot, cause_label
from .theme import STATE_LABEL, state_icon

_LEVEL_ICON = {
    "critical": QSystemTrayIcon.Critical,
    "warning": QSystemTrayIcon.Warning,
    "info": QSystemTrayIcon.Information,
}


class Tray(QObject):
    show_requested = Signal()
    pause_toggled = Signal()
    excel_requested = Signal()
    pdf_requested = Signal()
    settings_requested = Signal()
    quit_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.available = QSystemTrayIcon.isSystemTrayAvailable()
        self._state = ""
        self._tooltip = ""
        self.icon = QSystemTrayIcon(state_icon("starting"), self)
        self.icon.setToolTip(APP_NAME)
        menu = QMenu()
        self.act_show = QAction(f"Abrir {APP_NAME}", menu)
        self.act_pause = QAction("Pausar monitoramento", menu)
        act_excel = QAction("Exportar Excel…", menu)
        act_pdf = QAction("Relatório PDF…", menu)
        act_settings = QAction("Configurações…", menu)
        act_quit = QAction("Sair", menu)
        self.act_show.triggered.connect(self.show_requested)
        self.act_pause.triggered.connect(self.pause_toggled)
        act_excel.triggered.connect(self.excel_requested)
        act_pdf.triggered.connect(self.pdf_requested)
        act_settings.triggered.connect(self.settings_requested)
        act_quit.triggered.connect(self.quit_requested)
        menu.addAction(self.act_show)
        menu.addSeparator()
        menu.addAction(self.act_pause)
        menu.addAction(act_excel)
        menu.addAction(act_pdf)
        menu.addAction(act_settings)
        menu.addSeparator()
        menu.addAction(act_quit)
        self._menu = menu
        self.icon.setContextMenu(menu)
        self.icon.activated.connect(self._activated)
        self.icon.messageClicked.connect(self.show_requested)

    def show(self) -> None:
        if self.available:
            self.icon.show()

    def hide(self) -> None:
        self.icon.hide()

    def refresh(self) -> None:
        """Força o ícone a ser redesenhado (por exemplo, depois de trocar o tema)."""
        self._state = ""

    def _activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.show_requested.emit()

    def update(self, snap: Snapshot, now: float) -> None:
        if snap.state != self._state:
            self._state = snap.state
            self.icon.setIcon(state_icon(snap.state))
            self.act_pause.setText(
                "Retomar monitoramento" if snap.state == "stopped" else "Pausar monitoramento")
        tip = self.tooltip_text(snap, now)
        if tip != self._tooltip:
            self._tooltip = tip
            self.icon.setToolTip(tip)

    @staticmethod
    def tooltip_text(snap: Snapshot, now: float) -> str:
        label = STATE_LABEL.get(snap.state, snap.state)
        if snap.state == "offline":
            since = snap.offline_since or now
            return (f"{APP_NAME}\n{label} há {fmt_duration(int(now - since))}\n"
                    f"Causa provável: {cause_label(snap.cause or 'unknown')}")
        if snap.state in ("online", "unstable"):
            up = (f" há {fmt_duration(int(now - snap.online_since))}"
                  if snap.online_since is not None else "")
            return (f"{APP_NAME}\n{label}{up}\nLatência {fmt_ms(snap.avg_latency)} · "
                    f"perda {fmt_num(snap.loss_pct, 1, ' %')}")
        return f"{APP_NAME}\n{label}"

    def notify(self, title: str, message: str, level: str = "info", sound: bool = False) -> None:
        if self.available and self.icon.isVisible() and QSystemTrayIcon.supportsMessages():
            self.icon.showMessage(title, message, _LEVEL_ICON.get(level, QSystemTrayIcon.Information),
                                  10000)
        if sound:
            QApplication.beep()
