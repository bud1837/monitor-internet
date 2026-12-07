"""Exportação dos dados para Excel (.xlsx)."""

from __future__ import annotations

import os
from datetime import datetime
from typing import Callable, Iterator

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .config import Settings
from .db import Database
from .fmt import fmt_dt
from .monitor import cause_label
from .summary import conn_summary_rows, speed_summary_rows, wifi_summary_rows
from .wifi_monitor import wifi_event_label

LEVELS = {
    "raw": "Todas as medições",
    "second": "Resumo por segundo",
    "minute": "Resumo por minuto",
}
MAX_ROWS_PER_SHEET = 1_000_000

CONN_RAW = ["Data/Hora", "Online", "Latência (ms)", "Pings enviados", "Pings recebidos",
            "Perda (%)", "Roteador (ms)", "Roteador respondeu"]
CONN_AGG = ["Data/Hora", "Online (%)", "Latência média (ms)", "Latência mín (ms)",
            "Latência máx (ms)", "Pings enviados", "Pings recebidos", "Perda (%)",
            "Roteador média (ms)", "Perda roteador (%)"]
WIFI_RAW = ["Conectado", "Rede (SSID)", "Ponto de acesso (BSSID)", "Sinal (dBm)", "Sinal (%)",
            "Recepção (Mbps)", "Transmissão (Mbps)", "Canal", "Banda", "Padrão"]
WIFI_AGG = ["Conectado (%)", "Rede (SSID)", "Ponto de acesso (BSSID)", "Sinal médio (dBm)",
            "Sinal mín (dBm)", "Sinal máx (dBm)", "Sinal (%)", "Recepção (Mbps)",
            "Transmissão (Mbps)", "Canal", "Banda", "Padrão"]

_FILL_CONN = PatternFill("solid", fgColor="2A78D6")
_FILL_WIFI = PatternFill("solid", fgColor="6250D6")
_FILL_CONN_SOFT = PatternFill("solid", fgColor="CDE2FB")
_FILL_WIFI_SOFT = PatternFill("solid", fgColor="DCD8F7")
_WHITE_BOLD = Font(bold=True, color="FFFFFF")
_BOLD = Font(bold=True)
_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)


class ExportCancelled(Exception):
    pass


def _r(v, n=2):
    return None if v is None else round(v, n)


def _pct(part, total, n=2):
    return round(100.0 * part / total, n) if total else None


def _yn(v):
    return None if v is None else ("Sim" if v else "Não")


