"""Skill 包解析：上传单个 SKILL.md，或上传完整 Skill 文件夹的 zip。

Skill 是目录，不是单文件：
- SKILL.md 必须存在，且位于 zip 根目录或唯一的一层 Skill 文件夹内；
- scripts/、references/、assets/ 等附件原样保留；
- 二进制附件以 base64 存储在库里，但不注入模型上下文。

安全边界：不执行 zip 里的任何脚本/二进制；只解包、校验路径并保存文本。
"""
from __future__ import annotations

import base64
import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

import yaml

MAX_SKILL_BYTES = 10 * 1024 * 1024
MAX_SKILL_TEXT_CHARS = 50_000
MAX_PACKAGE_FILE_TEXT_CHARS = 150_000
MAX_PACKAGE_TEXT_CHARS = 1_000_000
MAX_ZIP_ENTRIES = 300
MAX_ZIP_UNCOMPRESSED = 30 * 1024 * 1024

_EXCLUDED_PARTS = {".git", "__MACOSX", ".DS_Store", "Thumbs.db"}
_SKILL_MD = "SKILL.md"


class SkillParseError(ValueError):
    def __init__(self, message: str, code: str = "SKILL_PARSE_FAILED") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class PackageFile:
    path: str
    content: str = ""
    content_b64: str = ""
    size_bytes: int = 0
    is_text: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "content": self.content,
            "content_b64": self.content_b64,
            "size_bytes": self.size_bytes,
            "is_text": self.is_text,
        }


@dataclass
class ParsedSkill:
    name: str
    description: str
    content: str
    files: list[PackageFile] = field(default_factory=list)
    folder_name: str = ""

    @property
    def file_count(self) -> int:
        return len(self.files)

    @property
    def package_bytes(self) -> int:
        return sum(item.size_bytes for item in self.files)


def _frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    header = text[3:end]
    body = text[end + 4 :].lstrip("\n")
    try:
        meta = yaml.safe_load(header) or {}
    except yaml.YAMLError:
        return {}, text
    if not isinstance(meta, dict):
        return {}, text
    return meta, body


def _safe_entry_name(raw: str) -> str:
    name = raw.replace("\\", "/").strip()
    if not name or name.startswith("/") or re.match(r"^[a-zA-Z]:", name):
        raise SkillParseError(f"zip 包含非法路径: {raw}", "SKILL_ZIP_UNSAFE")
    parts = PurePosixPath(name).parts
    if any(part in ("", ".", "..") for part in parts):
        raise SkillParseError(f"zip 包含非法路径: {raw}", "SKILL_ZIP_UNSAFE")
    return "/".join(parts)


def _excluded(path: str) -> bool:
    return any(part in _EXCLUDED_PARTS for part in PurePosixPath(path).parts)


def _looks_binary(raw: bytes) -> bool:
    if b"\x00" in raw:
        return True
    sample = raw[:4096]
    if not sample:
        return False
    controls = sum(1 for byte in sample if byte < 9 or 13 < byte < 32 or byte == 127)
    return controls / len(sample) > 0.1


