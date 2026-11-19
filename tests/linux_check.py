"""Verificação do código específico de Linux, usando só a biblioteca padrão do Python.

Uso (no Linux, na pasta do projeto):  python3 tests/linux_check.py
"""

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from netmonitor import autostart  # noqa: E402
from netmonitor.gateway import default_gateway  # noqa: E402
from netmonitor.ping import create_pinger, resolve_ipv4  # noqa: E402
from netmonitor.ping.tcp import TcpPinger  # noqa: E402
from netmonitor.wifi import create_wifi_reader  # noqa: E402
from netmonitor.wifi.linux import find_wireless_interfaces  # noqa: E402

assert sys.platform.startswith("linux"), "este script é para Linux"
problems = []


def check(label, ok, detail=""):
    print(("OK   " if ok else "FALHA") + f" {label} {detail}")
    if not ok:
        problems.append(label)


p = create_pinger("icmp")
check("ICMP sem root disponível", p.name == "icmp")
gw = default_gateway()
check("gateway padrão detectado", bool(gw), str(gw))
for ip in ("1.1.1.1", "8.8.8.8"):
    r = [p.ping(ip, 1.0) for _ in range(5)]
    got = [x for x in r if x is not None]
    check(f"ping {ip}", len(got) >= 3, str([None if x is None else round(x, 2) for x in r]))
if gw:
    # Informativo: há roteadores (e o gateway virtual do WSL) que não respondem a ping.
    r = [p.ping(gw, 0.5) for _ in range(3)]
    print(f"     ping no roteador {gw}: {[None if x is None else round(x, 2) for x in r]}")
t0 = time.perf_counter()
check("ping sem resposta respeita o tempo limite", p.ping("192.0.2.1", 0.5) is None
      and 0.4 < time.perf_counter() - t0 < 1.0, f"{time.perf_counter() - t0:.2f}s")

# vários pings ao mesmo tempo, de threads diferentes, sem trocar as respostas
results, lock = [], threading.Lock()


def worker(ip):
    for _ in range(10):
        r = p.ping(ip, 1.0)
        with lock:
            results.append((ip, r))


threads = [threading.Thread(target=worker, args=(ip,)) for ip in ("1.1.1.1", "8.8.8.8") * 4]
[t.start() for t in threads]
[t.join() for t in threads]
ok = sum(1 for _, r in results if r is not None)
check("80 pings simultâneos em 8 threads", ok >= 70, f"{ok}/80 respondidos")
p.close()

check("TCP 1.1.1.1:443", TcpPinger().ping("1.1.1.1", 2.0) is not None)
check("resolução de nome", resolve_ipv4("one.one.one.one") is not None)

ifaces = find_wireless_interfaces()
try:
    info = create_wifi_reader().read()
    check("leitura do Wi-Fi sem erro", True,
          f"interfaces={ifaces} leitura={info if info else 'sem adaptador Wi-Fi'}")
except Exception as e:  # sem iw/nmcli, por exemplo
    check("leitura do Wi-Fi sem erro", bool(ifaces), f"{type(e).__name__}: {e}")

with tempfile.TemporaryDirectory() as d:
    os.environ["XDG_CONFIG_HOME"] = d
    check("autostart desligado no início", autostart.is_enabled() is False)
    autostart.set_enabled(True)
    f = Path(d) / "autostart" / "monitor-internet.desktop"
    check("autostart cria o arquivo .desktop", f.exists() and autostart.is_enabled(),
          f.read_text().splitlines()[4] if f.exists() else "")
    autostart.set_enabled(False)
    check("autostart remove o arquivo", not f.exists() and not autostart.is_enabled())

print("\nTudo certo." if not problems else f"\nProblemas: {problems}")
sys.exit(1 if problems else 0)
