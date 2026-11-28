"""Skill 库：用户私有 + 公共只读 Skill。

`skills.content` 保留 SKILL.md 正文，供编辑器与注入使用；
`skills.files_json` 保存完整包内文件（含 references/scripts/assets），
供详情页预览和运行时按需读取。
"""
from __future__ import annotations

import json
import uuid

from app.database import db
from app.models.library import Skill
from app.services import skill_parser
from app.services.event_bus import utc_now
from app.services.tenancy import require_owner


class SkillNotFound(LookupError):
    pass


class SkillForbidden(PermissionError):
    pass


def _row_files(row) -> list[dict]:
    raw = row["files_json"] if "files_json" in row.keys() else None
    files = skill_parser.package_from_json(raw)
    if files:
        return files
    return skill_parser.legacy_package(
        str(row["content"] or ""), str(row["name"] or ""), str(row["description"] or "")
    )


def _row_to_skill(row, viewer: str) -> Skill:
    files = _row_files(row)
    return Skill(
        id=row["id"],
        name=row["name"],
        description=row["description"] or "",
        is_public=bool(row["is_public"]),
        is_owner=row["owner_id"] == viewer,
        source_filename=row["source_filename"] or "",
        content_chars=len(row["content"] or ""),
        file_count=len(files),
        package_bytes=sum(int(item.get("size_bytes") or 0) for item in files),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


async def create_skill(
    *,
    name: str,
    description: str,
    content: str,
    is_public: bool,
    source_filename: str,
    files: list[dict] | None = None,
    owner_id: str | None = None,
) -> Skill:
    owner = owner_id or require_owner()
    skill_id = f"skl_{uuid.uuid4().hex[:12]}"
    now = utc_now()
    package = files or skill_parser.legacy_package(content, name, description)
    await db.execute(
        "INSERT INTO skills (id, owner_id, name, description, content, files_json, is_public, "
        "source_filename, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            skill_id,
            owner,
            name,
            description,
            content,
            json.dumps(package, ensure_ascii=False),
            1 if is_public else 0,
            source_filename,
            now,
            now,
        ),
    )
    row = await db.fetchone("SELECT * FROM skills WHERE id = ?", (skill_id,))
    assert row is not None
    return _row_to_skill(row, owner)


async def list_skills(*, owner_id: str | None = None) -> list[Skill]:
    viewer = owner_id or require_owner()
    rows = await db.fetchall(
        "SELECT * FROM skills WHERE owner_id = ? OR is_public = 1 "
        "ORDER BY updated_at DESC, id DESC",
        (viewer,),
    )
    return [_row_to_skill(row, viewer) for row in rows]


async def get_skill(skill_id: str, *, owner_id: str | None = None) -> Skill:
    viewer = owner_id or require_owner()
    row = await db.fetchone(
        "SELECT * FROM skills WHERE id = ? AND (owner_id = ? OR is_public = 1)",
        (skill_id, viewer),
    )
    if row is None:
        raise SkillNotFound(f"Skill 不存在或不可访问: {skill_id}")
    return _row_to_skill(row, viewer)


async def get_skill_package(
    skill_id: str, *, owner_id: str | None = None
) -> tuple[Skill, str, list[dict]]:
    viewer = owner_id or require_owner()
    row = await db.fetchone(
        "SELECT * FROM skills WHERE id = ? AND (owner_id = ? OR is_public = 1)",
        (skill_id, viewer),
    )
    if row is None:
        raise SkillNotFound(f"Skill 不存在或不可访问: {skill_id}")
    return _row_to_skill(row, viewer), str(row["content"] or ""), _row_files(row)


async def get_skill_content(
    skill_id: str, *, owner_id: str | None = None
) -> tuple[Skill, str]:
    skill, content, _files = await get_skill_package(skill_id, owner_id=owner_id)
    return skill, content


async def update_skill(
    skill_id: str,
    *,
    name: str,
    description: str,
    content: str,
    is_public: bool,
    owner_id: str | None = None,
) -> Skill:
    owner = owner_id or require_owner()
    row = await db.fetchone(
        "SELECT * FROM skills WHERE id = ? AND owner_id = ?", (skill_id, owner)
    )
    if row is None:
        # 公共 Skill 对其他账号可见、可用，但编辑权限只属于上传者。
        if await db.fetchone(
            "SELECT id FROM skills WHERE id = ? AND is_public = 1", (skill_id,)
        ):
            raise SkillForbidden("只有上传者可以编辑这个 Skill")
        raise SkillNotFound(f"Skill 不存在或不可访问: {skill_id}")

    package = skill_parser.replace_skill_markdown(
        _row_files(row), name=name, description=description, content=content
    )
    now = utc_now()
    await db.execute(
        "UPDATE skills SET name = ?, description = ?, content = ?, files_json = ?, "
        "is_public = ?, updated_at = ? WHERE id = ? AND owner_id = ?",
        (
            name,
            description,
            content,
            json.dumps(package, ensure_ascii=False),
            1 if is_public else 0,
            now,
            skill_id,
            owner,
        ),
    )
    updated = await db.fetchone("SELECT * FROM skills WHERE id = ?", (skill_id,))
    assert updated is not None
    return _row_to_skill(updated, owner)


async def delete_skill(skill_id: str, *, owner_id: str | None = None) -> None:
    owner = owner_id or require_owner()
    row = await db.fetchone(
        "SELECT id FROM skills WHERE id = ? AND owner_id = ?", (skill_id, owner)
    )
    if row is None:
        raise SkillNotFound(f"Skill 不存在或不可访问: {skill_id}")
    await db.execute("DELETE FROM skills WHERE id = ? AND owner_id = ?", (skill_id, owner))
