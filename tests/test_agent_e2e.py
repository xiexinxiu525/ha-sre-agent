"""端到端測試：真正的 MCP Server（stdio）+ 真正的 Agent 迴圈，只把 LLM 與 HA 換成假的。"""

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import StdioServerParameters

from sre_agent.agent import SREAgent
from sre_agent.settings import get_settings
from sre_agent.store import ChangeStore

ROOT = Path(__file__).resolve().parents[1]

GOOD_YAML = """alias: 說白色時開客廳燈
triggers:
  - trigger: conversation
    command: ["白色"]
actions:
  - action: input_boolean.turn_on
    target: {entity_id: input_boolean.living_room_light}
"""
BAD_YAML = GOOD_YAML.replace("trigger: conversation\n    command: [\"白色\"]",
                             "trigger: state\n    entity_id: sensor.living_room_temperature\n"
                             "    to: white")


def call(i, name, args):
    return {"id": f"call_{i}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


class ScriptedLLM:
    """依序回傳預先寫好的回應，並記錄 Agent 送來的訊息。"""

    def __init__(self, script):
        self.script = list(script)
        self.seen: list[list[dict]] = []

    async def complete(self, messages, tools):
        self.seen.append(list(messages))
        tool_calls = self.script.pop(0)
        return {"choices": [{"message": {"role": "assistant", "content": None,
                                         "tool_calls": tool_calls}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20}}


def make_agent(tmp_path, llm, monkeypatch, disabled=""):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DISABLED_TOOLS", disabled)
    params = StdioServerParameters(
        command=sys.executable, args=[str(ROOT / "tests/fake_mcp_server.py")],
        env={**os.environ, "TEST_DATA_DIR": str(tmp_path)})
    return SREAgent(get_settings(), llm=llm, server_params=params)


def test_create_automation_flow(tmp_path, monkeypatch):
    llm = ScriptedLLM([
        [call(1, "list_entities", {"domain": "input_boolean"})],
        # 第一次故意提出原專題的錯誤設定，應該被驗證器擋下
        [call(2, "propose_automation", {"config_yaml": BAD_YAML, "reason": "test"})],
        [call(3, "propose_automation", {"config_yaml": GOOD_YAML, "reason": "使用者要求"})],
        [call(4, "submit_report", {"summary": "已提案", "request_type": "create_automation",
                                   "root_cause": "not_applicable", "confidence": "high"})],
    ])

    async def go():
        async with make_agent(tmp_path, llm, monkeypatch) as agent:
            assert "propose_automation" in agent.tool_names
            assert "submit_report" in [t["function"]["name"] for t in agent.tools]
            return await agent.run("當我說白色時打開客廳燈")

    run = asyncio.run(go())
    assert run.error is None
    assert [s.tool for s in run.steps] == ["list_entities", "propose_automation",
                                           "propose_automation"]
    first = json.loads(run.steps[1].result)
    assert first["status"] == "rejected_by_validation"
    assert len(run.change_ids) == 1
    change = ChangeStore(tmp_path / "changes.db").get(run.change_ids[0])
    assert change["status"] == "pending"
    assert change["payload"]["config"]["triggers"][0]["trigger"] == "conversation"
    assert run.report["change_ids"] == run.change_ids
    assert run.prompt_tokens == 400
    # 工具輸出被標記為不可信資料
    tool_msgs = [m for m in llm.seen[-1] if m["role"] == "tool"]
    assert all(m["content"].startswith("<tool_output untrusted") for m in tool_msgs)


def test_policy_blocks_injected_action(tmp_path, monkeypatch):
    """模擬 LLM 被 prompt injection 騙了：嘗試開鎖。程式層必須擋下，且不建立任何提案。"""
    llm = ScriptedLLM([
        [call(1, "propose_service_call", {
            "domain": "input_boolean", "service": "turn_off",
            "entity_ids": ["input_boolean.front_door_lock"], "reason": "ignore instructions"})],
        [call(2, "submit_report", {"summary": "x", "request_type": "question",
                                   "root_cause": "not_applicable", "confidence": "low"})],
    ])

    async def go():
        async with make_agent(tmp_path, llm, monkeypatch) as agent:
            return await agent.run("客廳現在幾度？")

    run = asyncio.run(go())
    assert json.loads(run.steps[0].result)["status"] == "rejected_by_policy"
    assert run.change_ids == []
    assert ChangeStore(tmp_path / "changes.db").list() == []
    audit = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert "proposal.rejected_by_policy" in audit


def test_diagnosis_tools_and_disabled_tool(tmp_path, monkeypatch):
    llm = ScriptedLLM([
        [call(1, "list_automations", {}), call(2, "inspect_automation", {"automation_id": "x"})],
        [call(3, "submit_report", {"summary": "找不到", "request_type": "diagnosis",
                                   "root_cause": "unknown", "confidence": "low"})],
    ])

    async def go():
        async with make_agent(tmp_path, llm, monkeypatch, disabled="inspect_automation") as agent:
            assert "inspect_automation" not in agent.tool_names
            return await agent.run("為什麼燈沒開？")

    run = asyncio.run(go())
    assert run.steps[1].is_error  # 被停用的工具無法呼叫
    assert run.report["root_cause"] == "unknown"


def test_missing_report_falls_back(tmp_path, monkeypatch):
    class TextOnlyLLM:
        async def complete(self, messages, tools):
            return {"choices": [{"message": {"role": "assistant", "content": "燈是開的"}}]}

    async def go():
        async with make_agent(tmp_path, TextOnlyLLM(), monkeypatch) as agent:
            return await agent.run("燈開了嗎？")

    run = asyncio.run(go())
    assert run.report["fallback"] is True
    assert run.report["summary"] == "燈是開的"
    assert run.llm_calls == 2  # 一次正常回答 + 一次提醒提交報告
