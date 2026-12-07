from datetime import datetime

import openpyxl
import pytest
from pypdf import PdfReader

from netmonitor.config import Settings
from netmonitor.export_excel import (
    CONN_AGG,
    CONN_RAW,
    WIFI_AGG,
    WIFI_RAW,
    ExportCancelled,
    export_excel,
    merge_rows,
)
from netmonitor.export_pdf import PdfOptions, export_pdf

import sample_data

START = 1_760_000_040.0  # múltiplo de 60


@pytest.fixture
def filled(db):
    info = sample_data.fill(db, START, hours=1.0, interval=0.5)
    return db, info


def _sheet(path, name):
    wb = openpyxl.load_workbook(path, read_only=True)
    rows = list(wb[name].iter_rows(values_only=True))
    names = wb.sheetnames
    wb.close()
    # no modo de leitura em fluxo, linhas com células vazias no fim vêm mais curtas
    width = max((len(r) for r in rows), default=0)
    rows = [tuple(r) + (None,) * (width - len(r)) for r in rows]
    return rows, names


def test_merge_rows_carry_forward():
    conn = [(float(t), [None, t]) for t in range(0, 40)]
    wifi = [(0.5, ["a"]), (1.5, ["b"]), (20.0, ["c"])]
    out = list(merge_rows(iter(conn), iter(wifi), 1))
    assert out[0][1] == [None, 0, None]  # antes da primeira leitura de Wi-Fi
    assert out[1][1][-1] == "a" and out[2][1][-1] == "b"
    assert out[6][1][-1] == "b"  # ainda dentro da validade (5 s)
    assert out[8][1][-1] is None  # leitura velha demais: fica em branco
    assert out[20][1][-1] == "c"
    assert out[39][1][-1] == "c"  # espaçamento passou a ser 18,5 s


@pytest.mark.parametrize("level,conn_cols,wifi_cols,expected", [
    ("raw", CONN_RAW, WIFI_RAW, 7200),
    ("second", CONN_AGG, WIFI_AGG, 3600),
    ("minute", CONN_AGG, WIFI_AGG, 60),
])
def test_excel_levels(filled, tmp_path, level, conn_cols, wifi_cols, expected):
    db, info = filled
    path = str(tmp_path / f"{level}.xlsx")
    seen = []
    res = export_excel(db, path, info["start"], info["end"], level=level, include_wifi=True,
                       settings=Settings(), progress=lambda a, b: seen.append((a, b)))
    assert res == {"rows": expected, "sheets": 1}
    assert seen and seen[-1] == (expected, expected)
    rows, names = _sheet(path, "Dados")
    assert names == ["Resumo", "Dados", "Quedas", "Eventos Wi-Fi"]
    assert rows[0][0] == "CONEXÃO" and rows[0][len(conn_cols)] == "WI-FI"
    assert list(rows[1]) == conn_cols + wifi_cols
    assert len(rows) == expected + 2
    first = rows[2]
    assert isinstance(first[0], datetime)
    assert abs(first[0].timestamp() - info["start"]) < 1
    # colunas de Wi-Fi preenchidas ao lado das de conexão
    filled_wifi = [r for r in rows[2:] if r[len(conn_cols) + 1] == "Casa 5G"]
    assert len(filled_wifi) > expected * 0.9
    # durante a queda de Wi-Fi a coluna "conectado" indica desconexão
    o_start, dur, _ = info["outages"][2]
    mid = [r for r in rows[2:] if o_start + 60 <= r[0].timestamp() < o_start + dur - 60]
    assert mid and all(r[len(conn_cols)] in ("Não", 0) for r in mid)
    assert all(r[1] in ("Não", 0) for r in mid)  # e a conexão está offline

    quedas, _ = _sheet(path, "Quedas")
    assert len(quedas) == 4 and quedas[0][0] == "Início"
    assert [q[3] for q in quedas[1:]] == ["Operadora / internet", "Rede local / roteador",
                                          "Wi-Fi desconectado"]
    assert quedas[1][2] == 95.0
    eventos, _ = _sheet(path, "Eventos Wi-Fi")
    assert len(eventos) == 4
    resumo, _ = _sheet(path, "Resumo")
    labels = {r[0]: r[1] for r in resumo if r and r[0]}
    assert labels["Quedas de conexão"] == "3"
    assert labels["Desconexões do Wi-Fi"] == "1"
    assert "Rede usada" in labels


def test_excel_without_wifi_and_empty_period(filled, tmp_path):
    db, info = filled
    path = str(tmp_path / "a.xlsx")
    export_excel(db, path, info["start"], info["end"], level="minute", include_wifi=False)
    rows, names = _sheet(path, "Dados")
    assert names == ["Resumo", "Dados", "Quedas"]
    assert list(rows[1]) == CONN_AGG
    res = export_excel(db, path, info["start"] - 7200, info["start"] - 3600, level="raw")
    assert res["rows"] == 0
    rows, _ = _sheet(path, "Dados")
    assert len(rows) == 2


