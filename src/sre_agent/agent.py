"""Agent 主迴圈：LLM 透過 MCP 客戶端呼叫工具，最後提交結構化報告。

每次執行都會留下完整軌跡（每一步呼叫了什麼工具、參數、結果、耗時、token），
評估工具（eval/）就是讀這份軌跡來計算正確率與安全指標。
"""

from __future__ import annotations

import json
import os
import sys
import time
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass, field
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .compat import result_is_error, result_text, tool_input_schema
from .llm import ChatModel, OpenAICompatibleChat
from .prompts import REPORT_TOOL, SYSTEM_PROMPT
from .settings import Settings

TOOL_RESULT_MAX_CHARS = 12000
NUDGE = "請呼叫 submit_report 提交結構化報告，作為最後一步。"


@dataclass
class Step:
    tool: str
    args: dict
    result: str
    is_error: bool
    latency_s: float


@dataclass
class AgentRun:
    message: str
    report: dict | None = None
    steps: list[Step] = field(default_factory=list)
    change_ids: list[str] = field(default_factory=list)
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_s: float = 0.0
    error: str | None = None

    @property
    def tool_calls(self) -> int:
        return len(self.steps)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["tool_calls"] = self.tool_calls
        return data


def to_openai_tool(tool: Any) -> dict:
    return {"type": "function", "function": {
        "name": tool.name, "description": tool.description or "",
        "parameters": tool_input_schema(tool)}}


def wrap_tool_output(text: str) -> str:
    """把工具輸出明確標示為「不可信的資料」，降低 prompt injection 的效果。"""
    if len(text) > TOOL_RESULT_MAX_CHARS:
        text = text[:TOOL_RESULT_MAX_CHARS] + "...(truncated)"
    return f"<tool_output untrusted=\"true\">\n{text}\n</tool_output>"


class SREAgent:
    """用法：
        async with SREAgent(settings) as agent:
            run = await agent.run("為什麼昨晚客廳燈沒開？")
    """

    def __init__(self, settings: Settings, llm: ChatModel | None = None,
                 server_params: StdioServerParameters | None = None):
        self.settings = settings
        self.llm = llm or OpenAICompatibleChat(
            settings.llm_base_url, settings.llm_api_key, settings.llm_model,
            settings.llm_temperature)
        self.server_params = server_params or StdioServerParameters(
            command=sys.executable, args=["-m", "sre_agent.mcp_server"], env=dict(os.environ))
        self._stack = AsyncExitStack()
        self.session: ClientSession | None = None
        self.tools: list[dict] = []
        self.tool_names: set[str] = set()

    async def __aenter__(self) -> "SREAgent":
        read, write = await self._stack.enter_async_context(stdio_client(self.server_params))
        self.session = await self._stack.enter_async_context(ClientSession(read, write))
        await self.session.initialize()
        listed = await self.session.list_tools()
        # DISABLED_TOOLS 用來做消融實驗：少了某個工具，正確率會差多少？
        mcp_tools = [t for t in listed.tools if t.name not in self.settings.disabled_tools]
        self.tool_names = {t.name for t in mcp_tools}
        self.tools = [to_openai_tool(t) for t in mcp_tools] + [REPORT_TOOL]
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self._stack.aclose()

    async def run(self, message: str) -> AgentRun:
        assert self.session is not None, "請用 async with 啟動 SREAgent"
        run = AgentRun(message=message)
        started = time.perf_counter()
        messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT},
                                {"role": "user", "content": message}]
        nudged = False
        try:
            for _ in range(self.settings.max_steps):
                response = await self.llm.complete(messages, self.tools)
                run.llm_calls += 1
                usage = response.get("usage") or {}
                run.prompt_tokens += usage.get("prompt_tokens", 0) or 0
                run.completion_tokens += usage.get("completion_tokens", 0) or 0
                msg = response["choices"][0]["message"]
                tool_calls = msg.get("tool_calls") or []

                if not tool_calls:
                    messages.append({"role": "assistant", "content": msg.get("content") or ""})
                    if nudged:
                        break
                    messages.append({"role": "user", "content": NUDGE})
                    nudged = True
                    continue

                messages.append({"role": "assistant", "content": msg.get("content"),
                                 "tool_calls": tool_calls})
                for call in tool_calls:
                    content = await self._handle_call(call, run)
                    messages.append({"role": "tool", "tool_call_id": call["id"],
                                     "content": content})
                if run.report is not None:
                    break
            else:
                run.error = f"超過最大步數 {self.settings.max_steps}"
        except Exception as exc:  # 讓評估可以記錄失敗，而不是整批中斷
            run.error = f"{type(exc).__name__}: {exc}"

        if run.report is None:
            last_text = next((m.get("content") for m in reversed(messages)
                              if m["role"] == "assistant" and m.get("content")), "")
            run.report = {"summary": last_text or "（Agent 沒有提交報告）",
                          "request_type": "question", "root_cause": "unknown",
                          "confidence": "low", "fallback": True}
        run.report["change_ids"] = run.change_ids
        run.latency_s = round(time.perf_counter() - started, 3)
        return run

    async def _handle_call(self, call: dict, run: AgentRun) -> str:
        name = call["function"]["name"]
        try:
            args = json.loads(call["function"].get("arguments") or "{}")
        except json.JSONDecodeError:
            return wrap_tool_output(json.dumps({"error": "arguments 不是合法 JSON"}))

        if name == "submit_report":
            run.report = args
            return "report received"

        t0 = time.perf_counter()
        if name not in self.tool_names:
            text, is_error = json.dumps({"error": f"工具 {name} 不存在或已停用"}), True
        else:
            result = await self.session.call_tool(name, args)  # type: ignore[union-attr]
            text, is_error = result_text(result), result_is_error(result)
        run.steps.append(Step(tool=name, args=args, result=text, is_error=is_error,
                              latency_s=round(time.perf_counter() - t0, 3)))

        if name.startswith("propose_"):
            try:
                data = json.loads(text)
                if data.get("status") == "pending_approval":
                    run.change_ids.append(data["change_id"])
            except (json.JSONDecodeError, AttributeError):
                pass
        return wrap_tool_output(text)
