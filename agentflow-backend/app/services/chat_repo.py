"""Agent 会话与聊天轮次：作用域 agent_id + flow_id + node_id。"""
import uuid

import orjson

from app.database import db
from app.models.chat import ChatMessage, ChatTurnResult, Conversation, ChatProcess, ChatProcessStep, ChatProcessTool
from app.services.event_bus import utc_now
from app.services.tenancy import require_owner

HISTORY_MAX_TURNS = 6
HISTORY_MAX_CHARS = 3000


class ConversationNotFound(LookupError):
    pass


def answer_text(outputs: dict | None) -> str:
    """从 Agent / end 产物里取可展示的完整回答（过程文本 + 最终回答）。"""
    if not outputs:
        return ""
    if not isinstance(outputs, dict):
        return str(outputs)
    final = ""
    for key in ("text", "result", "answer"):
        value = outputs.get(key)
        if isinstance(value, str) and value.strip():
            final = value.strip()
            break
    if final:
        narration = outputs.get("_narration")
        if isinstance(narration, str) and narration.strip():
            return f"{narration.strip()}\n\n{final}"
        return final
    for value in outputs.values():
        if isinstance(value, dict):
            nested = answer_text(value)
            if nested:
                return nested
        if isinstance(value, str) and value.strip():
            return value.strip()
    return orjson.dumps(outputs, option=orjson.OPT_NON_STR_KEYS).decode()


def _row_to_conversation(row) -> Conversation:
    return Conversation(
        id=row["id"],
        agent_id=row["agent_id"],
        flow_id=row["flow_id"],
        node_id=row["node_id"],
        title=row["title"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


async def create_conversation(
    agent_id: str,
    *,
    flow_id: str | None = None,
    node_id: str | None = None,
    title: str = "",
    owner_id: str | None = None,
) -> Conversation:
    owner = owner_id or require_owner()
    now = utc_now()
    conversation = Conversation(
        id=f"conv_{uuid.uuid4().hex[:12]}",
        agent_id=agent_id,
        flow_id=flow_id,
        node_id=node_id,
        title=title.strip() or "新对话",
        created_at=now,
        updated_at=now,
    )
    await db.execute(
        "INSERT INTO conversations (id, owner_id, agent_id, flow_id, node_id, title, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            conversation.id,
            owner,
            conversation.agent_id,
            conversation.flow_id,
            conversation.node_id,
            conversation.title,
            conversation.created_at,
            conversation.updated_at,
        ),
    )
    return conversation


async def find_or_create_conversation(
    agent_id: str,
    *,
    flow_id: str | None = None,
    node_id: str | None = None,
    title: str = "",
    owner_id: str | None = None,
) -> Conversation:
    owner = owner_id or require_owner()
    sql = "SELECT * FROM conversations WHERE owner_id = ? AND agent_id = ?"
    params: list = [owner, agent_id]
    for column, value in (("flow_id", flow_id), ("node_id", node_id)):
        if value is None:
            sql += f" AND {column} IS NULL"
        else:
            sql += f" AND {column} = ?"
            params.append(value)
    rows = await db.fetchall(sql + " ORDER BY updated_at DESC LIMIT 1", params)
    if rows:
        return _row_to_conversation(rows[0])
    return await create_conversation(
        agent_id, flow_id=flow_id, node_id=node_id, title=title, owner_id=owner
    )


async def list_conversations(
    agent_id: str | None = None,
    *,
    flow_id: str | None = None,
    node_id: str | None = None,
    owner_id: str | None = None,
) -> list[Conversation]:
    owner = owner_id or require_owner()
    where: list[str] = ["owner_id = ?"]
    params: list = [owner]
    if agent_id:
        where.append("agent_id = ?")
        params.append(agent_id)
    if flow_id:
        where.append("flow_id = ?")
        params.append(flow_id)
    if node_id:
        where.append("node_id = ?")
        params.append(node_id)
    sql = "SELECT * FROM conversations"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY updated_at DESC"
    return [_row_to_conversation(row) for row in await db.fetchall(sql, params)]


async def get_conversation(
    conversation_id: str, *, owner_id: str | None = None
) -> Conversation:
    owner = owner_id or require_owner()
    row = await db.fetchone(
        "SELECT * FROM conversations WHERE id = ? AND owner_id = ?",
        (conversation_id, owner),
    )
    if row is None:
        raise ConversationNotFound(f"会话不存在: {conversation_id}")
    return _row_to_conversation(row)


async def active_run_for_conversation(
    conversation_id: str, *, owner_id: str | None = None
) -> str | None:
    """同一会话是否已有未结束的 run；用于对话串行保护。"""
    owner = owner_id or require_owner()
    row = await db.fetchone(
        "SELECT id FROM runs WHERE conversation_id = ? AND owner_id = ? "
        "AND status NOT IN ('succeeded', 'failed', 'cancelled') "
        "ORDER BY started_at DESC LIMIT 1",
        (conversation_id, owner),
    )
    return row["id"] if row else None


async def touch_conversation(
    conversation_id: str, *, title: str | None = None, owner_id: str | None = None
) -> None:
    owner = owner_id or require_owner()
    if title is None:
        await db.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ? AND owner_id = ?",
            (utc_now(), conversation_id, owner),
        )
    else:
        await db.execute(
            "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ? AND owner_id = ?",
            (title, utc_now(), conversation_id, owner),
        )


