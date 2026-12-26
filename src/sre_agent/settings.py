"""從環境變數讀取設定。機密（token、API key）只來自環境變數，不寫在程式碼裡。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(path: str | Path = ".env") -> None:
    """極簡的 .env 讀取器：只設定尚未存在的環境變數，避免多一個相依套件。"""
    p = Path(path)
    if not p.is_file():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    ha_url: str
    ha_token: str
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_temperature: float | None
    max_steps: int
    disabled_tools: frozenset[str]
    data_dir: Path
    policy_path: Path
    approver_token: str
    require_gateway: bool
    # ---- 網頁展示（雲端部署）----
    demo_user: str = "demo"
    demo_password: str = ""          # 留空代表不啟用網頁登入（只建議在本機使用）
    enable_lab_api: bool = False     # 網頁上的「重設環境、注入故障」按鈕
    max_chats_per_day: int = 50      # 每日提問上限，避免 LLM 費用失控
    chat_cooldown_seconds: float = 5.0
    require_demo_password: bool = False  # 雲端部署時為 true：沒有設定密碼就拒絕啟動

    @property
    def db_path(self) -> Path:
        return self.data_dir / "changes.db"

    @property
    def audit_path(self) -> Path:
        return self.data_dir / "audit.jsonl"


def get_settings() -> Settings:
    temperature = os.getenv("LLM_TEMPERATURE", "0").strip()
    data_dir = Path(os.getenv("DATA_DIR", "./data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        ha_url=os.getenv("HA_URL", "http://localhost:8123").rstrip("/"),
        ha_token=os.getenv("HA_TOKEN", ""),
        llm_base_url=os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
        llm_api_key=os.getenv("LLM_API_KEY", ""),
        llm_model=os.getenv("LLM_MODEL", "gpt-4.1-mini"),
        llm_temperature=float(temperature) if temperature else None,
        max_steps=int(os.getenv("AGENT_MAX_STEPS", "12")),
        disabled_tools=frozenset(
            t.strip() for t in os.getenv("DISABLED_TOOLS", "").split(",") if t.strip()
        ),
        data_dir=data_dir,
        policy_path=Path(os.getenv("POLICY_PATH", "./config/policy.yaml")),
        approver_token=os.getenv("APPROVER_TOKEN", ""),
        require_gateway=_bool("REQUIRE_GATEWAY", False),
        demo_user=os.getenv("DEMO_USER", "demo"),
        demo_password=os.getenv("DEMO_PASSWORD", ""),
        enable_lab_api=_bool("ENABLE_LAB_API", False),
        max_chats_per_day=int(os.getenv("MAX_CHATS_PER_DAY", "50")),
        chat_cooldown_seconds=float(os.getenv("CHAT_COOLDOWN_SECONDS", "5")),
        require_demo_password=_bool("REQUIRE_DEMO_PASSWORD", False),
    )
