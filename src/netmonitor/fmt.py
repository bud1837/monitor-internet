"""Formatação de valores para exibição (pt-BR)."""

from __future__ import annotations

import math
from datetime import datetime


def fmt_duration(seconds: float | None) -> str:
    if seconds is None or (isinstance(seconds, float) and math.isnan(seconds)):
        return "-"
    s = int(round(max(0.0, seconds)))
    if seconds < 10 and seconds != int(seconds):
        return f"{seconds:.1f} s".replace(".", ",")
    if s < 60:
        return f"{s} s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} min {s:02d} s"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h} h {m:02d} min"
    d, h = divmod(h, 24)
    return f"{d} d {h} h {m:02d} min"


def fmt_dt(ts: float | None, with_date: bool = True) -> str:
    if ts is None:
        return "-"
    d = datetime.fromtimestamp(ts)
    return d.strftime("%d/%m/%Y %H:%M:%S" if with_date else "%H:%M:%S")


def fmt_num(v: float | None, decimals: int = 1, suffix: str = "") -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "-"
    text = f"{v:.{decimals}f}".replace(".", ",")
    return f"{text}{suffix}"


def fmt_ms(v: float | None) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "-"
    return fmt_num(v, 2 if v < 10 else 1, " ms")


def fmt_pct(v: float | None, decimals: int = 2) -> str:
    return fmt_num(v, decimals, " %")
