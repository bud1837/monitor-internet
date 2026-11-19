"""Ping ICMP no Windows via IcmpSendEcho (iphlpapi), sem exigir administrador."""

from __future__ import annotations

import ctypes
import logging
import socket
import struct
import threading
import time
from ctypes import wintypes

from .base import Pinger, PingReply, PingUnavailable

log = logging.getLogger(__name__)

IP_SUCCESS = 0
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _IP_OPTION_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("Ttl", ctypes.c_ubyte),
        ("Tos", ctypes.c_ubyte),
        ("Flags", ctypes.c_ubyte),
        ("OptionsSize", ctypes.c_ubyte),
        ("OptionsData", ctypes.c_void_p),
    ]


class _ICMP_ECHO_REPLY(ctypes.Structure):
    _fields_ = [
        ("Address", wintypes.DWORD),
        ("Status", wintypes.ULONG),
        ("RoundTripTime", wintypes.ULONG),
        ("DataSize", wintypes.USHORT),
        ("Reserved", wintypes.USHORT),
        ("Data", ctypes.c_void_p),
        ("Options", _IP_OPTION_INFORMATION),
    ]


_PAYLOAD = b"netmonitor-ping-payload-32bytes!"
_REPLY_SIZE = ctypes.sizeof(_ICMP_ECHO_REPLY) + len(_PAYLOAD) + 8 + 64


class WindowsIcmpPinger(Pinger):
    name = "icmp"

    def __init__(self) -> None:
        try:
            self._lib = ctypes.WinDLL("iphlpapi", use_last_error=True)
        except OSError as e:  # pragma: no cover - só em sistemas sem iphlpapi
            raise PingUnavailable(str(e)) from e
        self._lib.IcmpCreateFile.restype = wintypes.HANDLE
        self._lib.IcmpCreateFile.argtypes = []
        self._lib.IcmpCloseHandle.restype = wintypes.BOOL
        self._lib.IcmpCloseHandle.argtypes = [wintypes.HANDLE]
        self._lib.IcmpSendEcho.restype = wintypes.DWORD
        self._lib.IcmpSendEcho.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_char_p, wintypes.WORD,
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
        ]
        self._local = threading.local()
        self._handles: list[int] = []
        self._lock = threading.Lock()
        self._closed = False
        # Valida já na criação que o ICMP pode ser usado.
        self._handle()

    def _handle(self) -> int:
        h = getattr(self._local, "handle", None)
        if h is None:
            h = self._lib.IcmpCreateFile()
            if not h or h == INVALID_HANDLE_VALUE:
                raise PingUnavailable(f"IcmpCreateFile falhou (erro {ctypes.get_last_error()})")
            self._local.handle = h
            self._local.buf = ctypes.create_string_buffer(_REPLY_SIZE)
            with self._lock:
                self._handles.append(h)
        return h

    def ping(self, ip: str, timeout: float) -> float | None:
        return self.ping_ex(ip, timeout).rtt

    def ping_ex(self, ip: str, timeout: float) -> PingReply:
        if self._closed:
            return PingReply(None, "CLOSED")
        handle = self._handle()
        buf = self._local.buf
        # IPAddr é o endereço em ordem de rede guardado num DWORD.
        addr = struct.unpack("<I", socket.inet_aton(ip))[0]
        timeout_ms = max(1, int(timeout * 1000))
        t0 = time.perf_counter()
        n = self._lib.IcmpSendEcho(
            handle, addr, _PAYLOAD, len(_PAYLOAD), None, buf, _REPLY_SIZE, timeout_ms
        )
        elapsed = (time.perf_counter() - t0) * 1000.0
        error = ctypes.get_last_error() if n == 0 else 0
        if n == 0:
            if log.isEnabledFor(logging.DEBUG):
                log.debug("ping %s sem resposta (erro %s, %.0f ms)", ip, error, elapsed)
            return PingReply(None, str(error or 11010))
        reply = _ICMP_ECHO_REPLY.from_buffer(buf)
        if reply.Status != IP_SUCCESS or reply.Address != addr:
            if log.isEnabledFor(logging.DEBUG):
                log.debug("ping %s recusado (status %s, %.0f ms)", ip, reply.Status, elapsed)
            return PingReply(None, str(reply.Status) if reply.Status != IP_SUCCESS
                             else "ADDR_MISMATCH")
        # O sistema informa o tempo em ms inteiros; o relógio de alta resolução dá as
        # frações, mas pode ser inflado por atraso de agendamento da thread. Usamos
        # a medição fina limitada à faixa compatível com o valor do sistema.
        rtt = float(reply.RoundTripTime)
        return PingReply(min(max(elapsed, rtt - 1.0, 0.01), rtt + 1.0), "OK")

    def close(self) -> None:
        self._closed = True
        with self._lock:
            handles, self._handles = self._handles, []
        for h in handles:
            try:
                self._lib.IcmpCloseHandle(h)
            except OSError:
                pass
