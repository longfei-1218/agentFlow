"""只读检查本地代码项目，为「项目学习 Agent」提供真实工程证据。

安全边界：
- 只允许读取 `AGENTFLOW_PROJECT_ROOTS` 指定的目录；未配置时允许后端仓库及其父目录。
- 不执行代码、不跑脚本、不读 `.env` / 密钥 / 数据库 / 产物目录。
- 跳过依赖、构建、缓存目录与二进制文件。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

MAX_TREE_ENTRIES = 400
MAX_FILES = 24
MAX_FILE_CHARS = 8000
MAX_TOTAL_CHARS = 45_000
MAX_FILE_BYTES = 600_000

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "build",
    "coverage",
    ".next",
    ".cache",
    "__pycache__",
    ".pytest_cache",
    "target",
    "artifacts",
    "data",
}
SKIP_NAMES = {
    ".env",
    ".env.local",
    ".env.production",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
}
SENSITIVE_SUFFIXES = {
    ".key",
    ".pem",
    ".p12",
    ".pfx",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".log",
    ".zip",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".pdf",
    ".docx",
    ".xlsx",
    ".woff",
    ".woff2",
    ".ttf",
}
SOURCE_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".vue",
    ".java",
    ".go",
    ".rs",
    ".cs",
    ".rb",
    ".php",
    ".sql",
    ".md",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
    ".css",
    ".scss",
}
IMPORTANT_NAMES = {
    "readme.md",
    "readme",
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "requirements-dev.txt",
    "dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "tsconfig.json",
    "vite.config.ts",
    "vite.config.js",
    "next.config.js",
    "next.config.mjs",
    ".nvmrc",
    ".python-version",
    "makefile",
    "agents.md",
    "claude.md",
    "app/main.py",
    "main.py",
    "src/app.tsx",
    "src/main.tsx",
    "src/app.ts",
    "src/index.tsx",
}
STACK_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("React", ("react", "react-dom")),
    ("Vue", ("vue", "@vue/")),
    ("Next.js", ("next",)),
    ("Vite", ("vite",)),
    ("TypeScript", ("typescript",)),
    ("Tailwind CSS", ("tailwindcss",)),
    ("FastAPI", ("fastapi",)),
    ("LangGraph", ("langgraph",)),
    ("LangChain", ("langchain",)),
    ("Pydantic", ("pydantic",)),
    ("SQLite", ("sqlite", "aiosqlite")),
    ("PostgreSQL", ("psycopg", "asyncpg", "postgres")),
    ("Docker", ("docker", "docker-compose")),
    ("pytest", ("pytest",)),
    ("Playwright", ("playwright",)),
    ("OpenAI SDK", ("openai",)),
]


class ProjectError(RuntimeError):
    def __init__(self, message: str, code: str = "PROJECT_INSPECT_FAILED") -> None:
        super().__init__(message)
        self.code = code


def _allowed_roots() -> list[Path]:
    env_value = os.environ.get("AGENTFLOW_PROJECT_ROOTS", "").strip()
    candidates: list[Path] = []
    if env_value:
        for item in re.split(r"[;\n]", env_value):
            value = item.strip().strip('"')
            if value:
                candidates.append(Path(value).expanduser().resolve())
    backend_root = Path(__file__).resolve().parents[3]
    candidates.extend([backend_root, backend_root.parent])
    roots: list[Path] = []
    for path in candidates:
        if path.exists() and path.is_dir() and path not in roots:
            roots.append(path)
    return roots


def _resolve_project(raw: Any) -> tuple[Path, list[Path]]:
    text = str(raw or "").strip().strip('"')
    if not text:
        raise ProjectError("path 不能为空：请传入本地项目目录", "PROJECT_ARGS_INVALID")
    roots = _allowed_roots()
    if not roots:
        raise ProjectError("没有配置可读取的项目根目录", "PROJECT_ROOT_MISSING")
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = roots[-1] / path
    path = path.resolve()
    if not path.is_dir():
        raise ProjectError(f"项目目录不存在: {path}", "PROJECT_PATH_NOT_FOUND")
    if not any(path == root or root in path.parents for root in roots):
        raise ProjectError(
            "路径不在允许的项目根目录内。可用 AGENTFLOW_PROJECT_ROOTS 配置授权目录。",
            "PROJECT_PATH_FORBIDDEN",
        )
    return path, roots


def _is_skipped(path: Path) -> bool:
    name = path.name.lower()
    if name in SKIP_NAMES or name.startswith(".env"):
        return True
    if path.suffix.lower() in SENSITIVE_SUFFIXES:
        return True
    return False


def _walk(root: Path) -> tuple[list[dict[str, Any]], int]:
    entries: list[dict[str, Any]] = []
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in SKIP_DIRS and not (current / name).is_symlink()
        )
        for name in sorted(filenames):
            path = current / name
            if path.is_symlink() or _is_skipped(path):
                continue
            total += 1
            if len(entries) >= MAX_TREE_ENTRIES:
                continue
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            entries.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "size": size,
                    "type": "file",
                }
            )
    return entries, total


def _read_text(path: Path, budget: int) -> tuple[str, bool]:
    if path.stat().st_size > MAX_FILE_BYTES:
        return "", True
    raw = path.read_bytes()
    if b"\x00" in raw[:2000]:
        return "", True
    text = raw.decode("utf-8", errors="replace")
    limit = min(MAX_FILE_CHARS, budget)
    return (text[:limit], len(text) > limit)


def _detect_stack(root: Path, tree: list[dict[str, Any]]) -> list[str]:
    blob = ""
    candidates = ("package.json", "pyproject.toml", "requirements.txt", "requirements-dev.txt")
    for candidate in candidates:
        matches = [
            item["path"]
            for item in tree
            if item["path"].lower() == candidate or item["path"].lower().endswith("/" + candidate)
        ]
        for relative in matches[:3]:
            try:
                blob += (
                    root / relative
                ).read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                continue
    stack: list[str] = []
    for label, needles in STACK_RULES:
        if any(needle in blob for needle in needles):
            stack.append(label)
    suffix_counts: dict[str, int] = {}
    for item in tree:
        suffix = Path(item["path"]).suffix.lower()
        if suffix:
            suffix_counts[suffix] = suffix_counts.get(suffix, 0) + 1
    if suffix_counts.get(".tsx", 0) + suffix_counts.get(".ts", 0) > 3 and "TypeScript" not in stack:
        stack.append("TypeScript")
    if suffix_counts.get(".py", 0) > 3 and "Python" not in stack:
        stack.append("Python")
    return stack


def _score_file(path: str, focus: list[str]) -> int:
    lowered = path.lower()
    score = 0
    name = Path(lowered).name
    stem = Path(lowered).stem
    if lowered in IMPORTANT_NAMES or name in IMPORTANT_NAMES:
        score += 100
    if any(term and term in lowered for term in focus):
        score += 40
    # 用户明确点名的是哪个文件时，精确 stem 必须压过 README/main.py 这类通用入口。
    # 否则 focus=["eval_engine"] 仍会先返回 app/main.py，报告会基于错误证据得出结论。
    if stem and stem in focus:
        score += 120
    if Path(lowered).suffix in SOURCE_SUFFIXES:
        score += 5
    if name in {"main.py", "app.tsx", "main.tsx", "index.tsx"}:
        score += 30
    if any(part in lowered for part in ("/app/", "/src/", "/api/", "/services/", "/engine/")):
        score += 10
    return score


def _related_files(tree: list[dict[str, Any]], focus: list[str], limit: int) -> list[dict[str, Any]]:
    candidates = [item for item in tree if not _is_skipped(Path(item["path"]))]
    candidates.sort(key=lambda item: (-_score_file(item["path"], focus), item["path"]))
    selected: list[dict[str, Any]] = []
    for item in candidates:
        if _score_file(item["path"], focus) <= 0:
            continue
        if item["size"] > MAX_FILE_BYTES:
            continue
        selected.append(item)
        if len(selected) >= limit:
            break
    return selected


def run(args: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    root, roots = _resolve_project(args.get("path"))
    focus = [
        str(item).strip().lower()
        for item in (args.get("focus") or [])
        if str(item).strip()
    ][:10]
    try:
        max_files = int(args.get("max_files") or 14)
    except (TypeError, ValueError):
        max_files = 14
    max_files = max(3, min(max_files, MAX_FILES))

    tree, total = _walk(root)
    selected = _related_files(tree, focus, max_files)
    files: list[dict[str, Any]] = []
    read_errors: list[str] = []
    used = 0
    for item in selected:
        budget = MAX_TOTAL_CHARS - used
        if budget <= 0:
            break
        path = root / item["path"]
        try:
            content, truncated = _read_text(path, budget)
        except OSError as exc:
            read_errors.append(f"{item['path']}: {exc}")
            continue
        used += len(content)
        files.append(
            {
                "path": item["path"],
                "bytes": item["size"],
                "chars": len(content),
                "truncated": truncated,
                "content": content,
            }
        )
    stack = _detect_stack(root, tree)
    suffixes: dict[str, int] = {}
    for item in tree:
        suffix = Path(item["path"]).suffix.lower()
        if suffix in SOURCE_SUFFIXES:
            suffixes[suffix] = suffixes.get(suffix, 0) + 1

    return {
        "ok": True,
        "project": root.name,
        "path": str(root),
        "allowedRoots": [str(item) for item in roots],
        "treeEntryCount": len(tree),
        "totalFilesSeen": total,
        "treeTruncated": total > len(tree),
        "detectedStack": stack,
        "sourceFileCounts": suffixes,
        "focus": focus,
        "files": files,
        "notes": [
            "只读检查：未执行代码、未读取 .env/密钥/数据库/构建产物。",
            "detectedStack 是基于依赖声明与文件后缀的启发式判断，需要结合文件内容复核。",
        ]
        + (read_errors[-3:] if read_errors else []),
    }