# ---------------------------------------------------------------------- consultas
def _conn_rows(conn, start: float, end: float, level: str) -> Iterator[tuple[float, list]]:
    if level == "raw":
        cur = conn.execute(
            "SELECT ts, online, latency_ms, sent, recv, gw_latency_ms, gw_ok FROM samples "
            "WHERE ts >= ? AND ts < ? ORDER BY ts", (start, end))
        for ts, online, lat, sent, recv, gw, gw_ok in cur:
            yield ts, [None, _yn(online), _r(lat), sent, recv, _pct(sent - recv, sent),
                       _r(gw), _yn(gw_ok)]
    elif level == "second":
        cur = conn.execute(
            "SELECT CAST(ts AS INTEGER) AS s, AVG(online), AVG(latency_ms), MIN(latency_ms), "
            "MAX(latency_ms), SUM(sent), SUM(recv), AVG(gw_latency_ms), "
            "SUM(gw_ok IS NOT NULL), SUM(gw_ok) FROM samples "
            "WHERE ts >= ? AND ts < ? GROUP BY s ORDER BY s", (start, end))
        for s, online, lat, lmin, lmax, sent, recv, gw, gw_n, gw_ok in cur:
            yield float(s), [None, _r(100.0 * online), _r(lat), _r(lmin), _r(lmax), sent, recv,
                             _pct(sent - recv, sent), _r(gw),
                             _pct(gw_n - (gw_ok or 0), gw_n)]
    else:
        cur = conn.execute(
            "SELECT minute, ticks, online_ticks, lat_sum, lat_count, lat_min, lat_max, sent, "
            "recv, gw_lat_sum, gw_lat_count, gw_sent, gw_recv FROM minutes "
            "WHERE minute >= ? AND minute < ? ORDER BY minute", (int(start // 60) * 60, end))
        for (m, ticks, on, ls, lc, lmin, lmax, sent, recv, gls, glc, gsent, grecv) in cur:
            yield float(m), [None, _pct(on, ticks), _r(ls / lc) if lc else None, _r(lmin),
                             _r(lmax), sent, recv, _pct(sent - recv, sent),
                             _r(gls / glc) if glc else None, _pct(gsent - grecv, gsent)]


def _wifi_rows(conn, start: float, end: float, level: str) -> Iterator[tuple[float, list]]:
    if level == "raw":
        cur = conn.execute(
            "SELECT ts, connected, ssid, bssid, rssi_dbm, signal_pct, rx_mbps, tx_mbps, "
            "channel, band, phy FROM wifi_samples WHERE ts >= ? AND ts < ? ORDER BY ts",
            (start - 600, end))
        for ts, c, ssid, bssid, rssi, pct, rx, tx, ch, band, phy in cur:
            yield ts, [_yn(c), ssid, bssid, _r(rssi, 0), _r(pct, 0), _r(rx, 1), _r(tx, 1),
                       ch, band, phy]
    elif level == "second":
        cur = conn.execute(
            "SELECT CAST(ts AS INTEGER) AS s, AVG(connected), MAX(ssid), MAX(bssid), "
            "AVG(rssi_dbm), MIN(rssi_dbm), MAX(rssi_dbm), AVG(signal_pct), AVG(rx_mbps), "
            "AVG(tx_mbps), MAX(channel), MAX(band), MAX(phy) FROM wifi_samples "
            "WHERE ts >= ? AND ts < ? GROUP BY s ORDER BY s", (start - 600, end))
        for s, c, ssid, bssid, rssi, rmin, rmax, pct, rx, tx, ch, band, phy in cur:
            yield float(s), [_r(100.0 * c), ssid, bssid, _r(rssi, 1), _r(rmin, 0), _r(rmax, 0),
                             _r(pct, 0), _r(rx, 1), _r(tx, 1), ch, band, phy]
    else:
        cur = conn.execute(
            "SELECT minute, n, connected_n, rssi_sum, rssi_n, rssi_min, rssi_max, pct_sum, "
            "pct_n, rx_sum, tx_sum, rate_n, ssid, bssid, channel, band, phy FROM wifi_minutes "
            "WHERE minute >= ? AND minute < ? ORDER BY minute",
            (int(start // 60) * 60 - 600, end))
        for (m, n, cn, rs, rn, rmin, rmax, ps, pn, rx, tx, rate_n, ssid, bssid, ch, band,
             phy) in cur:
            yield float(m), [_pct(cn, n), ssid, bssid, _r(rs / rn, 1) if rn else None,
                             _r(rmin, 0), _r(rmax, 0), _r(ps / pn, 0) if pn else None,
                             _r(rx / rate_n, 1) if rate_n else None,
                             _r(tx / rate_n, 1) if rate_n else None, ch, band, phy]


def merge_rows(conn_rows: Iterator[tuple[float, list]], wifi_rows: Iterator[tuple[float, list]],
               wifi_width: int) -> Iterator[tuple[float, list]]:
    """Junta cada linha de conexão com a leitura de Wi-Fi mais recente daquele instante.

    A leitura de Wi-Fi vale até a próxima, limitada a 2,5x o espaçamento entre as duas
    últimas leituras (mínimo 5 s), para não repetir um valor antigo indefinidamente.
    """
    blank = [None] * wifi_width
    wifi_iter = iter(wifi_rows)
    nxt = next(wifi_iter, None)
    cur: tuple[float, list] | None = None
    spacing = 5.0
    for ts, row in conn_rows:
        while nxt is not None and nxt[0] <= ts + 1e-6:
            if cur is not None:
                spacing = nxt[0] - cur[0]
            cur = nxt
            nxt = next(wifi_iter, None)
        if cur is not None and ts - cur[0] <= min(1500.0, max(5.0, 2.5 * spacing)):
            yield ts, row + cur[1]
        else:
            yield ts, row + blank


# ---------------------------------------------------------------------- planilha
def _header_cells(ws, labels: list[str], fill, font=_WHITE_BOLD):
    out = []
    for label in labels:
        c = WriteOnlyCell(ws, value=label)
        c.fill, c.font, c.alignment = fill, font, _CENTER
        out.append(c)
    return out


def _new_data_sheet(wb, title: str, conn_cols: list[str], wifi_cols: list[str]):
    ws = wb.create_sheet(title)
    ws.freeze_panes = "B3"
    ws.column_dimensions["A"].width = 24
    for i in range(2, len(conn_cols) + len(wifi_cols) + 1):
        ws.column_dimensions[get_column_letter(i)].width = 17
    if wifi_cols:
        base = len(conn_cols)
        ws.column_dimensions[get_column_letter(base + 2)].width = 24
        ws.column_dimensions[get_column_letter(base + 3)].width = 24
        ws.column_dimensions[get_column_letter(base + len(wifi_cols))].width = 22
    group = _header_cells(ws, ["CONEXÃO"] + [""] * (len(conn_cols) - 1), _FILL_CONN)
    if wifi_cols:
        group += _header_cells(ws, ["WI-FI"] + [""] * (len(wifi_cols) - 1), _FILL_WIFI)
    ws.append(group)
    heads = _header_cells(ws, conn_cols, _FILL_CONN_SOFT, _BOLD)
    if wifi_cols:
        heads += _header_cells(ws, wifi_cols, _FILL_WIFI_SOFT, _BOLD)
    ws.append(heads)
    return ws


def _simple_sheet(wb, title: str, headers: list[str], rows: list[list], widths: list[int]):
    ws = wb.create_sheet(title)
    ws.freeze_panes = "A2"
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.append(_header_cells(ws, headers, _FILL_CONN))
    for r in rows:
        ws.append(r)
    return ws


def export_excel(
    db: Database,
    path: str,
    start: float,
    end: float,
    level: str = "minute",
    include_wifi: bool = True,
    settings: Settings | None = None,
    progress: Callable[[int, int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> dict:
    """Gera o arquivo .xlsx. Devolve {'rows': linhas de dados, 'sheets': abas de dados}."""
    if level not in LEVELS:
        raise ValueError(f"nível inválido: {level}")
    conn = db.reader()
    conn_cols = CONN_RAW if level == "raw" else CONN_AGG
    wifi_cols = (WIFI_RAW if level == "raw" else WIFI_AGG) if include_wifi else []
    date_fmt = "dd/mm/yyyy hh:mm:ss.000" if level == "raw" else "dd/mm/yyyy hh:mm:ss"
    if level == "minute":
        date_fmt = "dd/mm/yyyy hh:mm"

    # Estimativa do total de linhas, só para a barra de progresso.
    if level == "minute":
        total = conn.execute(
            "SELECT COUNT(*) FROM minutes WHERE minute >= ? AND minute < ?",
            (int(start // 60) * 60, end)).fetchone()[0]
    else:
        total = conn.execute(
            "SELECT COUNT(*) FROM samples WHERE ts >= ? AND ts < ?", (start, end)).fetchone()[0]
        if level == "second":
            total = min(total, int(end - start) + 1)

    wb = Workbook(write_only=True)
    tmp = path + ".parcial"
    try:
        # --- Resumo
        ws = wb.create_sheet("Resumo")
        ws.column_dimensions["A"].width = 36
        ws.column_dimensions["B"].width = 44
        title = WriteOnlyCell(ws, value="Monitor de Internet - Exportação de dados")
        title.font = Font(bold=True, size=14)
        ws.append([title])
        ws.append([])
        ws.append(["Período", f"{fmt_dt(start)} a {fmt_dt(end)}"])
        ws.append(["Gerado em", fmt_dt(datetime.now().timestamp())])
        ws.append(["Nível de detalhe", LEVELS[level]])
        if settings is not None:
            ws.append(["Alvos monitorados", ", ".join(settings.targets)])
        ws.append([])
        ws.append(_header_cells(ws, ["CONEXÃO", ""], _FILL_CONN))
        for label, value in conn_summary_rows(db.stats(start, end)):
            ws.append([label, value])
        speed_rows = sorted(db.speedtests(start, end), key=lambda r: r.ts)
        if speed_rows:
            ws.append([])
            ws.append(_header_cells(ws, ["VELOCIDADE DA INTERNET", ""], _FILL_CONN))
            for label, value in speed_summary_rows(db.speed_stats(start, end)):
                ws.append([label, value])
        if include_wifi:
            wst = db.wifi_stats(start, end)
            ws.append([])
            ws.append(_header_cells(ws, ["WI-FI", ""], _FILL_WIFI))
            for label, value in wifi_summary_rows(wst):
                ws.append([label, value])
            for ssid, bssid, band, phy in wst.networks:
                ws.append(["Rede usada", " · ".join(x for x in (ssid, bssid, band, phy) if x)])

        # --- Dados
        rows = _conn_rows(conn, start, end, level)
        if include_wifi:
            rows = merge_rows(rows, _wifi_rows(conn, start, end, level), len(wifi_cols))
        sheet_no = 1
        ws = _new_data_sheet(wb, "Dados", conn_cols, wifi_cols)
        in_sheet = written = 0
        for ts, row in rows:
            if in_sheet >= MAX_ROWS_PER_SHEET:
                sheet_no += 1
                ws = _new_data_sheet(wb, f"Dados ({sheet_no})", conn_cols, wifi_cols)
                in_sheet = 0
            cell = WriteOnlyCell(ws, value=datetime.fromtimestamp(ts))
            cell.number_format = date_fmt
            row[0] = cell
            ws.append(row)
            in_sheet += 1
            written += 1
            if written % 5000 == 0:
                if cancelled and cancelled():
                    raise ExportCancelled()
                if progress:
                    progress(written, max(total, written))

        # --- Quedas
        outs = sorted(db.outages(start, end), key=lambda o: o.start_ts)
        _simple_sheet(
            wb, "Quedas", ["Início", "Fim", "Duração (s)", "Causa provável"],
            [[fmt_dt(o.start_ts), fmt_dt(o.end_ts) if o.end_ts else "em andamento",
              round(o.end_ts - o.start_ts, 1) if o.end_ts else None, cause_label(o.cause)]
             for o in outs],
            [22, 22, 14, 28],
        )
        if speed_rows:
            ws = _simple_sheet(
                wb, "Velocidade",
                ["Data/Hora", "Download (Mbps)", "Upload (Mbps)", "Latência (ms)",
                 "Sob carga (ms)", "Observação"],
                [[datetime.fromtimestamp(r.ts), _r(r.down_mbps), _r(r.up_mbps), _r(r.ping_ms),
                  _r(r.loaded_ping_ms), r.error or ""] for r in speed_rows],
                [22, 18, 16, 16, 16, 60],
            )
        if include_wifi:
            evs = sorted(db.wifi_events(start, end), key=lambda e: e.ts)
            _simple_sheet(
                wb, "Eventos Wi-Fi", ["Data/Hora", "Evento", "Detalhe"],
                [[fmt_dt(e.ts), wifi_event_label(e.kind), e.detail] for e in evs],
                [22, 28, 60],
            )
        if cancelled and cancelled():
            raise ExportCancelled()
        wb.save(tmp)
        os.replace(tmp, path)
    except BaseException:
        # Exportação interrompida: fecha as abas em andamento e apaga os temporários delas.
        for sheet in wb.worksheets:
            try:
                if not sheet.closed:
                    sheet.close()
                sheet._writer.cleanup()
            except Exception:
                pass
        raise
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    if progress:
        progress(written, written)
    return {"rows": written, "sheets": sheet_no}
