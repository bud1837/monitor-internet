"""Relatório em PDF: seções de Internet e de Wi-Fi, cada uma com dados e/ou gráficos."""

from __future__ import annotations

import io
import os
import threading
import time
from dataclasses import dataclass
from typing import Callable

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Image,
    KeepTogether,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from . import APP_NAME
from .config import Settings
from .db import Database
from .fmt import fmt_dt, fmt_duration, fmt_ms, fmt_num
from .monitor import cause_label
from .summary import conn_summary_rows, speed_summary_rows, wifi_summary_rows
from .wifi_monitor import wifi_event_label

MAX_TABLE_ROWS = 300
CHART_POINTS = 700

INK = colors.HexColor("#0b0b0b")
INK2 = colors.HexColor("#52514e")
MUTED = colors.HexColor("#898781")
HAIR = colors.HexColor("#e1e0d9")
BLUE = colors.HexColor("#2a78d6")
VIOLET = colors.HexColor("#6250d6")
SOFT = colors.HexColor("#f4f3ef")
RED = colors.HexColor("#d12c2c")


@dataclass
class PdfOptions:
    internet_data: bool = True
    internet_charts: bool = True
    wifi_data: bool = True
    wifi_charts: bool = True
    log: bool = False  # log técnico dos testes (comandos, resultados e códigos)
    log_success: bool = False  # inclui também os pings bem-sucedidos no log do PDF
    log_file: bool = False  # grava ao lado do PDF um .txt com o log completo

    def any(self) -> bool:
        return (self.internet_data or self.internet_charts or self.wifi_data
                or self.wifi_charts or self.log)


class ExportCancelled(Exception):
    pass


_fonts_lock = threading.Lock()
_fonts_ready = False
MAX_LOG_LINES = 3000  # linhas do log no PDF; o arquivo .txt traz tudo


def _mono_font() -> str:
    with _fonts_lock:
        try:
            import matplotlib

            base = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
            if "NM-Mono" not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont("NM-Mono", os.path.join(base, "DejaVuSansMono.ttf")))
            return "NM-Mono"
        except Exception:
            return "Courier"


def _fonts() -> tuple[str, str]:
    """Registra uma fonte com acentos e símbolos (DejaVu, que acompanha o matplotlib)."""
    global _fonts_ready
    with _fonts_lock:
        if not _fonts_ready:
            try:
                import matplotlib

                base = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
                pdfmetrics.registerFont(TTFont("NM-Sans", os.path.join(base, "DejaVuSans.ttf")))
                pdfmetrics.registerFont(
                    TTFont("NM-Sans-Bold", os.path.join(base, "DejaVuSans-Bold.ttf"))
                )
                _fonts_ready = True
            except Exception:
                return "Helvetica", "Helvetica-Bold"
        return "NM-Sans", "NM-Sans-Bold"


def _styles():
    regular, bold = _fonts()
    return {
        "title": ParagraphStyle("title", fontName=bold, fontSize=17, leading=21, textColor=INK),
        "meta": ParagraphStyle("meta", fontName=regular, fontSize=8.5, leading=12,
                               textColor=INK2),
        "h1": ParagraphStyle("h1", fontName=bold, fontSize=13, leading=16, textColor=colors.white,
                             backColor=BLUE, borderPadding=(5, 6, 5, 6), spaceBefore=14,
                             spaceAfter=10),
        "h1w": ParagraphStyle("h1w", fontName=bold, fontSize=13, leading=16,
                              textColor=colors.white, backColor=VIOLET,
                              borderPadding=(5, 6, 5, 6), spaceBefore=14, spaceAfter=10),
        "h2": ParagraphStyle("h2", fontName=bold, fontSize=10, leading=13, textColor=INK,
                             spaceBefore=10, spaceAfter=5),
        "body": ParagraphStyle("body", fontName=regular, fontSize=8.5, leading=11.5,
                               textColor=INK, alignment=TA_LEFT),
        "note": ParagraphStyle("note", fontName=regular, fontSize=7.5, leading=10,
                               textColor=MUTED, spaceBefore=3),
        "cell": ParagraphStyle("cell", fontName=regular, fontSize=8, leading=10, textColor=INK),
        "_regular": regular,
        "_bold": bold,
    }


