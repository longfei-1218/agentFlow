"""安全与可移植性回归：密钥不落明文、MCP 路径不绑死 Windows、无 .git 时快照可追溯。"""
from app.services import code_meta, portable_paths


def test_portable_mcp_definition_maps_repo_paths():
    backend = str(portable_paths.BACKEND_ROOT)
    project = str(portable_paths.PROJECT_ROOT)
    payload = {
        "command": backend + r"\.venv\Scripts\python.exe",
        "args": [backend + r"\resources\mcp\demo\server.py"],
        "cwd": backend + r"\resources\mcp\demo",
        "env": {"AGENTFLOW_DOC_ROOTS": project},
    }

    portable = portable_paths.portable_mcp_definition(payload)

    assert portable["command"] == "${AGENTFLOW_PYTHON}"
    assert portable["args"] == ["${AGENTFLOW_BACKEND_ROOT}/resources/mcp/demo/server.py"]
    assert portable["cwd"] == "${AGENTFLOW_BACKEND_ROOT}/resources/mcp/demo"
    assert portable["env"]["AGENTFLOW_DOC_ROOTS"] == "${AGENTFLOW_PROJECT_ROOT}"


def test_git_meta_uses_build_env_without_repo(monkeypatch):
    monkeypatch.setattr(code_meta, "_git", lambda *args, **kwargs: None)
    monkeypatch.setenv("APP_COMMIT", "abc1234")
    monkeypatch.setenv("APP_BRANCH", "release")
    monkeypatch.setattr(code_meta, "_CACHE", None)

    meta = code_meta.git_meta(refresh=True)

    assert meta == {"commit": "abc1234", "branch": "release"}
