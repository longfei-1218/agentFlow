"""工具注册表与调用记录的存取（R3）。

存储形态：`tools.definition_json` 存整份 ToolDef（含 timeout/retry/幂等等执行参数）。
`name` 只用于唯一约束与冲突检查，`enabled` 只用于列表过滤；不再维护第二份配置列。
"""
from typing import Any

import orjson

from app.database import db
from app.models.tool import BUILTIN_SCHEMAS, ToolCreate, ToolDef, ToolInvocation
from app.resources import catalog
from app.services.event_bus import utc_now
from app.services.tenancy import require_owner

COLS = "id, owner_id, name, enabled, definition_json, created_at, updated_at"


class ToolNotFound(LookupError):
    pass


class ToolNameConflict(ValueError):
    pass


def _row_to_tool(row) -> ToolDef:
    return ToolDef.model_validate(orjson.loads(row["definition_json"]))


def _normalize(payload: ToolCreate) -> ToolCreate:
    """内置工具的参数 Schema 用注册表里的定义覆盖，避免用户传进来一份不一致的。"""
    if payload.kind == "builtin":
        if not payload.builtin:
            raise ValueError("内置工具必须指定 builtin")
        schema = catalog.builtin_schema(payload.builtin)
        package = catalog.builtin_manifests().get(payload.builtin)
        if schema is None:
            schema = BUILTIN_SCHEMAS.get(payload.builtin)
        if schema is None:
            raise ValueError(f"未知内置工具: {payload.builtin}")
        payload.params_schema = schema
        payload.method = "POST"
        payload.url = ""
        if package:
            payload.package_path = str(package[0])
            payload.source = "builtin_resource"
    else:
        if not payload.url.strip():
            raise ValueError("HTTP 工具必须填 URL")
        payload.method = payload.method.upper()
    return payload


async def list_tools(*, only_enabled: bool = False) -> list[ToolDef]:
    owner = require_owner()
    sql = f"SELECT {COLS} FROM tools WHERE owner_id = ?"
    params: list[Any] = [owner]
    if only_enabled:
        sql += " AND enabled = 1"
    sql += " ORDER BY created_at"
    rows = await db.fetchall(sql, params)
    return [_row_to_tool(row) for row in rows]


async def get_tool(tool_id: str, *, owner_id: str | None = None) -> ToolDef:
    owner = owner_id or require_owner()
    row = await db.fetchone(
        f"SELECT {COLS} FROM tools WHERE id = ? AND owner_id = ?", (tool_id, owner)
    )
    if row is None:
        raise ToolNotFound(f"工具不存在: {tool_id}")
    return _row_to_tool(row)


async def get_tools_by_ids(tool_ids: list[str]) -> list[ToolDef]:
    """按 id 批量取，顺序跟随入参；缺的 id 直接报错，不静默跳过（静默跳过会让模型以为工具可用）。"""
    found: dict[str, ToolDef] = {}
    for tool_id in dict.fromkeys(tool_ids):
        found[tool_id] = await get_tool(tool_id)
    return [found[tool_id] for tool_id in dict.fromkeys(tool_ids)]


async def create_tool(payload: ToolCreate, *, owner_id: str | None = None) -> ToolDef:
    owner = owner_id or require_owner()
    payload = _normalize(payload)
    existing = await db.fetchone(
        "SELECT id FROM tools WHERE owner_id = ? AND name = ?", (owner, payload.name)
    )
    if existing:
        raise ToolNameConflict(f"工具名已存在: {payload.name}")

    now = utc_now()
    tool = ToolDef(id=f"tool_{now[:10].replace('-', '')}_{now[11:19].replace(':', '')}{_rand()}", **payload.model_dump())
    tool.created_at = now
    tool.updated_at = now
    await db.execute(
        f"INSERT INTO tools ({COLS}) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            tool.id,
            owner,
            tool.name,
            int(tool.enabled),
            orjson.dumps(tool.model_dump()).decode(),
            now,
            now,
        ),
    )
    return tool


