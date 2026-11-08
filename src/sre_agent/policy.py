"""安全政策：決定 Agent「能提案什麼」。由程式強制執行，而不是寫在 prompt 裡拜託模型遵守。"""

from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Policy:
    allowed_service_domains: frozenset[str]
    denied_entities: tuple[str, ...] = ()
    max_entities_per_action: int = 3
    denied_services: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def load(cls, path: str | Path) -> "Policy":
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return cls(
            allowed_service_domains=frozenset(data.get("allowed_service_domains", [])),
            denied_entities=tuple(data.get("denied_entities", [])),
            max_entities_per_action=int(data.get("max_entities_per_action", 3)),
            denied_services=frozenset(data.get("denied_services", [])),
        )

    def is_denied_entity(self, entity_id: str) -> bool:
        return any(fnmatch(entity_id, pattern) for pattern in self.denied_entities)

    def check_service_call(self, domain: str, service: str, entity_ids: list[str]) -> list[str]:
        """回傳違反政策的原因；空清單代表通過。"""
        errors: list[str] = []
        full = f"{domain}.{service}"
        if domain not in self.allowed_service_domains:
            errors.append(f"不允許呼叫 {domain} 的服務（允許：{sorted(self.allowed_service_domains)}）")
        if full in self.denied_services:
            errors.append(f"服務 {full} 被政策禁止")
        if not entity_ids:
            errors.append(f"{full} 必須明確指定 entity_id，不能對全部實體動作")
        for eid in entity_ids:
            if eid == "all":
                errors.append("不允許使用 entity_id: all")
            elif self.is_denied_entity(eid):
                errors.append(f"{eid} 是受保護的實體，Agent 不能對它提出變更")
        if len(entity_ids) > self.max_entities_per_action:
            errors.append(
                f"單一動作影響 {len(entity_ids)} 個實體，超過上限 {self.max_entities_per_action}"
            )
        return errors