def _read_zip_file(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> PackageFile:
    try:
        raw = archive.read(info)
    except (RuntimeError, zipfile.BadZipFile) as exc:
        raise SkillParseError(f"读取 zip 文件失败: {info.filename}", "SKILL_ZIP_INVALID") from exc
    path = _safe_entry_name(info.filename)
    if len(raw) > MAX_ZIP_UNCOMPRESSED:
        raise SkillParseError(f"文件体积过大: {path}", "SKILL_ZIP_TOO_LARGE")
    if _looks_binary(raw):
        return PackageFile(
            path=path,
            content_b64=base64.b64encode(raw).decode("ascii"),
            size_bytes=len(raw),
            is_text=False,
        )
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return PackageFile(
            path=path,
            content_b64=base64.b64encode(raw).decode("ascii"),
            size_bytes=len(raw),
            is_text=False,
        )
    if len(text) > MAX_PACKAGE_FILE_TEXT_CHARS:
        raise SkillParseError(
            f"文件文本超过 {MAX_PACKAGE_FILE_TEXT_CHARS} 字: {path}",
            "SKILL_TEXT_TOO_LARGE",
        )
    return PackageFile(path=path, content=text, size_bytes=len(raw), is_text=True)


def _zip_skill_package(
    data: bytes,
    *,
    filename: str,
    name_override: str,
    description_override: str,
) -> ParsedSkill:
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

        entries: list[tuple[str, zipfile.ZipInfo]] = []
        for info in infos:
            mode = info.external_attr >> 16
            if mode and (mode & 0o170000) == 0o120000:
                raise SkillParseError(f"zip 不允许符号链接: {info.filename}", "SKILL_ZIP_UNSAFE")
            path = _safe_entry_name(info.filename)
            if not _excluded(path):
                entries.append((path, info))

        skill_candidates = [path for path, _ in entries if PurePosixPath(path).name == _SKILL_MD]
        if not skill_candidates:
            case_insensitive = any(
                PurePosixPath(path).name.lower() == _SKILL_MD.lower() for path, _ in entries
            )
            if case_insensitive:
                raise SkillParseError(
                    "SKILL.md 文件名必须大小写完全一致", "SKILL_MARKDOWN_CASE"
                )
            raise SkillParseError("zip 里没有 SKILL.md", "SKILL_MARKDOWN_MISSING")
        if len(skill_candidates) > 1:
            raise SkillParseError("zip 里只能有一个 SKILL.md", "SKILL_MARKDOWN_MULTIPLE")

        skill_path = skill_candidates[0]
        parent = PurePosixPath(skill_path).parent
        if parent == PurePosixPath("."):
            root = ""
            folder_name = PurePosixPath(filename).stem
        else:
            root_parts = parent.parts
            if len(root_parts) != 1:
                raise SkillParseError(
                    "SKILL.md 必须位于 zip 根目录，或唯一的一层 Skill 文件夹内",
                    "SKILL_FOLDER_INVALID",
                )
            root = root_parts[0]
            folder_name = root

        files: list[PackageFile] = []
        total_text = 0
        for path, info in entries:
            if root:
                if not path.startswith(f"{root}/"):
                    raise SkillParseError(
                        f"zip 顶层只能包含 Skill 文件夹 {root}/，发现: {path}",
                        "SKILL_FOLDER_INVALID",
                    )
                relative = path[len(root) + 1 :]
            else:
                relative = path
            if not relative:
                continue
            package_file = _read_zip_file(archive, info)
            package_file.path = relative
            if package_file.is_text:
                total_text += len(package_file.content)
                if total_text > MAX_PACKAGE_TEXT_CHARS:
                    raise SkillParseError(
                        f"Skill 包内文本 {total_text:,} 字，超过 {MAX_PACKAGE_TEXT_CHARS:,} 字上限",
                        "SKILL_TEXT_TOO_LARGE",
                    )
            files.append(package_file)

        skill_file = next((item for item in files if item.path == _SKILL_MD), None)
        if skill_file is None or not skill_file.is_text:
            raise SkillParseError("SKILL.md 必须是 UTF-8 文本", "SKILL_TEXT_INVALID")

        meta, body = _frontmatter(skill_file.content)
        name = (name_override or meta.get("name") or folder_name).strip()
        description = (description_override or meta.get("description") or "").strip()
        if not name:
            raise SkillParseError("Skill 名称不能为空", "SKILL_NAME_REQUIRED")
        body = body.strip()
        if not body:
            raise SkillParseError("SKILL.md 内容不能为空", "SKILL_TEXT_EMPTY")
        if len(body) > MAX_SKILL_TEXT_CHARS:
            body = body[:MAX_SKILL_TEXT_CHARS]
        return ParsedSkill(
            name=str(name)[:64],
            description=str(description)[:240],
            content=body,
            files=files,
            folder_name=folder_name,
        )


def _single_file_package(
    raw: str,
    *,
    filename: str,
    name_override: str,
    description_override: str,
) -> ParsedSkill:
    meta, body = _frontmatter(raw)
    name = (name_override or meta.get("name") or filename.rsplit(".", 1)[0]).strip()
    description = (description_override or meta.get("description") or "").strip()
    if not name:
        raise SkillParseError("Skill 名称不能为空", "SKILL_NAME_REQUIRED")
    body = body.strip()
    if not body:
        raise SkillParseError("SKILL.md 内容不能为空", "SKILL_TEXT_EMPTY")
    if len(body) > MAX_SKILL_TEXT_CHARS:
        body = body[:MAX_SKILL_TEXT_CHARS]
    return ParsedSkill(
        name=str(name)[:64],
        description=str(description)[:240],
        content=body,
        files=[PackageFile(path=_SKILL_MD, content=raw, size_bytes=len(raw), is_text=True)],
        folder_name=filename.rsplit(".", 1)[0],
    )


def parse_skill_file(
    filename: str,
    data: bytes,
    *,
    name_override: str = "",
    description_override: str = "",
) -> ParsedSkill:
    """解析 SKILL.md / .md / .txt / .zip / .skill，返回完整 Skill 包。"""
    if not data:
        raise SkillParseError("文件为空", "SKILL_EMPTY_FILE")
    if len(data) > MAX_SKILL_BYTES:
        raise SkillParseError("Skill 超过 10 MB 上限", "SKILL_TOO_LARGE")

    suffix = PurePosixPath(filename).suffix.lower()
    if suffix in {".zip", ".skill"}:
        return _zip_skill_package(
            data,
            filename=filename,
            name_override=name_override,
            description_override=description_override,
        )
    if suffix in {".md", ".markdown", ".txt"}:
        try:
            raw = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise SkillParseError("Skill 文件不是 UTF-8 文本", "SKILL_TEXT_INVALID") from exc
        return _single_file_package(
            raw,
            filename=filename,
            name_override=name_override,
            description_override=description_override,
        )
    raise SkillParseError("只支持 SKILL.md / .md / .txt / .zip / .skill", "SKILL_FORMAT_UNSUPPORTED")


def package_to_json(files: list[PackageFile]) -> str:
    return json.dumps([item.to_dict() for item in files], ensure_ascii=False)


def package_from_json(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    files: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        files.append(
            {
                "path": str(item["path"]),
                "content": str(item.get("content") or ""),
                "content_b64": str(item.get("content_b64") or ""),
                "size_bytes": int(item.get("size_bytes") or 0),
                "is_text": bool(item.get("is_text", True)),
            }
        )
    return files


def _build_skill_markdown(name: str, description: str, body: str) -> str:
    header = yaml.safe_dump(
        {"name": name, "description": description},
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    ).strip()
    return f"---\n{header}\n---\n\n{body.strip()}\n"


def legacy_package(content: str, name: str, description: str) -> list[dict[str, Any]]:
    raw = _build_skill_markdown(name, description, content)
    return [
        {
            "path": _SKILL_MD,
            "content": raw,
            "content_b64": "",
            "size_bytes": len(raw.encode("utf-8")),
            "is_text": True,
        }
    ]


def _rewrite_skill_markdown(raw: str, name: str, description: str, body: str) -> str:
    """只替换 SKILL.md 的 frontmatter 名称/描述和正文，保留其余元数据。"""
    if not raw.startswith("---"):
        return _build_skill_markdown(name, description, body)
    end = raw.find("\n---", 3)
    if end < 0:
        return _build_skill_markdown(name, description, body)
    try:
        meta = yaml.safe_load(raw[3:end]) or {}
    except yaml.YAMLError:
        return _build_skill_markdown(name, description, body)
    if not isinstance(meta, dict):
        meta = {}
    meta["name"] = name
    meta["description"] = description
    header = yaml.safe_dump(
        meta,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    ).strip()
    return f"---\n{header}\n---\n\n{body.strip()}\n"


def replace_skill_markdown(
    files: list[dict[str, Any]], *, name: str, description: str, content: str
) -> list[dict[str, Any]]:
    """编辑器只改 SKILL.md 正文；包内其他文件保持不变。"""
    updated = [dict(item) for item in files]
    for item in updated:
        if item.get("path") == _SKILL_MD:
            raw = str(item.get("content") or "")
            item["content"] = _rewrite_skill_markdown(raw, name, description, content)
            item["size_bytes"] = len(item["content"].encode("utf-8"))
            item["is_text"] = True
            item["content_b64"] = ""
            return updated
    updated.append(
        {
            "path": _SKILL_MD,
            "content": _build_skill_markdown(name, description, content),
            "content_b64": "",
            "size_bytes": 0,
            "is_text": True,
        }
    )
    return updated
