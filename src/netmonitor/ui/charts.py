"""Gráficos ao vivo (pyqtgraph): latência, perda, sinal e velocidade do Wi-Fi."""

from __future__ import annotations

import math

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from ..db import Outage, Series, SpeedRow, WifiSeries
from ..fmt import fmt_dt, fmt_ms, fmt_num
from .theme import colors

AXIS_WIDTH = 46
MAX_REGIONS = 150


def _pen(color: str, width: float = 2.0, style=Qt.SolidLine):
    return pg.mkPen(QColor(color), width=width, style=style)


class TimePlot:
    """Um gráfico de linhas no tempo, com título, legenda e linha de cursor."""

    def __init__(self, layout: pg.GraphicsLayout, row: int, title: str, unit: str,
                 series: list[tuple[str, str]], show_time_axis: bool, outage_legend: bool = False):
        c = colors()
        self.unit = unit
        legend = "".join(
            f'&nbsp;&nbsp;&nbsp;<span style="color:{c[key]}">■</span>&nbsp;{label}'
            for label, key in series if len(series) > 1
        )
        if outage_legend:
            legend += (f'&nbsp;&nbsp;&nbsp;<span style="color:{c["critical"]}">▮</span>'
                       "&nbsp;Sem conexão")
        html = (f'<span style="color:{c["ink"]}; font-size:10pt; font-weight:600">{title}</span>'
                f'<span style="color:{c["ink2"]}; font-size:8pt">&nbsp;&nbsp;{unit}{legend}</span>')
        self.label = layout.addLabel(html, row=row, col=0, justify="left")
        axis = pg.DateAxisItem(orientation="bottom")
        self.plot: pg.PlotItem = layout.addPlot(row=row + 1, col=0, axisItems={"bottom": axis})
        p = self.plot
        p.setMouseEnabled(False, False)
        p.setMenuEnabled(False)
        p.hideButtons()
        p.showGrid(x=False, y=True, alpha=0.35 if c is not None else 0.3)
        left = p.getAxis("left")
        left.setWidth(AXIS_WIDTH)
        for ax in (left, p.getAxis("bottom")):
            ax.setPen(pg.mkPen(QColor(c["axis"])))
            ax.setTextPen(pg.mkPen(QColor(c["muted"])))
        if not show_time_axis:
            p.getAxis("bottom").setStyle(showValues=False)
            p.getAxis("bottom").setHeight(6)
        p.getViewBox().setDefaultPadding(0.0)
        self.curves: list[pg.PlotDataItem] = []
        for _label, key in series:
            curve = p.plot([], [], pen=_pen(c[key]), connect="finite")
            self.curves.append(curve)
        self.cursor = pg.InfiniteLine(angle=90, movable=False, pen=_pen(c["muted"], 1.0))
        self.cursor.setZValue(50)
        self.cursor.hide()
        p.addItem(self.cursor, ignoreBounds=True)
        self._regions: list[pg.LinearRegionItem] = []
        self._region_key: tuple = ()

    def set_series(self, t: np.ndarray, *ys: np.ndarray) -> None:
        for curve, y in zip(self.curves, ys):
            if len(t) and np.isfinite(y).any():
                curve.setData(t, y, connect="finite")
            else:
                curve.setData([], [])

    def set_ranges(self, start: float, end: float, y0: float, y1: float) -> None:
        self.plot.setXRange(start, end, padding=0)
        if y1 <= y0:
            y1 = y0 + 1
        self.plot.setYRange(y0, y1, padding=0)

    def set_outages(self, outages: list[Outage], start: float, end: float) -> None:
        spans = []
        for o in outages[:MAX_REGIONS]:
            a = max(o.start_ts, start)
            b = min(o.end_ts if o.end_ts is not None else end, end)
            if b > a:
                spans.append((a, b))
        key = tuple(spans)
        if key == self._region_key:
            return
        self._region_key = key
        for r in self._regions:
            self.plot.removeItem(r)
        self._regions = []
        crit = QColor(colors()["critical"])
        crit.setAlpha(60)
        for a, b in spans:
            region = pg.LinearRegionItem(values=(a, b), movable=False, brush=crit,
                                         pen=pg.mkPen(None))
            region.setZValue(-10)
            self.plot.addItem(region, ignoreBounds=True)
            self._regions.append(region)


class ChartGroup(pg.GraphicsLayoutWidget):
    hovered = Signal(float)  # instante sob o cursor
    left = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        c = colors()
        self.setBackground(QColor(c["surface"]))
        self.ci.setContentsMargins(6, 6, 10, 4)
        self.ci.setSpacing(2)
        self.plots: list[TimePlot] = []
        self.scene().sigMouseMoved.connect(self._moved)
        self.setMouseTracking(True)

    def add(self, title: str, unit: str, series: list[tuple[str, str]], last: bool,
            outage_legend: bool = False) -> TimePlot:
        tp = TimePlot(self.ci, len(self.plots) * 2, title, unit, series, last, outage_legend)
        self.plots.append(tp)
        return tp

    def _moved(self, pos) -> None:
        for tp in self.plots:
            vb = tp.plot.getViewBox()
            if tp.plot.sceneBoundingRect().contains(pos):
                self.hovered.emit(vb.mapSceneToView(pos).x())
                return
        self.left.emit()

    def leaveEvent(self, ev) -> None:
        self.left.emit()
        super().leaveEvent(ev)

    def set_cursor(self, x: float | None) -> None:
        for tp in self.plots:
            if x is None:
                tp.cursor.hide()
            else:
                tp.cursor.setPos(x)
                tp.cursor.show()


