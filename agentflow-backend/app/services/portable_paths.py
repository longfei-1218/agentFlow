r"""把 Windows 绝对路径转成可移植占位符。

数据库里的 MCP / 工具配置不应该绑死某台机器。这里把后端目录、项目根目录
统一替换成运行时环境变量：

- `${AGENTFLOW_BACKEND_ROOT}`：agentflow-backend 目录
- `${AGENTFLOW_PROJECT_ROOT}`：仓库根目录
- `${AGENTFLOW_PYTHON}`：当前运行后端的 Python 解释器（跨平台替换 .venv\Scripts\python.exe）

转换只处理「落在当前仓库内」的路径；用户配置的仓外绝对路径保持原样，
避免把本来就想指向外部程序的配置改坏。
"""
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_ROOT.parent


def _normalized(path: Path | str) -> str:
    return str(path).replace("\\", "/").rstrip("/")


def to_portable(value: str | None) -> str | None:
    if not value:
        return value
    text = str(value).replace("\\", "/")
    if "${" in text:
        return text

    backend = _normalized(BACKEND_ROOT)
    project = _normalized(PROJECT_ROOT)

    # venv 里的解释器是平台相关的，单独映射成当前解释器，避免 Linux 下找不到 Scripts/python.exe
    lowered = text.lower()
    if lowered in {
        f"{backend.lower()}/.venv/scripts/python.exe",
        f"{backend.lower()}/.venv/bin/python",
        f"{backend.lower()}/.venv/bin/python3",
        f"{backend.lower()}/.venv312/scripts/python.exe",
        f"{backend.lower()}/.venv312/bin/python",
        f"{backend.lower()}/.venv312/bin/python3",
    }:
        return "${AGENTFLOW_PYTHON}"

    # 先替换更长的 backend，再替换 project，避免 project 前缀把 backend 截断
    if text.startswith(backend + "/"):
        return "${AGENTFLOW_BACKEND_ROOT}" + text[len(backend):]
    if text == backend:
        return "${AGENTFLOW_BACKEND_ROOT}"
    if text.startswith(project + "/"):
        return "${AGENTFLOW_PROJECT_ROOT}" + text[len(project):]
    if text == project:
        return "${AGENTFLOW_PROJECT_ROOT}"
    return text


def portable_mcp_definition(payload: dict[str, Any]) -> dict[str, Any]:
    """只改路径字段，不动名称/参数等业务字段。返回浅拷贝，避免改调用方对象。"""
    result = dict(payload)
    for key in ("command", "cwd", "packagePath", "package_path"):
        if key in result and isinstance(result[key], str):
            result[key] = to_portable(result[key])
    if isinstance(result.get("args"), list):
        result["args"] = [to_portable(str(item)) if item is not None else item for item in result["args"]]
    if isinstance(result.get("env"), dict):
        result["env"] = {
            str(key): to_portable(str(value)) if value is not None else value
            for key, value in result["env"].items()
        }
    return result
