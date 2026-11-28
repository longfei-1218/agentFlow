"""产物下载（内置工具生成的 HTML / DOCX / Markdown / PDF）。

只暴露 `ARTIFACT_DIR/users/<owner>` 下的一层文件：
- 文件名必须是纯文件名，不允许 `..` 或子目录，避免路径穿越；
- HTML/Markdown 用 inline，DOCX/PDF 用 attachment，浏览器直接下载。
"""
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app.config import settings
from app.services.tenancy import require_owner

router = APIRouter(prefix="/artifacts", tags=["artifacts"])

ALLOWED_TYPES = {
    ".html": ("text/html; charset=utf-8", "inline", "HTML"),
    ".md": ("text/markdown; charset=utf-8", "inline", "Markdown"),
    ".txt": ("text/plain; charset=utf-8", "inline", "文本"),
    ".pdf": ("application/pdf", "attachment", "PDF"),
    ".docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "attachment",
        "Word",
    ),
}


def _root() -> Path:
    owner = require_owner()
    return (
        Path(settings.ARTIFACT_DIR).expanduser().resolve()
        / "users"
        / owner
    )


def _safe_file(filename: str) -> tuple[Path, str, str]:
    name = Path(filename).name
    suffix = Path(name).suffix.lower()
    if name != filename or suffix not in ALLOWED_TYPES:
        raise HTTPException(status_code=404, detail=f"产物不存在: {filename}")
    root = _root()
    target = (root / name).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=f"产物不存在: {filename}") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"产物不存在: {filename}")
    media_type, disposition, _ = ALLOWED_TYPES[suffix]
    return target, media_type, disposition


@router.get("")
async def list_artifacts():
    root = _root()
    if not root.is_dir():
        return []
    files = sorted(
        (
            path
            for path in root.iterdir()
            if path.is_file() and path.suffix.lower() in ALLOWED_TYPES
        ),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    return [
        {
            "fileName": path.name,
            "bytes": path.stat().st_size,
            "downloadUrl": f"/api/artifacts/{quote(path.name)}",
            "format": ALLOWED_TYPES[path.suffix.lower()][2],
            "createdAt": datetime.fromtimestamp(
                path.stat().st_mtime, tz=timezone.utc
            ).isoformat(),
        }
        for path in files
    ]


@router.get("/{filename}")
async def download_artifact(filename: str):
    target, media_type, disposition = _safe_file(filename)
    return FileResponse(
        target,
        media_type=media_type,
        filename=target.name,
        content_disposition_type=disposition,
    )
