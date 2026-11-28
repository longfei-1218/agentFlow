"""Agent 上传文件的元数据与文本存取，按 owner 隔离。"""
from __future__ import annotations

import uuid

from app.database import db
from app.models.library import AgentFile
from app.services.event_bus import utc_now
from app.services.tenancy import require_owner


class AgentFileNotFound(LookupError):
    pass


def _row_to_file(row) -> AgentFile:
    return AgentFile(
        id=row["id"],
        filename=row["filename"],
        extension=row["extension"],
        size_bytes=int(row["size_bytes"] or 0),
        text_chars=int(row["text_chars"] or 0),
        truncated=bool(row["truncated"]),
        created_at=row["created_at"],
    )


async def create_file(
    *,
    filename: str,
    extension: str,
    size_bytes: int,
    text_content: str,
    truncated: bool,
    owner_id: str | None = None,
) -> AgentFile:
    owner = owner_id or require_owner()
    file_id = f"file_{uuid.uuid4().hex[:12]}"
    now = utc_now()
    await db.execute(
        "INSERT INTO agent_files (id, owner_id, filename, extension, size_bytes, "
        "text_content, text_chars, truncated, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            file_id,
            owner,
            filename,
            extension,
            size_bytes,
            text_content,
            len(text_content),
            1 if truncated else 0,
            now,
        ),
    )
    row = await db.fetchone("SELECT * FROM agent_files WHERE id = ?", (file_id,))
    assert row is not None
    return _row_to_file(row)


async def list_files(*, owner_id: str | None = None) -> list[AgentFile]:
    owner = owner_id or require_owner()
    rows = await db.fetchall(
        "SELECT * FROM agent_files WHERE owner_id = ? ORDER BY created_at DESC, id DESC",
        (owner,),
    )
    return [_row_to_file(row) for row in rows]


async def get_file(file_id: str, *, owner_id: str | None = None) -> AgentFile:
    owner = owner_id or require_owner()
    row = await db.fetchone(
        "SELECT * FROM agent_files WHERE id = ? AND owner_id = ?", (file_id, owner)
    )
    if row is None:
        raise AgentFileNotFound(f"文件不存在: {file_id}")
    return _row_to_file(row)


async def get_file_content(file_id: str, *, owner_id: str | None = None) -> tuple[AgentFile, str]:
    owner = owner_id or require_owner()
    row = await db.fetchone(
        "SELECT * FROM agent_files WHERE id = ? AND owner_id = ?", (file_id, owner)
    )
    if row is None:
        raise AgentFileNotFound(f"文件不存在: {file_id}")
    return _row_to_file(row), str(row["text_content"] or "")


async def delete_file(file_id: str, *, owner_id: str | None = None) -> None:
    await get_file(file_id, owner_id=owner_id)
    await db.execute(
        "DELETE FROM agent_files WHERE id = ? AND owner_id = ?",
        (file_id, owner_id or require_owner()),
    )
