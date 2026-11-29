"""Agent 对话 API：会话 + 每轮一次 Agent Run。"""
import asyncio
import logging
import uuid

import orjson
from fastapi import APIRouter, Response, status
from fastapi.responses import JSONResponse

from app.engine.agent_runner import AgentRunError
from app.engine.agent_task import create_agent_run, start_agent_run
from app.models.agent import Agent
from app.models.chat import (
    ChatTurnCreate,
    ChatTurnResult,
    Conversation,
    ConversationCreate,
    ConversationDetail,
)
from app.models.run import RunStatus
from app.services import agent_repo, agent_service
from app.services.chat_repo import (
    ConversationNotFound,
    ChatQueueFull,
    active_run_for_conversation,
    add_turn,
    build_history,
    cancel_queued_turns,
    conversation_messages,
    create_conversation,
    delete_conversation,
    enqueue_turn,
    find_or_create_conversation,
    get_conversation,
    list_conversations,
    mark_queued_dispatched,
    mark_queued_failed,
    next_queued_turn,
    pending_queue_conversations,
    touch_conversation,
    turn_count,
)
from app.services.chat_rate_limit import chat_rate_limiter
from app.services.event_bus import event_bus, utc_now
from app.services.flow_repo import load_flow
from app.services.run_manager import run_manager
from app.services.run_repo import load_run, max_seq, update_run
from app.services.settings_repo import get_llm_config
from app.services.tenancy import require_owner

router = APIRouter(prefix="/chat", tags=["chat"])


def _not_found(message: str) -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content={"code": "CONVERSATION_NOT_FOUND", "message": message, "detail": None},
    )


_TURN_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}


def _turn_lock(conversation_id: str) -> asyncio.Lock:
    """单进程内的同会话串行锁；多 worker 部署时还需数据库唯一约束兜底。"""
    key = (id(asyncio.get_running_loop()), conversation_id)
    lock = _TURN_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _TURN_LOCKS[key] = lock
    return lock


def _chat_variable(agent: Agent) -> str | None:
    if any(var.key == "query" for var in agent.variables):
        return "query"
    for var in agent.variables:
        if var.type == "string":
            return var.key
    return None


@router.post("/conversations", response_model=Conversation, status_code=status.HTTP_201_CREATED)
async def create(payload: ConversationCreate):
    try:
        agent = await agent_repo.get_agent(payload.agent_id)
    except agent_repo.AgentNotFound as exc:
        return JSONResponse(
            status_code=404,
            content={"code": "AGENT_NOT_FOUND", "message": str(exc), "detail": None},
        )
    if payload.flow_id or payload.node_id:
        if not (payload.flow_id and payload.node_id):
            return JSONResponse(
                status_code=422,
                content={
                    "code": "CHAT_SCOPE_INVALID",
                    "message": "flowId 与 nodeId 必须同时提供，或都不提供",
                    "detail": None,
                },
            )
        flow = await load_flow(payload.flow_id)
        node = next((item for item in flow.nodes if item.id == payload.node_id), None)
        node_agent_id = ""
        if node is not None:
            node_agent_id = str(
                node.config.get("agent_id") or node.config.get("agentId") or ""
            )
        if node is None or node.type != "agent" or node_agent_id != agent.id:
            return JSONResponse(
                status_code=422,
                content={
                    "code": "CHAT_SCOPE_INVALID",
                    "message": "flowId/nodeId 没有指向该 Agent 的流程节点",
                    "detail": None,
                },
            )
    return await create_conversation(
        agent.id,
        flow_id=payload.flow_id,
        node_id=payload.node_id,
        title=payload.title or agent.name,
    )


@router.get("/conversations", response_model=list[Conversation])
async def list_all(
    agent_id: str | None = None,
    flow_id: str | None = None,
    node_id: str | None = None,
):
    return await list_conversations(agent_id, flow_id=flow_id, node_id=node_id)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def detail(conversation_id: str):
    try:
        conversation = await get_conversation(conversation_id)
    except ConversationNotFound as exc:
        return _not_found(str(exc))
    return ConversationDetail(
        **conversation.model_dump(), messages=await conversation_messages(conversation_id)
    )


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove(conversation_id: str):
    try:
        await delete_conversation(conversation_id)
    except ConversationNotFound as exc:
        return _not_found(str(exc))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/conversations/{conversation_id}/turns",
    response_model=ChatTurnResult,
    status_code=status.HTTP_202_ACCEPTED,
)
async def send_turn(conversation_id: str, payload: ChatTurnCreate):
    async with _turn_lock(conversation_id):
        return await _send_turn_locked(conversation_id, payload)


