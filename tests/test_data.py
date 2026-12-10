"""The generated data matches the scenario table (SPEC 5.3) and value rules."""

import json
import re
from collections import Counter

import pytest

from generator.build import generate
from tests.conftest import DATA
from writeback.targets import TARGETS, export_column, from_record

# Written independently from the generator: SPEC 5.3, (erp, webshop).
SCENARIOS = {
    "D0": (300, 310), "D1": (40, 40), "D2": (30, 30), "D3": (20, 20),
    "D4": (15, 15), "D5": (10, 0), "D6": (5, 5), "F1": (5, 5), "F2": (5, 5),
    "F3": (3, 3), "F4": (2, 2), "C1": (5, 5),
}
DIFFERING = {  # golden fields that differ between golden and export
    "D0": set(), "D1": {"email"}, "D2": {"phone"}, "D3": {"family_name"},
    "D4": {"email", "phone", "family_name"}, "D5": {"tax_id"},
    "D6": {"email"}, "F1": {"email"}, "F2": {"email"}, "F3": {"email"},
    "F4": {"email"}, "C1": {"email"},
}
NIF_LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"


def norm(field, value):
    """Minimal normalisation, only to check the generator's intent."""
    if field == "email":
        return value.strip().lower()
    if field == "phone":
        return re.sub(r"\D", "", value)
    return " ".join(value.split())


def valid_nif(value):
    return (re.fullmatch(r"99\d{6}[A-Z]", value) is not None
            and NIF_LETTERS[int(value[:8]) % 23] == value[8])


def test_scenario_counts(truth):
    counts = Counter((r["target_system"], r["scenario"]) for r in truth)
    for code, (erp, shop) in SCENARIOS.items():
        assert counts[("erp", code)] == erp, code
        assert counts[("webshop", code)] == shop, code
    assert sum(1 for r in truth if r["target_system"] == "erp") == 440
    assert sum(1 for r in truth if r["target_system"] == "webshop") == 440


def test_golden_shape_and_ids(golden, truth):
    assert len(golden) == 440
    for col in ("person_id", "email", "tax_id", "erp_contact_id",
                "webshop_account_id"):
        assert len({p[col] for p in golden}) == 440, col
    by_person = {(r["target_system"], r["person_id"]): r["entity_id"] for r in truth}
    for p in golden:
        assert by_person[("erp", p["person_id"])] == p["erp_contact_id"]
        assert by_person[("webshop", p["person_id"])] == p["webshop_account_id"]


def test_value_rules(golden, exports, live):
    emails = [p["email"] for p in golden]
    phones = [p["phone"] for p in golden]
    nifs = [p["tax_id"] for p in golden]
    for system, rows in exports.items():
        spec = TARGETS[system]
        col = {f: export_column(p) for f, p in spec.fields.items()}
        for row in rows.values():
            emails.append(row[col["email"]])
            phones.append(row[col["phone"]])
            if "tax_id" in col:
                nifs.append(row[col["tax_id"]])
        for record in live[system].values():
            values = from_record(spec, record)
            emails.append(values["email"])
            phones.append(values["phone"])
    assert all(norm("email", e).endswith(".example") for e in emails)
    assert all(re.fullmatch(r"0\d{8}", norm("phone", p)) for p in phones)
    assert all(valid_nif(n) for n in nifs)
    assert all(re.fullmatch(r"\d{5}", p["postal_code"]) for p in golden)


def test_export_differs_exactly_as_scenario_says(golden, truth, exports):
    people = {p["person_id"]: p for p in golden}
    for r in truth:
        spec = TARGETS[r["target_system"]]
        row = exports[r["target_system"]][r["entity_id"]]
        person = people[r["person_id"]]
        diff = {f for f, path in spec.fields.items()
                if norm(f, row[export_column(path)]) != norm(f, person[f])}
        assert diff == DIFFERING[r["scenario"]], r


def test_some_d0_differ_only_in_format(golden, truth, exports):
    people = {p["person_id"]: p for p in golden}
    noisy = 0
    for r in truth:
        if r["scenario"] != "D0":
            continue
        spec = TARGETS[r["target_system"]]
        row = exports[r["target_system"]][r["entity_id"]]
        noisy += any(row[export_column(path)] != people[r["person_id"]][f]
                     for f, path in spec.fields.items())
    assert noisy > 0


def test_live_state_versus_export(truth, exports, live):
    for r in truth:
        system, eid, code = r["target_system"], r["entity_id"], r["scenario"]
        spec = TARGETS[system]
        if code == "D6":
            assert eid not in live[system]
            continue
        values = from_record(spec, live[system][eid])
        exported = {f: exports[system][eid][export_column(p)]
                    for f, p in spec.fields.items()}
        if code == "C1":
            assert values["email"] != exported["email"]
            assert {k: v for k, v in values.items() if k != "email"} == \
                   {k: v for k, v in exported.items() if k != "email"}
        else:
            assert values == exported


def test_faults_file_lists_exactly_f1_to_f4(truth):
    for system in ("erp", "webshop"):
        faults = json.loads((DATA / "targets" / f"{system}_faults.json")
                            .read_text("utf-8"))
        expected = {r["entity_id"]: r["scenario"] for r in truth
                    if r["target_system"] == system
                    and r["scenario"] in ("F1", "F2", "F3", "F4")}
        assert faults == expected


@pytest.mark.parametrize("run", ["first", "second"])
def test_generator_is_reproducible(tmp_path, run):
    generate(tmp_path)
    assert (tmp_path / "MANIFEST.sha256").read_bytes() == \
           (DATA / "MANIFEST.sha256").read_bytes()
