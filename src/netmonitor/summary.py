"""Resumo de um período em linhas (rótulo, valor), usado no Excel e no PDF."""

from __future__ import annotations

from .db import ConnStats, SpeedStats, WifiStats
from .fmt import fmt_duration, fmt_ms, fmt_num, fmt_pct
from .wifi.base import signal_quality_label


def conn_summary_rows(st: ConnStats) -> list[tuple[str, str]]:
    if st.ticks == 0:
        return [("Dados", "Sem medições de conexão no período")]
    rows = [
        ("Tempo monitorado", fmt_duration(st.monitored_s)),
        ("Tempo online", f"{fmt_duration(st.online_s)} ({fmt_pct(st.online_pct, 3)})"),
        ("Quedas de conexão", str(st.outage_count)),
        ("Tempo total em queda", fmt_duration(st.outage_total_s) if st.outage_count else "-"),
        ("Queda mais longa", fmt_duration(st.outage_longest_s) if st.outage_count else "-"),
        ("Latência média", fmt_ms(st.lat_avg)),
        ("Latência mínima", fmt_ms(st.lat_min)),
        ("Latência máxima", fmt_ms(st.lat_max)),
        ("Jitter médio", fmt_ms(st.jitter)),
        ("Pings enviados", f"{st.sent:,}".replace(",", ".")),
        ("Pings perdidos", f"{st.sent - st.recv:,}".replace(",", ".")),
        ("Perda de pacotes", fmt_pct(st.loss_pct, 3)),
    ]
    if st.gw_sent:
        rows += [
            ("Latência média até o roteador", fmt_ms(st.gw_lat_avg)),
            ("Perda de pacotes até o roteador", fmt_pct(st.gw_loss_pct, 3)),
        ]
    return rows


def wifi_summary_rows(st: WifiStats) -> list[tuple[str, str]]:
    if st.samples == 0:
        return [("Dados", "Sem medições de Wi-Fi no período")]
    rows = [
        ("Leituras", f"{st.samples:,}".replace(",", ".")),
        ("Tempo conectado ao Wi-Fi", fmt_pct(st.connected_pct, 2)),
        ("Sinal médio", _signal(st.rssi_avg, st.pct_avg)),
        ("Sinal mais fraco", fmt_num(st.rssi_min, 0, " dBm")),
        ("Sinal mais forte", fmt_num(st.rssi_max, 0, " dBm")),
        ("Velocidade média de recepção", fmt_num(st.rx_avg, 0, " Mbps")),
        ("Velocidade média de transmissão", fmt_num(st.tx_avg, 0, " Mbps")),
        ("Desconexões do Wi-Fi", str(st.disconnects)),
        ("Trocas de ponto de acesso", str(st.roams)),
    ]
    return rows


def _signal(dbm: float | None, pct: float | None) -> str:
    if dbm is None:
        return "-"
    text = fmt_num(dbm, 0, " dBm")
    if pct is not None:
        text += f" ({fmt_num(pct, 0, ' %')})"
    return f"{text} - {signal_quality_label(dbm)}"


def speed_summary_rows(st: SpeedStats) -> list[tuple[str, str]]:
    if st.count == 0:
        return [("Dados", "Nenhum teste de velocidade no período")]

    def span(avg, lo, hi):
        if avg is None:
            return "-"
        return f"{fmt_num(avg, 1, ' Mbps')} (mín {fmt_num(lo, 1)} · máx {fmt_num(hi, 1)})"

    rows = [
        ("Testes realizados", str(st.count)),
        ("Download médio", span(st.down_avg, st.down_min, st.down_max)),
        ("Upload médio", span(st.up_avg, st.up_min, st.up_max)),
        ("Latência média no teste", fmt_ms(st.ping_avg)),
    ]
    if st.loaded_ping_avg is not None:
        rows.append(("Latência média sob carga (Bufferbloat)", fmt_ms(st.loaded_ping_avg)))
    if st.failed:
        rows.append(("Testes com falha", str(st.failed)))
    return rows