async def _send_turn_locked(conversation_id: str, payload: ChatTurnCreate):
    owner = require_owner()
    allowed, retry_after = chat_rate_limiter.consume(owner)
    if not allowed:
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": str(retry_after)},
            content={
                "code": "CHAT_RATE_LIMITED",
                "message": f"发送太频繁，请 {retry_after} 秒后再试",
                "detail": None,
            },
        )
    try:
        conversation = await get_conversation(conversation_id, owner_id=owner)
    except ConversationNotFound as exc:
        return _not_found(str(exc))

    try:
        agent = await agent_repo.get_agent(conversation.agent_id)
    except agent_repo.AgentNotFound as exc:
        return JSONResponse(
            status_code=404,
            content={"code": "AGENT_NOT_FOUND", "message": str(exc), "detail": None},
        )

    # 入队前先做一次必填变量校验，避免排到了才发现 422。
    queued_vars = dict(payload.variables)
    chat_var = _chat_variable(agent)
    if chat_var is not None:
        queued_vars[chat_var] = payload.content.strip()
    try:
        agent_service.normalize_variables(agent, queued_vars)
    except ValueError as exc:
        return JSONResponse(
            status_code=422,
            content={"code": "AGENT_INPUT_MISSING", "message": str(exc), "detail": None},
        )

    llm = await get_llm_config()
    if not llm.configured:
        return JSONResponse(
            status_code=409,
            content={
                "code": "LLM_NOT_CONFIGURED",
                "message": "尚未配置 LLM API Key，请先在「模型设置」里填写后再对话",
                "detail": None,
            },
        )

    active_run_id = await active_run_for_conversation(conversation_id, owner_id=owner)
    if active_run_id:
        try:
            queued = await enqueue_turn(
                conversation_id,
                payload.content.strip(),
                payload.variables,
                owner_id=owner,
            )
        except ChatQueueFull as exc:
            return JSONResponse(
                status_code=409,
                content={"code": "CHAT_QUEUE_FULL", "message": str(exc), "detail": None},
            )
        return ChatTurnResult(
            conversation_id=conversation_id,
            turn_id=queued["id"],
            status="queued",
            queued=True,
            queue_id=queued["id"],
            queue_position=queued["position"],
            active_run_id=active_run_id,
        )

    return await _start_conversation_turn(
        conversation, agent, payload.content.strip(), payload.variables, owner_id=owner
    )


async def _start_conversation_turn(
    conversation: Conversation,
    agent: Agent,
    content: str,
    input_variables: dict,
    *,
    owner_id: str,
    queue_id: str | None = None,
):
    chat_var = _chat_variable(agent)
    variables = dict(input_variables)
    chat_text: str | None = None
    if chat_var is not None:
        variables[chat_var] = content
        if f"{{{{{chat_var}}}}}" not in agent.prompt.template:
            chat_text = content
    else:
        # 零变量 / 没有 string 变量的 Agent：把消息追加到模板末尾
        chat_text = content
    history_text = await build_history(conversation.id, owner_id=owner_id)
    has_history_var = any(var.key == "history" for var in agent.variables)
    chat_history: str | None = None
    if has_history_var:
        variables["history"] = history_text
    elif history_text.strip():
        # Agent 没有声明 history 变量时，把最近会话注入执行器，避免多轮失忆。
        chat_history = history_text

    try:
        variables = agent_service.normalize_variables(agent, variables)
    except ValueError as exc:
        return JSONResponse(
            status_code=422,
            content={"code": "AGENT_INPUT_MISSING", "message": str(exc), "detail": None},
        )

    run = await create_agent_run(agent, variables, conversation_id=conversation.id)
    is_first = await turn_count(conversation.id, owner_id=owner_id) == 0
    turn_id = await add_turn(conversation.id, content, run.id, owner_id=owner_id)
    if is_first and conversation.title in ("新对话", agent.name):
        title = content.splitlines()[0][:24]
        await touch_conversation(
            conversation.id, title=title or conversation.title, owner_id=owner_id
        )
    if queue_id:
        await mark_queued_dispatched(queue_id, run.id, owner_id=owner_id)

    event_bus.seed_seq(run.id, await max_seq(run.id))
    run_manager.launch(
        run.id,
        start_agent_run(
            run.id,
            agent,
            variables,
            chat_text=chat_text,
            chat_history=chat_history,
            user_text=content,
            on_settled=lambda: _dispatch_next_queued(conversation.id, agent, owner_id),
        ),
    )
    return ChatTurnResult(
        conversation_id=conversation.id,
        turn_id=turn_id,
        run_id=run.id,
        status=RunStatus.PENDING.value,
    )


