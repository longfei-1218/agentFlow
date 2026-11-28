"""MCP Server 注册表存取（R5）。

`definition_json` 是唯一真相；表内只保留 name / enabled 两列供唯一约束与列表过滤，
transport / command_or_url 不再单独冗余。
"""
import orjson

from app.database import db
from app.models.mcp import MCPServerCreate, MCPServerDef
from app.services.event_bus import utc_now
from app.services.portable_paths import portable_mcp_definition
from app.services.tenancy import require_owner

COLS = "id, owner_id, name, enabled, definition_json, created_at, updated_at"


class MCPServerNotFound(LookupError):
    pass


class MCPNameConflict(ValueError):
    pass


def _row_to_server(row) -> MCPServerDef:
    return MCPServerDef.model_validate(orjson.loads(row["definition_json"]))


async def list_servers(*, only_enabled: bool = False) -> list[MCPServerDef]:
    owner = require_owner()
    sql = f"SELECT {COLS} FROM mcp_servers WHERE owner_id = ?"
    if only_enabled:
        sql += " AND enabled = 1"
    sql += " ORDER BY name"
    rows = await db.fetchall(sql, (owner,))
    return [_row_to_server(row) for row in rows]


async def get_server(server_id: str, *, owner_id: str | None = None) -> MCPServerDef:
    owner = owner_id or require_owner()
    row = await db.fetchone(
        f"SELECT {COLS} FROM mcp_servers WHERE id = ? AND owner_id = ?", (server_id, owner)
    )
    if row is None:
        raise MCPServerNotFound(f"MCP Server 不存在: {server_id}")
    return _row_to_server(row)


async def create_server(
    payload: MCPServerCreate, *, owner_id: str | None = None
) -> MCPServerDef:
    owner = owner_id or require_owner()
    clash = await db.fetchone(
        "SELECT id FROM mcp_servers WHERE owner_id = ? AND name = ?", (owner, payload.name)
    )
    if clash:
        raise MCPNameConflict(f"MCP Server 名称已存在: {payload.name}")

    now = utc_now()
    server = MCPServerDef(
        id=f"mcp_{now[:10].replace('-', '')}_{now[11:19].replace(':', '')}{_rand()}",
        **portable_mcp_definition(payload.model_dump()),
    )
    server.created_at = now
    server.updated_at = now
    await db.execute(
        f"INSERT INTO mcp_servers ({COLS}) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            server.id,
            owner,
            server.name,
            int(server.enabled),
            orjson.dumps(server.model_dump(mode="json")).decode(),
            now,
            now,
        ),
    )
    return server


async def update_server(
    server_id: str, payload: MCPServerCreate, *, owner_id: str | None = None
) -> MCPServerDef:
    owner = owner_id or require_owner()
    existing = await get_server(server_id, owner_id=owner)
    if payload.name != existing.name:
        clash = await db.fetchone(
            "SELECT id FROM mcp_servers WHERE owner_id = ? AND name = ?", (owner, payload.name)
        )
        if clash and clash["id"] != server_id:
            raise MCPNameConflict(f"MCP Server 名称已存在: {payload.name}")

    server = MCPServerDef(id=server_id, **portable_mcp_definition(payload.model_dump()))
    server.created_at = existing.created_at
    server.updated_at = utc_now()
    await db.execute(
        "UPDATE mcp_servers SET name = ?, enabled = ?, definition_json = ?, updated_at = ? "
        "WHERE id = ? AND owner_id = ?",
        (
            server.name,
            int(server.enabled),
            orjson.dumps(server.model_dump(mode="json")).decode(),
            server.updated_at,
            server_id,
            owner,
        ),
    )
    return server


async def delete_server(server_id: str, *, owner_id: str | None = None) -> None:
    owner = owner_id or require_owner()
    deleted = await db.execute(
        "DELETE FROM mcp_servers WHERE id = ? AND owner_id = ?", (server_id, owner)
    )
    if deleted == 0:
        raise MCPServerNotFound(f"MCP Server 不存在: {server_id}")


def _rand() -> str:
    import uuid

    return uuid.uuid4().hex[:4]