async def delete_conversation(conversation_id: str, *, owner_id: str | None = None) -> None:
    owner = owner_id or require_owner()
    await get_conversation(conversation_id, owner_id=owner)
    await db.execute(
        "DELETE FROM chat_turns WHERE conversation_id = ? "
        "AND conversation_id IN (SELECT id FROM conversations WHERE owner_id = ?)",
        (conversation_id, owner),
    )
    await db.execute(
        "DELETE FROM conversations WHERE id = ? AND owner_id = ?", (conversation_id, owner)
    )


async def add_turn(
    conversation_id: str, content: str, run_id: str, *, owner_id: str | None = None
) -> str:
    owner = owner_id or require_owner()
    await get_conversation(conversation_id, owner_id=owner)
    turn_id = f"turn_{uuid.uuid4().hex[:12]}"
    await db.execute(
        "INSERT INTO chat_turns (id, conversation_id, user_content, run_id, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (turn_id, conversation_id, content, run_id, utc_now()),
    )
    await touch_conversation(conversation_id, owner_id=owner)
    return turn_id


async def turn_count(conversation_id: str, *, owner_id: str | None = None) -> int:
    owner = owner_id or require_owner()
    row = await db.fetchone(
        "SELECT COUNT(*) AS n FROM chat_turns WHERE conversation_id = ? "
        "AND conversation_id IN (SELECT id FROM conversations WHERE owner_id = ?)",
        (conversation_id, owner),
    )
    return int(row["n"]) if row else 0


CHAT_QUEUE_MAX = 5


class ChatQueueFull(LookupError):
    pass


async def enqueue_turn(
    conversation_id: str,
    content: str,
    variables: dict | None = None,
    *,
    owner_id: str | None = None,
) -> dict:
    """运行中追加的消息入队，等当前 run 结束后自动串行派发。"""
    owner = owner_id or require_owner()
    await get_conversation(conversation_id, owner_id=owner)
    row = await db.fetchone(
        "SELECT COUNT(*) AS n FROM chat_queue WHERE conversation_id = ? "
        "AND owner_id = ? AND status = 'pending'",
        (conversation_id, owner),
    )
    pending = int(row["n"]) if row else 0
    if pending >= CHAT_QUEUE_MAX:
        raise ChatQueueFull(f"排队消息最多 {CHAT_QUEUE_MAX} 条，请等当前任务完成")
    queue_id = f"que_{uuid.uuid4().hex[:12]}"
    now = utc_now()
    await db.execute(
        "INSERT INTO chat_queue "
        "(id, conversation_id, owner_id, content, variables_json, status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
        (
            queue_id,
            conversation_id,
            owner,
            content,
            orjson.dumps(variables or {}).decode(),
            now,
            now,
        ),
    )
    await touch_conversation(conversation_id, owner_id=owner)
    return {"id": queue_id, "position": pending + 1, "pending": pending + 1}


