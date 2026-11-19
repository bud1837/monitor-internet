"""Gera dados sintéticos realistas para testes e demonstração."""

import math
import random

from netmonitor.db import Database, SampleRow, WifiRow


def fill(db: Database, start: float, hours: float = 6.0, interval: float = 1.0, seed: int = 7,
         wifi: bool = True) -> dict:
    """Preenche o banco com `hours` horas de medições terminando em start + hours*3600."""
    rnd = random.Random(seed)
    n = int(hours * 3600 / interval)
    end = start + n * interval
    # três quedas: operadora, rede local e Wi-Fi
    outages = [
        (start + n * interval * 0.22, 95.0, "isp"),
        (start + n * interval * 0.55, 18.0, "local"),
        (start + n * interval * 0.81, 240.0, "wifi"),
    ]
    rows, prev = [], None
    for i in range(n):
        ts = start + i * interval
        out = next((o for o in outages if o[0] <= ts < o[0] + o[1]), None)
        wave = 6.0 * math.sin(i * interval / 900.0)
        spike = 60.0 * rnd.random() if rnd.random() < 0.004 else 0.0
        if out:
            gw_down = out[2] in ("local", "wifi")
            rows.append(SampleRow(ts, False, None, 2, 0, None if gw_down else 1.5,
                                  not gw_down, interval, None))
            prev = None
        else:
            lost = 1 if rnd.random() < 0.006 else 0
            lat = 18.0 + wave + rnd.gauss(0, 1.5) + spike
            jit = abs(lat - prev) if prev is not None else None
            rows.append(SampleRow(ts, True, lat, 2, 2 - lost, 1.5 + abs(rnd.gauss(0, 0.4)), True,
                                  interval, jit))
            prev = lat
        if len(rows) >= 20000:
            db.add_samples(rows)
            rows = []
    db.add_samples(rows)
    for o_start, dur, cause in outages:
        oid = db.open_outage(o_start, cause)
        db.close_outage(oid, o_start + dur, cause)

    if wifi:
        wrows = []
        wifi_out = outages[2]
        roam_at = start + n * interval * 0.4
        for i in range(int(hours * 3600)):
            ts = start + i + 0.37
            if wifi_out[0] <= ts < wifi_out[0] + wifi_out[1]:
                wrows.append(WifiRow(ts, False, None, None, None, None, None, None, None, None,
                                     None))
                continue
            second_ap = ts >= roam_at
            rssi = round((-71 if second_ap else -56) + 5 * math.sin(i / 700.0) + rnd.gauss(0, 1.5))
            rate = 400.0 if second_ap else 866.0
            wrows.append(WifiRow(
                ts, True, "Casa 5G", "c4:16:88:23:59:6a" if second_ap else "c4:16:88:23:59:5c",
                float(rssi), float(max(0, min(100, 2 * (rssi + 100)))), rate,
                rate * 1.3, 44 if second_ap else 149, "5 GHz", "Wi-Fi 6 (802.11ax)"))
            if len(wrows) >= 20000:
                db.add_wifi_samples(wrows)
                wrows = []
        db.add_wifi_samples(wrows)
        db.add_wifi_event(roam_at, "roam", "Casa 5G: c4:16:88:23:59:5c → c4:16:88:23:59:6a")
        db.add_wifi_event(wifi_out[0], "disconnected", "Casa 5G")
        db.add_wifi_event(wifi_out[0] + wifi_out[1], "connected", "Casa 5G (c4:16:88:23:59:6a)")
    return {"start": start, "end": end, "n": n, "outages": outages}
