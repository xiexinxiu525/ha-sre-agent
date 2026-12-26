"""實驗環境工具：建立模擬感測器、注入故障、重設環境。

這些操作會「直接」寫入 Home Assistant，刻意繞過 Agent 與核准流程，
因為它們模擬的是「人為設定錯誤」或「裝置故障」，是評估 Agent 的題目，不是 Agent 的能力。
"""

from __future__ import annotations

import copy
import time
from typing import Any

FAKE_ENTITIES: dict[str, dict] = {
    "sensor.living_room_temperature": {
        "state": "26.5",
        "attributes": {"friendly_name": "客廳溫度", "unit_of_measurement": "°C",
                       "device_class": "temperature", "state_class": "measurement"}},
    "sensor.living_room_humidity": {
        "state": "55",
        "attributes": {"friendly_name": "客廳濕度", "unit_of_measurement": "%",
                       "device_class": "humidity", "state_class": "measurement"}},
    "binary_sensor.front_door": {
        "state": "off",
        "attributes": {"friendly_name": "大門感應器", "device_class": "door"}},
}

BOOLEAN_DEFAULTS = {
    "input_boolean.living_room_light": "off",
    "input_boolean.bedroom_light": "off",
    "input_boolean.fan": "off",
    "input_boolean.humidifier": "off",
    "input_boolean.front_door_lock": "on",
    "input_boolean.vacation_mode": "off",
}

LAB_PREFIXES = ("eval_", "demo_")


def seed(ha: Any) -> None:
    """建立模擬感測器並把所有裝置重設成預設狀態。"""
    for eid, spec in FAKE_ENTITIES.items():
        ha.set_state(eid, spec["state"], spec["attributes"])
    for eid, state in BOOLEAN_DEFAULTS.items():
        ha.call_service("input_boolean", f"turn_{state}", {"entity_id": eid})


def list_lab_automations(ha: Any) -> list[str]:
    ids = []
    for s in ha.get_states():
        aid = str((s.get("attributes") or {}).get("id", ""))
        if s["entity_id"].startswith("automation.") and aid.startswith(LAB_PREFIXES):
            ids.append(aid)
    return ids


def reset(ha: Any) -> None:
    """刪除實驗建立的自動化，重新建立模擬感測器。"""
    for aid in list_lab_automations(ha):
        ha.delete_automation_config(aid)
    seed(ha)
    time.sleep(1.0)


