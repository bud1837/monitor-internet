"""Janela de configurações."""

from __future__ import annotations

import os
from typing import Callable

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import autostart
from ..config import (
    MAX_INTERVAL,
    MAX_SPEED_INTERVAL,
    MAX_TARGETS,
    MAX_WIFI_INTERVAL,
    MIN_INTERVAL,
    MIN_SPEED_INTERVAL,
    MIN_WIFI_INTERVAL,
    Settings,
    data_dir,
    db_path,
)
from ..fmt import fmt_duration

THEME_CHOICES = [("system", "Seguir o sistema"), ("light", "Claro"),
                 ("dark", "Escuro (modo noturno)")]
SPEED_MB_PER_TEST = 200  # limite de dados de cada teste (download + upload)

METHODS = [("auto", "Automático (ICMP, com TCP como alternativa)"), ("icmp", "ICMP (ping)"),
           ("tcp", "TCP (tempo de conexão)")]


def _hint(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("muted")
    lbl.setWordWrap(True)
    return lbl


def _seconds(lo: float, hi: float, decimals: int = 1, step: float = 1.0) -> QDoubleSpinBox:
    sb = QDoubleSpinBox()
    sb.setRange(lo, hi)
    sb.setDecimals(decimals)
    sb.setSingleStep(step)
    sb.setSuffix(" s")
    return sb


class SettingsDialog(QDialog):
    test_notification = Signal()

    def __init__(self, settings: Settings, parent=None, tray_available: bool = True,
                 clear_fn: Callable[[], str | None] | None = None):
        super().__init__(parent)
        # clear_fn apaga os dados e devolve uma mensagem de erro (ou None se deu certo).
        self._clear_fn = clear_fn
        self.setWindowTitle("Configurações")
        self.setMinimumWidth(520)
        self._original = settings.copy()
        s = settings
        tabs = QTabWidget()

        # ---------------------------------------------------------- conexão
        self.interval = _seconds(MIN_INTERVAL, MAX_INTERVAL, 1, 0.1)
        self.interval.setValue(s.interval_s)
        self.timeout = _seconds(0.1, 10.0, 1, 0.1)
        self.timeout.setValue(s.timeout_s)
        self.targets = QPlainTextEdit("\n".join(s.targets))
        self.targets.setFixedHeight(84)
        self.method = QComboBox()
        for key, text in METHODS:
            self.method.addItem(text, key)
        self.method.setCurrentIndex(max(0, [k for k, _ in METHODS].index(s.ping_method)))
        self.gateway = QCheckBox("Medir também o roteador (indica a causa provável das quedas)")
        self.gateway.setChecked(s.monitor_gateway)
        self.dns_check = QCheckBox("Monitorar saúde do DNS (detecta quando sites não abrem)")
        self.dns_check.setChecked(s.dns_check_enabled)
        self.captive_check = QCheckBox("Detectar portal cativo (Wi-Fi com tela de login)")
        self.captive_check.setChecked(s.captive_check_enabled)
        self.ipv6_check = QCheckBox("Monitorar conectividade IPv6 (dual-stack)")
        self.ipv6_check.setChecked(s.ipv6_enabled)
        self.outage = _seconds(0.0, 600.0, 1, 0.5)
        self.outage.setValue(s.outage_threshold_s)
        self.interval_hint = _hint("")
        self.interval.valueChanged.connect(self._update_interval_hint)
        self.interval.setToolTip("Com que frequência o app testa se a internet está respondendo.")
        self.timeout.setToolTip("Tempo máximo de espera por uma resposta antes de contar como perda.")
        self.method.setToolTip(
            "ICMP é o ping clássico (muito leve). TCP mede o tempo de conexão e funciona mesmo "
            "quando a rede bloqueia pings."
        )
        self.dns_check.setToolTip(
            "Testa periodicamente se os nomes de sites (como cloudflare.com) estão sendo "
            "traduzidos em endereços IP."
        )
        self.captive_check.setToolTip(
            "Verifica se há uma tela de login/termos bloqueando a navegação (comum em hotéis e "
            "aeroportos)."
        )
        self.ipv6_check.setToolTip(
            "Testa em paralelo se a versão moderna da internet (IPv6) também está alcançável."
        )
        page = QWidget()
        form = QFormLayout(page)
        form.addRow("Intervalo entre testes:", self.interval)
        form.addRow("", self.interval_hint)
        form.addRow("Tempo limite de resposta:", self.timeout)
        form.addRow(f"Alvos (um por linha, até {MAX_TARGETS}):", self.targets)
        form.addRow("", _hint("Endereços IP ou nomes. A conexão só é considerada fora do ar "
                              "quando nenhum alvo responde."))
        form.addRow("Método:", self.method)
        form.addRow("", self.gateway)
        form.addRow("", self.dns_check)
        form.addRow("", self.captive_check)
        form.addRow("", self.ipv6_check)
        form.addRow("Registrar queda após:", self.outage)
        form.addRow("", _hint("Tempo sem nenhuma resposta para contar como queda. Falhas mais "
                              "curtas entram só como perda de pacotes."))
        tabs.addTab(page, "Conexão")

        # ---------------------------------------------------------- Wi-Fi
        self.wifi = QCheckBox("Monitorar a qualidade do Wi-Fi")
        self.wifi.setChecked(s.wifi_enabled)
        self.wifi_interval = _seconds(MIN_WIFI_INTERVAL, MAX_WIFI_INTERVAL, 0, 1.0)
        self.wifi_interval.setValue(s.wifi_interval_s)
        page = QWidget()
        form = QFormLayout(page)
        form.addRow("", self.wifi)
        form.addRow("Intervalo entre leituras:", self.wifi_interval)
        form.addRow("", _hint("Registra rede, ponto de acesso, sinal, velocidade do link, canal "
                              "e banda. O sistema atualiza esses valores cerca de uma vez por "
                              "segundo, por isso o intervalo mínimo é 1 s."))
        tabs.addTab(page, "Wi-Fi")

        # ---------------------------------------------------------- velocidade
        self.speed = QCheckBox("Medir a velocidade da internet periodicamente")
        self.speed.setChecked(s.speedtest_enabled)
        self.speed_min = QSpinBox()
        self.speed_min.setRange(int(MIN_SPEED_INTERVAL), int(MAX_SPEED_INTERVAL))
        self.speed_min.setSingleStep(5)
        self.speed_min.setSuffix(" min")
        self.speed_min.setValue(int(round(s.speedtest_interval_min)))
        self.speed_hint = _hint("")
        self.speed_min.valueChanged.connect(self._update_speed_hint)
        page = QWidget()
        form = QFormLayout(page)
        form.addRow("", self.speed)
        form.addRow("Intervalo entre medições:", self.speed_min)
        form.addRow("", self.speed_hint)
        form.addRow("", _hint("Mede download, upload e latência usando os servidores de teste da "
                              "Cloudflare. Só dados aleatórios trafegam; nada sobre você é "
                              "enviado. Você também pode medir na hora com o botão "
                              "\"Medir agora\" da janela principal, mesmo com esta opção desligada. "
                              "Durante o teste a conexão fica ocupada, então a latência dos "
                              "pings sobe por alguns segundos. O teste é adiado enquanto a "
                              "internet estiver fora do ar."))
        tabs.addTab(page, "Velocidade")

        # ---------------------------------------------------------- notificações
        self.n_outage = QCheckBox("Avisar quando a conexão cair")
        self.n_outage.setChecked(s.notify_outage)
        self.n_after = _seconds(0.0, 3600.0, 0, 1.0)
        self.n_after.setValue(s.notify_after_s)
        self.n_restore = QCheckBox("Avisar quando a conexão voltar")
        self.n_restore.setChecked(s.notify_restore)
        self.n_sound = QCheckBox("Tocar som junto com o aviso")
        self.n_sound.setChecked(s.notify_sound)
        self.n_weak = QCheckBox("Avisar quando o sinal do Wi-Fi ficar fraco")
        self.n_weak.setChecked(s.notify_weak_wifi)
        self.n_weak_dbm = QSpinBox()
        self.n_weak_dbm.setRange(-100, -30)
        self.n_weak_dbm.setSuffix(" dBm")
        self.n_weak_dbm.setValue(s.weak_wifi_dbm)
        self.n_weak_after = _seconds(1.0, 3600.0, 0, 5.0)
        self.n_weak_after.setValue(s.weak_wifi_after_s)
        btn_test = QPushButton("Testar notificação")
        btn_test.clicked.connect(self.test_notification)
        page = QWidget()
        form = QFormLayout(page)
        form.addRow("", self.n_outage)
        form.addRow("Só avisar após ficar fora por:", self.n_after)
        form.addRow("", self.n_restore)
        form.addRow("", self.n_sound)
        form.addRow("", self.n_weak)
        form.addRow("Sinal abaixo de:", self.n_weak_dbm)
        form.addRow("Por pelo menos:", self.n_weak_after)
        form.addRow("", btn_test)
        if not tray_available:
            form.addRow("", _hint("Este ambiente não tem área de notificação (bandeja); os avisos "
                                  "podem não aparecer."))
        tabs.addTab(page, "Notificações")

        # ---------------------------------------------------------- sistema
        self.autostart = QCheckBox("Iniciar junto com o sistema")
        try:
            self.autostart.setChecked(autostart.is_enabled())
        except Exception:
            self.autostart.setChecked(s.start_with_system)
        self.minimized = QCheckBox("Ao iniciar com o sistema, abrir só na bandeja")
        self.minimized.setChecked(s.start_minimized)
        self.to_tray = QCheckBox("Ao fechar a janela, continuar monitorando na bandeja")
        self.to_tray.setChecked(s.close_to_tray)
        self.retention = QSpinBox()
        self.retention.setRange(1, 3650)
        self.retention.setSuffix(" dias")
        self.retention.setValue(s.raw_retention_days)
        self.size_label = _hint(self._db_info())
        btn_folder = QPushButton("Abrir pasta de dados")
        btn_folder.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(data_dir()))))
        self.theme = QComboBox()
        for key, text in THEME_CHOICES:
            self.theme.addItem(text, key)
        self.theme.setCurrentIndex([k for k, _ in THEME_CHOICES].index(s.theme))
        page = QWidget()
        form = QFormLayout(page)
        form.addRow("Aparência:", self.theme)
        form.addRow("", _hint("\"Seguir o sistema\" troca entre claro e escuro junto com o "
                              "Windows (ou o seu ambiente no Linux)."))
        form.addRow("", self.autostart)
        form.addRow("", self.minimized)
        form.addRow("", self.to_tray)
        form.addRow("Guardar medições detalhadas por:", self.retention)
        form.addRow("", _hint("Depois desse prazo ficam só os resumos por minuto, que são "
                              "guardados para sempre e bastam para gráficos e relatórios."))
        form.addRow("", self.size_label)
        form.addRow("", btn_folder)
        self.btn_clear = QPushButton("Apagar todos os dados coletados…")
        self.btn_clear.setEnabled(clear_fn is not None)
        self.btn_clear.clicked.connect(self._clear_data)
        form.addRow("", self.btn_clear)
        form.addRow("", _hint("Apaga medições, quedas, eventos de Wi-Fi, testes de velocidade e "
                              "registros técnicos, para recomeçar do zero. As configurações são "
                              "mantidas."))
        tabs.addTab(page, "Sistema e dados")

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Salvar")
        buttons.button(QDialogButtonBox.Cancel).setText("Cancelar")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(tabs)
        lay.addWidget(buttons)
        self.tabs = tabs
        self._update_interval_hint()
        self._update_speed_hint()

    def _update_speed_hint(self) -> None:
        minutes = self.speed_min.value()
        gb_day = 1440.0 / minutes * SPEED_MB_PER_TEST / 1000.0
        gb = f"{gb_day:,.1f}".replace(",", "X").replace(".", ",").replace("X", ".")
        text = (f"A cada {fmt_duration(minutes * 60)}. Cada medição usa até cerca de "
                f"{SPEED_MB_PER_TEST} MB de dados; neste intervalo, até "
                f"{gb} GB por dia.")
        if gb_day >= 20:
            text += " Atenção: isso consome muita banda; evite em planos limitados."
        self.speed_hint.setText(text)

    def _clear_data(self) -> None:
        if self._clear_fn is None:
            return
        box = QMessageBox(
            QMessageBox.Warning, "Apagar dados",
            "Apagar TODOS os dados coletados?\n\nSerão removidos para sempre: medições, "
            "quedas, eventos de Wi-Fi, testes de velocidade e o log técnico. O tempo online "
            "volta a contar do zero.\n\nAs configurações são mantidas. Esta ação não pode ser "
            "desfeita; se precisar dos dados, exporte-os antes.",
            QMessageBox.NoButton, self)
        box.addButton("Apagar tudo", QMessageBox.DestructiveRole)
        cancel = box.addButton("Cancelar", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        if box.clickedButton() is cancel:
            return
        error = self._clear_fn()
        if error:
            QMessageBox.warning(self, "Apagar dados", error)
            return
        self.size_label.setText(self._db_info())
        QMessageBox.information(self, "Apagar dados",
                                "Os dados foram apagados. O monitoramento recomeçou do zero.")

    def _db_info(self) -> str:
        try:
            size = sum(os.path.getsize(str(db_path()) + ext)
                       for ext in ("", "-wal") if os.path.exists(str(db_path()) + ext))
            return f"Banco de dados: {size / 1_048_576:.1f} MB em {data_dir()}".replace(".", ",", 1)
        except OSError:
            return f"Pasta de dados: {data_dir()}"

    def _update_interval_hint(self) -> None:
        v = self.interval.value()
        per_day = 86400.0 / v
        text = f"Cerca de {per_day:,.0f} medições por dia.".replace(",", ".")
        if v < 1.0:
            text += (" Intervalos abaixo de 1 s geram muitos dados, e servidores públicos podem "
                     "limitar respostas tão frequentes, o que aparece como perda de pacotes.")
        self.interval_hint.setText(text)

    def result_settings(self) -> Settings:
        s = self._original.copy()
        s.interval_s = self.interval.value()
        s.timeout_s = self.timeout.value()
        s.targets = [t.strip() for t in self.targets.toPlainText().replace(",", "\n").splitlines()]
        s.ping_method = self.method.currentData()
        s.monitor_gateway = self.gateway.isChecked()
        s.dns_check_enabled = self.dns_check.isChecked()
        s.captive_check_enabled = self.captive_check.isChecked()
        s.ipv6_enabled = self.ipv6_check.isChecked()
        s.outage_threshold_s = self.outage.value()
        s.wifi_enabled = self.wifi.isChecked()
        s.wifi_interval_s = self.wifi_interval.value()
        s.speedtest_enabled = self.speed.isChecked()
        s.speedtest_interval_min = float(self.speed_min.value())
        s.theme = self.theme.currentData()
        s.notify_outage = self.n_outage.isChecked()
        s.notify_after_s = self.n_after.value()
        s.notify_restore = self.n_restore.isChecked()
        s.notify_sound = self.n_sound.isChecked()
        s.notify_weak_wifi = self.n_weak.isChecked()
        s.weak_wifi_dbm = self.n_weak_dbm.value()
        s.weak_wifi_after_s = self.n_weak_after.value()
        s.start_with_system = self.autostart.isChecked()
        s.start_minimized = self.minimized.isChecked()
        s.close_to_tray = self.to_tray.isChecked()
        s.raw_retention_days = self.retention.value()
        return s.normalize()
