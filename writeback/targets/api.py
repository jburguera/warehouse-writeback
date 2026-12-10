"""Simulated target APIs. Requests never leave the process: httpx hands
them to ``SimulatedApi.handle`` through ``httpx.MockTransport``.

Faults are scripted per record in ``<system>_faults.json`` and only affect
PUT, counting the PUTs that record has received:

- F1: first two PUTs answer 500, then normal.
- F2: first PUT answers 429 with ``Retry-After: 30``, then normal.
- F3: every PUT answers 500.
- F4: every PUT answers 200 but nothing is stored.
"""

import copy
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

from writeback.clock import SimulatedClock
from writeback.targets.fields import TargetSpec


def write_json(path: Path, data) -> None:
    """Stable JSON on disk, so equal states give byte-identical files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8")


@dataclass(frozen=True)
class RequestLogEntry:
    at: datetime
    method: str
    entity_id: str
    status: int


def _paths(body: dict, prefix: str = "") -> list[str]:
    """{"billing": {"phone": ..}} -> ["billing.phone"]"""
    out = []
    for key, value in body.items():
        path = f"{prefix}{key}"
        out += _paths(value, f"{path}.") if isinstance(value, dict) else [path]
    return out


def _merge(target: dict, changes: dict) -> None:
    for key, value in changes.items():
        if isinstance(value, dict):
            _merge(target.setdefault(key, {}), value)
        else:
            target[key] = value


class SimulatedApi:
    def __init__(self, spec: TargetSpec, state: dict, faults: dict[str, str],
                 clock: SimulatedClock):
        self.spec = spec
        self.state = state
        self.faults = faults
        self.clock = clock
        self.put_counts: Counter[str] = Counter()
        self.requests: list[RequestLogEntry] = []

    @classmethod
    def from_data(cls, spec: TargetSpec, data_dir: Path,
                  clock: SimulatedClock) -> "SimulatedApi":
        targets = Path(data_dir) / "targets"
        state = json.loads((targets / f"{spec.name}_live.json").read_text("utf-8"))
        faults = json.loads((targets / f"{spec.name}_faults.json").read_text("utf-8"))
        return cls(spec, state, faults, clock)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle),
                            base_url=self.spec.base_url)

    def save(self, path: Path) -> None:
        write_json(path, self.state)

    def handle(self, request: httpx.Request) -> httpx.Response:
        prefix = f"/{self.spec.resource}/"
        path = request.url.path
        entity_id = path[len(prefix):] if path.startswith(prefix) else ""
        response = self._respond(request, entity_id)
        self.requests.append(RequestLogEntry(
            self.clock.now(), request.method, entity_id, response.status_code))
        return response

    def _respond(self, request: httpx.Request, entity_id: str) -> httpx.Response:
        if request.method not in ("GET", "PUT"):
            return httpx.Response(405, json={"error": "method_not_allowed"})
        if entity_id not in self.state:
            return httpx.Response(404, json={"error": "not_found"})
        if request.method == "GET":
            return httpx.Response(200, json=self.state[entity_id])

        body = json.loads(request.content or b"{}")
        unknown = set(_paths(body)) - set(self.spec.fields.values())
        if unknown:
            return httpx.Response(400, json={"error": "unknown_fields",
                                             "fields": sorted(unknown)})

        self.put_counts[entity_id] += 1
        attempt = self.put_counts[entity_id]
        fault = self.faults.get(entity_id)
        if fault == "F1" and attempt <= 2 or fault == "F3":
            return httpx.Response(500, json={"error": "internal_error"})
        if fault == "F2" and attempt == 1:
            return httpx.Response(429, headers={"Retry-After": "30"},
                                  json={"error": "rate_limited"})

        updated = copy.deepcopy(self.state[entity_id])
        _merge(updated, body)
        if fault != "F4":  # F4 claims success but drops the write
            self.state[entity_id] = updated
        return httpx.Response(200, json=updated)
