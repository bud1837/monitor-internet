"""Gera um banco de demonstração e exporta Excel e PDF de exemplo.

Uso: python tests/make_demo.py <pasta de saída> [horas]
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import sample_data  # noqa: E402
from netmonitor.config import Settings  # noqa: E402
from netmonitor.db import Database  # noqa: E402
from netmonitor.export_excel import export_excel  # noqa: E402
from netmonitor.export_pdf import PdfOptions, export_pdf  # noqa: E402


def main() -> None:
    out = Path(sys.argv[1])
    hours = float(sys.argv[2]) if len(sys.argv) > 2 else 6.0
    out.mkdir(parents=True, exist_ok=True)
    dbfile = out / "dados.db"
    for f in out.glob("dados.db*"):
        f.unlink()
    db = Database(dbfile)
    end = int(time.time() // 60) * 60
    start = end - hours * 3600
    t0 = time.perf_counter()
    info = sample_data.fill(db, start, hours=hours, interval=1.0)
    print(f"banco: {info['n']} amostras em {time.perf_counter() - t0:.1f}s")
    t0 = time.perf_counter()
    r = export_excel(db, str(out / "demo.xlsx"), start, end, level="second", settings=Settings())
    print(f"excel: {r} em {time.perf_counter() - t0:.1f}s")
    t0 = time.perf_counter()
    r = export_pdf(db, str(out / "demo.pdf"), start, end, PdfOptions(), Settings())
    print(f"pdf: {r} em {time.perf_counter() - t0:.1f}s")
    db.close()


if __name__ == "__main__":
    main()
