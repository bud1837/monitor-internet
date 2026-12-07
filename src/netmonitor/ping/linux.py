"""Ping ICMP no Linux usando socket ICMP não privilegiado (SOCK_DGRAM).

Funciona sem root quando net.ipv4.ping_group_range inclui o grupo do usuário,
que é o padrão nas distribuições atuais.
"""

from __future__ import annotations

import itertools
import select
import socket
import struct
import threading
import time

from .base import Pinger, PingReply, PingUnavailable

ICMP_ECHO_REQUEST = 8
ICMP_ECHO_REPLY = 0
_PAYLOAD = b"netmonitor-ping-payload-32bytes!"


def _checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\x00"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return ~total & 0xFFFF


def _packet(seq: int) -> bytes:
    header = struct.pack("!BBHHH", ICMP_ECHO_REQUEST, 0, 0, 0, seq)
    csum = _checksum(header + _PAYLOAD)
    return struct.pack("!BBHHH", ICMP_ECHO_REQUEST, 0, csum, 0, seq) + _PAYLOAD


class LinuxIcmpPinger(Pinger):
    name = "icmp"

    def __init__(self) -> None:
        self._local = threading.local()
        self._socks: list[socket.socket] = []
        self._lock = threading.Lock()
        self._seq = itertools.count(1)
        self._closed = False
        self._sock()  # valida a permissão já na criação

    def _sock(self) -> socket.socket:
        s = getattr(self._local, "sock", None)
        if s is None:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
            except (OSError, AttributeError) as e:
                raise PingUnavailable(
                    "ICMP sem privilégio indisponível (verifique net.ipv4.ping_group_range): "
                    f"{e}"
                ) from e
            s.setblocking(False)
            self._local.sock = s
            with self._lock:
                self._socks.append(s)
        return s

    def ping(self, ip: str, timeout: float) -> float | None:
        return self.ping_ex(ip, timeout).rtt

    def ping_ex(self, ip: str, timeout: float) -> PingReply:
        if self._closed:
            return PingReply(None, "CLOSED")
        s = self._sock()
        seq = next(self._seq) & 0xFFFF
        # Descarta respostas atrasadas de pings anteriores desta thread.
        while True:
            try:
                s.recvfrom(1024)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                break
        t0 = time.perf_counter()
        try:
            s.sendto(_packet(seq), (ip, 0))
        except OSError as e:
            return PingReply(None, f"SEND_ERRNO_{e.errno}")
        deadline = t0 + timeout
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return PingReply(None, "TIMEOUT")
            try:
                ready, _, _ = select.select([s], [], [], remaining)
            except (OSError, ValueError):
                return PingReply(None, "SELECT_ERROR")
            if not ready:
                return PingReply(None, "TIMEOUT")
            t1 = time.perf_counter()
            try:
                data, addr = s.recvfrom(1024)
            except (BlockingIOError, InterruptedError):
                continue
            except OSError as e:
                return PingReply(None, f"RECV_ERRNO_{e.errno}")
            if len(data) < 8 or addr[0] != ip:
                continue
            icmp_type, _code, _csum, _ident, rseq = struct.unpack("!BBHHH", data[:8])
            if icmp_type == ICMP_ECHO_REPLY and rseq == seq:
                return PingReply(max((t1 - t0) * 1000.0, 0.01), "OK")

    def ping_ttl(self, ip: str, timeout: float, ttl: int) -> tuple[str | None, str]:
        if self._closed:
            return None, "CLOSED"
        s = self._sock()
        seq = next(self._seq) & 0xFFFF
        try:
            old_ttl = s.getsockopt(socket.IPPROTO_IP, socket.IP_TTL)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, max(1, min(255, ttl)))
        except OSError:
            return None, "TTL_UNSUPPORTED"
        try:
            s.sendto(_packet(seq), (ip, 0))
            ready, _, _ = select.select([s], [], [], timeout)
            if not ready:
                return None, "TIMEOUT"
            data, addr = s.recvfrom(1024)
            if len(data) >= 1:
                icmp_type = data[0]
                if icmp_type == ICMP_ECHO_REPLY:
                    return addr[0], "OK"
                if icmp_type == 11:
                    return addr[0], "TTL_EXPIRED"
                return addr[0], f"ICMP_{icmp_type}"
            return addr[0], "OK"
        except OSError as e:
            return None, f"ERRNO_{e.errno}"
        finally:
            try:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, old_ttl)
            except OSError:
                pass

    def close(self) -> None:
        self._closed = True
        with self._lock:
            socks, self._socks = self._socks, []
        for s in socks:
            try:
                s.close()
            except OSError:
                pass


class LinuxIcmp6Pinger(Pinger):
    """Ping ICMPv6 no Linux usando socket ICMPV6 não privilegiado (SOCK_DGRAM)."""

    name = "icmp6"

    def __init__(self) -> None:
        self._local = threading.local()
        self._socks: list[socket.socket] = []
        self._lock = threading.Lock()
        self._seq = itertools.count(1)
        self._closed = False
        self._sock()

    def _sock(self) -> socket.socket:
        s = getattr(self._local, "sock", None)
        if s is None:
            try:
                s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM, socket.IPPROTO_ICMPV6)
            except (OSError, AttributeError) as e:
                raise PingUnavailable(f"ICMPv6 indisponível: {e}") from e
            s.setblocking(False)
            self._local.sock = s
            with self._lock:
                self._socks.append(s)
        return s

    def ping(self, ip: str, timeout: float) -> float | None:
        return self.ping_ex(ip, timeout).rtt

    def ping_ex(self, ip: str, timeout: float) -> PingReply:
        if self._closed:
            return PingReply(None, "CLOSED")
        s = self._sock()
        seq = next(self._seq) & 0xFFFF
        while True:
            try:
                s.recvfrom(1024)
            except OSError:
                break
        t0 = time.perf_counter()
        pkt = struct.pack("!BBHHH", 128, 0, 0, 0, seq) + _PAYLOAD
        try:
            s.sendto(pkt, (ip, 0, 0, 0))
        except OSError as e:
            return PingReply(None, f"SEND_ERRNO_{e.errno}")
        deadline = t0 + timeout
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return PingReply(None, "TIMEOUT")
            try:
                ready, _, _ = select.select([s], [], [], remaining)
            except (OSError, ValueError):
                return PingReply(None, "SELECT_ERROR")
            if not ready:
                return PingReply(None, "TIMEOUT")
            t1 = time.perf_counter()
            try:
                data, _addr = s.recvfrom(1024)
            except (BlockingIOError, InterruptedError):
                continue
            except OSError as e:
                return PingReply(None, f"RECV_ERRNO_{e.errno}")
            if len(data) < 8:
                continue
            icmp_type, _code, _csum, _ident, rseq = struct.unpack("!BBHHH", data[:8])
            if icmp_type == 129 and rseq == seq:
                return PingReply(max((t1 - t0) * 1000.0, 0.01), "OK")

    def close(self) -> None:
        self._closed = True
        with self._lock:
            socks, self._socks = self._socks, []
        for s in socks:
            try:
                s.close()
            except OSError:
                pass
