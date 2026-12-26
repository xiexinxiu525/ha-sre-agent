"""網頁 API 的測試：登入保護、核准權限、使用量限制、狀態與展示功能。

不啟動 lifespan（不連真的 Home Assistant 與 LLM），直接把假的元件放進 app.state。
"""

import asyncio
import dataclasses

import pytest
from fastapi.testclient import TestClient

from sre_agent import api, lab
from sre_agent.agent import AgentRun, Step
from sre_agent.executor import Executor
from tests.fakes import FakeHA

AUTH = ("demo", "pw-for-tests")
APPROVER = {"X-Approver-Token": "approver-for-tests"}


class FakeAgent:
    def __init__(self, store):
        self.store = store
        self.calls = 0

    async def run(self, message):
        self.calls += 1
        run = AgentRun(message=message)
        run.steps.append(Step(tool="list_automations", args={}, result='{"automations": []}',
                              is_error=False, latency_s=0.01))
        change = self.store.create("service_call", {"domain": "input_boolean", "service": "turn_on",
                                                    "entity_ids": ["input_boolean.fan"], "data": {}},
                                   "呼叫 input_boolean.turn_on：input_boolean.fan", "測試")
        run.change_ids.append(change["id"])
        run.report = {"summary": "已提案", "root_cause": "not_applicable", "confidence": "high",
                      "change_ids": run.change_ids}
        return run


@pytest.fixture
def client(monkeypatch, ha, store, audit, policy):
    s = dataclasses.replace(api.settings, demo_user=AUTH[0], demo_password=AUTH[1],
                            approver_token=APPROVER["X-Approver-Token"], require_gateway=False,
                            enable_lab_api=True, max_chats_per_day=3, chat_cooldown_seconds=0)
    monkeypatch.setattr(api, "settings", s)
    monkeypatch.setattr(lab.time, "sleep", lambda *_: None)
    lab.reset_demo(ha)
    app = api.app
    app.state.ha, app.state.store, app.state.audit = ha, store, audit
    app.state.executor = Executor(ha, store, audit, policy)
    app.state.agent = FakeAgent(store)
    app.state.chat_guard = api.ChatGuard()
    return TestClient(app)


def test_login_required(client):
    assert client.get("/").status_code == 401
    assert client.get("/agent/status").status_code == 401
    assert client.get("/agent/status", auth=("demo", "wrong")).status_code == 401
    page = client.get("/", auth=AUTH)
    assert page.status_code == 200 and "AI Agent 異常診斷系統" in page.text


def test_healthz_is_public(client):
    assert client.get("/agent/healthz").json()["status"] == "ok"


def test_status_shows_devices_and_automation(client):
    s = client.get("/agent/status", auth=AUTH).json()
    states = {d["entity_id"]: d["state"] for d in s["devices"]}
    assert states["input_boolean.front_door_lock"] == "on"
    assert states["sensor.living_room_temperature"] == "26.5"
    auto = s["automations"][0]
    assert auto["automation_id"] == "demo_door_light"
    assert auto["triggers"] == ["state binary_sensor.front_door → on"]
    assert s["lab_enabled"] is True


def test_faults_change_status_and_reset_restores(client, ha):
    assert client.post("/agent/lab/faults/bad-trigger", auth=AUTH).status_code == 200
    s = client.get("/agent/status", auth=AUTH).json()
    assert s["automations"][0]["triggers"] == ["state sensor.living_room_temperature → white"]

    client.post("/agent/lab/faults/door-offline", auth=AUTH)
    assert ha.states["binary_sensor.front_door"]["state"] == "unavailable"

    client.post("/agent/lab/faults/disable", auth=AUTH)
    assert client.get("/agent/status", auth=AUTH).json()["automations"][0]["state"] == "off"

    assert client.post("/agent/lab/reset", auth=AUTH).status_code == 200
    s = client.get("/agent/status", auth=AUTH).json()
    assert s["automations"][0]["state"] == "on"
    assert s["automations"][0]["triggers"] == ["state binary_sensor.front_door → on"]
    assert ha.states["binary_sensor.front_door"]["state"] == "off"
    assert client.post("/agent/lab/faults/unknown", auth=AUTH).status_code == 404


