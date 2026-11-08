"""稽核紀錄：每一次工具呼叫、提案、核准、執行、回滾都寫一行 JSON。"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from .store import now_iso

MAX_FIELD_CHARS = 2000
_lock = threading.Lock()


def _truncate(value: Any) -> Any:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if len(text) > MAX_FIELD_CHARS:
        return text[:MAX_FIELD_CHARS] + f"...(截斷，共 {len(text)} 字元)"
    return value


class AuditLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, event: str, actor: str, **data: Any) -> None:
        record = {"ts": now_iso(), "event": event, "actor": actor, "pid": os.getpid(),
                  **{k: _truncate(v) for k, v in data.items()}}
        line = json.dumps(record, ensure_ascii=False, default=str)
        with _lock, self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def tail(self, n: int = 50) -> list[dict]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()[-n:]
        return [json.loads(line) for line in lines if line.strip()]