async def next_queued_turn(
    conversation_id: str, *, owner_id: str | None = None
) -> dict | None:
    owner = owner_id or require_owner()
    row = await db.fetchone(
        "SELECT id, content, variables_json FROM chat_queue "
        "WHERE conversation_id = ? AND owner_id = ? AND status = 'pending' "
        "ORDER BY created_at ASC, id ASC LIMIT 1",
        (conversation_id, owner),
    )
    if row is None:
        return None
    return {
        "id": row["id"],
        "content": row["content"],
        "variables": orjson.loads(row["variables_json"] or "{}"),
    }


async def pending_queue_conversations() -> list[dict]:
    """服务启动时找回有 pending 队列的会话（跨 owner）。"""
    rows = await db.fetchall(
        "SELECT conversation_id, owner_id FROM chat_queue "
        "WHERE status = 'pending' GROUP BY conversation_id, owner_id "
        "ORDER BY MIN(created_at) ASC"
    )
    return [
        {"conversation_id": row["conversation_id"], "owner_id": row["owner_id"]}
        for row in rows
    ]


async def mark_queued_dispatched(
    queue_id: str, run_id: str, *, owner_id: str | None = None
) -> None:
    owner = owner_id or require_owner()
    await db.execute(
        "UPDATE chat_queue SET status = 'dispatched', run_id = ?, updated_at = ? "
        "WHERE id = ? AND owner_id = ?",
        (run_id, utc_now(), queue_id, owner),
    )


async def mark_queued_failed(
    queue_id: str, error: str, *, owner_id: str | None = None
) -> None:
    owner = owner_id or require_owner()
    await db.execute(
        "UPDATE chat_queue SET status = 'failed', error = ?, updated_at = ? "
        "WHERE id = ? AND owner_id = ?",
        (error[:300], utc_now(), queue_id, owner),
    )


async def cancel_queued_turns(
    conversation_id: str, *, owner_id: str | None = None
) -> int:
    """用户主动停止当前任务时，把还没派发的追加消息一起取消。"""
    owner = owner_id or require_owner()
    row = await db.fetchone(
        "SELECT COUNT(*) AS n FROM chat_queue WHERE conversation_id = ? "
        "AND owner_id = ? AND status = 'pending'",
        (conversation_id, owner),
    )
    count = int(row["n"]) if row else 0
    if count:
        await db.execute(
            "UPDATE chat_queue SET status = 'cancelled', updated_at = ? "
            "WHERE conversation_id = ? AND owner_id = ? AND status = 'pending'",
            (utc_now(), conversation_id, owner),
        )
    return count


async def _turn_rows(conversation_id: str, *, owner_id: str | None = None) -> list:
    owner = owner_id or require_owner()
    return await db.fetchall(
        "SELECT t.id AS turn_id, t.user_content, t.run_id, t.created_at, "
        "r.status, r.outputs_json, r.error, r.token_usage, r.cost "
        "FROM chat_turns t "
        "JOIN conversations c ON c.id = t.conversation_id "
        "LEFT JOIN runs r ON r.id = t.run_id AND r.owner_id = c.owner_id "
        "WHERE t.conversation_id = ? AND c.owner_id = ? "
        "ORDER BY t.created_at ASC, t.id ASC",
        (conversation_id, owner),
    )


def _process_from_outputs(outputs: dict | None) -> ChatProcess | None:
    """把 run outputs 里的计划和紧凑工具轨迹还原成聊天过程卡。"""
    if not isinstance(outputs, dict):
        return None
    plan = outputs.get("_plan")
    if not isinstance(plan, dict):
        return None
    raw_steps = plan.get("steps")
    if not isinstance(raw_steps, list):
        return None
    titles = [str(item).strip() for item in raw_steps if str(item).strip()]
    if not titles:
        return None
    states = plan.get("stepStates")
    if not isinstance(states, list) or len(states) != len(titles):
        states = ["pending"] * len(titles)
    notes = plan.get("stepNotes") if isinstance(plan.get("stepNotes"), dict) else {}
    steps = [
        ChatProcessStep(
            index=index + 1,
            title=title,
            status=str(states[index] if states[index] in {"pending", "running", "completed", "failed"} else "pending"),
            note=str(notes.get(str(index + 1)) or "")[:160],
        )
        for index, title in enumerate(titles)
    ]
    tools: list[ChatProcessTool] = []
    raw_tools = outputs.get("_tool_calls")
    if isinstance(raw_tools, list):
        for item in raw_tools:
            if not isinstance(item, dict):
                continue
            tools.append(
                ChatProcessTool(
                    name=str(item.get("tool") or item.get("name") or "工具")[:80],
                    status="ok" if item.get("ok", True) else "error",
                    latency_ms=int(item.get("latencyMs") or 0),
                    error=str(item.get("error") or "")[:200],
                )
            )
    raw_verification = outputs.get("_verification")
    verification = None
    if isinstance(raw_verification, dict):
        verification = {
            "ok": bool(raw_verification.get("ok")),
            "errors": [str(item)[:200] for item in (raw_verification.get("errors") or [])][:3],
            "warnings": [str(item)[:200] for item in (raw_verification.get("warnings") or [])][:3],
        }
    return ChatProcess(
        goal=str(plan.get("goal") or "").strip()[:200],
        steps=steps,
        tools=tools,
        verification=verification,
    )


