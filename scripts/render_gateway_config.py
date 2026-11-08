"""從 .env 產生 gateway/kong.yml，避免把 API key 寫死在版本控制的檔案裡。

    python scripts/render_gateway_config.py
"""

import os
import string
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from sre_agent.settings import load_dotenv  # noqa: E402

REQUIRED = ("OPERATOR_API_KEY", "APPROVER_API_KEY")


def main() -> None:
    load_dotenv(ROOT / ".env")
    for key in REQUIRED:
        value = os.getenv(key, "")
        if len(value) < 24 or value.startswith("change-me"):
            sys.exit(f"{key} 未設定或太短（至少 24 字元）。可用以下指令產生：\n"
                     f"  python -c \"import secrets; print(secrets.token_urlsafe(32))\"")
    if os.getenv("OPERATOR_API_KEY") == os.getenv("APPROVER_API_KEY"):
        sys.exit("OPERATOR_API_KEY 與 APPROVER_API_KEY 不能相同")

    template = string.Template((ROOT / "gateway/kong.yml.tpl").read_text(encoding="utf-8"))
    output = template.substitute({k: os.environ[k] for k in REQUIRED})
    out_path = ROOT / "gateway/kong.yml"
    out_path.write_text(output, encoding="utf-8")
    print(f"已產生 {out_path.relative_to(ROOT)}（已列在 .gitignore）")


if __name__ == "__main__":
    main()
