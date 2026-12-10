"""How each target system names the golden-record fields.

Paths with a dot (``billing.phone``) are nested objects in the API and
flattened with an underscore (``billing_phone``) in CSV exports.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class TargetSpec:
    name: str
    resource: str              # URL collection: /<resource>/{id}
    fields: dict[str, str]     # golden field -> target path
    protected: frozenset[str]  # golden fields that are never written

    @property
    def base_url(self) -> str:
        # .invalid is a reserved domain: it can never resolve on a real network.
        return f"https://{self.name}.invalid"


ERP = TargetSpec(
    name="erp",
    resource="contacts",
    fields={
        "given_name": "nombre",
        "family_name": "apellidos",
        "email": "correo",
        "phone": "telefono",
        "postal_code": "cp",
        "tax_id": "nif",
    },
    protected=frozenset({"tax_id"}),
)

WEBSHOP = TargetSpec(
    name="webshop",
    resource="customers",
    fields={
        "given_name": "first_name",
        "family_name": "last_name",
        "email": "email",
        "phone": "billing.phone",
        "postal_code": "billing.postcode",
    },
    protected=frozenset(),
)

TARGETS = {spec.name: spec for spec in (ERP, WEBSHOP)}


def export_column(path: str) -> str:
    return path.replace(".", "_")


def to_payload(spec: TargetSpec, values: dict[str, str]) -> dict:
    """Golden-named values -> the target's (possibly nested) JSON body."""
    payload: dict = {}
    for field, value in values.items():
        *parents, leaf = spec.fields[field].split(".")
        node = payload
        for key in parents:
            node = node.setdefault(key, {})
        node[leaf] = value
    return payload


def from_record(spec: TargetSpec, record: dict) -> dict[str, str]:
    """Target JSON record -> golden-named values (only the mapped fields)."""
    values = {}
    for field, path in spec.fields.items():
        node = record
        for key in path.split("."):
            node = node[key]
        values[field] = node
    return values
