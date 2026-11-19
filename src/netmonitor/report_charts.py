"""Gráficos estáticos (matplotlib) usados no relatório PDF."""

from __future__ import annotations

import io
from datetime import datetime

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402

from .db import Outage, Series, SpeedRow, WifiSeries  # noqa: E402

# Paleta (tema claro): cada entidade mantém a mesma cor em todos os gráficos.
C_INTERNET = "#2a78d6"
C_GATEWAY = "#eb6834"
C_SIGNAL = "#6250d6"
C_RX = "#1baf7a"
C_TX = "#eda100"
C_UP = "#e87ba4"
C_GOOD = "#0ca30c"
C_WARNING = "#fab219"
C_CRITICAL = "#d03b3b"
C_SURFACE = "#fcfcfb"
C_INK = "#0b0b0b"
C_INK2 = "#52514e"
C_MUTED = "#898781"
C_GRID = "#e1e0d9"
C_AXIS = "#c3c2b7"
C_NODATA = "#e1e0d9"

FIG_W_IN = 6.9  # ~17,5 cm


def _dt(t: np.ndarray) -> list[datetime]:
    return [datetime.fromtimestamp(float(x)) for x in t]


def _figure(height_in: float, title: str, ylabel: str, start: float, end: float):
    fig = Figure(figsize=(FIG_W_IN, height_in), dpi=200, facecolor=C_SURFACE)
    ax = fig.add_subplot(111)
    ax.set_facecolor(C_SURFACE)
    ax.set_title(title, loc="left", fontsize=9.5, fontweight="bold", color=C_INK, pad=8)
    if ylabel:
        ax.set_ylabel(ylabel, fontsize=7.5, color=C_INK2)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(C_AXIS)
        ax.spines[side].set_linewidth(0.8)
    ax.grid(True, axis="y", color=C_GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    ax.tick_params(colors=C_MUTED, labelsize=7, length=3, width=0.6)
    ax.set_xlim(datetime.fromtimestamp(start), datetime.fromtimestamp(end))
    locator = mdates.AutoDateLocator(minticks=4, maxticks=9)
    fmt = mdates.ConciseDateFormatter(
        locator,
        formats=["%Y", "%d/%m", "%d/%m", "%H:%M", "%H:%M", "%H:%M:%S"],
        zero_formats=["", "%Y", "%d/%m", "%d/%m", "%H:%M", "%H:%M"],
        offset_formats=["", "%Y", "%m/%Y", "%d/%m/%Y", "%d/%m/%Y", "%d/%m/%Y %H:%M"],
    )
    ax.xaxis.set_major_locator(locator)
    ax.xaxis.set_major_formatter(fmt)
    ax.xaxis.get_offset_text().set_fontsize(7)
    ax.xaxis.get_offset_text().set_color(C_MUTED)
    return fig, ax


def _shade_outages(ax, outages: list[Outage], start: float, end: float) -> bool:
    drawn = False
    for o in outages:
        a = max(o.start_ts, start)
        b = min(o.end_ts if o.end_ts is not None else end, end)
        if b <= a:
            continue
        ax.axvspan(datetime.fromtimestamp(a), datetime.fromtimestamp(b), color=C_CRITICAL,
                   alpha=0.16, linewidth=0, zorder=0)
        drawn = True
    return drawn


def _legend(ax, handles=None, ncol=4):
    kw = dict(loc="lower right", bbox_to_anchor=(1.0, 1.0), ncol=ncol, fontsize=7,
              frameon=False, labelcolor=C_INK2, handlelength=1.6, columnspacing=1.2,
              borderaxespad=0.2)
    if handles is not None:
        ax.legend(handles=handles, **kw)
    else:
        ax.legend(**kw)


def _png(fig: Figure) -> bytes:
    fig.tight_layout(pad=0.8)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    return buf.getvalue()


def _has(a: np.ndarray) -> bool:
    return len(a) > 0 and bool(np.isfinite(a).any())


def latency_chart(s: Series, outages: list[Outage], start: float, end: float) -> bytes:
    fig, ax = _figure(2.3, "Latência", "ms", start, end)
    x = _dt(s.t)
    if _has(s.lat):
        if s.bucket > 0 and _has(s.lat_max) and not np.allclose(
            np.nan_to_num(s.lat_min), np.nan_to_num(s.lat_max)
        ):
            ax.fill_between(x, s.lat_min, s.lat_max, color=C_INTERNET, alpha=0.15, linewidth=0,
                            label="Faixa mín–máx")
        ax.plot(x, s.lat, color=C_INTERNET, linewidth=1.4, label="Internet (média)")
    if _has(s.gw_lat):
        ax.plot(x, s.gw_lat, color=C_GATEWAY, linewidth=1.4, label="Roteador (média)")
    shaded = _shade_outages(ax, outages, start, end)
    ax.set_ylim(bottom=0)
    handles, _ = ax.get_legend_handles_labels()
    if shaded:
        handles.append(Patch(facecolor=C_CRITICAL, alpha=0.3, label="Sem conexão"))
    if handles:
        _legend(ax, handles)
    return _png(fig)


def loss_chart(s: Series, outages: list[Outage], start: float, end: float) -> bytes:
    fig, ax = _figure(2.0, "Perda de pacotes", "%", start, end)
    x = _dt(s.t)
    if _has(s.loss):
        ax.plot(x, s.loss, color=C_INTERNET, linewidth=1.4, label="Internet")
        ax.fill_between(x, 0, s.loss, color=C_INTERNET, alpha=0.15, linewidth=0)
    if _has(s.gw_loss):
        ax.plot(x, s.gw_loss, color=C_GATEWAY, linewidth=1.4, label="Roteador")
    shaded = _shade_outages(ax, outages, start, end)
    top = np.nanmax(s.loss) if _has(s.loss) else 0
    if _has(s.gw_loss):
        top = max(top, np.nanmax(s.gw_loss))
    ax.set_ylim(0, max(5.0, min(100.0, top * 1.15)))
    handles, _ = ax.get_legend_handles_labels()
    if shaded:
        handles.append(Patch(facecolor=C_CRITICAL, alpha=0.3, label="Sem conexão"))
    if handles:
        _legend(ax, handles)
    return _png(fig)


def availability_chart(s: Series, outages: list[Outage], start: float, end: float) -> bytes:
    """Faixa de tempo: online, instável (perda parcial), sem conexão e sem medição."""
    fig, ax = _figure(1.15, "Disponibilidade da conexão", "", start, end)
    ax.grid(False)
    ax.set_yticks([])
    ax.spines["left"].set_visible(False)
    ax.set_ylim(0, 1)
    ax.axvspan(datetime.fromtimestamp(start), datetime.fromtimestamp(end), ymin=0.2, ymax=0.8,
               color=C_NODATA, linewidth=0)
    half = s.bucket / 2.0 if s.bucket else 0.5
    used = {"good": False, "warn": False, "bad": False}
    # Agrupa buckets vizinhos de mesmo estado em um único retângulo.
    run_state, run_a, run_b = None, 0.0, 0.0

    def flush():
        if run_state is None:
            return
        color = {"good": C_GOOD, "warn": C_WARNING, "bad": C_CRITICAL}[run_state]
        ax.axvspan(datetime.fromtimestamp(max(run_a, start)),
                   datetime.fromtimestamp(min(run_b, end)), ymin=0.2, ymax=0.8, color=color,
                   linewidth=0)
        used[run_state] = True

    for t, online, loss in zip(s.t, s.online, s.loss):
        if not np.isfinite(online):
            flush()
            run_state = None
            continue
        if online >= 0.999:
            state = "good" if (not np.isfinite(loss) or loss < 5.0) else "warn"
        elif online <= 0.001:
            state = "bad"
        else:
            state = "warn"
        a, b = float(t) - half, float(t) + half
        if state == run_state and a <= run_b + 1e-6:
            run_b = b
        else:
            flush()
            run_state, run_a, run_b = state, a, b
    flush()
    # As quedas registradas são desenhadas por cima, com a duração exata.
    for o in outages:
        a = max(o.start_ts, start)
        b = min(o.end_ts if o.end_ts is not None else end, end)
        if b > a:
            ax.axvspan(datetime.fromtimestamp(a), datetime.fromtimestamp(b), ymin=0.2, ymax=0.8,
                       color=C_CRITICAL, linewidth=0)
            used["bad"] = True
    handles = [Patch(facecolor=C_GOOD, label="Online")]
    if used["warn"]:
        handles.append(Patch(facecolor=C_WARNING, label="Instável (perda de pacotes)"))
    handles.append(Patch(facecolor=C_CRITICAL, label="Sem conexão"))
    handles.append(Patch(facecolor=C_NODATA, label="Sem medição"))
    _legend(ax, handles)
    return _png(fig)


def wifi_signal_chart(w: WifiSeries, start: float, end: float) -> bytes:
    fig, ax = _figure(2.0, "Sinal do Wi-Fi", "dBm", start, end)
    if _has(w.rssi):
        ax.plot(_dt(w.t), w.rssi, color=C_SIGNAL, linewidth=1.4)
        lo, hi = float(np.nanmin(w.rssi)), float(np.nanmax(w.rssi))
        ax.set_ylim(min(lo - 5, -80), max(hi + 5, -40))
    else:
        ax.set_ylim(-90, -30)
    # Referência de leitura: abaixo de -75 dBm o sinal é considerado fraco.
    ax.axhline(-75, color=C_MUTED, linewidth=0.7, linestyle=(0, (4, 3)))
    ax.annotate("fraco abaixo de -75 dBm", xy=(1.0, -75), xycoords=("axes fraction", "data"),
                xytext=(-3, -3), textcoords="offset points", ha="right", va="top",
                fontsize=6.5, color=C_MUTED)
    return _png(fig)


def wifi_speed_chart(w: WifiSeries, start: float, end: float) -> bytes:
    fig, ax = _figure(2.0, "Velocidade do link Wi-Fi", "Mbps", start, end)
    x = _dt(w.t)
    if _has(w.rx):
        ax.plot(x, w.rx, color=C_RX, linewidth=1.4, label="Recepção")
    if _has(w.tx):
        ax.plot(x, w.tx, color=C_TX, linewidth=1.4, label="Transmissão")
    ax.set_ylim(bottom=0)
    if ax.get_legend_handles_labels()[0]:
        _legend(ax)
    return _png(fig)


def speed_chart(rows: list[SpeedRow], start: float, end: float) -> bytes:
    fig, ax = _figure(2.2, "Velocidade da internet", "Mbps", start, end)
    rows = sorted(rows, key=lambda r: r.ts)
    x = _dt(np.array([r.ts for r in rows]))
    down = np.array([np.nan if r.down_mbps is None else r.down_mbps for r in rows])
    up = np.array([np.nan if r.up_mbps is None else r.up_mbps for r in rows])
    kw = dict(linewidth=1.4, marker="o", markersize=3.2, markeredgewidth=0)
    if _has(down):
        ax.plot(x, down, color=C_INTERNET, label="Download", **kw)
    if _has(up):
        ax.plot(x, up, color=C_UP, label="Upload", **kw)
    ax.set_ylim(bottom=0)
    if ax.get_legend_handles_labels()[0]:
        _legend(ax)
    return _png(fig)