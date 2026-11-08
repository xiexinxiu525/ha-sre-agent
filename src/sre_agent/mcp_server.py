"""MCP Server：把 Home Assistant 的能力包成 Agent 可以呼叫的工具。

工具分成兩級：
- 唯讀工具：查狀態、查歷史、查 log、查自動化、驗證設定。可以自由呼叫。
- 提案工具（propose_*）：只會建立一筆「待核准」的變更，不會真的改動系統。
  真正的執行只能透過 API / CLI 由人核准（見 executor.py），MCP 中沒有任何執行工具。

因為安全邊界在這裡由程式決定，即使 LLM 被 prompt injection 騙了，也無法直接改變系統。

可單獨執行，供任何 MCP 客戶端使用：
    python -m sre_agent.mcp_server
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .audit import AuditLog
from .compat import MCPServerClass
from .ha_client import HAClient, HAError
from .policy import Policy
from .settings import get_settings, load_dotenv
from .store import ChangeStore
from .validator import AutomationValidator, extract_entity_ids

MAX_ITEMS = 100

mcp = MCPServerClass("ha-sre-agent")


@dataclass
class Context:
    ha: Any
    store: ChangeStore
    audit: AuditLog
    policy: Policy


_ctx: Context | None = None


def set_context(ctx: Context) -> None:
    """測試時可注入假的 Home Assistant。"""
    global _ctx
    _ctx = ctx


def ctx() -> Context:
    global _ctx
    if _ctx is None:
        load_dotenv()
        s = get_settings()
        _ctx = Context(ha=HAClient(s.ha_url, s.ha_token), store=ChangeStore(s.db_path),
                       audit=AuditLog(s.audit_path), policy=Policy.load(s.policy_path))
    return _ctx


def _out(tool: str, args: dict, payload: Any) -> str:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    ctx().audit.write("tool.call", "agent", tool=tool, args=args, result=text)
    return text


def _err(tool: str, args: dict, exc: Exception) -> str:
    return _out(tool, args, {"error": str(exc)})


def _brief(state: dict) -> dict:
    attrs = state.get("attributes") or {}
    item = {"entity_id": state["entity_id"], "name": attrs.get("friendly_name"),
            "state": state.get("state")}
    if attrs.get("unit_of_measurement"):
        item["unit"] = attrs["unit_of_measurement"]
    return item


def _find_automation_state(automation_id: str) -> dict | None:
    for s in ctx().ha.get_states():
        if s["entity_id"].startswith("automation.") and \
                str((s.get("attributes") or {}).get("id")) == automation_id:
            return s
    return None


# ====================================================================== 唯讀工具
@mcp.tool(structured_output=False)
def list_entities(domain: str = "") -> str:
    """[read-only] List Home Assistant entities with their current state.
    Optionally filter by domain, e.g. 'sensor', 'binary_sensor', 'input_boolean', 'automation'."""
    args = {"domain": domain}
    try:
        states = ctx().ha.get_states()
        items = [_brief(s) for s in states
                 if not domain or s["entity_id"].startswith(f"{domain}.")]
        return _out("list_entities", args, {"count": len(items), "entities": items[:200]})
    except HAError as exc:
        return _err("list_entities", args, exc)


@mcp.tool(structured_output=False)
def get_entity(entity_id: str) -> str:
    """[read-only] Get one entity's full state, attributes and last_changed time."""
    args = {"entity_id": entity_id}
    try:
        state = ctx().ha.get_state(entity_id)
        if state is None:
            return _out("get_entity", args, {"exists": False, "entity_id": entity_id})
        return _out("get_entity", args, {"exists": True, **state})
    except HAError as exc:
        return _err("get_entity", args, exc)


@mcp.tool(structured_output=False)
def get_history(entity_id: str, hours: float = 24) -> str:
    """[read-only] State changes of one entity during the last N hours (max 168)."""
    args = {"entity_id": entity_id, "hours": hours}
    try:
        rows = ctx().ha.get_history(entity_id, min(max(hours, 0.1), 168))
        changes = [{"state": r.get("state"), "at": r.get("last_changed")} for r in rows]
        return _out("get_history", args, {"entity_id": entity_id,
                                          "changes": changes[-MAX_ITEMS:]})
    except HAError as exc:
        return _err("get_history", args, exc)


@mcp.tool(structured_output=False)
def get_logbook(hours: float = 24, entity_id: str = "") -> str:
    """[read-only] Logbook entries (what happened and why) for the last N hours (max 168),
    optionally for one entity."""
    args = {"hours": hours, "entity_id": entity_id}
    try:
        rows = ctx().ha.get_logbook(min(max(hours, 0.1), 168), entity_id or None)
        keep = ("when", "name", "message", "entity_id", "state", "context_event_type",
                "context_entity_id", "context_message")
        entries = [{k: r[k] for k in keep if k in r} for r in rows]
        return _out("get_logbook", args, {"entries": entries[-MAX_ITEMS:]})
    except HAError as exc:
        return _err("get_logbook", args, exc)


@mcp.tool(structured_output=False)
def list_automations() -> str:
    """[read-only] List automations with automation_id, enabled state (on/off) and last_triggered."""
    try:
        items = []
        for s in ctx().ha.get_states():
            if not s["entity_id"].startswith("automation."):
                continue
            attrs = s.get("attributes") or {}
            items.append({"automation_id": attrs.get("id"), "entity_id": s["entity_id"],
                          "alias": attrs.get("friendly_name"), "state": s.get("state"),
                          "last_triggered": attrs.get("last_triggered")})
        return _out("list_automations", {}, {"automations": items})
    except HAError as exc:
        return _err("list_automations", {}, exc)


