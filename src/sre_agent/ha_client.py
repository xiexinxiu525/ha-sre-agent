"""Home Assistant REST API 的薄封裝。

只使用官方 REST API（https://developers.home-assistant.io/docs/api/rest/），
以及 UI 也在使用的自動化設定端點 /api/config/automation/config/<id>。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import requests


class HAError(RuntimeError):
    """Home Assistant API 呼叫失敗。訊息中不會包含 token。"""


class HAClient:
    def __init__(self, base_url: str, token: str, timeout: float = 10.0,
                 session: requests.Session | None = None):
        if not token:
            raise HAError("HA_TOKEN 未設定，請在 .env 填入 Home Assistant 長期存取權杖")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._s = session or requests.Session()
        self._s.headers.update({
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        })

    # ------------------------------------------------------------------ 基礎
    def _request(self, method: str, path: str, *, allow_404: bool = False,
                 **kwargs: Any) -> Any:
        url = f"{self.base_url}{path}"
        try:
            r = self._s.request(method, url, timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:
            raise HAError(f"無法連線到 Home Assistant（{method} {path}）：{type(exc).__name__}") from exc
        if allow_404 and r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise HAError(f"{method} {path} 失敗：HTTP {r.status_code} {r.text[:300]}")
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError:
            return r.text

    @staticmethod
    def _ts(hours_ago: float) -> str:
        start = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        return quote(start.isoformat(timespec="seconds"), safe="")

    # ------------------------------------------------------------------ 讀取
    def ping(self) -> dict:
        return self._request("GET", "/api/")

    def get_states(self) -> list[dict]:
        return self._request("GET", "/api/states") or []

    def get_state(self, entity_id: str) -> dict | None:
        return self._request("GET", f"/api/states/{entity_id}", allow_404=True)

    def get_history(self, entity_id: str, hours: float = 24) -> list[dict]:
        data = self._request(
            "GET", f"/api/history/period/{self._ts(hours)}",
            params={"filter_entity_id": entity_id, "minimal_response": "", "no_attributes": ""},
        ) or []
        return data[0] if data else []

    def get_logbook(self, hours: float = 24, entity_id: str | None = None) -> list[dict]:
        params = {"entity": entity_id} if entity_id else None
        return self._request("GET", f"/api/logbook/{self._ts(hours)}", params=params) or []

    def get_automation_config(self, automation_id: str) -> dict | None:
        return self._request("GET", f"/api/config/automation/config/{automation_id}",
                             allow_404=True)

    # ------------------------------------------------------------------ 寫入
    # 這些方法只會被 executor（人工核准後）與實驗用的 lab 模組呼叫，
    # 不會直接暴露成 Agent 的工具。
    def call_service(self, domain: str, service: str, data: dict | None = None) -> Any:
        return self._request("POST", f"/api/services/{domain}/{service}", json=data or {})

    def save_automation_config(self, automation_id: str, config: dict) -> Any:
        return self._request("POST", f"/api/config/automation/config/{automation_id}",
                             json=config)

    def delete_automation_config(self, automation_id: str) -> Any:
        return self._request("DELETE", f"/api/config/automation/config/{automation_id}",
                             allow_404=True)

    def set_state(self, entity_id: str, state: str, attributes: dict | None = None) -> Any:
        """直接寫入狀態機。僅供實驗環境建立模擬感測器與注入故障使用。"""
        return self._request("POST", f"/api/states/{entity_id}",
                             json={"state": state, "attributes": attributes or {}})
