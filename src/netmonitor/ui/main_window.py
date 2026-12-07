"""Janela principal: estado atual, gráficos e histórico de quedas e eventos."""

from __future__ import annotations

import time

from PySide6.QtCore import QDateTime, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateTimeEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME
from ..db import Outage, Series, SpeedRow, WifiEvent, WifiSeries
from ..fmt import fmt_dt, fmt_duration, fmt_ms, fmt_num
from ..monitor import Snapshot, cause_label
from ..wifi import WifiInfo, signal_quality_label
from ..wifi_monitor import wifi_event_label
from .charts import ChartsPanel
from .theme import STATE_LABEL, app_icon, state_icon

PERIODS = [
    ("Últimos 5 minutos", 300),
    ("Últimos 15 minutos", 900),
    ("Última hora", 3600),
    ("Últimas 6 horas", 6 * 3600),
    ("Últimas 24 horas", 24 * 3600),
    ("Últimos 7 dias", 7 * 86400),
    ("Últimos 30 dias", 30 * 86400),
    ("Personalizado…", None),
]

WIFI_STATUS_TEXT = {
    "no_adapter": "Nenhum adaptador Wi-Fi encontrado neste computador. O monitoramento da "
                  "conexão continua normalmente.",
    "access_denied": "O Windows bloqueou a leitura do Wi-Fi. Ative os Serviços de localização em "
                     "Configurações > Privacidade e segurança > Localização (e permita o acesso "
                     "para aplicativos de área de trabalho).",
    "unavailable": "Não foi possível ler o Wi-Fi neste sistema.",
    "disabled": "O monitoramento do Wi-Fi está desligado nas configurações.",
    "stopped": "Monitoramento pausado.",
    "starting": "Lendo o Wi-Fi…",
}


class Card(QFrame):
    def __init__(self, title: str, min_width: int = 140, tooltip: str = ""):
        super().__init__()
        self.setObjectName("card")
        self.setMinimumWidth(min_width)
        self._help_tooltip = tooltip
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 9, 12, 9)
        lay.setSpacing(2)
        self.title = QLabel(title)
        self.title.setObjectName("cardTitle")
        row = QHBoxLayout()
        row.setSpacing(7)
        self.icon = QLabel()
        self.icon.setFixedSize(20, 20)
        self.icon.hide()
        self.value = QLabel("-")
        self.value.setObjectName("cardValue")
        self.value.setTextFormat(Qt.PlainText)
        row.addWidget(self.icon)
        row.addWidget(self.value, 1)
        self.sub = QLabel(" ")
        self.sub.setObjectName("cardSub")
        self.sub.setTextFormat(Qt.PlainText)
        lay.addWidget(self.title)
        lay.addLayout(row)
        lay.addWidget(self.sub)
        if tooltip:
            self.setToolTip(tooltip)

    def set(self, value: str, sub: str = " ") -> None:
        if self.value.text() != value:
            self.value.setText(value)
        sub = sub or " "
        if self.sub.text() != sub:
            self.sub.setText(sub)
            clean = sub.strip()
            if self._help_tooltip and clean:
                self.sub.setToolTip(f"{clean}\n\n{self._help_tooltip}")
            else:
                self.sub.setToolTip(self._help_tooltip or clean)

    def set_icon(self, icon) -> None:
        self.icon.setPixmap(icon.pixmap(20, 20))
        self.icon.show()


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().hide()
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setAlternatingRowColors(True)
    t.setShowGrid(False)
    t.horizontalHeader().setStretchLastSection(True)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    t.verticalHeader().setDefaultSectionSize(24)
    return t


