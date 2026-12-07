from __future__ import annotations

from typing import NamedTuple


class PingUnavailable(Exception):
    """O método de ping não pode ser usado neste sistema."""


IP_STATUS_NAMES = {
    "11001": "BUF_TOO_SMALL", "11002": "DEST_NET_UNREACHABLE", "11003": "DEST_HOST_UNREACHABLE",
    "11004": "DEST_PROT_UNREACHABLE", "11005": "DEST_PORT_UNREACHABLE", "11006": "NO_RESOURCES",
    "11007": "BAD_OPTION", "11008": "HW_ERROR", "11009": "PACKET_TOO_BIG",
    "11010": "REQ_TIMED_OUT", "11011": "BAD_REQ", "11012": "BAD_ROUTE",
    "11013": "TTL_EXPIRED_TRANSIT", "11014": "TTL_EXPIRED_REASSEM", "11050": "GENERAL_FAILURE",
}


class PingReply(NamedTuple):
    """Resultado de um ping: latência (None se não houve resposta) e um código sem espaços.

    O código é "OK" quando respondeu; senão o código do sistema (por exemplo 11010 no Windows,
    "tempo esgotado") ou um nome curto (TIMEOUT, REFUSED, NORESOLVE...).
    """

    rtt: float | None
    code: str


class Pinger:
    """Interface de um método de ping. Deve ser seguro para uso por várias threads."""

    name = "?"

    def ping(self, ip: str, timeout: float) -> float | None:
        """Envia um ping e devolve a latência em ms, ou None se não houve resposta."""
        raise NotImplementedError

    def ping_ex(self, ip: str, timeout: float) -> PingReply:
        """Como ping(), mas também devolve o código da resposta."""
        rtt = self.ping(ip, timeout)
        return PingReply(rtt, "OK" if rtt is not None else "TIMEOUT")

    def ping_ttl(self, ip: str, timeout: float, ttl: int) -> tuple[str | None, str]:
        """Envia um ping com TTL limitado. Retorna (ip_que_respondeu, código)."""
        return None, "UNSUPPORTED"

    def close(self) -> None:
        pass
