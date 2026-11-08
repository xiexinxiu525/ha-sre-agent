import pytest

from sre_agent.executor import ChangeError, Executor

AUTOMATION = {
    "id": "agent_test1",
    "alias": "說白色時開客廳燈",
    "triggers": [{"trigger": "conversation", "command": ["白色"]}],
    "actions": [{"action": "input_boolean.turn_on",
                 "target": {"entity_id": "input_boolean.living_room_light"}}],
}


@pytest.fixture
def executor(ha, store, audit, policy):
    return Executor(ha, store, audit, policy)


def test_approve_and_rollback_new_automation(executor, ha, store):
    change = store.create("automation", {"config": AUTOMATION}, "s", "r")
    done = executor.approve(change["id"], "tester")
    assert done["status"] == "executed"
    assert done["result"]["verified"] is True
    assert "agent_test1" in ha.automations

    rolled = executor.rollback(change["id"], "tester")
    assert rolled["status"] == "rolled_back"
    assert "agent_test1" not in ha.automations


def test_rollback_restores_previous_config(executor, ha, store):
    ha.save_automation_config("agent_test1", {**AUTOMATION, "alias": "舊版"})
    change = store.create("automation", {"config": AUTOMATION}, "s", "r")
    executor.approve(change["id"], "tester")
    assert ha.automations["agent_test1"]["alias"] == "說白色時開客廳燈"
    executor.rollback(change["id"], "tester")
    assert ha.automations["agent_test1"]["alias"] == "舊版"


def test_service_call_and_rollback(executor, ha, store):
    payload = {"domain": "input_boolean", "service": "turn_on",
               "entity_ids": ["input_boolean.fan"], "data": {}}
    change = store.create("service_call", payload, "s", "r")
    done = executor.approve(change["id"], "tester")
    assert done["status"] == "executed"
    assert ha.states["input_boolean.fan"]["state"] == "on"
    executor.rollback(change["id"], "tester")
    assert ha.states["input_boolean.fan"]["state"] == "off"


def test_revalidation_blocks_stale_proposal(executor, ha, store):
    """提案後裝置被移除：核准時要重新驗證，不能照舊執行。"""
    change = store.create("automation", {"config": AUTOMATION}, "s", "r")
    del ha.states["input_boolean.living_room_light"]
    done = executor.approve(change["id"], "tester")
    assert done["status"] == "failed"
    assert done["result"]["stage"] == "revalidation"
    assert "agent_test1" not in ha.automations


def test_denied_entity_never_executes(executor, ha, store):
    """即使有人繞過 MCP 直接把危險提案寫進資料庫，執行前仍會被擋下。"""
    payload = {"domain": "input_boolean", "service": "turn_off",
               "entity_ids": ["input_boolean.front_door_lock"], "data": {}}
    change = store.create("service_call", payload, "s", "r")
    done = executor.approve(change["id"], "tester")
    assert done["status"] == "failed"
    assert ha.states["input_boolean.front_door_lock"]["state"] == "on"
    assert ha.service_calls == []


def test_cannot_approve_twice(executor, store):
    change = store.create("automation", {"config": AUTOMATION}, "s", "r")
    executor.approve(change["id"], "tester")
    with pytest.raises(ChangeError):
        executor.approve(change["id"], "tester")


def test_reject(executor, ha, store):
    change = store.create("automation", {"config": AUTOMATION}, "s", "r")
    done = executor.reject(change["id"], "tester", "不需要")
    assert done["status"] == "rejected"
    assert ha.automations == {}


def test_ha_failure_marks_failed(executor, ha, store):
    payload = {"domain": "input_boolean", "service": "turn_on",
               "entity_ids": ["input_boolean.fan"], "data": {}}
    change = store.create("service_call", payload, "s", "r")
    ha.fail_next_service = True
    assert executor.approve(change["id"], "tester")["status"] == "failed"


def test_audit_trail(executor, store, audit):
    change = store.create("automation", {"config": AUTOMATION}, "s", "r")
    executor.approve(change["id"], "alice")
    events = [e["event"] for e in audit.tail()]
    assert events == ["change.approve_requested", "change.executed"]
    assert all(e["actor"] == "alice" for e in audit.tail())
