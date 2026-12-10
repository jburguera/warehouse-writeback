import csv
import json
from pathlib import Path

import pytest

DATA = Path(__file__).resolve().parents[1] / "data"


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


@pytest.fixture(scope="session")
def golden():
    return read_csv(DATA / "golden" / "golden_person.csv")


@pytest.fixture(scope="session")
def truth():
    return read_csv(DATA / "truth" / "expected_outcomes.csv")


@pytest.fixture(scope="session")
def exports():
    return {s: {r["id"]: r for r in read_csv(DATA / "exports" / f"{s}_export.csv")}
            for s in ("erp", "webshop")}


@pytest.fixture(scope="session")
def live():
    return {s: json.loads((DATA / "targets" / f"{s}_live.json").read_text("utf-8"))
            for s in ("erp", "webshop")}