def test_excel_splits_sheets(filled, tmp_path, monkeypatch):
    import netmonitor.export_excel as ee

    db, info = filled
    monkeypatch.setattr(ee, "MAX_ROWS_PER_SHEET", 3000)
    path = str(tmp_path / "s.xlsx")
    res = export_excel(db, path, info["start"], info["end"], level="raw")
    assert res == {"rows": 7200, "sheets": 3}
    _, names = _sheet(path, "Dados (3)")
    assert names[:4] == ["Resumo", "Dados", "Dados (2)", "Dados (3)"]


def test_excel_cancel_leaves_no_file(filled, tmp_path):
    db, info = filled
    path = tmp_path / "c.xlsx"
    with pytest.raises(ExportCancelled):
        export_excel(db, str(path), info["start"], info["end"], level="raw",
                     cancelled=lambda: True)
    assert list(tmp_path.glob("c.xlsx*")) == []


def _pdf_text(path):
    r = PdfReader(path)
    return "\n".join(p.extract_text() for p in r.pages), r


def test_pdf_all_sections(filled, tmp_path):
    db, info = filled
    path = str(tmp_path / "r.pdf")
    res = export_pdf(db, path, info["start"], info["end"], PdfOptions(), Settings())
    assert res["sections"] == ["internet", "wifi"] and res["pages"] >= 2
    text, reader = _pdf_text(path)
    for needle in ("Relatório de monitoramento de internet", "Internet", "Wi-Fi",
                   "Tempo online", "Perda de pacotes", "Quedas de conexão",
                   "Operadora / internet", "Wi-Fi desconectado", "Sinal médio", "Casa 5G",
                   "Troca de ponto de acesso", "1.1.1.1"):
        assert needle in text, needle
    images = sum(len(p.images) for p in reader.pages)
    assert images == 5  # 3 gráficos de internet + 2 de Wi-Fi


@pytest.mark.parametrize("opt,present,absent,images", [
    (PdfOptions(True, False, False, False), ["Tempo online"], ["Sinal médio"], 0),
    (PdfOptions(False, True, False, False), ["Gráficos"], ["Tempo online", "Sinal médio"], 3),
    (PdfOptions(False, False, True, False), ["Sinal médio"], ["Tempo online"], 0),
    (PdfOptions(False, False, False, True), ["Gráficos"], ["Tempo online", "Sinal médio"], 2),
    (PdfOptions(True, False, False, True), ["Tempo online", "Gráficos"], ["Sinal médio"], 2),
])
def test_pdf_options(filled, tmp_path, opt, present, absent, images):
    db, info = filled
    path = str(tmp_path / "o.pdf")
    res = export_pdf(db, path, info["start"], info["end"], opt)
    text, reader = _pdf_text(path)
    for p in present:
        assert p in text, p
    for a in absent:
        assert a not in text, a
    assert sum(len(p.images) for p in reader.pages) == images
    assert ("internet" in res["sections"]) == (opt.internet_data or opt.internet_charts)
    assert ("wifi" in res["sections"]) == (opt.wifi_data or opt.wifi_charts)


def test_pdf_empty_period_and_no_options(db, tmp_path):
    path = str(tmp_path / "e.pdf")
    export_pdf(db, path, START, START + 3600)
    text, reader = _pdf_text(path)
    assert "Sem medições de conexão no período" in text
    assert "Sem medições de Wi-Fi no período" in text
    assert sum(len(p.images) for p in reader.pages) == 0
    with pytest.raises(ValueError):
        export_pdf(db, path, START, START + 3600, PdfOptions(False, False, False, False))


def test_speed_in_excel_and_pdf(filled, tmp_path):
    from netmonitor.db import SpeedRow

    db, info = filled
    for i in range(5):
        db.add_speedtest(SpeedRow(info["start"] + 600 * (i + 1), 200.0 + i, 40.0, 9.5,
                                  "falha parcial" if i == 4 else None))
    path = str(tmp_path / "v.xlsx")
    export_excel(db, path, info["start"], info["end"], level="minute")
    rows, names = _sheet(path, "Velocidade")
    assert names == ["Resumo", "Dados", "Quedas", "Velocidade", "Eventos Wi-Fi"]
    assert list(rows[0]) == ["Data/Hora", "Download (Mbps)", "Upload (Mbps)", "Latência (ms)",
                             "Sob carga (ms)", "Observação"]
    assert len(rows) == 6 and rows[1][1] == 200.0 and rows[5][5] == "falha parcial"
    resumo, _ = _sheet(path, "Resumo")
    labels = {r[0]: r[1] for r in resumo if r and r[0]}
    assert labels["Testes realizados"] == "5" and "Download médio" in labels

    pdf = str(tmp_path / "v.pdf")
    export_pdf(db, pdf, info["start"], info["end"], PdfOptions())
    text, reader = _pdf_text(pdf)
    assert "Teste de velocidade" in text and "Download médio" in text and "Testes com falha" in text
    assert sum(len(p.images) for p in reader.pages) == 6  # 3 internet + velocidade + 2 Wi-Fi
    only = str(tmp_path / "d.pdf")
    export_pdf(db, only, info["start"], info["end"], PdfOptions(True, False, False, False))
    text, reader = _pdf_text(only)
    assert "Teste de velocidade" in text and sum(len(p.images) for p in reader.pages) == 0