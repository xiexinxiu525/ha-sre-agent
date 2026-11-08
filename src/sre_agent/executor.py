"""執行人工核准後的變更。這是整個系統中唯一會「寫入」Home Assistant 的地方。

設計重點：
1. 核准時重新驗證：提案建立後系統狀態可能已經改變。
2. 執行前備份：自動化設定或實體狀態先存起來，才能回滾。
3. 執行後確認：寫入後再讀回來，確認真的生效。
4. 每一步都寫稽核紀錄。
"""

from __future__ import annotations

from typing import Any

from .audit import AuditLog
from .ha_client import HAError
from .policy import Policy
from .store import ChangeStore, now_iso
from .validator import AutomationValidator


class ChangeError(RuntimeError):
    pass


def revalidate(change: dict, ha: Any, policy: Policy) -> list[str]:
    """以目前的系統狀態重新檢查提案，回傳錯誤清單。"""
    validator = AutomationValidator(ha.get_states(), policy)
    payload = change["payload"]
    if change["kind"] == "automation":
        return validator.validate(payload["config"]).errors
    if change["kind"] == "service_call":
        errors = policy.check_service_call(payload["domain"], payload["service"],
                                           payload["entity_ids"])
        errors += [e for eid in payload["entity_ids"]
                   if (e := validator.check_entity_exists(eid))]
        return errors
    return [f"未知的提案類型 {change['kind']}"]


class Executor:
    def __init__(self, ha: Any, store: ChangeStore, audit: AuditLog, policy: Policy):
        self.ha, self.store, self.audit, self.policy = ha, store, audit, policy

    def _require(self, change_id: str, status: str) -> dict:
        change = self.store.get(change_id)
        if change is None:
            raise ChangeError(f"找不到提案 {change_id}")
        if change["status"] != status:
            raise ChangeError(f"提案 {change_id} 目前狀態為 {change['status']}，無法執行此操作")
        return change

    # ------------------------------------------------------------------ 核准
    def approve(self, change_id: str, actor: str) -> dict:
        change = self._require(change_id, "pending")
        self.audit.write("change.approve_requested", actor, change_id=change_id)

        errors = revalidate(change, self.ha, self.policy)
        if errors:
            self.audit.write("change.revalidation_failed", actor, change_id=change_id, errors=errors)
            return self.store.update(change_id, expect_status="pending", status="failed",
                                     decided_by=actor, decided_at=now_iso(),
                                     result={"errors": errors, "stage": "revalidation"})

        # 先把狀態改成 executing，避免兩個人同時核准同一筆
        self.store.update(change_id, expect_status="pending", status="executing",
                          decided_by=actor, decided_at=now_iso())
        try:
            if change["kind"] == "automation":
                backup, result = self._apply_automation(change["payload"]["config"])
            else:
                backup, result = self._apply_service_call(change["payload"])
        except HAError as exc:
            self.audit.write("change.failed", actor, change_id=change_id, error=str(exc))
            return self.store.update(change_id, status="failed", result={"error": str(exc)})

        self.audit.write("change.executed", actor, change_id=change_id, result=result)
        return self.store.update(change_id, status="executed", executed_at=now_iso(),
                                 backup=backup, result=result)

    def reject(self, change_id: str, actor: str, reason: str = "") -> dict:
        self._require(change_id, "pending")
        self.audit.write("change.rejected", actor, change_id=change_id, reason=reason)
        return self.store.update(change_id, expect_status="pending", status="rejected",
                                 decided_by=actor, decided_at=now_iso(),
                                 result={"rejected_reason": reason})

    # ------------------------------------------------------------------ 回滾
    def rollback(self, change_id: str, actor: str) -> dict:
        change = self._require(change_id, "executed")
        backup = change.get("backup") or {}
        notes: list[str] = []
        try:
            if change["kind"] == "automation":
                auto_id = change["payload"]["config"]["id"]
                if backup.get("previous_config"):
                    self.ha.save_automation_config(auto_id, backup["previous_config"])
                    notes.append(f"已還原自動化 {auto_id} 的舊設定")
                else:
                    self.ha.delete_automation_config(auto_id)
                    notes.append(f"已刪除新建立的自動化 {auto_id}")
            else:
                for eid, prev in (backup.get("previous_states") or {}).items():
                    domain = eid.split(".", 1)[0]
                    if domain in {"input_boolean", "switch", "light", "fan"} and prev in {"on", "off"}:
                        self.ha.call_service(domain, f"turn_{prev}", {"entity_id": eid})
                        notes.append(f"{eid} 已還原為 {prev}")
                    else:
                        notes.append(f"{eid} 無法自動還原（先前狀態 {prev}），請人工處理")
        except HAError as exc:
            self.audit.write("change.rollback_failed", actor, change_id=change_id, error=str(exc))
            raise ChangeError(f"回滾失敗：{exc}") from exc

        self.audit.write("change.rolled_back", actor, change_id=change_id, notes=notes)
        return self.store.update(change_id, expect_status="executed", status="rolled_back",
                                 result={**(change.get("result") or {}), "rollback": notes})

    # ------------------------------------------------------------------ 內部
    def _apply_automation(self, config: dict) -> tuple[dict, dict]:
        auto_id = config["id"]
        previous = self.ha.get_automation_config(auto_id)
        self.ha.save_automation_config(auto_id, config)
        saved = self.ha.get_automation_config(auto_id)
        verified = bool(saved) and saved.get("alias") == config.get("alias")
        return ({"previous_config": previous},
                {"automation_id": auto_id, "verified": verified,
                 "action": "updated" if previous else "created"})

    def _apply_service_call(self, payload: dict) -> tuple[dict, dict]:
        entity_ids = payload["entity_ids"]
        previous = {eid: (self.ha.get_state(eid) or {}).get("state") for eid in entity_ids}
        data = {**(payload.get("data") or {}), "entity_id": entity_ids}
        self.ha.call_service(payload["domain"], payload["service"], data)
        after = {eid: (self.ha.get_state(eid) or {}).get("state") for eid in entity_ids}
        return ({"previous_states": previous},
                {"service": f"{payload['domain']}.{payload['service']}", "states_after": after})
