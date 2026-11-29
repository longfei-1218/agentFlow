"""单 Agent Run：把 AgentRunner 接进现有 runs/SSE 体系。"""
import asyncio
import logging
import uuid
from typing import Awaitable, Callable

import orjson

from app.database import db
from app.engine.agent_runner import AgentRunError, run_agent
from app.models.agent import Agent, AgentCreate
from app.models.run import Run, RunStatus
from app.services import run_manifest
from app.services.agent_service import normalize_variables
from app.services.event_bus import event_bus, utc_now
from app.services.run_manager import run_manager
from app.services.run_repo import update_run
from app.services.tenancy import require_owner


def _compact_tool_calls(trace: list[dict]) -> list[dict]:
    """聊天历史只需要工具名/成败/耗时，不回传参数和完整结果，避免过程卡膨胀。"""
    compacted: list[dict] = []
    for item in trace:
        if not isinstance(item, dict):
            continue
        compacted.append(
            {
                "tool": str(item.get("tool") or item.get("name") or "工具")[:80],
                "source": str(item.get("source") or "")[:20],
                "ok": bool(item.get("ok", True)),
                "latencyMs": int(item.get("latencyMs") or 0),
                "error": str(item.get("error") or "")[:200],
            }
        )
    return compacted


async def create_agent_run(
    agent: Agent,
    variables: dict,
    *,
    conversation_id: str | None = None,
) -> Run:
    manifest = await run_manifest.build_agent_run_manifest(agent)
    mode = str(manifest.get("versionMode") or "draft")
    run = Run(
        id=f"run_{uuid.uuid4().hex[:8]}",
        target_type="agent",
        target_id=agent.id,
        target_version=agent.version,
        version_mode=mode,  # type: ignore[arg-type]
        manifest=manifest,
        status=RunStatus.PENDING,
        inputs=variables,
        started_at=utc_now(),
        conversation_id=conversation_id,
    )
    await db.execute(
        "INSERT INTO runs (id, owner_id, target_type, target_id, target_version, version_mode, "
        "manifest_json, status, inputs_json, state_json, token_usage, cost, started_at, conversation_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run.id,
            require_owner(),
            run.target_type,
            run.target_id,
            run.target_version,
            run.version_mode,
            orjson.dumps(manifest).decode(),
            run.status.value,
            orjson.dumps(variables).decode(),
            "{}",
            0,
            0.0,
            run.started_at,
            conversation_id,
        ),
    )
    return run


async def start_agent_run(
    run_id: str,
    agent: Agent,
    variables: dict,
    *,
    chat_text: str | None = None,
    chat_history: str | None = None,
    user_text: str | None = None,
    on_settled: Callable[[], Awaitable[None]] | None = None,
) -> None:
    notified = False

    async def notify_settled() -> None:
        nonlocal notified
        if notified or on_settled is None:
            return
        notified = True
        try:
            await on_settled()
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).exception("on_settled 回调失败 run=%s", run_id)

    await update_run(
        run_id, status=RunStatus.RUNNING.value, started_at=utc_now()
    )
    await event_bus.emit(
        run_id,
        "run_started",
        payload={
            "agentId": agent.id,
            "agentVersion": agent.version,
            "versionMode": (
                "published"
                if agent.published_hash and agent.draft_hash == agent.published_hash
                else "draft"
            ),
            "inputs": variables,
            "engine": "agent",
        },
    )

    async def emit(event_type: str, payload: dict) -> None:
        await event_bus.emit(run_id, event_type, "agent", {**payload, "agentId": agent.id})

    try:
        await event_bus.emit(
            run_id, "node_started", "agent", {"agentId": agent.id, "name": agent.name}
        )
        result = await run_agent(
            agent,
            variables,
            emit=emit,
            stop=lambda: run_manager.is_cancelled(run_id),
            chat_text=chat_text,
            chat_history=chat_history,
            user_text=user_text,
            engineering=True,
        )
    except AgentRunError as exc:
        await event_bus.emit(
            run_id,
            "run_failed",
            "agent",
            {"error": str(exc), "code": exc.code, "agentId": agent.id},
        )
        cancelled = exc.code == "RUN_CANCELLED"
        await update_run(
            run_id,
            status=(RunStatus.CANCELLED.value if cancelled else RunStatus.FAILED.value),
            error=str(exc),
            finished_at=utc_now(),
        )
        await notify_settled()
        return
    except Exception as exc:  # noqa: BLE001
        message = f"{type(exc).__name__}: {exc}"
        await event_bus.emit(
            run_id, "run_failed", "agent", {"error": message, "agentId": agent.id}
        )
        await update_run(
            run_id, status=RunStatus.FAILED.value, error=message, finished_at=utc_now()
        )
        await notify_settled()
        return

    await event_bus.emit(
        run_id,
        "node_completed",
        "agent",
        {
            "agentId": agent.id,
            "output": result.outputs,
            "text": result.text,
            "tokens": result.tokens,
            "cost": result.cost,
        },
    )
    stored_outputs = dict(result.outputs)
    if result.narration:
        # 该键只用于会话回放；不参与 Agent 输出 schema 校验
        stored_outputs["_narration"] = result.narration
    if result.plan:
        stored_outputs["_plan"] = result.plan
    if result.verification:
        stored_outputs["_verification"] = result.verification
    if result.artifacts:
        # 该键只用于会话回放；不参与 Agent 输出 schema 校验
        stored_outputs["_artifacts"] = result.artifacts
    if result.tool_calls:
        stored_outputs["_tool_calls"] = _compact_tool_calls(result.tool_calls)

    # 先落库再发 run_completed：前端收到终态后会立即重载会话，必须能读到过程卡数据
    await update_run(
        run_id,
        status=RunStatus.SUCCEEDED.value,
        outputs_json=orjson.dumps(stored_outputs).decode(),
        token_usage=result.tokens,
        cost=round(result.cost, 6),
        finished_at=utc_now(),
    )
    # 先启动队列里的下一条，再发 run_completed；前端收到终态后重载会话时
    # 能直接看到新的 pending assistant 并继续订阅，不会出现中间空窗。
    await notify_settled()
    await event_bus.emit(
        run_id,
        "run_completed",
        payload={
            "agentId": agent.id,
            "outputs": result.outputs,
            "text": result.text,
            "tokens": result.tokens,
            "cost": round(result.cost, 6),
            "steps": result.steps,
            "model": result.model,
            "engine": "agent",
            "artifacts": result.artifacts,
            "plan": result.plan,
            "verification": result.verification,
        },
    )
