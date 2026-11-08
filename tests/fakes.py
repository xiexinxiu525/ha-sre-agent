"""測試用的假 Home Assistant：介面與 HAClient 相同，資料存在記憶體中。"""

from __future__ import annotations

import copy
import re

from sre_agent.ha_client import HAError


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9_]", "_", text.lower()).strip("_") or "automation"


class FakeHA:
    def __init__(self):
        self.states: dict[str, dict] = {}
        self.automations: dict[str, dict] = {}
        self.service_calls: list[tuple] = []
        self.fail_next_service = False
        for eid, state, name in [
            ("input_boolean.living_room_light", "off", "客廳燈"),
            ("input_boolean.bedroom_light", "off", "臥室燈"),
            ("input_boolean.fan", "off", "電風扇"),
            ("input_boolean.humidifier", "off", "加濕器"),
            ("input_boolean.front_door_lock", "on", "大門鎖"),
            ("input_boolean.vacation_mode", "off", "度假模式"),
        ]:
            self.set_state(eid, state, {"friendly_name": name})
        self.set_state("sensor.living_room_temperature", "26.5",
                       {"friendly_name": "客廳溫度", "unit_of_measurement": "°C"})
        self.set_state("sensor.living_room_humidity", "55",
                       {"friendly_name": "客廳濕度", "unit_of_measurement": "%"})
        self.set_state("binary_sensor.front_door", "off", {"friendly_name": "大門感應器"})

    # 讀取
    def ping(self):
        return {"message": "API running."}

    def get_states(self):
        return [copy.deepcopy(s) for s in self.states.values()]

    def get_state(self, entity_id):
        s = self.states.get(entity_id)
        return copy.deepcopy(s) if s else None

    def get_history(self, entity_id, hours=24):
        s = self.states.get(entity_id)
        return [{"state": s["state"], "last_changed": "2026-10-31T10:00:00+00:00"}] if s else []

    def get_logbook(self, hours=24, entity_id=None):
        return []

    def get_automation_config(self, automation_id):
        cfg = self.automations.get(automation_id)
        return copy.deepcopy(cfg) if cfg else None

    # 寫入
    def set_state(self, entity_id, state, attributes=None):
        self.states[entity_id] = {"entity_id": entity_id, "state": state,
                                  "attributes": attributes or {},
                                  "last_changed": "2026-10-31T10:00:00+00:00"}

    def call_service(self, domain, service, data=None):
        if self.fail_next_service:
            self.fail_next_service = False
            raise HAError("模擬的服務失敗")
        self.service_calls.append((domain, service, copy.deepcopy(data)))
        ids = (data or {}).get("entity_id", [])
        for eid in ids if isinstance(ids, list) else [ids]:
            if eid in self.states and service in {"turn_on", "turn_off"}:
                self.states[eid]["state"] = service.removeprefix("turn_")

    def save_automation_config(self, automation_id, config):
        self.automations[automation_id] = copy.deepcopy(config)
        self.set_state(f"automation.{_slug(automation_id)}", "on",
                       {"id": automation_id, "friendly_name": config.get("alias"),
                        "last_triggered": None})

    def delete_automation_config(self, automation_id):
        self.automations.pop(automation_id, None)
        self.states.pop(f"automation.{_slug(automation_id)}", None)
