"""Gera os arquivos de ícone (icon.ico e icon.png) a partir do desenho em código."""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtGui import QGuiApplication  # noqa: E402

from netmonitor.ui.theme import app_pixmap  # noqa: E402

app = QGuiApplication(sys.argv[:1])
out = Path(__file__).resolve().parent
png = app_pixmap(256)
assert png.save(str(out / "icon.png"), "PNG")
assert png.save(str(out / "icon.ico"), "ICO")
print("ícones gerados em", out)