class MainWindow(QMainWindow):
    pause_toggled = Signal()
    settings_requested = Signal()
    speed_requested = Signal()
    excel_requested = Signal()
    pdf_requested = Signal()
    period_changed = Signal()
    hidden_to_tray = Signal()
    closed_for_real = Signal()  # janela fechada sem ir para a bandeja: o app deve encerrar

    def __init__(self, close_to_tray=lambda: False):
        super().__init__()
        self._close_to_tray = close_to_tray
        self._really_quit = False
        self._state = ""
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(app_icon())
        self.resize(1180, 980)

        root = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(root)
        self.setCentralWidget(scroll)
        main = QVBoxLayout(root)
        main.setContentsMargins(14, 12, 14, 12)
        main.setSpacing(10)

        # ---------------------------------------------------------- barra superior
        top = QHBoxLayout()
        title = QLabel("Internet")
        title.setObjectName("groupTitle")
        top.addWidget(title)
        top.addStretch(1)
        self.btn_pause = QPushButton("Pausar")
        self.btn_excel = QPushButton("Exportar Excel…")
        self.btn_pdf = QPushButton("Relatório PDF…")
        self.btn_settings = QPushButton("Configurações…")
        for b in (self.btn_pause, self.btn_excel, self.btn_pdf, self.btn_settings):
            top.addWidget(b)
        self.btn_pause.clicked.connect(self.pause_toggled)
        self.btn_excel.clicked.connect(self.excel_requested)
        self.btn_pdf.clicked.connect(self.pdf_requested)
        self.btn_settings.clicked.connect(self.settings_requested)
        main.addLayout(top)

        # ---------------------------------------------------------- cartões: internet
        self.c_state = Card(
            "Estado", 200,
            "Mostra se a internet está funcionando (Online), apresentando falhas (Instável) "
            "ou fora do ar (Sem conexão). Quando o ping normal falha, o app testa uma conexão "
            "TCP real antes de confirmar que a internet caiu.",
        )
        self.c_lat = Card(
            "Latência", 130,
            "Tempo que um sinal leva para ir até a internet e voltar (em milissegundos, ms). "
            "Quanto menor, mais rápida é a resposta: até 30 ms é ótimo para jogos e chamadas; "
            "acima de 150 ms você pode notar atrasos.",
        )
        self.c_loss = Card(
            "Perda de pacotes", 130,
            "Porcentagem de testes enviados que não receberam resposta. O ideal é 0%. "
            "Acima de 2% já pode causar travamentos em vídeos, jogos e ligações.",
        )
        self.c_jit = Card(
            "Jitter", 130,
            "Mede o quanto a latência oscila de um instante para outro (estabilidade da rede). "
            "Jitter baixo (até 10 ms) deixa chamadas de voz e vídeo fluidas; jitter alto causa cortes.",
        )
        self.c_gw = Card(
            "Roteador", 130,
            "Tempo de resposta até o seu roteador/modem local. Se o roteador falhar, o problema "
            "está na sua rede interna (Wi-Fi, cabo ou aparelho). Se ele responder e a internet "
            "não, a falha é na operadora.",
        )
        self.c_diag = Card(
            "DNS e Rede", 145,
            "Verifica três coisas essenciais:\n"
            "• DNS: traduz nomes de sites (ex.: google.com) em endereços numéricos; sem DNS os "
            "sites não abrem mesmo com sinal.\n"
            "• Portal cativo: detecta telas de login em Wi-Fi de hotéis/aeroportos.\n"
            "• IPv6: versão moderna dos endereços da internet.",
        )
        net = QGridLayout()
        net.setSpacing(8)
        for i, card in enumerate((self.c_state, self.c_lat, self.c_loss, self.c_jit,
                                 self.c_gw, self.c_diag)):
            net.addWidget(card, 0, i)
            net.setColumnStretch(i, 3 if i == 0 else 2)
        main.addLayout(net)

        # ---------------------------------------------------------- cartões: Wi-Fi
        wtitle = QLabel("Wi-Fi")
        wtitle.setObjectName("groupTitle")
        main.addWidget(wtitle)
        self.c_ssid = Card(
            "Rede", 210,
            "Nome da rede Wi-Fi conectada (SSID), endereço físico do ponto de acesso (BSSID) "
            "e geração do padrão sem fio (ex.: Wi-Fi 5 ou Wi-Fi 6).",
        )
        self.c_sig = Card(
            "Sinal", 140,
            "Força do sinal Wi-Fi medida em dBm (números negativos: quanto mais perto de 0, "
            "mais forte). Acima de -60 dBm é ótimo; abaixo de -75 dBm o sinal fica fraco.",
        )
        self.c_rx = Card(
            "Recepção", 140,
            "Velocidade máxima de recepção negociada entre o seu computador e o roteador "
            "(link local do Wi-Fi). Não é a velocidade contratada da sua operadora.",
        )
        self.c_tx = Card(
            "Transmissão", 140,
            "Velocidade máxima de envio negociada entre o seu computador e o roteador "
            "(link local do Wi-Fi). Depende da distância e de obstáculos até o roteador.",
        )
        self.c_chan = Card(
            "Canal", 140,
            "Faixa de frequência (2,4 GHz tem mais alcance; 5 GHz e 6 GHz são mais rápidas "
            "e sofrem menos interferência) e o número do canal usado pelo roteador.",
        )
        self.wifi_cards = QWidget()
        wifi = QGridLayout(self.wifi_cards)
        wifi.setContentsMargins(0, 0, 0, 0)
        wifi.setSpacing(8)
        for i, card in enumerate((self.c_ssid, self.c_sig, self.c_rx, self.c_tx, self.c_chan)):
            wifi.addWidget(card, 0, i)
            wifi.setColumnStretch(i, 3 if i == 0 else 2)
        main.addWidget(self.wifi_cards)
        self.wifi_notice = QLabel("")
        self.wifi_notice.setObjectName("notice")
        self.wifi_notice.setWordWrap(True)
        self.wifi_notice.hide()
        main.addWidget(self.wifi_notice)

        # ---------------------------------------------------------- cartões: velocidade
        sp_head = QHBoxLayout()
        sp_title = QLabel("Velocidade da internet")
        sp_title.setObjectName("groupTitle")
        self.btn_speed = QPushButton("Medir agora")
        self.btn_speed.clicked.connect(self.speed_requested)
        sp_head.addWidget(sp_title)
        sp_head.addStretch(1)
        sp_head.addWidget(self.btn_speed)
        main.addLayout(sp_head)
        self.c_down = Card(
            "Download", 210,
            "Velocidade real da internet para baixar arquivos, carregar vídeos e abrir páginas "
            "(medida em Mbps — megabits por segundo).",
        )
        self.c_up = Card(
            "Upload", 140,
            "Velocidade real da internet para enviar arquivos, fazer videochamadas e transmitir "
            "ao vivo (medida em Mbps).",
        )
        self.c_sp_ping = Card(
            "Latência no teste", 160,
            "Tempo de resposta até o servidor de teste com a rede livre e também 'sob carga' "
            "(Bufferbloat: quanto o atraso aumenta enquanto alguém baixa/envia arquivos pesados).",
        )
        self.c_sp_next = Card(
            "Próximo teste", 150,
            "Quando será executado o próximo teste automático de velocidade. "
            "Você pode clicar em 'Medir agora' a qualquer momento.",
        )
        sp = QGridLayout()
        sp.setSpacing(8)
        for i, card in enumerate((self.c_down, self.c_up, self.c_sp_ping, self.c_sp_next)):
            sp.addWidget(card, 0, i)
            sp.setColumnStretch(i, 3 if i == 0 else 2)
        main.addLayout(sp)

        # ---------------------------------------------------------- período
        bar = QHBoxLayout()
        lbl = QLabel("Período dos gráficos:")
        bar.addWidget(lbl)
        self.period = QComboBox()
        for text, secs in PERIODS:
            self.period.addItem(text, secs)
        self.period.setCurrentIndex(1)
        bar.addWidget(self.period)
        now = QDateTime.currentDateTime()
        self.dt_from = QDateTimeEdit(now.addSecs(-3600))
        self.dt_to = QDateTimeEdit(now)
        for w in (self.dt_from, self.dt_to):
            w.setDisplayFormat("dd/MM/yyyy HH:mm")
            w.setCalendarPopup(True)
        self.lbl_from, self.lbl_to = QLabel("de"), QLabel("até")
        self.btn_apply = QPushButton("Aplicar")
        self._custom_widgets = (self.lbl_from, self.dt_from, self.lbl_to, self.dt_to,
                                self.btn_apply)
        for w in self._custom_widgets:
            bar.addWidget(w)
            w.hide()
        bar.addStretch(1)
        self.status_line = QLabel("")
        self.status_line.setObjectName("muted")
        bar.addWidget(self.status_line)
        main.addLayout(bar)
        self.period.currentIndexChanged.connect(self._period_index_changed)
        self.btn_apply.clicked.connect(self.period_changed)

        # ---------------------------------------------------------- gráficos e tabelas
        self.charts = ChartsPanel()
        self.tabs = QTabWidget()
        self.tbl_outages = _table(["Início", "Fim", "Duração", "Causa provável"])
        self.tbl_wifi = _table(["Data/Hora", "Evento", "Detalhe"])
        self.tabs.addTab(self.tbl_outages, "Quedas de conexão")
        self.tabs.addTab(self.tbl_wifi, "Eventos do Wi-Fi")
        self.tbl_speed = _table(["Data/Hora", "Download", "Upload", "Latência",
                                 "Sob carga", "Observação"])
        self.tabs.addTab(self.tbl_speed, "Testes de velocidade")
        for t, widths in ((self.tbl_outages, (170, 170, 130)), (self.tbl_wifi, (170, 220)),
                           (self.tbl_speed, (170, 110, 110, 100, 110))):
            for i, w in enumerate(widths):
                t.setColumnWidth(i, w)
        split = QSplitter(Qt.Vertical)
        self.split = split
        self._state_cache = None
        split.addWidget(self.charts)
        split.addWidget(self.tabs)
        split.setStretchFactor(0, 5)
        split.setStretchFactor(1, 1)
        split.setSizes([560, 150])
        split.setChildrenCollapsible(False)
        self.tabs.setMinimumHeight(110)
        main.addWidget(split, 1)

    # ------------------------------------------------------------------ período
    def _period_index_changed(self) -> None:
        custom = self.period.currentData() is None
        for w in self._custom_widgets:
            w.setVisible(custom)
        if custom:
            now = QDateTime.currentDateTime()
            self.dt_to.setDateTime(now)
            self.dt_from.setDateTime(now.addSecs(-3600))
        self.period_changed.emit()

    def is_live(self) -> bool:
        return self.period.currentData() is not None

    def current_range(self) -> tuple[float, float]:
        secs = self.period.currentData()
        if secs is not None:
            end = time.time()
            return end - secs, end
        a = self.dt_from.dateTime().toSecsSinceEpoch()
        b = self.dt_to.dateTime().toSecsSinceEpoch()
        if b <= a:
            b = a + 60
        return float(a), float(b)

    # ------------------------------------------------------------------ atualização
    def update_status(self, snap: Snapshot, wifi: WifiInfo | None, wifi_status: str,
                      now: float | None = None) -> None:
        now = time.time() if now is None else now
        state = snap.state
        if state != self._state:
            self._state = state
            self.c_state.set_icon(state_icon(state))
            self.btn_pause.setText("Retomar" if state == "stopped" else "Pausar")
        label = STATE_LABEL.get(state, state)
        if state == "offline":
            since = snap.offline_since or now
            sub = f"há {fmt_duration(int(now - since))} · {cause_label(snap.cause or 'unknown')}"
        elif state in ("online", "unstable"):
            if snap.online_since is not None:
                sub = (f"há {fmt_duration(int(now - snap.online_since))} "
                       f"(desde {fmt_dt(snap.online_since, False)})")
            else:
                sub = "verificando…"
            if state == "unstable" and snap.captive_portal is True:
                sub = "portal cativo detectado (requer login) · online " + sub
            elif state == "unstable" and snap.dns_ok is False:
                sub = "DNS falhando (sites podem não abrir) · online " + sub
            elif state == "unstable" and snap.pings_blocked:
                sub = "pings sem resposta, mas a conexão funciona · online " + sub
            elif state == "unstable":
                sub = "perda de pacotes · online " + sub
        elif state == "stopped":
            sub = "monitoramento parado"
        else:
            sub = "aguardando a primeira medição"
        self.c_state.set(label, sub)

        w = int(snap.window_s)
        if state in ("stopped", "starting"):
            for card in (self.c_lat, self.c_loss, self.c_jit, self.c_gw, self.c_diag):
                card.set("-", " ")
        else:
            shown = snap.last_latency if state != "offline" else None
            self.c_lat.set(
                fmt_ms(shown),
                f"média {fmt_ms(snap.avg_latency)} · mín {fmt_num(snap.min_latency, 0)} · "
                f"máx {fmt_num(snap.max_latency, 0)}" if snap.avg_latency is not None
                else f"sem resposta nos últimos {w} s",
            )
            self.c_loss.set(fmt_num(snap.loss_pct, 1, " %"), f"últimos {w} s")
            self.c_jit.set(fmt_ms(snap.jitter), f"variação média · {w} s")
            if snap.gw_ip is None:
                self.c_gw.set("-", "não monitorado" if snap.ping_method else " ")
            elif snap.gw_responsive is False:
                self.c_gw.set("-", f"{snap.gw_ip} não responde a ping")
            else:
                self.c_gw.set(fmt_ms(snap.gw_latency),
                              f"{snap.gw_ip} · perda {fmt_num(snap.gw_loss_pct, 1, ' %')}")
            # ---- DNS, Portal Cativo e IPv6
            if snap.captive_portal is True:
                diag_val = "Portal cativo"
            elif snap.dns_ok is False:
                diag_val = "Sem DNS"
            elif snap.dns_ok is True:
                diag_val = f"DNS {fmt_ms(snap.dns_latency)}"
            elif snap.ipv6_ok is True:
                diag_val = "IPv6 ok"
            else:
                diag_val = "Verificando…"
            sub_parts = []
            if snap.captive_portal is False:
                sub_parts.append("HTTP livre")
            elif snap.captive_portal is True:
                sub_parts.append("autenticação necessária")
            if snap.ipv6_ok is True:
                sub_parts.append(f"IPv6 {fmt_ms(snap.ipv6_latency)}")
            elif snap.ipv6_ok is False:
                sub_parts.append("sem IPv6")
            self.c_diag.set(diag_val, " · ".join(sub_parts) if sub_parts else " ")

        # ---- Wi-Fi
        if wifi_status == "ok" and wifi is not None:
            self.wifi_notice.hide()
            self.wifi_cards.show()
            if wifi.connected:
                self.c_ssid.set(wifi.ssid or "(rede oculta)",
                                " · ".join(x for x in (wifi.bssid, wifi.phy) if x))
                self.c_sig.set(
                    fmt_num(wifi.rssi_dbm, 0, " dBm"),
                    f"{fmt_num(wifi.signal_pct, 0, ' %')} · {signal_quality_label(wifi.rssi_dbm)}",
                )
                self.c_rx.set(fmt_num(wifi.rx_mbps, 0, " Mbps"), "velocidade do link")
                self.c_tx.set(fmt_num(wifi.tx_mbps, 0, " Mbps"), "velocidade do link")
                self.c_chan.set(str(wifi.channel) if wifi.channel else "-", wifi.band or " ")
            else:
                self.c_ssid.set("Desconectado", wifi.iface[:60])
                for card in (self.c_sig, self.c_rx, self.c_tx, self.c_chan):
                    card.set("-", " ")
        elif wifi_status in ("ok", "starting"):
            self.wifi_notice.hide()
            self.wifi_cards.show()
            self.c_ssid.set("-", WIFI_STATUS_TEXT["starting"])
            for card in (self.c_sig, self.c_rx, self.c_tx, self.c_chan):
                card.set("-", " ")
        else:
            self.wifi_cards.hide()
            self.wifi_notice.setText(WIFI_STATUS_TEXT.get(wifi_status, wifi_status))
            self.wifi_notice.show()

        method = {"icmp": "ICMP (ping direto, rápido e leve)",
                  "tcp": "TCP (conexão direta, usado quando o ICMP está bloqueado)"}.get(
            snap.ping_method, "")
        self.status_line.setText(f"Método de ping: {method.split(' (')[0]}" if method else "")
        self.status_line.setToolTip(method)

    def set_chart_data(self, series: Series, wseries: WifiSeries, outages: list[Outage],
                       start: float, end: float, show_wifi: bool,
                       speed: list[SpeedRow] = (), show_speed: bool = False) -> None:
        self.charts.set_wifi_visible(show_wifi)
        self.charts.set_speed_visible(show_speed)
        self.charts.set_data(series, wseries, outages, start, end, speed)

    def retheme(self) -> None:
        """Recria os gráficos com as cores do tema atual (o resto segue a paleta da aplicação)."""
        self._state = ""
        old = self.charts
        wifi_vis = not old.wifi.isHidden()
        speed_vis = not old.speed.isHidden()
        self.charts = ChartsPanel()
        self.charts.set_wifi_visible(wifi_vis)
        self.charts.set_speed_visible(speed_vis)
        self.split.replaceWidget(0, self.charts)
        old.deleteLater()

    def update_speed(self, last: SpeedRow | None, status: str, next_ts: float | None,
                     enabled: bool, can_run: bool, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self.btn_speed.setEnabled(can_run and status != "running")
        self.btn_speed.setText("Medindo…" if status == "running" else "Medir agora")
        if last is None:
            self.c_down.set("-", "nenhum teste ainda")
            self.c_up.set("-", " ")
            self.c_sp_ping.set("-", " ")
        else:
            ago = f"há {fmt_duration(int(now - last.ts))}"
            self.c_down.set(fmt_num(last.down_mbps, 1, " Mbps"), ago)
            self.c_up.set(fmt_num(last.up_mbps, 1, " Mbps"), ago)
            if last.error:
                ping_sub = last.error[:60]
            elif last.loaded_ping_ms is not None:
                ping_sub = f"sob carga {fmt_ms(last.loaded_ping_ms)}"
            else:
                ping_sub = "servidor de teste"
            self.c_sp_ping.set(fmt_ms(last.ping_ms), ping_sub)
        if status == "running":
            self.c_sp_next.set("Medindo…", "aguarde alguns segundos")
        elif status == "stopped":
            self.c_sp_next.set("Pausado", " ")
        elif not enabled or next_ts is None:
            self.c_sp_next.set("Desligado", "só ao clicar em Medir agora")
        else:
            self.c_sp_next.set(f"em {fmt_duration(max(0, int(next_ts - now)))}",
                               f"às {fmt_dt(next_ts, False)}")

    def set_speed_tests(self, rows: list[SpeedRow]) -> None:
        data = [[fmt_dt(r.ts), fmt_num(r.down_mbps, 1, " Mbps"), fmt_num(r.up_mbps, 1, " Mbps"),
                 fmt_ms(r.ping_ms), fmt_ms(r.loaded_ping_ms), r.error or ""] for r in rows]
        _fill(self.tbl_speed, data)
        self.tabs.setTabText(2, f"Testes de velocidade ({len(rows)})" if rows
                             else "Testes de velocidade")

    def set_outages(self, outages: list[Outage], now: float | None = None) -> None:
        now = time.time() if now is None else now
        rows = []
        for o in outages:
            if o.end_ts is None:
                rows.append([fmt_dt(o.start_ts), "em andamento",
                             fmt_duration(int(now - o.start_ts)), cause_label(o.cause)])
            else:
                rows.append([fmt_dt(o.start_ts), fmt_dt(o.end_ts),
                             fmt_duration(o.end_ts - o.start_ts), cause_label(o.cause)])
        _fill(self.tbl_outages, rows)
        self.tabs.setTabText(0, f"Quedas de conexão ({len(rows)})" if rows
                             else "Quedas de conexão")

    def set_wifi_events(self, events: list[WifiEvent]) -> None:
        rows = [[fmt_dt(e.ts), wifi_event_label(e.kind), e.detail] for e in events]
        _fill(self.tbl_wifi, rows)
        self.tabs.setTabText(1, f"Eventos do Wi-Fi ({len(rows)})" if rows else "Eventos do Wi-Fi")

    # ------------------------------------------------------------------ janela
    def show_and_raise(self) -> None:
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def quit_for_real(self) -> None:
        self._really_quit = True
        self.close()

    def closeEvent(self, ev) -> None:
        if not self._really_quit and self._close_to_tray():
            ev.ignore()
            self.hide()
            self.hidden_to_tray.emit()
        else:
            ev.accept()
            if not self._really_quit:
                self._really_quit = True
                self.closed_for_real.emit()


def _fill(table: QTableWidget, rows: list[list[str]]) -> None:
    table.setUpdatesEnabled(False)
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            item = table.item(r, c)
            if item is None:
                item = QTableWidgetItem(text)
                table.setItem(r, c, item)
            elif item.text() != text:
                item.setText(text)
    table.setUpdatesEnabled(True)