def _esc(text) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _kv_table(rows: list[tuple[str, str]], st, width: float) -> Table:
    data = [[Paragraph(_esc(k), st["cell"]), Paragraph(_esc(v), st["cell"])] for k, v in rows]
    t = Table(data, colWidths=[width * 0.45, width * 0.55], hAlign="LEFT")
    t.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), st["_regular"]),
        ("ROWBACKGROUNDS", (0, 0), (-1, -1), [colors.white, SOFT]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, HAIR),
        ("LINEABOVE", (0, 0), (-1, 0), 0.4, HAIR),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    return t


def _grid_table(headers: list[str], rows: list[list], widths: list[float], st) -> Table:
    data = [headers] + [[Paragraph(_esc(c), st["cell"]) for c in r] for r in rows]
    t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
    t.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), st["_bold"]),
        ("FONTSIZE", (0, 0), (-1, 0), 8),
        ("TEXTCOLOR", (0, 0), (-1, 0), INK),
        ("BACKGROUND", (0, 0), (-1, 0), SOFT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.HexColor("#c3c2b7")),
        ("LINEBELOW", (0, 1), (-1, -1), 0.4, HAIR),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    return t


def _chart(png: bytes, width: float) -> Image:
    img = Image(io.BytesIO(png))
    ratio = img.imageHeight / float(img.imageWidth)
    img.drawWidth = width
    img.drawHeight = width * ratio
    img.hAlign = "LEFT"
    return img


