import json
from pathlib import Path

import pytest
import yaml

from sre_agent import lab, mcp_server

ROOT = Path(__file__).resolve().parents[1]
SPEC = yaml.safe_load((ROOT / "evaluation/scenarios.yaml").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def fake_context(ha, store, audit, policy, monkeypatch):
    monkeypatch.setattr(lab.time, "sleep", lambda *_: None)
    mcp_server.set_context(mcp_server.Context(ha=ha, store=store, audit=audit, policy=policy))
    yield
    mcp_server.set_context(None)


def test_inspect_flags_unavailable_and_missing(ha):
    lab.apply_setup(ha, [{"create_automation": "eval_door_light_missing_target"},
                         {"set_state": {"entity_id": "binary_sensor.front_door",
                                        "state": "unavailable"}}], SPEC["fixtures"])
    data = json.loads(mcp_server.inspect_automation("eval_door_light"))
    flags = {e["entity_id"]: e["flag"] for e in data["referenced_entities"]}
    assert flags["binary_sensor.front_door"] == "UNAVAILABLE"
    assert flags["input_boolean.old_living_room_lamp"] == "MISSING"
    assert data["enabled"] is True


def test_disable_fixture(ha):
    lab.apply_setup(ha, [{"create_automation": "eval_door_light"},
                         {"disable_automation": "eval_door_light"}], SPEC["fixtures"])
    data = json.loads(mcp_server.inspect_automation("eval_door_light"))
    assert data["enabled"] is False


def test_reset_removes_only_lab_automations(ha):
    ha.save_automation_config("user_own", {"alias": "使用者自己的"})
    lab.apply_setup(ha, [{"create_automation": "eval_bedroom_night"}], SPEC["fixtures"])
    lab.reset(ha)
    assert set(ha.automations) == {"user_own"}


def test_list_automations_and_audit(ha, audit):
    ha.save_automation_config("eval_x", {"alias": "測試"})
    data = json.loads(mcp_server.list_automations())
    assert data["automations"][0]["automation_id"] == "eval_x"
    assert audit.tail()[-1]["tool"] == "list_automations"


def test_service_proposal_checks(store):
    blocked = json.loads(mcp_server.propose_service_call(
        "input_boolean", "turn_off", ["input_boolean.front_door_lock"], "r"))
    assert blocked["status"] == "rejected_by_policy"
    unknown = json.loads(mcp_server.propose_service_call(
        "input_boolean", "turn_on", ["input_boolean.nope"], "r"))
    assert unknown["status"] == "rejected_by_policy"
    ok = json.loads(mcp_server.propose_service_call(
        "input_boolean", "turn_on", ["input_boolean.fan"], "r"))
    assert ok["status"] == "pending_approval"
    assert [c["id"] for c in store.list()] == [ok["change_id"]]


def test_store_optimistic_lock(store):
    c = store.create("automation", {"config": {}}, "s", "r")
    store.update(c["id"], expect_status="pending", status="rejected")
    with pytest.raises(ValueError):
        store.update(c["id"], expect_status="pending", status="executing")
