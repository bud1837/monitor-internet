"""Janela de exportação (Excel ou PDF) e execução em segundo plano."""

from __future__ import annotations

import time

from PySide6.QtCore import QDateTime, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
)

from ..db import Database
from ..export_excel import LEVELS, MAX_ROWS_PER_SHEET
from ..export_pdf import PdfOptions
from ..fmt import fmt_dt

PRESETS = [
    ("Última hora", 3600),
    ("Últimas 24 horas", 86400),
    ("Últimos 7 dias", 7 * 86400),
    ("Últimos 30 dias", 30 * 86400),
    ("Todo o histórico", "all"),
    ("Personalizado", None),
]


class ExportDialog(QDialog):
    def __init__(self, kind: str, db: Database, parent=None, has_wifi: bool = True):
        super().__init__(parent)
        assert kind in ("excel", "pdf")
        self.kind = kind
        self.db = db
        self.setWindowTitle("Exportar para Excel" if kind == "excel" else "Relatório em PDF")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)

        # ---------------------------------------------------------- período
        box = QGroupBox("Período")
        form = QFormLayout(box)
        self.preset = QComboBox()
        for text, value in PRESETS:
            self.preset.addItem(text, value)
        self.preset.setCurrentIndex(1)
        now = QDateTime.currentDateTime()
        self.dt_from = QDateTimeEdit(now.addSecs(-86400))
        self.dt_to = QDateTimeEdit(now)
        for w in (self.dt_from, self.dt_to):
            w.setDisplayFormat("dd/MM/yyyy HH:mm")
            w.setCalendarPopup(True)
        row = QHBoxLayout()
        row.addWidget(QLabel("de"))
        row.addWidget(self.dt_from, 1)
        row.addWidget(QLabel("até"))
        row.addWidget(self.dt_to, 1)
        form.addRow("Intervalo:", self.preset)
        form.addRow("", row)
        lay.addWidget(box)

        # ---------------------------------------------------------- conteúdo
        box = QGroupBox("Conteúdo")
        inner = QVBoxLayout(box)
        if kind == "excel":
            f = QFormLayout()
            self.level = QComboBox()
            for key in ("minute", "second", "raw"):
                self.level.addItem(LEVELS[key], key)
            f.addRow("Nível de detalhe:", self.level)
            inner.addLayout(f)
            self.wifi_cols = QCheckBox("Incluir as colunas de Wi-Fi ao lado das de conexão")
            self.wifi_cols.setChecked(has_wifi)
            inner.addWidget(self.wifi_cols)
            self.level.currentIndexChanged.connect(self._refresh_info)
        else:
            self.cb_net_data = QCheckBox("Dados da internet (resumo e quedas)")
            self.cb_net_charts = QCheckBox("Gráficos da internet")
            self.cb_wifi_data = QCheckBox("Dados do Wi-Fi (resumo, redes e eventos)")
            self.cb_wifi_charts = QCheckBox("Gráficos do Wi-Fi")
            for cb, on in ((self.cb_net_data, True), (self.cb_net_charts, True),
                           (self.cb_wifi_data, has_wifi), (self.cb_wifi_charts, has_wifi)):
                cb.setChecked(on)
                cb.toggled.connect(self._refresh_info)
                inner.addWidget(cb)
            self.cb_log = QCheckBox("Log técnico dos testes (comandos, resultados e códigos)")
            self.cb_log_ok = QCheckBox("Incluir também os pings bem-sucedidos (log bem maior)")
            self.cb_log_file = QCheckBox("Salvar também o log completo em um arquivo .txt")
            self.cb_log.setChecked(False)
            self.cb_log.toggled.connect(self._refresh_info)
            inner.addWidget(self.cb_log)
            for cb in (self.cb_log_ok, self.cb_log_file):
                cb.setStyleSheet("margin-left: 22px;")
                cb.setEnabled(False)
                inner.addWidget(cb)
            self.cb_log.toggled.connect(self.cb_log_ok.setEnabled)
            self.cb_log.toggled.connect(self.cb_log_file.setEnabled)
        lay.addWidget(box)

        self.info = QLabel(" ")
        self.info.setObjectName("muted")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText("Exportar…")
        self.buttons.button(QDialogButtonBox.Cancel).setText("Cancelar")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)

        self.preset.currentIndexChanged.connect(self._preset_changed)
        self.dt_from.dateTimeChanged.connect(self._refresh_info)
        self.dt_to.dateTimeChanged.connect(self._refresh_info)
        self._preset_changed()

    # ------------------------------------------------------------------ período
    def _preset_changed(self) -> None:
        value = self.preset.currentData()
        custom = value is None
        self.dt_from.setEnabled(custom)
        self.dt_to.setEnabled(custom)
        if not custom:
            start, end = self.period()
            for w, ts in ((self.dt_from, start), (self.dt_to, end)):
                w.blockSignals(True)
                w.setDateTime(QDateTime.fromSecsSinceEpoch(int(ts)))
                w.blockSignals(False)
        self._refresh_info()

    def period(self) -> tuple[float, float]:
        value = self.preset.currentData()
        now = time.time()
        if value == "all":
            lo, hi = self.db.data_range()
            if lo is None:
                return now - 3600, now
            return float(lo), max(float(hi), now)
        if value is not None:
            return now - value, now
        a = float(self.dt_from.dateTime().toSecsSinceEpoch())
        b = float(self.dt_to.dateTime().toSecsSinceEpoch())
        return (a, b) if b > a else (a, a + 60)

    # ------------------------------------------------------------------ opções
    def excel_options(self) -> tuple[str, bool]:
        return self.level.currentData(), self.wifi_cols.isChecked()

    def pdf_options(self) -> PdfOptions:
        log = self.cb_log.isChecked()
        return PdfOptions(self.cb_net_data.isChecked(), self.cb_net_charts.isChecked(),
                          self.cb_wifi_data.isChecked(), self.cb_wifi_charts.isChecked(),
                          log=log, log_success=log and self.cb_log_ok.isChecked(),
                          log_file=log and self.cb_log_file.isChecked())

    def _refresh_info(self) -> None:
        start, end = self.period()
        ok = True
        if self.kind == "pdf":
            ok = self.pdf_options().any()
            text = "" if ok else "Marque ao menos um conteúdo para gerar o relatório."
            if ok and self.db.stats(start, end).ticks == 0:
                text = "Não há medições de conexão neste período."
        else:
            level = self.level.currentData()
            if level == "minute":
                n = self.db._read(
                    "SELECT COUNT(*) FROM minutes WHERE minute >= ? AND minute < ?",
                    (int(start // 60) * 60, end))[0][0]
            else:
                n = self.db.count_raw(start, end)
                if level == "second":
                    n = min(n, int(end - start) + 1)
            text = f"Aproximadamente {n:,} linhas.".replace(",", ".")
            if n > MAX_ROWS_PER_SHEET:
                text += (" O Excel comporta cerca de 1 milhão de linhas por aba; os dados "
                         "serão divididos em várias abas.")
            if level != "minute":
                oldest = self.db.raw_start()
                if oldest is None or oldest > start + 120:
                    since = f"a partir de {fmt_dt(oldest)}" if oldest else "ainda não"
                    text += (f" As medições detalhadas existem {since}; para períodos mais "
                             "antigos use o resumo por minuto.")
        self.info.setText(text or " ")
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(ok)


class ExportWorker(QThread):
    """Roda a exportação fora da thread da interface."""

    progressed = Signal(int, int)
    succeeded = Signal(dict)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        from ..export_excel import ExportCancelled as XCancel
        from ..export_pdf import ExportCancelled as PCancel

        try:
            result = self._fn(lambda a, b: self.progressed.emit(a, b), lambda: self._cancel)
        except (XCancel, PCancel):
            self.cancelled.emit()
        except PermissionError:
            self.failed.emit("Não foi possível gravar o arquivo. Se ele estiver aberto em outro "
                             "programa, feche-o e tente de novo.")
        except Exception as e:  # mostra o erro em vez de derrubar o app
            self.failed.emit(f"{type(e).__name__}: {e}")
        else:
            self.succeeded.emit(result or {})
