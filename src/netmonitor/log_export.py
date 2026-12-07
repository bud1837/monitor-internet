"""Log técnico de todos os testes feitos: cada ping (alvo, resultado e código), quedas, eventos
de Wi-Fi e testes de velocidade (requisições e códigos HTTP), em ordem cronológica."""

from __future__ import annotations

import heapq
import sys
import textwrap
from datetime import datetime
from typing import Iterator

from . import APP_NAME
from .config import Settings
from .db import Database
from .fmt import fmt_dt, fmt_duration
from .monitor import cause_label
from .ping.base import IP_STATUS_NAMES
from .wifi_monitor import wifi_event_label

WRAP = 125

SYSTEM_KINDS = {
    "monitor_start": "Monitoramento iniciado",
    "monitor_stop": "Monitoramento parado",
    "gateway": "Roteador",
    "dns": "Resolução de nome (DNS)",
    "dns_health": "Saúde do DNS",
    "captive_portal": "Portal cativo",
    "ipv6": "Conectividade IPv6",
    "ttl_probe": "Diagnóstico de saltos (TTL)",
    "tcp_confirm": "Confirmação por TCP",
}


def _ts(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _code_text(code: str) -> str:
    name = IP_STATUS_NAMES.get(code)
    return f"{code} {name}" if name else code


def _target_text(token: str) -> str:
    """'*1.2.3.4=5.1' -> 'roteador 1.2.3.4 5.1 ms'; '8.8.8.8!11010' -> '8.8.8.8 FALHOU(11010 ...)'."""
    gw = token.startswith("*")
    token = token.lstrip("*")
    if "!" in token:
        ip, code = token.split("!", 1)
        body = f"{ip} FALHOU({_code_text(code)})"
    elif "=" in token:
        ip, rtt = token.split("=", 1)
        body = f"{ip} {rtt} ms"
    else:
        body = token
    return ("roteador " if gw else "") + body


def _sample_line(row, include_ok: bool) -> str | None:
    ts, online, lat, sent, recv, gw_lat, gw_ok, detail = row
    failed = recv < sent or gw_ok == 0
    if not failed and not include_ok:
        return None
    if detail:
        body = " | ".join(_target_text(t) for t in detail.split())
    else:
        body = f"enviados={sent} recebidos={recv}" + (
            f" latência média={lat:.1f} ms" if lat is not None else "")
    tag = "PING " if not failed else "PING!"
    if failed and recv == 0 and online:
        body += "  [pings bloqueados; internet confirmada por TCP]"
    return f"{tag} {body}"


def _wifi_line(row, include_ok: bool) -> str | None:
    ts, connected, ssid, bssid, rssi, pct, rx, tx, channel, band = row
    if connected and not include_ok:
        return None
    if not connected:
        return "WIFI! desconectado"
    parts = [f"rede={ssid or '?'}", f"ap={bssid or '?'}"]
    if rssi is not None:
        parts.append(f"sinal={rssi:.0f} dBm")
    if pct is not None:
        parts.append(f"({pct:.0f}%)")
    if rx is not None and tx is not None:
        parts.append(f"enlace rx/tx={rx:.0f}/{tx:.0f} Mbps")
    if channel:
        parts.append(f"canal={channel}")
    if band:
        parts.append(f"banda={band}")
    return "WIFI  " + " ".join(parts)


def _speed_lines(row) -> str:
    ts, down, up, ping, error, detail = row[:6]
    loaded = row[6] if len(row) > 6 else None
    head = (f"VELOC teste de velocidade: download={_n(down)} Mbps upload={_n(up)} Mbps "
            f"latência={_n(ping)} ms")
    if loaded is not None:
        head += f" sob_carga={_n(loaded)} ms"
    if error:
        head += f"  ERRO: {error}"
    if detail:
        head += "".join("\n        " + line for line in detail.splitlines())
    return head


def _n(v) -> str:
    return "-" if v is None else f"{v:.1f}"


def _stream(items: Iterator[tuple], source: int, fn) -> Iterator[tuple[float, int, str]]:
    for it in items:
        text = fn(it)
        if text is not None:
            yield it[0], source, text


def iter_log_lines(db: Database, start: float, end: float,
                   include_ok: bool = True) -> Iterator[str]:
    """Linhas do log, em ordem cronológica. Com include_ok=False, só o que deu errado
    ou mudou de estado (pings que falharam, quedas, eventos, testes de velocidade)."""
    streams: list[Iterator[tuple[float, int, str]]] = [
        _stream(db.iter_samples_raw(start, end), 0, lambda r: _sample_line(r, include_ok)),
        _stream(db.iter_wifi_raw(start, end), 1, lambda r: _wifi_line(r, include_ok)),
        _stream(db.iter_logs(start, end), 2,
                lambda r: f"SIST  {SYSTEM_KINDS.get(r[1], r[1])}" + (f": {r[2]}" if r[2] else "")),
    ]
    events: list[tuple[float, int, str]] = []
    for o in db.outages(start, end):
        if start <= o.start_ts < end:
            events.append((o.start_ts, 3, f"QUEDA! início da queda — causa provável: "
                                          f"{cause_label(o.cause)}"))
        if o.end_ts is not None and start <= o.end_ts < end:
            events.append((o.end_ts, 3, f"QUEDA  fim da queda — duração "
                                        f"{fmt_duration(o.end_ts - o.start_ts)}"))
    for e in db.wifi_events(start, end):
        events.append((e.ts, 4, f"WIFI! {wifi_event_label(e.kind)}"
                                + (f": {e.detail}" if e.detail else "")))
    for r in db.speedtests(start, end):
        events.append((r.ts, 5, _speed_lines(tuple(r))))
    events.sort(key=lambda x: x[0])
    streams.append(iter(events))
    for ts, _src, text in heapq.merge(*streams, key=lambda x: (x[0], x[1])):
        yield f"{_ts(ts)}  {text}"


def header_lines(settings: Settings | None, start: float, end: float,
                 include_ok: bool) -> list[str]:
    win = sys.platform.startswith("win")
    lines = [
        f"{APP_NAME} — log técnico dos testes",
        f"Período: {fmt_dt(start)} a {fmt_dt(end)}",
        "Conteúdo: " + ("todos os testes, inclusive os bem-sucedidos"
                        if include_ok else "testes com falha, quedas, eventos e testes de "
                                           "velocidade (os pings bem-sucedidos foram omitidos)"),
    ]
    if settings is not None:
        method = {"auto": "automático (ICMP; TCP se o ICMP não estiver disponível)",
                  "icmp": "ICMP (ping)", "tcp": "conexão TCP"}.get(settings.ping_method,
                                                                    settings.ping_method)
        lines += [
            f"Método de ping: {method}; intervalo {settings.interval_s:g} s; "
            f"tempo limite {settings.timeout_s:g} s",
            f"Alvos: {', '.join(settings.targets)}"
            + ("; roteador padrão monitorado" if settings.monitor_gateway else ""),
            f"Queda registrada quando nenhum alvo responde por {settings.outage_threshold_s:g} s "
            "e a conexão TCP (portas 443 e 53) também falha.",
        ]
    ping_cmd = (f"ping -n 1 -w {int((settings.timeout_s if settings else 2) * 1000)} <ip>"
                if win else f"ping -c 1 -W {max(1, int(settings.timeout_s if settings else 2))} <ip>")
    lines += [
        "",
        "Comandos equivalentes para repetir os testes à mão:",
        f"  ping:          {ping_cmd}",
        "  latência HTTP: curl -s -o /dev/null -w \"%{time_total}\" "
        "\"https://speed.cloudflare.com/__down?bytes=0\"",
        "  download:      curl -s -o /dev/null -w \"%{speed_download}\" "
        "\"https://speed.cloudflare.com/__down?bytes=25000000\"",
        "  upload:        curl -s -o /dev/null -w \"%{speed_upload}\" --data-binary @arquivo "
        "\"https://speed.cloudflare.com/__up\"",
        "",
        "Legenda: linhas em vermelho = testes que deram errado (PING!, QUEDA!, WIFI!, falha no "
        "teste de velocidade). Em cada alvo, "
        "'<ip> X ms' é a latência;",
        "'FALHOU(código)' traz o código do sistema (Windows: 11010 REQ_TIMED_OUT = sem resposta "
        "no tempo limite;",
        "11003 DEST_HOST_UNREACHABLE = destino inalcançável; 11050 GENERAL_FAILURE = falha "
        "geral; TIMEOUT / TCP_TIMEOUT / NORESOLVE = sem resposta / sem conexão / nome não "
        "resolvido).",
    ]
    return lines


def is_failure(line: str) -> bool:
    """Linha do log que representa um teste com falha (marcada em vermelho no PDF)."""
    body = line[25:].lstrip()  # depois de "AAAA-MM-DD HH:MM:SS.mmm"
    if body.startswith(("PING!", "QUEDA!", "WIFI!")):
        return True
    return body.startswith("VELOC") and ("ERRO:" in body or "FALHOU" in body)


def wrap_line(line: str) -> list[str]:
    """Quebra linhas longas mantendo o recuo (para o PDF em fonte monoespaçada)."""
    out: list[str] = []
    for part in line.split("\n"):
        indent = len(part) - len(part.lstrip(" "))
        out.extend(textwrap.wrap(part, WRAP, subsequent_indent=" " * (indent + 4),
                                 drop_whitespace=False, break_long_words=True) or [""])
    return out


def write_log_file(db: Database, path: str, start: float, end: float,
                   settings: Settings | None = None) -> int:
    """Grava o log completo (todos os testes) em texto. Devolve o número de linhas de log."""
    n = 0
    tmp = path + ".parcial"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for line in header_lines(settings, start, end, True):
            f.write(line + "\n")
        f.write("\n" + "-" * 100 + "\n")
        for line in iter_log_lines(db, start, end, True):
            f.write(line + "\n")
            n += 1
    import os
    os.replace(tmp, path)
    return n
