"""Cores da interface (claro e escuro) e ícones desenhados em código."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)

LIGHT = {
    "page": "#f9f9f7", "surface": "#fcfcfb", "ink": "#0b0b0b", "ink2": "#52514e",
    "muted": "#898781", "grid": "#e1e0d9", "axis": "#c3c2b7", "border": "#e1e0d9",
    "button": "#f0efec",
    "internet": "#2a78d6", "gateway": "#eb6834", "signal": "#6250d6", "rx": "#1baf7a",
    "tx": "#eda100", "up": "#e87ba4",
    "good": "#0ca30c", "warning": "#fab219", "critical": "#d03b3b", "neutral": "#898781",
}
DARK = {
    "page": "#0d0d0d", "surface": "#1a1a19", "ink": "#f0efec", "ink2": "#c3c2b7",
    "muted": "#898781", "grid": "#2c2c2a", "axis": "#383835", "border": "#2c2c2a",
    "button": "#2c2c2a",
    "internet": "#3987e5", "gateway": "#d95926", "signal": "#9085e9", "rx": "#199e70",
    "tx": "#c98500", "up": "#d55181",
    "good": "#0ca30c", "warning": "#fab219", "critical": "#d03b3b", "neutral": "#898781",
}

_current = LIGHT


def colors() -> dict:
    return _current


def is_dark() -> bool:
    return _current is DARK


def apply_theme(app, force: str | None = None) -> dict:
    """Aplica o tema conforme o sistema (ou 'light'/'dark' se forçado)."""
    global _current
    dark = False
    if force in ("light", "dark"):
        dark = force == "dark"
    else:
        try:
            dark = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        except AttributeError:
            dark = False
    _current = DARK if dark else LIGHT
    c = _current
    app.setStyle("Fusion")
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(c["page"]))
    pal.setColor(QPalette.WindowText, QColor(c["ink"]))
    pal.setColor(QPalette.Base, QColor(c["surface"]))
    pal.setColor(QPalette.AlternateBase, QColor(c["page"]))
    pal.setColor(QPalette.Text, QColor(c["ink"]))
    pal.setColor(QPalette.Button, QColor(c["button"]))
    pal.setColor(QPalette.ButtonText, QColor(c["ink"]))
    pal.setColor(QPalette.ToolTipBase, QColor(c["surface"]))
    pal.setColor(QPalette.ToolTipText, QColor(c["ink"]))
    pal.setColor(QPalette.PlaceholderText, QColor(c["muted"]))
    pal.setColor(QPalette.Highlight, QColor(c["internet"]))
    pal.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.Link, QColor(c["internet"]))
    pal.setColor(QPalette.Mid, QColor(c["axis"]))
    pal.setColor(QPalette.Dark, QColor(c["axis"]))
    pal.setColor(QPalette.Light, QColor(c["surface"]))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, QColor(c["muted"]))
    app.setPalette(pal)
    app.setStyleSheet(f"""
        QToolTip {{ color: {c['ink']}; background: {c['surface']}; border: 1px solid {c['border']}; }}
        QFrame#card {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 8px; }}
        QLabel#cardTitle {{ color: {c['ink2']}; font-size: 11px; }}
        QLabel#cardValue {{ color: {c['ink']}; font-size: 20px; font-weight: 600; }}
        QLabel#cardSub {{ color: {c['ink2']}; font-size: 11px; }}
        QLabel#groupTitle {{ color: {c['ink']}; font-size: 13px; font-weight: 600; }}
        QLabel#muted {{ color: {c['ink2']}; }}
        QLabel#notice {{ color: {c['ink']}; background: {c['surface']};
                         border: 1px solid {c['border']}; border-radius: 8px; padding: 10px; }}
        QTableWidget {{ gridline-color: {c['grid']}; border: 1px solid {c['border']}; }}
        QHeaderView::section {{ background: {c['button']}; color: {c['ink']}; padding: 4px 6px;
                                border: none; border-bottom: 1px solid {c['axis']}; }}
    """)
    return c


STATE_COLOR = {
    "online": "good", "unstable": "warning", "offline": "critical",
    "starting": "neutral", "stopped": "neutral",
}
STATE_LABEL = {
    "online": "Online", "unstable": "Instável", "offline": "Sem conexão",
    "starting": "Iniciando…", "stopped": "Pausado",
}


def state_icon(state: str, size: int = 64) -> QIcon:
    """Ícone de estado: a cor e também o símbolo mudam (não depende só da cor)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    color = QColor(colors()[STATE_COLOR.get(state, "neutral")])
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(color))
    m = size * 0.04
    p.drawEllipse(QRectF(m, m, size - 2 * m, size - 2 * m))
    ink = QColor("#0b0b0b") if state == "unstable" else QColor("#ffffff")
    pen = QPen(ink, size * 0.11, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    s = size
    if state == "online":
        path = QPainterPath(QPointF(s * 0.28, s * 0.52))
        path.lineTo(s * 0.44, s * 0.68)
        path.lineTo(s * 0.73, s * 0.35)
        p.drawPath(path)
    elif state == "offline":
        p.drawLine(QPointF(s * 0.33, s * 0.33), QPointF(s * 0.67, s * 0.67))
        p.drawLine(QPointF(s * 0.67, s * 0.33), QPointF(s * 0.33, s * 0.67))
    elif state == "unstable":
        p.drawLine(QPointF(s * 0.5, s * 0.25), QPointF(s * 0.5, s * 0.56))
        p.drawPoint(QPointF(s * 0.5, s * 0.75))
    elif state == "stopped":
        p.drawLine(QPointF(s * 0.4, s * 0.32), QPointF(s * 0.4, s * 0.68))
        p.drawLine(QPointF(s * 0.6, s * 0.32), QPointF(s * 0.6, s * 0.68))
    else:
        for x in (0.3, 0.5, 0.7):
            p.drawPoint(QPointF(s * x, s * 0.5))
    p.end()
    return QIcon(pm)


def app_pixmap(size: int = 256) -> QPixmap:
    """Ícone do aplicativo: quadrado azul arredondado com uma linha de pulso."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(QColor("#2a78d6")))
    m = size * 0.04
    p.drawRoundedRect(QRectF(m, m, size - 2 * m, size - 2 * m), size * 0.22, size * 0.22)
    pen = QPen(QColor("#ffffff"), size * 0.075, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    s = size
    path = QPainterPath(QPointF(s * 0.16, s * 0.54))
    for x, y in ((0.34, 0.54), (0.43, 0.28), (0.55, 0.76), (0.64, 0.46), (0.70, 0.54),
                 (0.84, 0.54)):
        path.lineTo(s * x, s * y)
    p.drawPath(path)
    p.end()
    return pm


def app_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(app_pixmap(size))
    return icon
