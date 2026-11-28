"""读取公开 GitHub 仓库的内置工具。

不 clone、不执行仓库代码；只走 GitHub REST API：
- 仓库信息 / 默认分支
- 递归 tree（一次请求拿全量文件列表，进程内短缓存降低限流）
- 文本文件内容（Contents API，超过 1MB 时回退到 Blobs API）

限制在 `api.github.com`，不接受任意 URL，避免 SSRF。
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

API_BASE = "https://api.github.com"
HTTP_TIMEOUT = 20
CACHE_TTL = 120
MAX_ENTRIES = 500
MAX_FILE_CHARS = 60_000
MAX_BLOB_BYTES = 8 * 1024 * 1024
USER_AGENT = "AgentFlow-Studio/1.0 (read_public_repo)"

_REPO_PART = re.compile(r"^[A-Za-z0-9_.-]+$")
_REF = re.compile(r"^[A-Za-z0-9._/-]+$")
_CACHE: dict[tuple[str, ...], tuple[float, Any]] = {}
_CACHE_LOCK = threading.Lock()


class RepoError(RuntimeError):
    def __init__(self, message: str, code: str = "REPO_READ_FAILED") -> None:
        super().__init__(message)
        self.code = code


def _cache_get(key: tuple[str, ...]) -> Any | None:
    with _CACHE_LOCK:
        item = _CACHE.get(key)
        if not item:
            return None
        stamp, value = item
        if time.time() - stamp > CACHE_TTL:
            _CACHE.pop(key, None)
            return None
        return value


def _cache_put(key: tuple[str, ...], value: Any) -> None:
    with _CACHE_LOCK:
        if len(_CACHE) > 200:
            oldest = sorted(_CACHE.items(), key=lambda pair: pair[1][0])[:50]
            for cache_key, _ in oldest:
                _CACHE.pop(cache_key, None)
        _CACHE[key] = (time.time(), value)


def _headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _request_json(path: str) -> Any:
    url = f"{API_BASE}{path}"
    request = urllib.request.Request(url, headers=_headers(), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            body = response.read()
            return json.loads(body.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            payload = json.loads(exc.read().decode("utf-8", errors="replace"))
            detail = str(payload.get("message") or "")
        except Exception:  # noqa: BLE001 - 错误体不是 JSON 时保留状态码即可
            detail = ""
        if exc.code == 404:
            raise RepoError("仓库或路径不存在，或不是公开仓库", "REPO_NOT_FOUND") from exc
        if exc.code == 403 and "rate limit" in detail.lower():
            raise RepoError(
                "GitHub API 触发未登录限流（60 次/小时）。请稍后再试，或由管理员配置 GITHUB_TOKEN。",
                "REPO_RATE_LIMITED",
            ) from exc
        if exc.code == 401:
            raise RepoError("GitHub 鉴权失败，请检查 GITHUB_TOKEN", "REPO_UNAUTHORIZED") from exc
        raise RepoError(
            f"GitHub API 返回 HTTP {exc.code}: {detail or '请求失败'}",
            "REPO_HTTP_ERROR",
        ) from exc
    except urllib.error.URLError as exc:
        raise RepoError(f"无法连接 GitHub API: {exc.reason}", "REPO_NETWORK_ERROR") from exc
    except TimeoutError as exc:
        raise RepoError("GitHub API 请求超时", "REPO_TIMEOUT") from exc
    except json.JSONDecodeError as exc:
        raise RepoError("GitHub API 返回了非 JSON 内容", "REPO_BAD_RESPONSE") from exc


def _parse_repo(raw: Any) -> tuple[str, str | None, str | None]:
    text = str(raw or "").strip()
    if not text:
        raise RepoError("repo 不能为空", "REPO_ARGS_INVALID")
    # git@github.com:owner/repo.git
    match = re.match(r"git@github\.com:([^/]+)/(.+?)(?:\.git)?$", text)
    if match:
        owner, name = match.group(1), match.group(2)
        return _normalize_repo(owner, name), None, None

    parsed = urllib.parse.urlparse(text)
    if parsed.scheme or parsed.netloc:
        host = (parsed.hostname or "").lower()
        if host not in {"github.com", "www.github.com"}:
            raise RepoError("只支持公开 GitHub 仓库（github.com）", "REPO_HOST_UNSUPPORTED")
        parts = [item for item in parsed.path.split("/") if item]
        if len(parts) < 2:
            raise RepoError("GitHub 仓库地址缺少 owner/repo", "REPO_ARGS_INVALID")
        owner, name = parts[0], parts[1]
        ref = None
        path = None
        if len(parts) >= 4 and parts[2] in {"tree", "blob"}:
            ref = parts[3]
            path = "/".join(parts[4:]) or None
        return _normalize_repo(owner, name), ref, path

    if text.startswith("github.com/"):
        text = text[len("github.com/") :]
    parts = [item for item in text.split("/") if item]
    if len(parts) != 2:
        raise RepoError("repo 应写成 owner/repo 或 GitHub 仓库地址", "REPO_ARGS_INVALID")
    return _normalize_repo(parts[0], parts[1]), None, None


def _normalize_repo(owner: str, name: str) -> str:
    owner = owner.strip()
    name = name.strip()
    if name.lower().endswith(".git"):
        name = name[:-4]
    if not _REPO_PART.match(owner) or not _REPO_PART.match(name):
        raise RepoError("owner/repo 含非法字符", "REPO_ARGS_INVALID")
    return f"{owner}/{name}"


def _safe_ref(raw: Any) -> str:
    ref = str(raw or "").strip()
    if not ref:
        return ""
    if not _REF.match(ref) or ".." in ref or ref.startswith("/") or ref.endswith("/"):
        raise RepoError("ref 含非法字符", "REPO_ARGS_INVALID")
    return ref


def _safe_path(raw: Any) -> str:
    text = str(raw or "").strip().replace("\\", "/").lstrip("/")
    if not text:
        return ""
    if any(ord(ch) < 32 for ch in text) or ".." in text.split("/"):
        raise RepoError("path 含非法路径段", "REPO_ARGS_INVALID")
    return "/".join(part for part in text.split("/") if part)


def _quote_segment(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def _repo_info(repo: str) -> dict[str, Any]:
    cached = _cache_get(("info", repo))
    if cached is not None:
        return cached
    data = _request_json(f"/repos/{_quote_segment(repo.split('/')[0])}/{_quote_segment(repo.split('/')[1])}")
    if not isinstance(data, dict):
        raise RepoError("GitHub 仓库信息格式异常", "REPO_BAD_RESPONSE")
    if data.get("private"):
        raise RepoError("只支持公开仓库，当前仓库是私有仓库", "REPO_PRIVATE")
    info = {
        "repo": data.get("full_name") or repo,
        "defaultBranch": data.get("default_branch") or "main",
        "description": data.get("description") or "",
        "stars": int(data.get("stargazers_count") or 0),
        "language": data.get("language") or "",
        "htmlUrl": data.get("html_url") or f"https://github.com/{repo}",
    }
    _cache_put(("info", repo), info)
    return info


def _tree(repo: str, ref: str) -> dict[str, Any]:
    key = ("tree", repo, ref)
    cached = _cache_get(key)
    if cached is not None:
        return cached
    encoded_ref = urllib.parse.quote(ref, safe="")
    data = _request_json(f"/repos/{repo}/git/trees/{encoded_ref}?recursive=1")
    if not isinstance(data, dict) or not isinstance(data.get("tree"), list):
        raise RepoError("GitHub tree 返回格式异常", "REPO_BAD_RESPONSE")
    entries = []
    for item in data["tree"]:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "")
        if not path:
            continue
        entries.append(
            {
                "path": path,
                "type": str(item.get("type") or ""),
                "size": int(item.get("size") or 0),
                "sha": str(item.get("sha") or ""),
            }
        )
    result = {
        "entries": entries,
        "truncatedByGitHub": bool(data.get("truncated")),
        "sha": str(data.get("sha") or ""),
    }
    _cache_put(key, result)
    return result


def _dir_entries(entries: list[dict], prefix: str, recursive: bool, limit: int) -> list[dict]:
    prefix = prefix.strip("/")
    items: list[dict] = []
    for item in entries:
        path = item["path"]
        if prefix:
            if path == prefix:
                continue
            if not path.startswith(prefix + "/"):
                continue
            child = path[len(prefix) + 1 :]
        else:
            child = path
        if not recursive and "/" in child:
            continue
        if item["type"] == "tree" and recursive:
            continue
        items.append(item)
    items.sort(key=lambda item: (item["type"] != "tree", item["path"].lower()))
    return items[:limit]


def _is_binary(data: bytes) -> bool:
    if b"\x00" in data[:2000]:
        return True
    if not data:
        return False
    sample = data[:4000]
    text_bytes = sum(
        1 for byte in sample if byte in b"\t\n\r\f\b" or 32 <= byte <= 126 or byte >= 0x80
    )
    return text_bytes / len(sample) < 0.75


def _decode_text(data: bytes) -> tuple[str, bool]:
    if _is_binary(data):
        return "", True
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(encoding), False
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace"), False


def _read_blob(repo: str, sha: str) -> bytes:
    key = ("blob", repo, sha)
    cached = _cache_get(key)
    if cached is not None:
        return cached
    data = _request_json(f"/repos/{repo}/git/blobs/{_quote_segment(sha)}")
    if not isinstance(data, dict):
        raise RepoError("GitHub blob 返回格式异常", "REPO_BAD_RESPONSE")
    if data.get("encoding") != "base64":
        raise RepoError("GitHub blob 不是 base64 编码", "REPO_BAD_RESPONSE")
    try:
        raw = base64.b64decode(str(data.get("content") or ""), validate=False)
    except (binascii.Error, ValueError) as exc:
        raise RepoError("GitHub blob 解码失败", "REPO_BAD_RESPONSE") from exc
    if len(raw) > MAX_BLOB_BYTES:
        raise RepoError("文件超过 8 MB，无法读取", "REPO_FILE_TOO_LARGE")
    _cache_put(key, raw)
    return raw


def _read_file(repo: str, ref: str, path: str, entry: dict | None) -> dict[str, Any]:
    if entry and int(entry.get("size") or 0) > MAX_BLOB_BYTES:
        raise RepoError("文件超过 8 MB，无法读取", "REPO_FILE_TOO_LARGE")
    encoded_path = "/".join(_quote_segment(part) for part in path.split("/"))
    payload: dict[str, Any] | None = None
    raw = b""
    try:
        response = _request_json(
            f"/repos/{repo}/contents/{encoded_path}?ref={urllib.parse.quote(ref, safe='')}"
        )
        if isinstance(response, dict):
            payload = response
            if response.get("encoding") == "base64" and response.get("content"):
                raw = base64.b64decode(str(response["content"]), validate=False)
    except RepoError:
        # Contents API 对 >1MB 文件会拒绝或省略 content，交给 Blobs API 兜底
        raw = b""
    if not raw and entry and entry.get("sha"):
        raw = _read_blob(repo, entry["sha"])
    if not raw and int((payload or {}).get("size") or 0) > 0:
        # 大文件 Contents API 会省略 content，此时必须有 blob sha 才能继续
        raise RepoError("文件内容为空或过大，无法读取", "REPO_FILE_TOO_LARGE")
    text, binary = _decode_text(raw)
    if binary:
        raise RepoError("目标是二进制文件，不能作为文本读取", "REPO_BINARY_FILE")
    return {
        "path": path,
        "sha": str((entry or {}).get("sha") or ""),
        "bytes": len(raw),
        "content": text,
    }


def run(args: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    repo, url_ref, url_path = _parse_repo(args.get("repo"))
    ref = _safe_ref(args.get("ref")) or _safe_ref(url_ref)
    path = _safe_path(args.get("path"))
    if not path and url_path:
        path = _safe_path(url_path)
    recursive = bool(args.get("recursive", False))
    try:
        max_chars = int(args.get("max_chars") or 20_000)
    except (TypeError, ValueError):
        max_chars = 20_000
    max_chars = max(1, min(max_chars, MAX_FILE_CHARS))
    try:
        limit = int(args.get("limit") or 100)
    except (TypeError, ValueError):
        limit = 100
    limit = max(1, min(limit, MAX_ENTRIES))

    info = _repo_info(repo)
    ref = ref or info["defaultBranch"]
    tree = _tree(repo, ref)
    entries = tree["entries"]
    by_path = {item["path"]: item for item in entries}

    target = by_path.get(path) if path else None
    if path and target is None:
        # 允许传目录但末尾带斜杠
        directory = path.rstrip("/")
        if any(item["path"].startswith(directory + "/") for item in entries):
            path = directory
        else:
            raise RepoError(f"仓库里没有路径: {path}", "REPO_PATH_NOT_FOUND")

    is_dir = (not path) or (target is not None and target.get("type") == "tree")
    if not is_dir and any(item["path"].startswith(path + "/") for item in entries):
        is_dir = True

    base = {
        "ok": True,
        "repo": info["repo"],
        "ref": ref,
        "defaultBranch": info["defaultBranch"],
        "description": info["description"],
        "stars": info["stars"],
        "htmlUrl": info["htmlUrl"],
        "path": path,
    }
    if is_dir:
        items = _dir_entries(entries, path, recursive, limit)
        total = len(_dir_entries(entries, path, recursive, MAX_ENTRIES))
        base.update(
            {
                "kind": "directory",
                "entries": [
                    {
                        "path": item["path"],
                        "type": "dir" if item["type"] == "tree" else "file",
                        "size": item["size"],
                    }
                    for item in items
                ],
                "totalEntries": total,
                "returnedEntries": len(items),
                "truncated": total > len(items) or tree["truncatedByGitHub"],
            }
        )
        return base

    file_data = _read_file(repo, ref, path, target)
    content = file_data["content"]
    truncated = len(content) > max_chars
    if truncated:
        content = content[:max_chars]
    base.update(
        {
            "kind": "file",
            "bytes": file_data["bytes"],
            "sha": file_data["sha"],
            "content": content,
            "chars": len(file_data["content"]),
            "truncated": truncated,
        }
    )
    return base