def _nearest(t: np.ndarray, x: float, max_dist: float) -> int | None:
    if len(t) == 0:
        return None
    valid = np.isfinite(t)
    if not valid.any():
        return None
    i = int(np.nanargmin(np.abs(t - x)))
    return i if abs(t[i] - x) <= max_dist else None


def _top(*arrays: np.ndarray, minimum: float, cap: float | None = None) -> float:
    top = 0.0
    for a in arrays:
        if len(a) and np.isfinite(a).any():
            top = max(top, float(np.nanmax(a)))
    top = max(minimum, top * 1.15)
    return min(cap, top) if cap is not None else top


class ChartsPanel(QWidget):
    """Os quatro gráficos, alinhados no mesmo eixo de tempo, com leitura sob o cursor."""

    def __init__(self, parent=None):
        super().__init__(parent)
        pg.setConfigOptions(antialias=True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        self.net = ChartGroup()
        self.p_lat = self.net.add("Latência", "ms",
                                  [("Internet", "internet"), ("Roteador", "gateway")], False,
                                  outage_legend=True)
        self.p_loss = self.net.add("Perda de pacotes", "%",
                                   [("Internet", "internet"), ("Roteador", "gateway")], True,
                                   outage_legend=True)
        self.p_lat.plot.setToolTip(
            "Gráfico de Latência (tempo de resposta em ms): linhas baixas e estáveis indicam "
            "conexão rápida. Picos indicam lentidão; faixas vermelhas mostram quedas."
        )
        self.p_loss.plot.setToolTip(
            "Gráfico de Perda de Pacotes (%): o ideal é ficar em 0%. Qualquer subida indica "
            "dados perdidos no caminho (engasgos em chamadas, vídeos e jogos)."
        )
        self.net.setToolTip(
            "Gráficos da Internet: passe o mouse sobre a linha para ver os valores exatos "
            "de latência e perda de pacotes em cada instante."
        )
        c = colors()
        fill = QColor(c["internet"])
        fill.setAlpha(40)
        self.p_loss.curves[0].setFillLevel(0)
        self.p_loss.curves[0].setBrush(fill)

        self.wifi = ChartGroup()
        self.p_sig = self.wifi.add("Sinal do Wi-Fi", "dBm", [("Sinal", "signal")], False)
        self.p_speed = self.wifi.add("Velocidade do link Wi-Fi", "Mbps",
                                     [("Recepção", "rx"), ("Transmissão", "tx")], True)
        self.p_sig.plot.setToolTip(
            "Gráfico do Sinal Wi-Fi (dBm): quanto mais alto (mais próximo de 0), melhor o sinal. "
            "A linha tracejada em -75 dBm marca o limite em que o sinal fica fraco."
        )
        self.p_speed.plot.setToolTip(
            "Velocidade do link Wi-Fi (Mbps): mostra a taxa de comunicação entre seu computador "
            "e o roteador (não é a velocidade contratada da internet)."
        )
        self.wifi.setToolTip(
            "Gráficos do Wi-Fi: acompanham a força do sinal e a velocidade da conexão sem fio "
            "com o roteador ao longo do tempo."
        )
        ref = pg.InfiniteLine(pos=-75, angle=0, movable=False,
                              pen=_pen(c["muted"], 1.0, Qt.DashLine))
        ref.setZValue(-5)
        self.p_sig.plot.addItem(ref, ignoreBounds=True)

        self.speed = ChartGroup()
        self.p_spd = self.speed.add("Velocidade da internet", "Mbps",
                                    [("Download", "internet"), ("Upload", "up")], True)
        self.p_spd.plot.setToolTip(
            "Gráfico de Velocidade da Internet (Mbps): cada ponto é um teste de Download (baixar) "
            "e Upload (enviar) realizado na internet."
        )
        self.speed.setToolTip(
            "Gráfico dos testes de velocidade: passe o mouse sobre os pontos para ver os valores."
        )
        for curve, key in zip(self.p_spd.curves, ("internet", "up")):
            curve.setSymbol("o")
            curve.setSymbolSize(6)
            curve.setSymbolBrush(QColor(c[key]))
            curve.setSymbolPen(pg.mkPen(QColor(c["surface"]), width=1))

        self.readout = QLabel(" ")
        self.readout.setObjectName("muted")
        self.readout.setTextFormat(Qt.PlainText)
        self.readout.setMinimumHeight(18)
        self.net.setMinimumHeight(230)
        self.wifi.setMinimumHeight(200)
        self.speed.setMinimumHeight(150)
        lay.addWidget(self.net, 11)
        lay.addWidget(self.wifi, 10)
        lay.addWidget(self.speed, 6)
        lay.addWidget(self.readout)

        for g in (self.net, self.wifi, self.speed):
            g.hovered.connect(self._hover)
            g.left.connect(self._leave)
        self._series = Series()
        self._wseries = WifiSeries()
        self._speed: list[SpeedRow] = []
        self._span = 3600.0
        self._hover_x: float | None = None

    def set_wifi_visible(self, visible: bool) -> None:
        self.wifi.setVisible(visible)

    def set_speed_visible(self, visible: bool) -> None:
        self.speed.setVisible(visible)

    def set_data(self, series: Series, wseries: WifiSeries, outages: list[Outage],
                 start: float, end: float, speed: list[SpeedRow] = ()) -> None:
        self._series, self._wseries = series, wseries
        self._speed = sorted(speed, key=lambda r: r.ts)
        self._span = max(end - start, 1.0)
        rows = self._speed
        st = np.array([r.ts for r in rows], dtype=float)
        down = np.array([np.nan if r.down_mbps is None else r.down_mbps for r in rows], dtype=float)
        up = np.array([np.nan if r.up_mbps is None else r.up_mbps for r in rows], dtype=float)
        self.p_spd.set_series(st, down, up)
        self.p_spd.set_ranges(start, end, 0, _top(down, up, minimum=10.0))
        s, w = series, wseries
        self.p_lat.set_series(s.t, s.lat, s.gw_lat)
        self.p_lat.set_ranges(start, end, 0, _top(s.lat, s.gw_lat, minimum=10.0))
        self.p_lat.set_outages(outages, start, end)
        self.p_loss.set_series(s.t, s.loss, s.gw_loss)
        self.p_loss.set_ranges(start, end, 0, _top(s.loss, s.gw_loss, minimum=5.0, cap=100.0))
        self.p_loss.set_outages(outages, start, end)

        self.p_sig.set_series(w.t, w.rssi)
        lo, hi = -80.0, -40.0
        if len(w.rssi) and np.isfinite(w.rssi).any():
            lo = min(lo, float(np.nanmin(w.rssi)) - 5)
            hi = max(hi, float(np.nanmax(w.rssi)) + 5)
        self.p_sig.set_ranges(start, end, lo, hi)
        self.p_speed.set_series(w.t, w.rx, w.tx)
        self.p_speed.set_ranges(start, end, 0, _top(w.rx, w.tx, minimum=100.0))
        if self._hover_x is not None:
            self._hover(self._hover_x)

    # ------------------------------------------------------------------ cursor
    def _hover(self, x: float) -> None:
        self._hover_x = x
        self.net.set_cursor(x)
        self.wifi.set_cursor(x)
        self.speed.set_cursor(x)
        self.readout.setText(self.readout_text(x))

    def _leave(self) -> None:
        self._hover_x = None
        self.net.set_cursor(None)
        self.wifi.set_cursor(None)
        self.speed.set_cursor(None)
        self.readout.setText(" ")

    def readout_text(self, x: float) -> str:
        s, w = self._series, self._wseries
        parts = [fmt_dt(x)]
        i = _nearest(s.t, x, max(2.0, 1.5 * s.bucket))
        if i is not None and math.isfinite(s.online[i]):
            parts.append(f"Latência {fmt_ms(_v(s.lat[i]))}")
            if math.isfinite(s.gw_lat[i]):
                parts.append(f"Roteador {fmt_ms(_v(s.gw_lat[i]))}")
            parts.append(f"Perda {fmt_num(_v(s.loss[i]), 1, ' %')}")
        else:
            parts.append("sem medição de conexão")
        if self.wifi.isVisible():
            j = _nearest(w.t, x, max(2.0, 1.5 * w.bucket))
            if j is not None and math.isfinite(w.connected[j]):
                if math.isfinite(w.rssi[j]):
                    parts.append(f"Sinal {fmt_num(_v(w.rssi[j]), 0, ' dBm')}")
                    parts.append(f"Recepção {fmt_num(_v(w.rx[j]), 0)} / "
                                 f"Transmissão {fmt_num(_v(w.tx[j]), 0, ' Mbps')}")
                else:
                    parts.append("Wi-Fi desconectado")
        if self.speed.isVisible() and self._speed:
            near = min(self._speed, key=lambda r: abs(r.ts - x))
            if abs(near.ts - x) <= max(60.0, 0.02 * self._span):
                parts.append(f"Velocidade ↓ {fmt_num(near.down_mbps, 1)} / "
                             f"↑ {fmt_num(near.up_mbps, 1)} Mbps")
        return "   ·   ".join(parts)


def _v(x: float) -> float | None:
    return float(x) if math.isfinite(x) else None
