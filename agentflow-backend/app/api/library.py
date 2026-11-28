"""Agent 文件库与 Skill 库 API。"""
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile

from app.models.library import AgentFile, Skill, SkillDetail, SkillFile, SkillUpdate
from app.services import agent_file_repo, document_parser, skill_parser, skill_repo

files_router = APIRouter(prefix="/files", tags=["files"])
skills_router = APIRouter(prefix="/skills", tags=["skills"])


def _safe_filename(raw: str | None) -> str:
    name = Path(raw or "upload").name.strip()
    return (name or "upload")[:200]


@files_router.get("", response_model=list[AgentFile])
async def list_files():
    return await agent_file_repo.list_files()


@files_router.post("", response_model=AgentFile, status_code=201)
async def upload_file(file: UploadFile = File(...)):
    filename = _safe_filename(file.filename)
    data = await file.read()
    try:
        text, truncated = document_parser.extract_text(filename, data)
    except document_parser.DocumentParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await agent_file_repo.create_file(
        filename=filename,
        extension=Path(filename).suffix.lower(),
        size_bytes=len(data),
        text_content=text,
        truncated=truncated,
    )


@files_router.delete("/{file_id}", status_code=204)
async def delete_file(file_id: str):
    try:
        await agent_file_repo.delete_file(file_id)
    except agent_file_repo.AgentFileNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(status_code=204)


@skills_router.get("", response_model=list[Skill])
async def list_skills():
    return await skill_repo.list_skills()


@skills_router.post("", response_model=Skill, status_code=201)
async def upload_skill(
    file: UploadFile = File(...),
    name: str = Form(default=""),
    description: str = Form(default=""),
    is_public: bool = Form(default=True),
):
    filename = _safe_filename(file.filename)
    data = await file.read()
    try:
        parsed = skill_parser.parse_skill_file(
            filename,
            data,
            name_override=name.strip(),
            description_override=description.strip(),
        )
    except skill_parser.SkillParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await skill_repo.create_skill(
        name=parsed.name,
        description=parsed.description,
        content=parsed.content,
        is_public=is_public,
        source_filename=filename,
        files=[item.to_dict() for item in parsed.files],
    )


@skills_router.get("/{skill_id}", response_model=SkillDetail)
async def get_skill(skill_id: str):
    try:
        skill, content, files = await skill_repo.get_skill_package(skill_id)
    except skill_repo.SkillNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return SkillDetail(
        **skill.model_dump(),
        content=content,
        files=[
            SkillFile(
                path=str(item.get("path") or ""),
                is_text=bool(item.get("is_text", True)),
                size_bytes=int(item.get("size_bytes") or 0),
                content=(
                    str(item.get("content") or "")
                    if bool(item.get("is_text", True))
                    else None
                ),
            )
            for item in files
        ],
    )


@skills_router.put("/{skill_id}", response_model=Skill)
async def update_skill(skill_id: str, payload: SkillUpdate):
    name = payload.name.strip()
    description = payload.description.strip()
    content = payload.content.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Skill 名称不能为空")
    if not content:
        raise HTTPException(status_code=400, detail="Skill 内容不能为空")
    try:
        return await skill_repo.update_skill(
            skill_id,
            name=name,
            description=description,
            content=content,
            is_public=payload.is_public,
        )
    except skill_repo.SkillForbidden as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except skill_repo.SkillNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@skills_router.delete("/{skill_id}", status_code=204)
async def delete_skill(skill_id: str):
    try:
        await skill_repo.delete_skill(skill_id)
    except skill_repo.SkillNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(status_code=204)