def test_lab_disabled(client, monkeypatch):
    monkeypatch.setattr(api, "settings", dataclasses.replace(api.settings, enable_lab_api=False))
    assert client.post("/agent/lab/reset", auth=AUTH).status_code == 404


def test_chat_then_approval_requires_token(client, ha):
    data = client.post("/agent/chat", json={"message": "開電風扇"}, auth=AUTH).json()
    cid = data["pending_changes"][0]["id"]
    assert data["trace"][0]["tool"] == "list_automations"
    assert data["remaining_today"] == 2

    # 沒有權杖、權杖錯誤 → 403，系統不變
    assert client.post(f"/agent/admin/changes/{cid}/approve", auth=AUTH).status_code == 403
    assert client.post(f"/agent/admin/changes/{cid}/approve", auth=AUTH,
                       headers={"X-Approver-Token": "wrong"}).status_code == 403
    assert ha.states["input_boolean.fan"]["state"] == "off"

    done = client.post(f"/agent/admin/changes/{cid}/approve", auth=AUTH, headers=APPROVER).json()
    assert done["status"] == "executed"
    assert ha.states["input_boolean.fan"]["state"] == "on"
    rolled = client.post(f"/agent/admin/changes/{cid}/rollback", auth=AUTH, headers=APPROVER).json()
    assert rolled["status"] == "rolled_back"
    assert ha.states["input_boolean.fan"]["state"] == "off"


def test_daily_limit(client):
    for _ in range(3):
        assert client.post("/agent/chat", json={"message": "hi"}, auth=AUTH).status_code == 200
    r = client.post("/agent/chat", json={"message": "hi"}, auth=AUTH)
    assert r.status_code == 429 and "上限" in r.json()["detail"]
    assert client.app.state.agent.calls == 3


def test_cooldown(client, monkeypatch):
    monkeypatch.setattr(api, "settings", dataclasses.replace(api.settings, chat_cooldown_seconds=60))
    assert client.post("/agent/chat", json={"message": "hi"}, auth=AUTH).status_code == 200
    r = client.post("/agent/chat", json={"message": "hi"}, auth=AUTH)
    assert r.status_code == 429 and "頻繁" in r.json()["detail"]


def test_busy_agent_rejects_new_chat(client):
    guard = client.app.state.chat_guard

    async def hold():
        await guard.lock.acquire()

    asyncio.run(hold())
    try:
        r = client.post("/agent/chat", json={"message": "hi"}, auth=AUTH)
        assert r.status_code == 429 and "另一個問題" in r.json()["detail"]
        assert client.post("/agent/lab/reset", auth=AUTH).status_code == 409
    finally:
        guard.lock.release()


def test_no_password_means_open(client, monkeypatch):
    monkeypatch.setattr(api, "settings", dataclasses.replace(api.settings, demo_password=""))
    assert client.get("/agent/status").status_code == 200


def test_placeholder_approver_token_is_rejected(client, monkeypatch):
    placeholder = "change-me-to-a-long-random-string"
    monkeypatch.setattr(api, "settings", dataclasses.replace(api.settings, approver_token=placeholder))
    cid = client.post("/agent/chat", json={"message": "x"}, auth=AUTH).json()["pending_changes"][0]["id"]
    r = client.post(f"/agent/admin/changes/{cid}/approve", auth=AUTH,
                    headers={"X-Approver-Token": placeholder})
    assert r.status_code == 403


@pytest.mark.parametrize("password,token,ok", [
    ("", "a-strong-approver-token", False),
    ("short", "a-strong-approver-token", False),
    ("a-strong-demo-password", "change-me-to-a-long-random-string", False),
    ("same-secret-value-123", "same-secret-value-123", False),
    ("a-strong-demo-password", "a-strong-approver-token", True),
])
def test_public_deploy_refuses_weak_settings(monkeypatch, password, token, ok):
    monkeypatch.setattr(api, "settings", dataclasses.replace(
        api.settings, require_demo_password=True, demo_password=password, approver_token=token))
    if ok:
        api.check_public_settings()
    else:
        with pytest.raises(RuntimeError, match="拒絕啟動"):
            api.check_public_settings()
