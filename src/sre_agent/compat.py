"""MCP Python SDK 1.x 與 2.x 的相容層。

2.x 把 FastMCP 改名為 MCPServer，結果物件的欄位也從 camelCase 改成 snake_case。
"""

from __future__ import annotations

from typing import Any

try:  # mcp >= 2
    from mcp.server.mcpserver import MCPServer as MCPServerClass
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServerClass  # type: ignore[no-redef]


def tool_input_schema(tool: Any) -> dict:
    return getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {
        "type": "object", "properties": {}}


def result_is_error(result: Any) -> bool:
    return bool(getattr(result, "is_error", None) or getattr(result, "isError", None))


def result_text(result: Any) -> str:
    parts = [getattr(c, "text", "") for c in getattr(result, "content", []) or []]
    return "\n".join(p for p in parts if p)


__all__ = ["MCPServerClass", "tool_input_schema", "result_is_error", "result_text"]
