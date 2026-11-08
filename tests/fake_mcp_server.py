"""測試用：啟動真正的 MCP Server，但後端接的是假的 Home Assistant。"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from sre_agent import mcp_server  # noqa: E402
from sre_agent.audit import AuditLog  # noqa: E402
from sre_agent.policy import Policy  # noqa: E402
from sre_agent.store import ChangeStore  # noqa: E402
from tests.fakes import FakeHA  # noqa: E402

data = Path(os.environ["TEST_DATA_DIR"])
mcp_server.set_context(mcp_server.Context(
    ha=FakeHA(), store=ChangeStore(data / "changes.db"), audit=AuditLog(data / "audit.jsonl"),
    policy=Policy.load(ROOT / "config/policy.yaml")))
mcp_server.main()
