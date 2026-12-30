"""Build data/: golden records, yesterday's exports, live API state,
scripted faults and the expected outcome of every target record.

Everything comes from one seed, and files are written in a fixed format,
so two runs give byte-identical files (checked through MANIFEST.sha256).
"""

import csv
import hashlib
import random
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

from faker import Faker

from writeback.targets import TARGETS, export_column, to_payload, write_json

SEED = 20261203
N_PEOPLE = 440
NOISY_D0 = 30  # D0 records whose export only differs in formatting

# What happens to each record:
#   D0 same values (some only in another format)   D1 old email   D2 old phone
#   D3 old surnames   D4 old surnames, email and phone   D5 tax id differs
#   D6 deleted in the target after the export
#   F1 two 500 errors, then fine   F2 one 429 with Retry-After, then fine
#   F3 always 500   F4 answers 200 but stores nothing
#   C1 someone changed the email by hand after the export
SCENARIO_COUNTS = {
    "erp": {"D0": 300, "D1": 40, "D2": 30, "D3": 20, "D4": 15, "D5": 10,
            "D6": 5, "F1": 5, "F2": 5, "F3": 3, "F4": 2, "C1": 5},
    "webshop": {"D0": 310, "D1": 40, "D2": 30, "D3": 20, "D4": 15, "D5": 0,
                "D6": 5, "F1": 5, "F2": 5, "F3": 3, "F4": 2, "C1": 5},
}

# scenario -> (expected_status, expected_reason, changed_fields, put_attempts)
EXPECTED = {
    "D0": ("no_intent", "", [], 0),
    "D1": ("done", "", ["email"], 1),
    "D2": ("done", "", ["phone"], 1),
    "D3": ("done", "", ["family_name"], 1),
    "D4": ("done", "", ["family_name", "email", "phone"], 1),
    "D5": ("no_intent", "protected_difference", [], 0),
    "D6": ("failed", "not_found", ["email"], 0),
    "F1": ("done", "", ["email"], 3),
    "F2": ("done", "", ["email"], 2),
    "F3": ("failed", "retries_exhausted", ["email"], 5),
    "F4": ("verification_failed", "", ["email"], 1),
    "C1": ("conflict", "", ["email"], 0),
}

GOLDEN_COLUMNS = ["person_id", "given_name", "family_name", "email", "phone",
                  "postal_code", "tax_id", "erp_contact_id",
                  "webshop_account_id", "updated_at"]
GOLDEN_FIELDS = ["given_name", "family_name", "email", "phone",
                 "postal_code", "tax_id"]
NIF_LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"
EMAIL_DOMAINS = ["correo.example", "buzon.example", "mail.example"]


def nif(six_digits: int) -> str:
    number = 99_000_000 + six_digits  # '99' + 6 digits: never a real ID
    return f"{number}{NIF_LETTERS[number % 23]}"


