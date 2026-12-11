"""Write docs/results.md from the working database, then copy its figures
table into README.md and README.en.md. No figure is typed by hand.

Run after `make demo`:  python -m scripts.write_results --db build/writeback.duckdb
"""

import argparse
import csv
import re
from pathlib import Path

import duckdb

from writeback.audit import first_broken, read_chain
from writeback.report import compute_figures

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = ROOT / "tests" / "expected_figures.csv"
START, END = "<!-- results:start -->", "<!-- results:end -->"
BLOCK = re.compile(re.escape(START) + r"\n(.*?)\n" + re.escape(END), re.S)

HEADERS = {
    "es": "| Cifra | Facturación | Tienda | Total | Cuadra |",
    "en": "| Figure | Billing | Webshop | Total | As expected |",
}


def matches(value, want: str) -> bool:
    if want.startswith("<="):
        return value is not None and value <= int(want[2:])
    return value == (None if want == "" else int(want))


def figures_rows(figures: list[dict]) -> list[str]:
    with EXPECTED.open(encoding="utf-8", newline="") as f:
        expected = {r["figure"]: r for r in csv.DictReader(f)}

    def cell(v):
        return "—" if v is None else str(v)

    lines = []
    for r in figures:
        exp = expected[r["figure"]]
        ok = all(matches(r[c], exp[c]) for c in ("erp", "webshop", "total"))
        lines.append(f"| `{r['figure']}` | {cell(r['erp'])} | {cell(r['webshop'])} "
                     f"| {cell(r['total'])} | {'✓' if ok else '✗'} |")
    return lines


def table(header: str, rows: list[str]) -> str:
    n = header.count("|") - 1
    return "\n".join([header, "|" + "---|" * n, *rows])


def results_md(con) -> str:
    rows = figures_rows(compute_figures(con))
    status = con.execute(
        "SELECT status, coalesce(last_error, '') AS reason, "
        "count(*) FILTER (WHERE target_system = 'erp'), "
        "count(*) FILTER (WHERE target_system = 'webshop'), count(*) "
        "FROM outbox GROUP BY ALL ORDER BY status, reason").fetchall()
    actions = con.execute(
        "SELECT action, outcome, "
        "count(*) FILTER (WHERE target_system = 'erp'), "
        "count(*) FILTER (WHERE target_system = 'webshop'), count(*) "
        "FROM audit_log GROUP BY ALL ORDER BY action, outcome").fetchall()
    chain = read_chain(con)
    broken = first_broken(chain)
    verdict = (f"la cadena de {len(chain)} filas está intacta" if broken is None
               else f"la cadena está rota en `audit_seq={broken}`")

    return "\n".join([
        "# Resultados",
        "",
        "> Fichero generado por `scripts/write_results.py` a partir de "
        "`build/writeback.duckdb` tras `make demo`. No se edita a mano: "
        "`make all` lo vuelve a escribir.",
        "",
        "Datos sintéticos (semilla 20261203) y APIs simuladas. "
        "*Facturación* es el sistema `erp` y *Tienda* el sistema `webshop`.",
        "",
        "## Cifras",
        "",
        "La columna *Cuadra* compara cada cifra con `tests/expected_figures.csv`.",
        "",
        START,
        table(HEADERS["es"], rows),
        END,
        "",
        "## Estado final de cada cambio en la cola",
        "",
        table("| Estado | Motivo | Facturación | Tienda | Total |",
              [f"| `{s}` | {f'`{r}`' if r else '—'} | {a} | {b} | {t} |"
               for s, r, a, b, t in status]),
        "",
        "## Registro de auditoría",
        "",
        table("| Acción | Resultado | Facturación | Tienda | Total |",
              [f"| `{a}` | `{o}` | {x} | {y} | {t} |" for a, o, x, y, t in actions]),
        "",
        f"Comprobación de la cadena (`writeback verify-audit`): {verdict}.",
        "",
    ])


def copy_into_readme(path: Path, rows_block: str, lang: str) -> None:
    rows = rows_block.split("\n")[2:]  # drop the Spanish header and rule
    text = path.read_text("utf-8")
    new = BLOCK.sub(lambda _: f"{START}\n{table(HEADERS[lang], rows)}\n{END}",
                    text, count=1)
    if new == text and START not in text:
        raise SystemExit(f"{path}: results markers not found")
    path.write_text(new, "utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=ROOT / "build" / "writeback.duckdb")
    args = parser.parse_args()
    # Not read-only: compute_figures creates any table a partial run lacks.
    with duckdb.connect(str(args.db)) as con:
        text = results_md(con)
    out = ROOT / "docs" / "results.md"
    out.write_text(text, "utf-8")
    block = BLOCK.search(text).group(1)
    copy_into_readme(ROOT / "README.md", block, "es")
    copy_into_readme(ROOT / "README.en.md", block, "en")
    print(f"wrote {out.relative_to(ROOT)} and the figures in both READMEs")


if __name__ == "__main__":
    main()
