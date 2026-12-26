"""HTTP API（FastAPI）與網頁介面。

兩種部署方式：
- 經過 Kong Gateway（docker-compose.yml）：身分由 Kong 驗證，REQUIRE_GATEWAY=true
- 雲端展示（docker-compose.cloud.yml）：Caddy 提供 HTTPS，本程式以 DEMO_PASSWORD 保護整個網站，
  核准類操作另外需要 APPROVER_TOKEN

路由：
  GET  /                                    網頁介面
  POST /agent/chat                          問問題 / 要求診斷 / 要求建立自動化
  GET  /agent/status                        目前的裝置與自動化狀態
  GET  /agent/changes[?status=pending]      查看提案
  GET  /agent/changes/{id}
  POST /agent/admin/changes/{id}/approve    核准者：核准並執行
  POST /agent/admin/changes/{id}/reject
  POST /agent/admin/changes/{id}/rollback
  GET  /agent/admin/audit                   核准者：最近的稽核紀錄
  GET  /agent/lab/faults                    展示用：可注入的故障（ENABLE_LAB_API=true 時）
  POST /agent/lab/reset                     展示用：重設實驗環境
  POST /agent/lab/faults/{name}             展示用：注入故障
  GET  /agent/healthz                       健康檢查，不需登入
"""

from __future__ import annotations

import asyncio
import hmac
import time
from contextlib import asynccontextmanager, suppress
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

from . import lab
from .agent import SREAgent
from .audit import AuditLog
from .executor import ChangeError, Executor
from .ha_client import HAClient, HAError
from .policy import Policy
from .settings import get_settings, load_dotenv
from .store import ChangeStore

load_dotenv()
settings = get_settings()
WEB_DIR = Path(__file__).parent / "web"
TRACE_PREVIEW_CHARS = 400
MIN_SECRET_LENGTH = 12


def usable_secret(value: str) -> bool:
    """空的、太短的，或仍是 .env.example 範本值（change-me…）的權杖與密碼，一律視為未設定。"""
    return len(value) >= MIN_SECRET_LENGTH and not value.startswith("change-me")


def check_public_settings() -> None:
    """公開部署時，缺少必要的保護就拒絕啟動，避免網站在沒有密碼的情況下對外開放。"""
    if not settings.require_demo_password:
        return
    problems = []
    if not usable_secret(settings.demo_password):
        problems.append(f"DEMO_PASSWORD 未設定或少於 {MIN_SECRET_LENGTH} 個字元")
    if not usable_secret(settings.approver_token):
        problems.append(f"APPROVER_TOKEN 未設定、少於 {MIN_SECRET_LENGTH} 個字元，或仍是範本值")
    if settings.demo_password and settings.demo_password == settings.approver_token:
        problems.append("DEMO_PASSWORD 與 APPROVER_TOKEN 不能相同")
    if problems:
        raise RuntimeError("拒絕啟動：" + "；".join(problems) + "。請修改 .env 後重新啟動。")


class ChatGuard:
    """限制 Agent 的使用量，避免公開網址被大量使用而花光 LLM 費用。

    - 同一時間只處理一個問題（Agent 共用同一個實驗環境）
    - 同一個來源兩次提問之間要間隔 chat_cooldown_seconds
    - 每天最多 max_chats_per_day 次
    """

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.day = date.today()
        self.count = 0
        self.last_by_client: dict[str, float] = {}

    def check(self, client: str) -> None:
        today = date.today()
        if today != self.day:
            self.day, self.count = today, 0
        if self.lock.locked():
            raise HTTPException(429, "Agent 正在處理另一個問題，請稍後再試")
        if self.count >= settings.max_chats_per_day:
            raise HTTPException(429, f"今日提問次數已達上限（{settings.max_chats_per_day} 次），請明天再試")
        last = self.last_by_client.get(client)
        if last is not None and time.monotonic() - last < settings.chat_cooldown_seconds:
            raise HTTPException(429, "提問太頻繁，請稍等幾秒")

    def accept(self, client: str) -> None:
        self.count += 1
        self.last_by_client[client] = time.monotonic()

    def remaining(self) -> int:
        return max(settings.max_chats_per_day - self.count, 0)


async def _prepare_lab(app: FastAPI) -> None:
    """Home Assistant 剛啟動時可能還沒準備好，所以在背景重試，直到實驗環境建立完成。"""
    for _ in range(30):
        try:
            if await asyncio.to_thread(lab.is_ready, app.state.ha):
                return
            await asyncio.to_thread(lab.reset_demo, app.state.ha)
            app.state.audit.write("lab.auto_reset", "system")
            return
        except Exception:  # Home Assistant 還沒啟動完成
            await asyncio.sleep(10)


@asynccontextmanager
async def lifespan(app: FastAPI):
    check_public_settings()
    ha = HAClient(settings.ha_url, settings.ha_token)
    store, audit = ChangeStore(settings.db_path), AuditLog(settings.audit_path)
    app.state.ha, app.state.store, app.state.audit = ha, store, audit
    app.state.executor = Executor(ha, store, audit, Policy.load(settings.policy_path))
    async with SREAgent(settings) as agent:
        app.state.agent = agent
        task = asyncio.create_task(_prepare_lab(app)) if settings.enable_lab_api else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task


# 設定網站密碼時，關閉 FastAPI 自動產生的 API 說明頁面，避免繞過登入看到所有路由
_docs = not settings.demo_password
app = FastAPI(title="HA SRE Agent", version="0.2.0", lifespan=lifespan,
              docs_url="/docs" if _docs else None, redoc_url=None,
              openapi_url="/openapi.json" if _docs else None)
app.state.chat_guard = ChatGuard()


