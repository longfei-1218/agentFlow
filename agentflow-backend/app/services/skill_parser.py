"""Skill 包解析：上传 SKILL.md，或上传包含 SKILL.md 的 zip。

只读取说明文本，不执行 zip 里的脚本/二进制；脚本可后续再从仓库引用。
"""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

MAX_SKILL_BYTES = 10 * 1024 * 1024
MAX_SKILL_TEXT_CHARS = 60_000
MAX_ZIP_ENTRIES = 300
MAX_ZIP_UNCOMPRESSED = 30 * 1024 * 1024


class SkillParseError(ValueError):
    def __init__(self, message: str, code: str = "SKILL_PARSE_FAILED") -> None:
        super().__init__(message)
        self.code = code


def _frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    header = text[3:end]
    body = text[end + 4 :].lstrip("\n")
    meta: dict[str, str] = {}
    for line in header.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        meta[key.strip().lower()] = value.strip().strip("'\"")
    return meta, body


def _zip_skill_markdown(data: bytes) -> tuple[str, str]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise SkillParseError("不是有效的 zip 包", "SKILL_ZIP_INVALID") from exc

    with archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if len(infos) > MAX_ZIP_ENTRIES:
            raise SkillParseError(f"zip 文件数超过 {MAX_ZIP_ENTRIES}", "SKILL_ZIP_TOO_LARGE")
        total = sum(info.file_size for info in infos)
        if total > MAX_ZIP_UNCOMPRESSED:
            raise SkillParseError("zip 解压后体积过大", "SKILL_ZIP_TOO_LARGE")
        candidates = [
            info for info in infos if Path(info.filename).name.lower() == "skill.md"
        ]
        for info in infos:
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in Path(name).parts:
                raise SkillParseError(f"zip 包含非法路径: {info.filename}", "SKILL_ZIP_UNSAFE")
            mode = info.external_attr >> 16
            if mode and (mode & 0o170000) == 0o120000:
                raise SkillParseError(f"zip 不允许符号链接: {info.filename}", "SKILL_ZIP_UNSAFE")
        if not candidates:
            raise SkillParseError("zip 里没有 SKILL.md", "SKILL_MARKDOWN_MISSING")
        if len(candidates) > 1:
            raise SkillParseError("zip 里只能有一个 SKILL.md", "SKILL_MARKDOWN_MULTIPLE")

        info = candidates[0]
        try:
            raw = archive.read(info).decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise SkillParseError("SKILL.md 不是 UTF-8 文本", "SKILL_TEXT_INVALID") from exc
        return raw, info.filename


def parse_skill_file(
    filename: str,
    data: bytes,
    *,
    name_override: str = "",
    description_override: str = "",
) -> tuple[str, str, str]:
    """返回 (name, description, markdown_content)。"""
    if not data:
        raise SkillParseError("文件为空", "SKILL_EMPTY_FILE")
    if len(data) > MAX_SKILL_BYTES:
        raise SkillParseError("Skill 超过 10 MB 上限", "SKILL_TOO_LARGE")

    is_zip = Path(filename).suffix.lower() == ".zip"
    if is_zip:
        raw, source = _zip_skill_markdown(data)
    elif Path(filename).suffix.lower() in {".md", ".markdown", ".txt"}:
        try:
            raw = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise SkillParseError("Skill 文件不是 UTF-8 文本", "SKILL_TEXT_INVALID") from exc
        source = filename
    else:
        raise SkillParseError("只支持 SKILL.md / .md / .zip", "SKILL_FORMAT_UNSUPPORTED")

    meta, body = _frontmatter(raw)
    name = (name_override or meta.get("name") or Path(filename).stem).strip()
    description = (description_override or meta.get("description") or "").strip()
    if not name:
        raise SkillParseError("Skill 名称不能为空", "SKILL_NAME_REQUIRED")
    body = body.strip()
    if not body:
        raise SkillParseError("SKILL.md 内容不能为空", "SKILL_TEXT_EMPTY")
    if len(body) > MAX_SKILL_TEXT_CHARS:
        body = body[:MAX_SKILL_TEXT_CHARS]
    return name[:64], description[:240], body
