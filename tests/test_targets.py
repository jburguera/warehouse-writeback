"""Call the simulated APIs directly and check each scenario of SPEC 5.3."""

import json

import pytest

from tests.conftest import DATA
from writeback.clock import SimulatedClock
from writeback.targets import ERP, TARGETS, WEBSHOP, SimulatedApi, from_record, to_payload

NEW_EMAIL = {"email": "nueva.direccion@correo.example"}


@pytest.fixture
def apis():
    clock = SimulatedClock()
    return {name: SimulatedApi.from_data(spec, DATA, clock)
            for name, spec in TARGETS.items()}


def first(truth, system, code):
    return next(r["entity_id"] for r in truth
                if r["target_system"] == system and r["scenario"] == code)


def url(system, eid):
    return f"/{TARGETS[system].resource}/{eid}"


def put(api, eid, values):
    with api.client() as c:
        return c.put(url(api.spec.name, eid), json=to_payload(api.spec, values))


def get(api, eid):
    with api.client() as c:
        return c.get(url(api.spec.name, eid))


def test_translation_round_trip():
    values = {"given_name": "Ana", "family_name": "Ruiz Gil",
              "email": "a@correo.example", "phone": "012345678",
              "postal_code": "28001"}
    shop = to_payload(WEBSHOP, values)
    assert shop["billing"] == {"phone": "012345678", "postcode": "28001"}
    assert from_record(WEBSHOP, shop) == values
    erp = to_payload(ERP, {**values, "tax_id": "99000000T"})
    assert erp["correo"] == "a@correo.example" and erp["nif"] == "99000000T"


@pytest.mark.parametrize("system", ["erp", "webshop"])
def test_get_and_partial_idempotent_put(apis, truth, system):
    api, eid = apis[system], first(truth, system, "D1")
    before = get(api, eid).json()
    r1 = put(api, eid, NEW_EMAIL)
    r2 = put(api, eid, NEW_EMAIL)
    after = get(api, eid).json()
    assert r1.status_code == r2.status_code == 200
    assert from_record(api.spec, after) == {**from_record(api.spec, before),
                                             **NEW_EMAIL}


@pytest.mark.parametrize("system", ["erp", "webshop"])
def test_d6_deleted_record_is_404(apis, truth, system):
    api, eid = apis[system], first(truth, system, "D6")
    assert get(api, eid).status_code == 404
    assert put(api, eid, NEW_EMAIL).status_code == 404


@pytest.mark.parametrize("system", ["erp", "webshop"])
def test_f1_two_500_then_ok(apis, truth, system):
    api, eid = apis[system], first(truth, system, "F1")
    codes = [put(api, eid, NEW_EMAIL).status_code for _ in range(3)]
    assert codes == [500, 500, 200]
    assert get(api, eid).json() == put(api, eid, NEW_EMAIL).json()


@pytest.mark.parametrize("system", ["erp", "webshop"])
def test_f2_429_with_retry_after_then_ok(apis, truth, system):
    api, eid = apis[system], first(truth, system, "F2")
    r1 = put(api, eid, NEW_EMAIL)
    assert r1.status_code == 429 and r1.headers["Retry-After"] == "30"
    assert put(api, eid, NEW_EMAIL).status_code == 200
    assert from_record(api.spec, get(api, eid).json())["email"] == NEW_EMAIL["email"]


@pytest.mark.parametrize("system", ["erp", "webshop"])
def test_f3_always_500(apis, truth, system):
    api, eid = apis[system], first(truth, system, "F3")
    before = get(api, eid).json()
    assert [put(api, eid, NEW_EMAIL).status_code for _ in range(6)] == [500] * 6
    assert get(api, eid).json() == before


@pytest.mark.parametrize("system", ["erp", "webshop"])
def test_f4_says_ok_but_does_not_store(apis, truth, system):
    api, eid = apis[system], first(truth, system, "F4")
    before = get(api, eid).json()
    r = put(api, eid, NEW_EMAIL)
    assert r.status_code == 200
    assert from_record(api.spec, r.json())["email"] == NEW_EMAIL["email"]
    assert get(api, eid).json() == before


def test_unknown_field_is_400(apis, truth):
    api, eid = apis["webshop"], first(truth, "webshop", "D1")
    with api.client() as c:
        assert c.put(url("webshop", eid), json={"correo": "x"}).status_code == 400


def test_requests_are_logged_with_simulated_time(apis, truth):
    api, eid = apis["erp"], first(truth, "erp", "D1")
    get(api, eid)
    api.clock.sleep(30)
    put(api, eid, NEW_EMAIL)
    log = api.requests
    assert [(e.method, e.status) for e in log] == [("GET", 200), ("PUT", 200)]
    assert (log[1].at - log[0].at).total_seconds() == 30


@pytest.mark.parametrize("system", ["erp", "webshop"])
def test_untouched_state_saves_byte_identical(apis, tmp_path, system):
    api = apis[system]
    for eid in list(api.state)[:5]:
        get(api, eid)
    out = tmp_path / f"{system}_live.json"
    api.save(out)
    assert out.read_bytes() == (DATA / "targets" / f"{system}_live.json").read_bytes()
