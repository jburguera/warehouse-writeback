"""The figures in both READMEs are the ones in docs/results.md."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BLOCK = re.compile(r"<!-- results:start -->\n(.*?)\n<!-- results:end -->", re.S)


def figure_rows(path: Path) -> list[str]:
    block = BLOCK.search(path.read_text("utf-8")).group(1)
    return block.split("\n")[2:]   # without header and rule


def test_readme_figures_come_from_results():
    rows = figure_rows(ROOT / "docs" / "results.md")
    assert len(rows) == 18
    assert figure_rows(ROOT / "README.md") == rows
    assert figure_rows(ROOT / "README.en.md") == rows