async def conversation_messages(
    conversation_id: str, *, owner_id: str | None = None
) -> list[ChatMessage]:
    messages: list[ChatMessage] = []
    owner = owner_id or require_owner()
    for row in await _turn_rows(conversation_id, owner_id=owner):
        status = row["status"] or "pending"
        outputs = orjson.loads(row["outputs_json"]) if row["outputs_json"] else None
        artifacts: list[dict] = []
        if isinstance(outputs, dict) and isinstance(outputs.get("_artifacts"), list):
            artifacts = [
                item for item in outputs["_artifacts"] if isinstance(item, dict)
            ]
        content = ""
        error = row["error"]
        if status == "succeeded":
            content = answer_text(outputs)
        elif status in ("failed", "cancelled"):
            content = "运行失败：%s" % (error or "未知错误")
        messages.append(
            ChatMessage(
                id=f"{row['turn_id']}:user",
                role="user",
                content=row["user_content"],
                turn_id=row["turn_id"],
                run_id=row["run_id"],
            )
        )
        if status in ("succeeded", "failed", "cancelled", "running", "pending", "waiting_human"):
            messages.append(
                ChatMessage(
                    id=f"{row['turn_id']}:assistant",
                    role="assistant",
                    content=content,
                    turn_id=row["turn_id"],
                    run_id=row["run_id"],
                    status=status,
                    error=error,
                    tokens=int(row["token_usage"] or 0),
                    cost=float(row["cost"] or 0.0),
                    artifacts=artifacts,
                    process=_process_from_outputs(outputs),
                )
            )
    queued = await db.fetchall(
        "SELECT id, content FROM chat_queue WHERE conversation_id = ? "
        "AND owner_id = ? AND status = 'pending' ORDER BY created_at ASC, id ASC",
        (conversation_id, owner),
    )
    for row in queued:
        messages.append(
            ChatMessage(
                id=f"{row['id']}:user",
                role="user",
                content=row["content"],
                turn_id=row["id"],
                status="queued",
            )
        )
    return messages


async def build_history(
    conversation_id: str,
    *,
    max_turns: int = HISTORY_MAX_TURNS,
    max_chars: int = HISTORY_MAX_CHARS,
    owner_id: str | None = None,
) -> str:
    parts: list[str] = []
    for row in await _turn_rows(conversation_id, owner_id=owner_id):
        if (row["status"] or "") != "succeeded":
            continue
        outputs = orjson.loads(row["outputs_json"]) if row["outputs_json"] else None
        answer = answer_text(outputs).strip()
        if not answer:
            continue
        parts.append(f"用户：{row['user_content']}\n助手：{answer}")

    parts = parts[-max_turns:]
    while len(parts) > 1 and len("\n\n".join(parts)) > max_chars:
        parts.pop(0)
    text = "\n\n".join(parts)
    if len(text) > max_chars:
        text = text[-max_chars:]
    return text


async def list_turns(
    conversation_id: str, *, owner_id: str | None = None
) -> list[ChatTurnResult]:
    rows = await _turn_rows(conversation_id, owner_id=owner_id)
    return [
        ChatTurnResult(
            conversation_id=conversation_id,
            turn_id=row["turn_id"],
            run_id=row["run_id"] or "",
            status=row["status"] or "pending",
        )
        for row in rows
    ]