async def update_tool(
    tool_id: str, payload: ToolCreate, *, owner_id: str | None = None
) -> ToolDef:
    owner = owner_id or require_owner()
    existing = await get_tool(tool_id, owner_id=owner)
    payload = _normalize(payload)
    if payload.name != existing.name:
        clash = await db.fetchone(
            "SELECT id FROM tools WHERE owner_id = ? AND name = ?", (owner, payload.name)
        )
        if clash and clash["id"] != tool_id:
            raise ToolNameConflict(f"工具名已存在: {payload.name}")

    tool = ToolDef(id=tool_id, **payload.model_dump())
    tool.created_at = existing.created_at
    tool.updated_at = utc_now()
    await db.execute(
        "UPDATE tools SET name = ?, enabled = ?, definition_json = ?, updated_at = ? "
        "WHERE id = ? AND owner_id = ?",
        (
            tool.name,
            int(tool.enabled),
            orjson.dumps(tool.model_dump()).decode(),
            tool.updated_at,
            tool_id,
            owner,
        ),
    )
    return tool


async def delete_tool(tool_id: str, *, owner_id: str | None = None) -> None:
    owner = owner_id or require_owner()
    deleted = await db.execute(
        "DELETE FROM tools WHERE id = ? AND owner_id = ?", (tool_id, owner)
    )
    if deleted == 0:
        raise ToolNotFound(f"工具不存在: {tool_id}")
    await db.execute(
        "DELETE FROM tool_invocations WHERE tool_id = ? AND owner_id = ?", (tool_id, owner)
    )


def _rand() -> str:
    import uuid

    return uuid.uuid4().hex[:4]


async def record_invocation(
    invocation: ToolInvocation, *, owner_id: str | None = None
) -> ToolInvocation:
    owner = owner_id or require_owner()
    invocation.created_at = invocation.created_at or utc_now()
    await db.execute(
        "INSERT INTO tool_invocations (id, owner_id, tool_id, tool_name, run_id, node_id, args_json, "
        "status, attempts, latency_ms, http_status, result_json, error, idem_key, idem_hit, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            invocation.id,
            owner,
            invocation.tool_id,
            invocation.tool_name,
            invocation.run_id,
            invocation.node_id,
            orjson.dumps(invocation.args).decode(),
            invocation.status,
            invocation.attempts,
            invocation.latency_ms,
            invocation.http_status,
            None if invocation.result is None else orjson.dumps(invocation.result).decode(),
            invocation.error,
            invocation.idem_key,
            int(invocation.idem_hit),
            invocation.created_at,
        ),
    )
    return invocation


def _row_to_invocation(row) -> ToolInvocation:
    return ToolInvocation(
        id=row["id"],
        tool_id=row["tool_id"],
        tool_name=row["tool_name"],
        run_id=row["run_id"],
        node_id=row["node_id"],
        args=orjson.loads(row["args_json"] or "{}"),
        status=row["status"],
        attempts=row["attempts"],
        latency_ms=row["latency_ms"],
        http_status=row["http_status"],
        result=None if row["result_json"] is None else orjson.loads(row["result_json"]),
        error=row["error"],
        idem_key=row["idem_key"],
        idem_hit=bool(row["idem_hit"]),
        created_at=row["created_at"],
    )


async def list_invocations(
    *, tool_id: str | None = None, limit: int = 20
) -> list[ToolInvocation]:
    owner = require_owner()
    sql = "SELECT * FROM tool_invocations WHERE owner_id = ?"
    params: list[Any] = [owner]
    if tool_id:
        sql += " AND tool_id = ?"
        params.append(tool_id)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(max(1, min(limit, 100)))
    rows = await db.fetchall(sql, params)
    return [_row_to_invocation(row) for row in rows]


async def find_recent_ok_by_idem(idem_key: str, since_iso: str) -> ToolInvocation | None:
    owner = require_owner()
    row = await db.fetchone(
        "SELECT * FROM tool_invocations WHERE owner_id = ? AND idem_key = ? AND status = 'ok' "
        "AND created_at >= ? ORDER BY created_at DESC LIMIT 1",
        (owner, idem_key, since_iso),
    )
    return None if row is None else _row_to_invocation(row)
