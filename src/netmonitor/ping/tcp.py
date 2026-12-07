"""Ping por conexão TCP: mede o tempo do handshake. Usado quando o ICMP não está disponível."""

from __future__ import annotations

import errno
import socket
import time

from .base import Pinger, PingReply

# Portas tentadas em ordem; a primeira que responder passa a ser usada para aquele host.
_PORTS = (443, 53, 80)


class TcpPinger(Pinger):
    name = "tcp"

    def __init__(self) -> None:
        self._port_for: dict[str, int] = {}

    def ping(self, ip: str, timeout: float) -> float | None:
        return self.ping_ex(ip, timeout).rtt

    def ping_ex(self, ip: str, timeout: float) -> PingReply:
        known = self._port_for.get(ip)
        ports = (known,) if known else _PORTS
        deadline = time.perf_counter() + timeout
        for port in ports:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            rtt = self._connect(ip, port, remaining)
            if rtt is not None:
                self._port_for[ip] = port
                return PingReply(rtt, "OK")
        if known:
            # A porta conhecida parou de responder: na próxima tenta todas de novo.
            self._port_for.pop(ip, None)
        return PingReply(None, "TCP_TIMEOUT")

    @staticmethod
    def _connect(ip: str, port: int, timeout: float) -> float | None:
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        s = socket.socket(family, socket.SOCK_STREAM)
        try:
            s.settimeout(timeout)
            t0 = time.perf_counter()
            try:
                addr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
                s.connect(addr)
            except ConnectionRefusedError:
                # Recusa ativa também prova que o host está alcançável.
                return (time.perf_counter() - t0) * 1000.0
            except OSError as e:
                if e.errno == errno.ECONNREFUSED:
                    return (time.perf_counter() - t0) * 1000.0
                return None
            return (time.perf_counter() - t0) * 1000.0
        finally:
            try:
                s.close()
            except OSError:
                pass