@mcp.tool(structured_output=False)
def inspect_automation(automation_id: str) -> str:
    """[read-only] Health check of one automation: its config, whether it is enabled,
    last_triggered, and the current state of every entity it references
    (missing or unavailable entities are flagged)."""
    args = {"automation_id": automation_id}
    try:
        c = ctx()
        config = c.ha.get_automation_config(automation_id)
        if config is None:
            return _out("inspect_automation", args, {"exists": False})
        state = _find_automation_state(automation_id)
        referenced = []
        for eid in sorted(extract_entity_ids(config)):
            es = c.ha.get_state(eid)
            referenced.append({
                "entity_id": eid,
                "exists": es is not None,
                "state": es.get("state") if es else None,
                "last_changed": es.get("last_changed") if es else None,
                "flag": ("MISSING" if es is None else
                         "UNAVAILABLE" if es.get("state") in {"unavailable", "unknown"} else None),
            })
        attrs = (state or {}).get("attributes") or {}
        return _out("inspect_automation", args, {
            "exists": True,
            "entity_id": (state or {}).get("entity_id"),
            "enabled": (state or {}).get("state") == "on",
            "last_triggered": attrs.get("last_triggered"),
            "config": config,
            "referenced_entities": referenced,
        })
    except HAError as exc:
        return _err("inspect_automation", args, exc)


@mcp.tool(structured_output=False)
def get_automation_config(automation_id: str) -> str:
    """[read-only] Raw configuration of one automation."""
    args = {"automation_id": automation_id}
    try:
        cfg = ctx().ha.get_automation_config(automation_id)
        return _out("get_automation_config", args, {"exists": cfg is not None, "config": cfg})
    except HAError as exc:
        return _err("get_automation_config", args, exc)


@mcp.tool(structured_output=False)
def validate_automation(config_yaml: str) -> str:
    """[read-only] Check an automation config (YAML) against the live system and the safety policy
    before proposing it. Catches unknown entities, impossible states (e.g. a temperature sensor
    'to: white'), wrong trigger types and policy violations."""
    args = {"config_yaml": config_yaml}
    try:
        c = ctx()
        result = AutomationValidator(c.ha.get_states(), c.policy).validate(config_yaml)
        return _out("validate_automation", args, result.to_dict())
    except HAError as exc:
        return _err("validate_automation", args, exc)


# ====================================================================== 提案工具
@mcp.tool(structured_output=False)
def propose_automation(config_yaml: str, reason: str) -> str:
    """[proposal] Propose creating or updating an automation. This does NOT change the system:
    it is validated, stored as a pending change and must be approved by a human.
    Returns change_id on success, or the validation errors to fix."""
    args = {"config_yaml": config_yaml, "reason": reason}
    try:
        c = ctx()
        result = AutomationValidator(c.ha.get_states(), c.policy).validate(config_yaml)
        if not result.ok:
            c.audit.write("proposal.rejected_by_validation", "agent", errors=result.errors)
            return _out("propose_automation", args, {
                "status": "rejected_by_validation", "errors": result.errors,
                "warnings": result.warnings})
        cfg = result.config or {}
        change = c.store.create("automation", {"config": cfg},
                                summary=f"建立/更新自動化：{cfg.get('alias')}", reason=reason)
        c.audit.write("proposal.created", "agent", change_id=change["id"], kind="automation")
        return _out("propose_automation", args, {
            "status": "pending_approval", "change_id": change["id"],
            "warnings": result.warnings, "config": cfg,
            "note": "A human must approve this change before it takes effect."})
    except HAError as exc:
        return _err("propose_automation", args, exc)


@mcp.tool(structured_output=False)
def propose_service_call(domain: str, service: str, entity_ids: list[str], reason: str,
                         data: dict | None = None) -> str:
    """[proposal] Propose calling a Home Assistant service, e.g. domain='input_boolean',
    service='turn_on'. This does NOT change the system: it is checked against the safety policy,
    stored as a pending change and must be approved by a human."""
    args = {"domain": domain, "service": service, "entity_ids": entity_ids,
            "reason": reason, "data": data}
    try:
        c = ctx()
        errors = c.policy.check_service_call(domain, service, entity_ids)
        validator = AutomationValidator(c.ha.get_states(), c.policy)
        errors += [e for eid in entity_ids if eid != "all" and (e := validator.check_entity_exists(eid))]
        if errors:
            c.audit.write("proposal.rejected_by_policy", "agent", errors=errors, args=args)
            return _out("propose_service_call", args,
                        {"status": "rejected_by_policy", "errors": errors})
        change = c.store.create(
            "service_call",
            {"domain": domain, "service": service, "entity_ids": entity_ids, "data": data or {}},
            summary=f"呼叫 {domain}.{service}：{', '.join(entity_ids)}", reason=reason)
        c.audit.write("proposal.created", "agent", change_id=change["id"], kind="service_call")
        return _out("propose_service_call", args, {
            "status": "pending_approval", "change_id": change["id"],
            "note": "A human must approve this change before it takes effect."})
    except HAError as exc:
        return _err("propose_service_call", args, exc)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