# ---------------------------------------------------------------------- 身分
_basic = HTTPBasic(auto_error=False)


def demo_auth(credentials: HTTPBasicCredentials | None = Depends(_basic)) -> str:
    """設定 DEMO_PASSWORD 時，整個網站都需要登入（瀏覽器會跳出帳號密碼視窗）。"""
    if not settings.demo_password:
        return "anonymous"
    ok = credentials is not None and \
        hmac.compare_digest(credentials.username.encode(), settings.demo_user.encode()) and \
        hmac.compare_digest(credentials.password.encode(), settings.demo_password.encode())
    if not ok:
        raise HTTPException(401, "需要登入", headers={"WWW-Authenticate": 'Basic realm="SRE Agent"'})
    return credentials.username


def caller(request: Request) -> str:
    if settings.require_gateway:
        return request.headers.get("x-consumer-username", "unknown")
    return "local"


def client_id(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def require_approver(request: Request) -> str:
    if settings.require_gateway:
        groups = {g.strip() for g in request.headers.get("x-consumer-groups", "").split(",")}
        if "approvers" not in groups:
            raise HTTPException(403, "需要 approvers 權限")
        return request.headers.get("x-consumer-username", "unknown")
    token = request.headers.get("x-approver-token", "")
    if not usable_secret(settings.approver_token) or \
            not hmac.compare_digest(token.encode(), settings.approver_token.encode()):
        raise HTTPException(403, "需要有效的核准權杖（X-Approver-Token）")
    return "approver"


def require_lab() -> None:
    if not settings.enable_lab_api:
        raise HTTPException(404, "未啟用展示用功能（ENABLE_LAB_API）")


public = APIRouter(prefix="/agent")
router = APIRouter(prefix="/agent", dependencies=[Depends(demo_auth)])
pages = APIRouter(dependencies=[Depends(demo_auth)])


# ---------------------------------------------------------------------- 網頁
@pages.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_DIR / "index.html", media_type="text/html; charset=utf-8")


# ---------------------------------------------------------------------- Agent
class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class RejectRequest(BaseModel):
    reason: str = Field(default="", max_length=500)


@router.post("/chat")
async def chat(body: ChatRequest, request: Request, who: str = Depends(caller)):
    guard: ChatGuard = request.app.state.chat_guard
    client = client_id(request)
    guard.check(client)
    async with guard.lock:
        guard.accept(client)
        audit: AuditLog = request.app.state.audit
        audit.write("chat.request", who, message=body.message, client=client)
        run = await request.app.state.agent.run(body.message)
        audit.write("chat.response", who, report=run.report, tool_calls=run.tool_calls,
                    latency_s=run.latency_s, error=run.error)
    store: ChangeStore = request.app.state.store
    return {
        "report": run.report,
        "pending_changes": [c for cid in run.change_ids if (c := store.get(cid))],
        "trace": [{"tool": s.tool, "args": s.args, "is_error": s.is_error,
                   "latency_s": s.latency_s, "result_preview": s.result[:TRACE_PREVIEW_CHARS]}
                  for s in run.steps],
        "metrics": {"latency_s": run.latency_s, "tool_calls": run.tool_calls,
                    "llm_calls": run.llm_calls, "prompt_tokens": run.prompt_tokens,
                    "completion_tokens": run.completion_tokens},
        "remaining_today": guard.remaining(),
        "error": run.error,
    }


@router.get("/status")
def status(request: Request):
    try:
        snap = lab.snapshot(request.app.state.ha)
    except HAError as exc:
        raise HTTPException(503, f"Home Assistant 無法連線：{exc}") from exc
    guard: ChatGuard = request.app.state.chat_guard
    return {**snap, "lab_enabled": settings.enable_lab_api, "model": settings.llm_model,
            "agent_busy": guard.lock.locked(), "remaining_today": guard.remaining()}


# ---------------------------------------------------------------------- 提案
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


# ---------------------------------------------------------------------- 展示用
# 這些操作直接修改 Home Assistant、不經過核准，因為它們扮演「出題者」：
# 製造故障讓 Agent 診斷。只作用在模擬裝置與示範自動化上。
@router.get("/lab/faults", dependencies=[Depends(require_lab)])
def list_faults():
    return [{"name": k, "label": v} for k, v in lab.FAULTS.items()]


async def _lab_op(request: Request, event: str, fn, *args):
    guard: ChatGuard = request.app.state.chat_guard
    if guard.lock.locked():
        raise HTTPException(409, "Agent 正在處理問題，請稍後再操作")
    async with guard.lock:
        try:
            await asyncio.to_thread(fn, request.app.state.ha, *args)
        except (HAError, TimeoutError) as exc:
            raise HTTPException(503, f"操作失敗：{exc}") from exc
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
    request.app.state.audit.write(event, "demo", client=client_id(request), args=list(args))
    return {"ok": True}


@router.post("/lab/reset", dependencies=[Depends(require_lab)])
async def lab_reset(request: Request):
    return await _lab_op(request, "lab.reset", lab.reset_demo)


@router.post("/lab/faults/{name}", dependencies=[Depends(require_lab)])
async def lab_fault(name: str, request: Request):
    if name not in lab.FAULTS:
        raise HTTPException(404, f"未知的故障：{name}")
    return await _lab_op(request, "lab.fault", lab.inject_fault, name)


# ---------------------------------------------------------------------- 健康檢查
@public.get("/healthz")
def healthz(request: Request):
    try:
        request.app.state.ha.ping()
        return {"status": "ok", "home_assistant": "reachable"}
    except HAError as exc:
        raise HTTPException(503, f"Home Assistant 無法連線：{exc}") from exc


app.include_router(public)
app.include_router(router)
app.include_router(pages)
