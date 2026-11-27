"""代码版本元信息：进程启动时读取当前 HEAD commit / 分支，运行期保持不变。

发布、运行清单只记录「本次启动时的代码版本」；不再判断工作区是否有未提交改动。
"""
import os
import subprocess
from pathlib import Path

_CACHE: dict | None = None


def _env(*names: str) -> str | None:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return None


def repo_root() -> Path:
    """从后端目录向上找 .git；找不到就把后端目录当工作区。"""
    start = Path(__file__).resolve().parents[2]
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return candidate
    return start


def _git(args: list[str], cwd: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def _read_meta() -> dict:
    root = repo_root()
    commit = _git(["rev-parse", "--short", "HEAD"], root)
    branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], root)

    # Docker / 源码包通常没有 .git：由构建参数或运行环境注入，保证快照仍可追溯
    commit = commit or _env("APP_COMMIT", "GIT_COMMIT")
    branch = branch or _env("APP_BRANCH", "GIT_BRANCH")
    return {"commit": commit or None, "branch": branch or None}


def init_code_meta() -> dict:
    """应用启动时调用一次，固定本次进程的代码版本。"""
    global _CACHE
    _CACHE = _read_meta()
    return dict(_CACHE)


def git_meta(*, refresh: bool = False) -> dict:
    """返回启动时读取的代码版本；测试可用 refresh=True 强制重读。"""
    global _CACHE
    if _CACHE is None or refresh:
        _CACHE = _read_meta()
    return dict(_CACHE)
