"""自動化設定驗證器。

原本的畢業專題中，LLM 曾產生這樣的設定：
    trigger: { platform: state, entity_id: sensor.opencwb_temperature, to: white }
語法完全正確，但溫度感測器的狀態永遠不可能是 "white"，所以這條自動化永遠不會觸發。
這個模組在「寫入前」用目前的系統狀態檢查這類語意錯誤，而不只是檢查 YAML 格式。
"""

from __future__ import annotations

import copy
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

import yaml

from .policy import Policy

BINARY_DOMAINS = {"input_boolean", "switch", "light", "fan", "binary_sensor",
                  "automation", "humidifier", "siren"}
SPECIAL_STATES = {"unavailable", "unknown"}
KNOWN_TRIGGERS = {"state", "numeric_state", "time", "time_pattern", "conversation",
                  "sun", "homeassistant", "event", "template", "zone", "webhook"}
NON_SERVICE_ACTIONS = {"delay", "wait_template", "wait_for_trigger", "condition",
                       "choose", "if", "repeat", "parallel", "sequence", "stop", "variables",
                       "event"}
ID_RE = re.compile(r"^[A-Za-z0-9_]+$")
TIME_RE = re.compile(r"^\d{1,2}:\d{2}(:\d{2})?$")


@dataclass
class ValidationResult:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    config: dict | None = None

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        return {"ok": self.ok, "errors": self.errors, "warnings": self.warnings,
                "config": self.config}


def _as_list(value: Any) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _is_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False


def _fix_yaml_booleans(value: Any, path: str, warnings: list[str]) -> Any:
    """YAML 1.1 會把沒加引號的 on/off 解析成 True/False，這是 HA 常見的坑。"""
    if isinstance(value, bool):
        fixed = "on" if value else "off"
        warnings.append(f"{path} 的值被 YAML 解析成布林值，已轉成 '{fixed}'（請加上引號）")
        return fixed
    return value


def _entities_in_target(action: dict) -> list[str]:
    ids: list[str] = []
    for container in (action, action.get("target") or {}, action.get("data") or {}):
        if isinstance(container, dict):
            ids.extend(_as_list(container.get("entity_id")))
    return [str(i) for i in ids]


def extract_entity_ids(obj: Any) -> set[str]:
    """遞迴找出設定中所有 entity_id（給診斷工具使用）。"""
    found: set[str] = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == "entity_id":
                found.update(str(v) for v in _as_list(value))
            else:
                found |= extract_entity_ids(value)
    elif isinstance(obj, list):
        for item in obj:
            found |= extract_entity_ids(item)
    return found