def slug(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore")
    return "".join(c for c in ascii_text.decode().lower() if c.isalnum())


def make_people(fake: Faker, rng: random.Random) -> list[dict]:
    tax_numbers = rng.sample(range(1_000_000), N_PEOPLE)
    erp_ids = [f"CT-{10001 + i}" for i in range(N_PEOPLE)]
    shop_ids = [f"WS-{50001 + i}" for i in range(N_PEOPLE)]
    rng.shuffle(erp_ids)
    rng.shuffle(shop_ids)
    start = datetime(2026, 12, 2, tzinfo=timezone.utc)
    people = []
    for i in range(N_PEOPLE):
        given = fake.first_name()
        family = f"{fake.last_name()} {fake.last_name()}"
        local = f"{slug(given.split()[0])}.{slug(family.split()[0])}.{i + 1:04d}"
        updated = start + timedelta(seconds=rng.randrange(86_400))
        people.append({
            "person_id": f"P-{i + 1:04d}",
            "given_name": given,
            "family_name": family,
            "email": f"{local}@{rng.choice(EMAIL_DOMAINS)}",
            "phone": f"0{rng.randrange(10**8):08d}",
            "postal_code": fake.postcode(),
            "tax_id": nif(tax_numbers[i]),
            "erp_contact_id": erp_ids[i],
            "webshop_account_id": shop_ids[i],
            "updated_at": updated.strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
    return people


def other_phone(rng, current):
    while (phone := f"0{rng.randrange(10**8):08d}") == current:
        pass
    return phone


def other_family_name(fake, current):
    while (name := f"{fake.last_name()} {fake.last_name()}") == current:
        pass
    return name


def with_domain(email: str, domain: str) -> str:
    return f"{email.split('@')[0]}@{domain}"


def add_format_noise(values: dict, kind: int) -> None:
    """Same value, different formatting: the diff must not see a change."""
    if kind == 0:
        values["email"] = f" {values['email'].upper()} "
    elif kind == 1:
        p = values["phone"]
        values["phone"] = f"{p[:3]} {p[3:6]} {p[6:]}"
    else:
        values["family_name"] = values["family_name"].replace(" ", "  ")


def build_system(system, people, fake, rng, used_tax):
    """Return (export_rows, live_state, faults, truth_rows) for one system."""
    spec = TARGETS[system]
    fields = [f for f in GOLDEN_FIELDS if f in spec.fields]
    codes = [c for c, n in SCENARIO_COUNTS[system].items() for _ in range(n)]
    rng.shuffle(codes)

    exports, live, faults, truth = [], {}, {}, []
    noisy = 0
    for person, code in zip(people, codes):
        entity_id = person[f"{system}_{'contact' if system == 'erp' else 'account'}_id"]
        old = {f: person[f] for f in fields}  # what the target had yesterday
        if code in ("D1", "D4", "D6", "F1", "F2", "F3", "F4", "C1"):
            old["email"] = with_domain(person["email"], "antiguo.example")
        if code in ("D2", "D4"):
            old["phone"] = other_phone(rng, person["phone"])
        if code in ("D3", "D4"):
            old["family_name"] = other_family_name(fake, person["family_name"])
        if code == "D5":
            while (n := rng.randrange(1_000_000)) in used_tax:
                pass
            used_tax.add(n)
            old["tax_id"] = nif(n)
        if code == "D0" and noisy < NOISY_D0:
            add_format_noise(old, noisy % 3)
            noisy += 1

        record = to_payload(spec, old)
        exports.append({"id": entity_id,
                        **{export_column(spec.fields[f]): old[f] for f in fields}})
        if code == "C1":  # someone changed it after the export
            record = to_payload(spec, {**old, "email": with_domain(
                person["email"], "nuevo.example")})
        if code != "D6":  # D6 was deleted after the export
            live[entity_id] = record
        if code in ("F1", "F2", "F3", "F4"):
            faults[entity_id] = code

        status, reason, changed, puts = EXPECTED[code]
        truth.append({"target_system": system, "entity_id": entity_id,
                      "person_id": person["person_id"], "scenario": code,
                      "expected_status": status, "expected_reason": reason,
                      "changed_fields": "|".join(changed),
                      "put_attempts": puts})
    exports.sort(key=lambda r: r["id"])
    return exports, live, faults, truth


def write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def write_manifest(out: Path) -> None:
    files = sorted(p for p in out.rglob("*")
                   if p.is_file() and p.name != "MANIFEST.sha256")
    lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  "
             f"{p.relative_to(out).as_posix()}" for p in files]
    (out / "MANIFEST.sha256").write_text("\n".join(lines) + "\n", "utf-8")


def generate(out: Path) -> None:
    out = Path(out)
    fake = Faker("es_ES")
    fake.seed_instance(SEED)
    rng = random.Random(SEED)

    people = make_people(fake, rng)
    write_csv(out / "golden" / "golden_person.csv", people, GOLDEN_COLUMNS)

    used_tax = {int(p["tax_id"][2:8]) for p in people}
    truth = []
    for system, spec in TARGETS.items():
        exports, live, faults, rows = build_system(system, people, fake, rng,
                                                   used_tax)
        columns = ["id"] + [export_column(spec.fields[f])
                            for f in GOLDEN_FIELDS if f in spec.fields]
        write_csv(out / "exports" / f"{system}_export.csv", exports, columns)
        write_json(out / "targets" / f"{system}_live.json", live)
        write_json(out / "targets" / f"{system}_faults.json", faults)
        truth += rows

    truth.sort(key=lambda r: (r["target_system"], r["entity_id"]))
    write_csv(out / "truth" / "expected_outcomes.csv", truth, list(truth[0]))
    write_manifest(out)