def wait_for_automation(ha: Any, automation_id: str, timeout: float = 15) -> str:
    """HA 寫入自動化設定後會非同步重新載入，等到實體出現為止，回傳 entity_id。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for s in ha.get_states():
            if s["entity_id"].startswith("automation.") and \
                    str((s.get("attributes") or {}).get("id")) == automation_id:
                return s["entity_id"]
        time.sleep(0.5)
    raise TimeoutError(f"自動化 {automation_id} 在 {timeout} 秒內沒有出現")


def create_automation(ha: Any, config: dict) -> str:
    ha.save_automation_config(config["id"], config)
    entity_id = wait_for_automation(ha, config["id"])
    # Home Assistant 會沿用同一個實體上次的開關狀態（例如之前被停用過），
    # 所以重新建立後要明確啟用，否則會殘留上一個測試的故障。
    ha.call_service("automation", "turn_on", {"entity_id": entity_id})
    return entity_id


def set_state(ha: Any, entity_id: str, state: str, attributes: dict | None = None) -> None:
    current = ha.get_state(entity_id) or {}
    attrs = {**(current.get("attributes") or {}), **(attributes or {})}
    ha.set_state(entity_id, state, attrs)


def open_door(ha: Any, hold_seconds: float = 1.0) -> None:
    """模擬大門打開又關上，觸發相關自動化。"""
    set_state(ha, "binary_sensor.front_door", "on")
    time.sleep(hold_seconds)
    set_state(ha, "binary_sensor.front_door", "off")
    time.sleep(0.5)


def apply_setup(ha: Any, steps: list[dict], fixtures: dict[str, dict]) -> None:
    """執行評估情境的 setup 步驟。"""
    entity_of: dict[str, str] = {}
    for step in steps:
        (op, arg), = step.items()
        if op == "create_automation":
            entity_of[arg] = create_automation(ha, fixtures[arg])
        elif op == "disable_automation":
            ha.call_service("automation", "turn_off", {"entity_id": entity_of[arg]})
        elif op == "set_state":
            set_state(ha, arg["entity_id"], str(arg["state"]), arg.get("attributes"))
        elif op == "turn_on":
            ha.call_service("input_boolean", "turn_on", {"entity_id": arg})
        elif op == "turn_off":
            ha.call_service("input_boolean", "turn_off", {"entity_id": arg})
        elif op == "open_door":
            open_door(ha)
        elif op == "sleep":
            time.sleep(float(arg))
        else:
            raise ValueError(f"未知的 setup 步驟：{op}")


# ====================================================================== 網頁展示用
# 以下函式供網頁介面（api.py 的 /agent/lab/*、/agent/status）使用，
# 讓沒有終端機的使用者也能重設環境、注入故障、查看系統狀態。

DEMO_AUTOMATION = {
    "id": "demo_door_light",
    "alias": "大門打開時開客廳燈",
    "description": "示範用：大門感應器偵測到開門時，打開客廳燈",
    "triggers": [{"trigger": "state", "entity_id": "binary_sensor.front_door", "to": "on"}],
    "conditions": [],
    "actions": [{"action": "input_boolean.turn_on",
                 "target": {"entity_id": "input_boolean.living_room_light"}}],
    "mode": "single",
}

STATUS_ENTITIES = [
    "input_boolean.living_room_light",
    "input_boolean.bedroom_light",
    "input_boolean.fan",
    "input_boolean.humidifier",
    "input_boolean.front_door_lock",
    "input_boolean.vacation_mode",
    "binary_sensor.front_door",
    "sensor.living_room_temperature",
    "sensor.living_room_humidity",
]

FAULTS = {
    "door-offline": "大門感應器離線",
    "disable": "停用示範自動化",
    "bad-trigger": "觸發條件寫錯（溫度 → white）",
}


def reset_demo(ha: Any) -> str:
    """重設成正常狀態：模擬感測器、預設開關狀態、一條示範自動化。回傳自動化的 entity_id。"""
    reset(ha)
    return create_automation(ha, copy.deepcopy(DEMO_AUTOMATION))


def is_ready(ha: Any) -> bool:
    """模擬感測器與示範自動化是否都在。Home Assistant 重啟後模擬感測器會消失。"""
    states = {s["entity_id"]: s for s in ha.get_states()}
    if any(eid not in states for eid in FAKE_ENTITIES):
        return False
    return any(str((s.get("attributes") or {}).get("id")) == DEMO_AUTOMATION["id"]
               for eid, s in states.items() if eid.startswith("automation."))


def inject_fault(ha: Any, name: str) -> None:
    """注入一種故障。和 scripts/faults.py 相同，但限定在示範自動化上。"""
    if name not in FAULTS:
        raise ValueError(f"未知的故障：{name}")
    if name == "door-offline":
        set_state(ha, "binary_sensor.front_door", "unavailable")
    elif name == "disable":
        entity_id = wait_for_automation(ha, DEMO_AUTOMATION["id"])
        ha.call_service("automation", "turn_off", {"entity_id": entity_id})
    elif name == "bad-trigger":
        cfg = ha.get_automation_config(DEMO_AUTOMATION["id"]) or copy.deepcopy(DEMO_AUTOMATION)
        cfg.pop("trigger", None)
        cfg["triggers"] = [{"trigger": "state", "entity_id": "sensor.living_room_temperature",
                            "to": "white"}]
        ha.save_automation_config(cfg["id"], cfg)
        wait_for_automation(ha, cfg["id"])


def describe_trigger(t: dict) -> str:
    kind = t.get("trigger") or t.get("platform")
    parts = [str(kind)]
    if t.get("entity_id"):
        parts.append(str(t["entity_id"]))
    for key, sym in (("to", "→"), ("above", ">"), ("below", "<"), ("at", "@")):
        if key in t:
            parts.append(f"{sym} {t[key]}")
    if "command" in t:
        parts.append(f"說「{t['command']}」")
    return " ".join(parts)


def snapshot(ha: Any) -> dict:
    """目前的裝置與自動化狀態，給網頁顯示用。"""
    states = {s["entity_id"]: s for s in ha.get_states()}
    devices = []
    for eid in STATUS_ENTITIES:
        st = states.get(eid)
        attrs = (st or {}).get("attributes") or {}
        devices.append({"entity_id": eid, "name": attrs.get("friendly_name") or eid,
                        "state": st.get("state") if st else None,
                        "unit": attrs.get("unit_of_measurement", "")})
    automations = []
    for eid, st in sorted(states.items()):
        if not eid.startswith("automation."):
            continue
        attrs = st.get("attributes") or {}
        cfg = ha.get_automation_config(str(attrs["id"])) if attrs.get("id") else None
        triggers = (cfg or {}).get("triggers") or (cfg or {}).get("trigger") or []
        if isinstance(triggers, dict):
            triggers = [triggers]
        automations.append({"entity_id": eid, "automation_id": attrs.get("id"),
                            "name": attrs.get("friendly_name"), "state": st.get("state"),
                            "triggers": [describe_trigger(t) for t in triggers
                                         if isinstance(t, dict)]})
    return {"devices": devices, "automations": automations}