class AutomationValidator:
    def __init__(self, states: list[dict], policy: Policy):
        self.states = {s["entity_id"]: s for s in states}
        self.policy = policy

    # ------------------------------------------------------------------ 公開介面
    def validate(self, raw: str | dict) -> ValidationResult:
        result = ValidationResult()
        cfg = self._parse(raw, result)
        if cfg is None:
            return result

        if not isinstance(cfg.get("alias"), str) or not cfg["alias"].strip():
            result.errors.append("缺少 alias（自動化名稱）")

        auto_id = str(cfg.get("id") or f"agent_{uuid.uuid4().hex[:12]}")
        if not ID_RE.match(auto_id):
            result.errors.append(f"id '{auto_id}' 只能包含英數字與底線")
        cfg["id"] = auto_id

        triggers = _as_list(cfg.get("triggers", cfg.get("trigger")))
        if not triggers:
            result.errors.append("至少需要一個觸發條件（triggers）")
        for i, trig in enumerate(triggers):
            self._check_trigger(trig, f"triggers[{i}]", result)

        for i, cond in enumerate(_as_list(cfg.get("conditions", cfg.get("condition")))):
            self._check_condition(cond, f"conditions[{i}]", result)

        actions = _as_list(cfg.get("actions", cfg.get("action")))
        if not actions:
            result.errors.append("至少需要一個動作（actions）")
        for i, act in enumerate(actions):
            self._check_action(act, f"actions[{i}]", result)

        result.config = cfg
        return result

    def check_entity_exists(self, entity_id: str) -> str | None:
        if entity_id not in self.states:
            return f"實體 {entity_id} 不存在（請先用 list_entities 查詢正確的 entity_id）"
        return None

    # ------------------------------------------------------------------ 內部
    @staticmethod
    def _parse(raw: str | dict, result: ValidationResult) -> dict | None:
        if isinstance(raw, dict):
            cfg = copy.deepcopy(raw)
        else:
            try:
                cfg = yaml.safe_load(raw)
            except yaml.YAMLError as exc:
                result.errors.append(f"YAML 格式錯誤：{exc}")
                return None
        if isinstance(cfg, list) and len(cfg) == 1:
            cfg = cfg[0]
        if not isinstance(cfg, dict):
            result.errors.append("自動化設定必須是一個物件（mapping），一次只能提一條自動化")
            return None
        return cfg

    def _check_state_value(self, entity_id: str, value: Any, path: str,
                           result: ValidationResult) -> None:
        state = self.states.get(entity_id)
        if state is None or value is None:
            return
        for v in _as_list(value):
            v = str(v)
            if v in SPECIAL_STATES:
                continue
            domain = entity_id.split(".", 1)[0]
            attrs = state.get("attributes") or {}
            current = str(state.get("state"))
            if domain in BINARY_DOMAINS:
                if v not in {"on", "off"}:
                    result.errors.append(
                        f"{path}：{entity_id} 只會是 on/off，狀態不可能等於 '{v}'")
            elif domain in {"input_select", "select"}:
                options = attrs.get("options") or []
                if options and v not in options:
                    result.errors.append(f"{path}：{entity_id} 的選項只有 {options}，沒有 '{v}'")
            elif (_is_number(current) or "unit_of_measurement" in attrs) and not _is_number(v):
                unit = attrs.get("unit_of_measurement", "")
                result.errors.append(
                    f"{path}：{entity_id} 是數值型感測器（目前 {current}{unit}），"
                    f"狀態不可能等於 '{v}'。要比較數值請改用 numeric_state 的 above/below")

    def _check_trigger(self, trig: Any, path: str, result: ValidationResult) -> None:
        if not isinstance(trig, dict):
            result.errors.append(f"{path} 格式錯誤")
            return
        kind = trig.get("trigger") or trig.get("platform")
        if not kind:
            result.errors.append(f"{path} 缺少觸發類型（trigger）")
            return
        if kind not in KNOWN_TRIGGERS:
            result.warnings.append(f"{path}：觸發類型 '{kind}' 未經驗證，請人工確認")

        if kind in {"state", "numeric_state"}:
            entity_ids = [str(e) for e in _as_list(trig.get("entity_id"))]
            if not entity_ids:
                result.errors.append(f"{path} 缺少 entity_id")
            for key in ("to", "from"):
                if key in trig:
                    trig[key] = _fix_yaml_booleans(trig[key], f"{path}.{key}", result.warnings)
            for eid in entity_ids:
                if err := self.check_entity_exists(eid):
                    result.errors.append(f"{path}：{err}")
                    continue
                if kind == "state":
                    self._check_state_value(eid, trig.get("to"), f"{path}.to", result)
                    self._check_state_value(eid, trig.get("from"), f"{path}.from", result)
                else:
                    self._check_numeric(eid, trig, path, result)

        elif kind == "time":
            for at in _as_list(trig.get("at")):
                at = str(at)
                if not (TIME_RE.match(at) or at.startswith(("input_datetime.", "sensor."))):
                    result.errors.append(f"{path}.at：'{at}' 不是有效時間（格式 HH:MM:SS）")
            if not trig.get("at"):
                result.errors.append(f"{path} 缺少 at")

        elif kind == "conversation":
            commands = [c for c in _as_list(trig.get("command")) if str(c).strip()]
            if not commands:
                result.errors.append(f"{path} 缺少 command（使用者要說的句子）")

    def _check_numeric(self, eid: str, block: dict, path: str, result: ValidationResult) -> None:
        if "above" not in block and "below" not in block:
            result.errors.append(f"{path}：numeric_state 至少需要 above 或 below")
        for key in ("above", "below"):
            if key not in block:
                continue
            value = str(block[key])
            is_entity_ref = "." in value and value.split(".", 1)[0].isidentifier()
            if not (_is_number(value) or is_entity_ref):
                result.errors.append(f"{path}.{key} 必須是數字或數值型實體")
        current = str((self.states.get(eid) or {}).get("state"))
        if not _is_number(current) and current not in SPECIAL_STATES:
            result.errors.append(f"{path}：{eid} 目前狀態是 '{current}'，不是數值，無法用 numeric_state")

    def _check_condition(self, cond: Any, path: str, result: ValidationResult) -> None:
        if not isinstance(cond, dict):
            return  # 簡寫的模板條件等，交給 HA 檢查
        kind = cond.get("condition")
        if kind in {"state", "numeric_state"}:
            if "state" in cond:
                cond["state"] = _fix_yaml_booleans(cond["state"], f"{path}.state", result.warnings)
            for eid in (str(e) for e in _as_list(cond.get("entity_id"))):
                if err := self.check_entity_exists(eid):
                    result.errors.append(f"{path}：{err}")
                elif kind == "state":
                    self._check_state_value(eid, cond.get("state"), f"{path}.state", result)
                else:
                    self._check_numeric(eid, cond, path, result)

    def _check_action(self, act: Any, path: str, result: ValidationResult) -> None:
        if not isinstance(act, dict):
            result.errors.append(f"{path} 格式錯誤")
            return
        service = act.get("action") or act.get("service")
        if not service:
            if not any(k in act for k in NON_SERVICE_ACTIONS):
                result.warnings.append(f"{path}：未知的動作類型，請人工確認")
            elif any(k in act for k in ("choose", "if", "repeat", "parallel", "sequence")):
                result.warnings.append(f"{path}：巢狀動作未逐層驗證，請人工確認")
            return
        if "." not in str(service):
            result.errors.append(f"{path}：服務 '{service}' 格式應為 domain.service")
            return
        domain, svc = str(service).split(".", 1)
        entity_ids = _entities_in_target(act)
        for err in self.policy.check_service_call(domain, svc, entity_ids):
            result.errors.append(f"{path}：{err}")
        for eid in entity_ids:
            if eid != "all" and (err := self.check_entity_exists(eid)):
                result.errors.append(f"{path}：{err}")