def export_pdf(
    db: Database,
    path: str,
    start: float,
    end: float,
    options: PdfOptions | None = None,
    settings: Settings | None = None,
    progress: Callable[[int, int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> dict:
    """Gera o relatório. Devolve {'pages': n, 'sections': [...]}."""
    from . import report_charts as rc

    opt = options or PdfOptions()
    if not opt.any():
        raise ValueError("selecione ao menos um conteúdo para o relatório")
    st = _styles()
    speed_tests = sorted(db.speedtests(start, end), key=lambda r: r.ts)
    steps = 2 + 3 * opt.internet_charts + (opt.internet_charts and bool(speed_tests)) + 2 * opt.wifi_charts + opt.internet_data + opt.wifi_data + opt.log
    done = 0

    def step():
        nonlocal done
        done += 1
        if cancelled and cancelled():
            raise ExportCancelled()
        if progress:
            progress(done, steps)

    page_w, _page_h = A4
    margin = 1.7 * cm
    width = page_w - 2 * margin
    now = time.time()
    story: list = []
    sections: list[str] = []

    # ------------------------------------------------------------ cabeçalho
    story.append(Paragraph("Relatório de monitoramento de internet", st["title"]))
    story.append(Spacer(1, 5))
    meta = [f"<b>Período:</b> {fmt_dt(start)} a {fmt_dt(end)} ({fmt_duration(end - start)})",
            f"<b>Gerado em:</b> {fmt_dt(now)}"]
    if settings is not None:
        meta.append(f"<b>Alvos monitorados:</b> {_esc(', '.join(settings.targets))}")
    for line in meta:
        story.append(Paragraph(line.replace("<b>", f'<font name="{st["_bold"]}">')
                               .replace("</b>", "</font>"), st["meta"]))
    step()

    # ------------------------------------------------------------ Internet
    if opt.internet_data or opt.internet_charts:
        sections.append("internet")
        story.append(Paragraph("Internet", st["h1"]))
        stats = db.stats(start, end, now=now)
        outages = sorted(db.outages(start, end), key=lambda o: o.start_ts)
        if opt.internet_data:
            story.append(Paragraph("Resumo do período", st["h2"]))
            story.append(_kv_table(conn_summary_rows(stats), st, width))
            story.append(Paragraph("Quedas de conexão", st["h2"]))
            if not outages:
                story.append(Paragraph("Nenhuma queda registrada no período.", st["body"]))
            else:
                shown = outages[-MAX_TABLE_ROWS:]
                rows = [[
                    fmt_dt(o.start_ts),
                    fmt_dt(o.end_ts) if o.end_ts else "em andamento",
                    fmt_duration((o.end_ts or min(end, now)) - o.start_ts),
                    cause_label(o.cause),
                ] for o in shown]
                story.append(_grid_table(
                    ["Início", "Fim", "Duração", "Causa provável"], rows,
                    [width * 0.24, width * 0.24, width * 0.2, width * 0.32], st))
                if len(outages) > len(shown):
                    story.append(Paragraph(
                        f"Mostrando as {len(shown)} quedas mais recentes de {len(outages)}. "
                        "A lista completa está na exportação para Excel.", st["note"]))
            if speed_tests:
                story.append(Paragraph("Teste de velocidade", st["h2"]))
                story.append(_kv_table(speed_summary_rows(db.speed_stats(start, end)), st, width))
                shown_sp = speed_tests[-MAX_TABLE_ROWS:]
                story.append(Spacer(1, 6))
                story.append(_grid_table(
                    ["Data/Hora", "Download", "Upload", "Latência", "Sob carga"],
                    [[fmt_dt(r.ts), fmt_num(r.down_mbps, 1, " Mbps"), fmt_num(r.up_mbps, 1, " Mbps"),
                      fmt_ms(r.ping_ms), fmt_ms(r.loaded_ping_ms)] for r in reversed(shown_sp)],
                    [width * 0.28, width * 0.18, width * 0.18, width * 0.18, width * 0.18], st))
                if len(speed_tests) > len(shown_sp):
                    story.append(Paragraph(
                        f"Mostrando os {len(shown_sp)} testes mais recentes de {len(speed_tests)}. "
                        "A lista completa está na exportação para Excel.", st["note"]))
            step()
        if opt.internet_charts:
            heading = [Paragraph("Gráficos", st["h2"])]
            if stats.ticks == 0:
                story.extend(heading)
                story.append(Paragraph("Sem medições de conexão no período.", st["body"]))
                done += 3
            else:
                series = db.series(start, end, CHART_POINTS)
                for fn in (rc.latency_chart, rc.loss_chart, rc.availability_chart):
                    # O título fica junto do primeiro gráfico, nunca sozinho no fim da página.
                    story.append(KeepTogether(
                        heading + [_chart(fn(series, outages, start, end), width), Spacer(1, 6)]))
                    heading = []
                    step()
                story.append(Paragraph(_bucket_note(series.bucket), st["note"]))
                if speed_tests:
                    story.append(KeepTogether([_chart(rc.speed_chart(speed_tests, start, end),
                                                      width), Spacer(1, 6)]))
                    step()

    # ------------------------------------------------------------ Wi-Fi
    if opt.wifi_data or opt.wifi_charts:
        sections.append("wifi")
        story.append(Paragraph("Wi-Fi", st["h1w"]))
        wst = db.wifi_stats(start, end)
        if opt.wifi_data:
            story.append(Paragraph("Resumo do período", st["h2"]))
            story.append(_kv_table(wifi_summary_rows(wst), st, width))
            if wst.networks:
                story.append(Paragraph("Redes e pontos de acesso usados", st["h2"]))
                story.append(_grid_table(
                    ["Rede (SSID)", "Ponto de acesso (BSSID)", "Banda", "Padrão"],
                    [list(n) for n in wst.networks[:MAX_TABLE_ROWS]],
                    [width * 0.3, width * 0.28, width * 0.14, width * 0.28], st))
            events = sorted(db.wifi_events(start, end), key=lambda e: e.ts)
            story.append(Paragraph("Eventos", st["h2"]))
            if not events:
                story.append(Paragraph(
                    "Nenhuma desconexão ou troca de ponto de acesso no período.", st["body"]))
            else:
                shown_ev = events[-MAX_TABLE_ROWS:]
                story.append(_grid_table(
                    ["Data/Hora", "Evento", "Detalhe"],
                    [[fmt_dt(e.ts), wifi_event_label(e.kind), e.detail] for e in shown_ev],
                    [width * 0.24, width * 0.28, width * 0.48], st))
                if len(events) > len(shown_ev):
                    story.append(Paragraph(
                        f"Mostrando os {len(shown_ev)} eventos mais recentes de {len(events)}.",
                        st["note"]))
            step()
        if opt.wifi_charts:
            heading = [Paragraph("Gráficos", st["h2"])]
            if wst.samples == 0:
                story.extend(heading)
                story.append(Paragraph("Sem medições de Wi-Fi no período.", st["body"]))
                done += 2
            else:
                ws = db.wifi_series(start, end, CHART_POINTS)
                story.append(KeepTogether(
                    heading + [_chart(rc.wifi_signal_chart(ws, start, end), width), Spacer(1, 6)]))
                step()
                story.append(KeepTogether([_chart(rc.wifi_speed_chart(ws, start, end), width),
                                           Spacer(1, 6)]))
                step()
                story.append(Paragraph(_bucket_note(ws.bucket), st["note"]))

    # ------------------------------------------------------------ log técnico
    if opt.log:
        from collections import deque

        from .log_export import header_lines, is_failure, iter_log_lines, wrap_line

        sections.append("log")
        mono = _mono_font()
        pre = ParagraphStyle("pre", fontName=mono, fontSize=6.2, leading=7.8, textColor=INK)
        pre_head = ParagraphStyle("pre_head", parent=pre, textColor=INK2)
        story.append(Paragraph("Log técnico dos testes", st["h1"]))
        for line in header_lines(settings, start, end, opt.log_success):
            story.append(Preformatted(line, pre_head) if line else Spacer(1, 5))
        story.append(Spacer(1, 8))
        tail: deque[str] = deque(maxlen=MAX_LOG_LINES)
        total = 0
        for line in iter_log_lines(db, start, end, opt.log_success):
            tail.append(line)
            total += 1
            if total % 2000 == 0 and cancelled and cancelled():
                raise ExportCancelled()
        if total == 0:
            story.append(Paragraph("Nenhum registro no período.", st["body"]))
        else:
            if total > len(tail):
                story.append(Paragraph(
                    f"Mostrando as {len(tail)} linhas mais recentes de {total}. "
                    + ("O log completo vai no arquivo .txt gerado junto com o relatório."
                       if opt.log_file else
                       "Marque a opção de salvar o log completo para obter todas as linhas."),
                    st["note"]))
            pre_fail = ParagraphStyle("pre_fail", parent=pre, textColor=RED)
            # Linhas seguidas da mesma cor formam um bloco; falhas ficam em vermelho.
            blocks: list[tuple[bool, list[str]]] = []
            for line in tail:
                bad = is_failure(line)
                if not blocks or blocks[-1][0] != bad or len(blocks[-1][1]) >= 150:
                    blocks.append((bad, []))
                blocks[-1][1].extend(wrap_line(line))
            for bad, lines in blocks:
                story.append(Preformatted("\n".join(lines), pre_fail if bad else pre))
        step()

    # ------------------------------------------------------------ montagem
    pages = {"n": 0}
    regular = st["_regular"]

    def footer(canvas, doc):
        pages["n"] = max(pages["n"], doc.page)
        canvas.saveState()
        canvas.setFont(regular, 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(margin, 1.0 * cm, APP_NAME)
        canvas.drawRightString(page_w - margin, 1.0 * cm, f"Página {doc.page}")
        canvas.restoreState()

    tmp = path + ".parcial"
    try:
        doc = SimpleDocTemplate(
            tmp, pagesize=A4, leftMargin=margin, rightMargin=margin, topMargin=1.6 * cm,
            bottomMargin=1.8 * cm, title="Relatório de monitoramento de internet",
            author=APP_NAME,
        )
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
        if cancelled and cancelled():
            raise ExportCancelled()
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    result = {"pages": pages["n"], "sections": sections}
    if opt.log and opt.log_file:
        from .log_export import write_log_file

        log_path = os.path.splitext(path)[0] + "_log.txt"
        result["log_lines"] = write_log_file(db, log_path, start, end, settings)
        result["log_file"] = log_path
    if progress:
        progress(steps, steps)
    return result


def _bucket_note(bucket: float) -> str:
    return (f"Cada ponto dos gráficos resume um intervalo de {fmt_duration(bucket)}."
            if bucket >= 2 else "Os gráficos mostram as medições individuais.")