async def _dispatch_next_queued(
    conversation_id: str, agent: Agent, owner_id: str
) -> None:
    """当前 run 落终态后，按队列顺序自动派发下一条补充消息。"""
    async with _turn_lock(conversation_id):
        if await active_run_for_conversation(conversation_id, owner_id=owner_id):
            return
        queued = await next_queued_turn(conversation_id, owner_id=owner_id)
        if queued is None:
            return
        try:
            conversation = await get_conversation(conversation_id, owner_id=owner_id)
            result = await _start_conversation_turn(
                conversation,
                agent,
                str(queued["content"]),
                dict(queued["variables"] or {}),
                owner_id=owner_id,
                queue_id=str(queued["id"]),
            )
            if isinstance(result, JSONResponse):
                await mark_queued_failed(
                    str(queued["id"]),
                    "排队消息启动失败",
                    owner_id=owner_id,
                )
        except Exception as exc:  # noqa: BLE001
            await mark_queued_failed(
                str(queued["id"]), f"{type(exc).__name__}: {exc}", owner_id=owner_id
            )


@router.post("/conversations/{conversation_id}/cancel")
async def cancel_conversation(conversation_id: str):
    """停止当前任务，并清空尚未派发的追加消息。"""
    async with _turn_lock(conversation_id):
        return await _cancel_conversation_locked(conversation_id)


async def _cancel_conversation_locked(conversation_id: str):
    owner = require_owner()
    try:
        await get_conversation(conversation_id, owner_id=owner)
    except ConversationNotFound as exc:
        return _not_found(str(exc))
    cleared = await cancel_queued_turns(conversation_id, owner_id=owner)
    run_id = await active_run_for_conversation(conversation_id, owner_id=owner)
    if not run_id:
        return {
            "status": "idle",
            "cancelled": False,
            "clearedQueue": cleared,
        }

    run_manager.request_cancel(run_id)
    stopped = await run_manager.wait(run_id, timeout=1.2)
    if not stopped:
        # 模型流阻塞在 await 上时协作令牌检查不到，宽限期后强制取消协程。
        run_manager.force_cancel(run_id)
        stopped = await run_manager.wait(run_id, timeout=1.0)
    run = await load_run(run_id, owner_id=owner)
    if run.status in (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED):
        return {
            "status": run.status.value,
            "cancelled": run.status == RunStatus.CANCELLED,
            "runId": run_id,
            "clearedQueue": cleared,
        }
    if not stopped:
        return {
            "status": "stopping",
            "cancelled": False,
            "runId": run_id,
            "clearedQueue": cleared,
        }

    # 执行任务已退出但没有自己写终态：由 API 兜底，避免一直显示运行中。
    await event_bus.emit(
        run_id, "run_failed", "agent", {"error": "用户取消", "cancelled": True}
    )
    await update_run(
        run_id, status=RunStatus.CANCELLED.value, error="用户取消", finished_at=utc_now()
    )
    return {
        "status": RunStatus.CANCELLED.value,
        "cancelled": True,
        "runId": run_id,
        "clearedQueue": cleared,
    }


async def resume_pending_queues() -> None:
    """服务启动后为 pending 队列续跑；上一个进程留下的活跃 run 已先落 failed。"""
    rows = await pending_queue_conversations()
    for row in rows:
        try:
            conversation = await get_conversation(
                row["conversation_id"], owner_id=row["owner_id"]
            )
            agent = await agent_repo.get_agent(conversation.agent_id)
            await _dispatch_next_queued(
                conversation.id, agent, str(row["owner_id"])
            )
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).exception(
                "恢复排队消息失败 conversation=%s", row["conversation_id"]
            )
