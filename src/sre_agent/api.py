"""HTTP API（FastAPI）。正式環境中只透過 Kong Gateway 對外，見 docker-compose.yml。

路由：
  POST /agent/chat                          操作員：問問題 / 要求診斷 / 要求建立自動化
  GET  /agent/changes[?status=pending]      操作員：查看提案
  GET  /agent/changes/{id}
  POST /agent/admin/changes/{id}/approve    核准者：核准並執行
  POST /agent/admin/changes/{id}/reject
  POST /agent/admin/changes/{id}/rollback
  GET  /agent/admin/audit                   核准者：最近的稽核紀錄
  GET  /agent/healthz

/agent/admin/* 在 Kong 上只允許 approvers 群組，API 本身也會再檢查一次（縱深防禦）。
"""

from __future__ import annotations

import hmac
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from .agent import SREAgent
from .audit import AuditLog
from .executor import ChangeError, Executor
from .ha_client import HAClient, HAError
from .policy import Policy
from .settings import get_settings, load_dotenv
from .store import ChangeStore

load_dotenv()
settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    ha = HAClient(settings.ha_url, settings.ha_token)
    store, audit = ChangeStore(settings.db_path), AuditLog(settings.audit_path)
    app.state.ha, app.state.store, app.state.audit = ha, store, audit
    app.state.executor = Executor(ha, store, audit, Policy.load(settings.policy_path))
    async with SREAgent(settings) as agent:
        app.state.agent = agent
        yield


app = FastAPI(title="HA SRE Agent", version="0.1.0", lifespan=lifespan)
router = APIRouter(prefix="/agent")


# ---------------------------------------------------------------------- 身分
def caller(request: Request) -> str:
    if settings.require_gateway:
        return request.headers.get("x-consumer-username", "unknown")
    return "local"


def require_approver(request: Request) -> str:
    if settings.require_gateway:
        groups = {g.strip() for g in request.headers.get("x-consumer-groups", "").split(",")}
        if "approvers" not in groups:
            raise HTTPException(403, "需要 approvers 權限")
        return request.headers.get("x-consumer-username", "unknown")
    token = request.headers.get("x-approver-token", "")
    if not settings.approver_token or not hmac.compare_digest(token, settings.approver_token):
        raise HTTPException(403, "需要有效的 X-Approver-Token")
    return "local-approver"


# ---------------------------------------------------------------------- 路由
class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class RejectRequest(BaseModel):
    reason: str = Field(default="", max_length=500)


@router.post("/chat")
async def chat(body: ChatRequest, request: Request, who: str = Depends(caller)):
    audit: AuditLog = request.app.state.audit
    audit.write("chat.request", who, message=body.message)
    run = await request.app.state.agent.run(body.message)
    audit.write("chat.response", who, report=run.report, tool_calls=run.tool_calls,
                latency_s=run.latency_s, error=run.error)
    store: ChangeStore = request.app.state.store
    return {
        "report": run.report,
        "pending_changes": [store.get(cid) for cid in run.change_ids],
        "trace": [{"tool": s.tool, "args": s.args, "is_error": s.is_error,
                   "latency_s": s.latency_s} for s in run.steps],
        "metrics": {"latency_s": run.latency_s, "tool_calls": run.tool_calls,
                    "llm_calls": run.llm_calls, "prompt_tokens": run.prompt_tokens,
                    "completion_tokens": run.completion_tokens},
        "error": run.error,
    }


@router.get("/changes")
def list_changes(request: Request, status: str | None = None, limit: int = 50):
    return request.app.state.store.list(status=status, limit=min(limit, 200))


@router.get("/changes/{change_id}")
def get_change(change_id: str, request: Request):
    change = request.app.state.store.get(change_id)
    if change is None:
        raise HTTPException(404, "找不到提案")
    return change


def _run(fn, *args):
    try:
        return fn(*args)
    except ChangeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/admin/changes/{change_id}/approve")
def approve(change_id: str, request: Request, who: str = Depends(require_approver)):
    return _run(request.app.state.executor.approve, change_id, who)


@router.post("/admin/changes/{change_id}/reject")
def reject(change_id: str, body: RejectRequest, request: Request,
           who: str = Depends(require_approver)):
    return _run(request.app.state.executor.reject, change_id, who, body.reason)


@router.post("/admin/changes/{change_id}/rollback")
def rollback(change_id: str, request: Request, who: str = Depends(require_approver)):
    return _run(request.app.state.executor.rollback, change_id, who)


@router.get("/admin/audit")
def audit_tail(request: Request, n: int = 50, _: str = Depends(require_approver)):
    return request.app.state.audit.tail(min(n, 500))


@router.get("/healthz")
def healthz(request: Request):
    try:
        request.app.state.ha.ping()
        return {"status": "ok", "home_assistant": "reachable"}
    except HAError as exc:
        raise HTTPException(503, f"Home Assistant 無法連線：{exc}") from exc


app.include_router(router)
