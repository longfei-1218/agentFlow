"""公开 GitHub 仓库读取 + 简历 DOCX 产物下载。"""
import base64

from app.resources import catalog
from app.services.document_parser import extract_text


def builtin_payload(name: str, builtin: str):
    return {"name": name, "kind": "builtin", "builtin": builtin, "description": "测试内置工具"}


def test_read_public_repo_file_and_directory(monkeypatch):
    catalog.clear_cache()
    package_dir, manifest = catalog.builtin_manifests()["read_public_repo"]
    module = catalog._load_module(package_dir, manifest, "read_public_repo")
    module._CACHE.clear()
    file_text = "# Demo\n\n这是一个公开仓库的 README。\n"
    content_b64 = base64.b64encode(file_text.encode("utf-8")).decode()

    tree = {
        "sha": "tree-sha",
        "truncated": False,
        "tree": [
            {"path": "README.md", "type": "blob", "size": len(file_text), "sha": "readme-sha"},
            {"path": "docs", "type": "tree", "sha": "docs-sha"},
            {"path": "docs/a.md", "type": "blob", "size": len(file_text), "sha": "a-sha"},
            {"path": "docs/sub", "type": "tree", "sha": "sub-sha"},
            {"path": "docs/sub/b.ts", "type": "blob", "size": 20, "sha": "b-sha"},
        ],
    }

    def fake_request(path: str):
        if path == "/repos/acme/demo":
            return {"full_name": "acme/demo", "default_branch": "main", "private": False, "stargazers_count": 12}
        if path.startswith("/repos/acme/demo/git/trees/main"):
            return tree
        if path.startswith("/repos/acme/demo/contents/README.md"):
            return {"encoding": "base64", "content": content_b64, "size": len(file_text)}
        raise AssertionError(f"unexpected GitHub path: {path}")

    monkeypatch.setattr(module, "_request_json", fake_request)

    file_result = module.run(
        {"repo": "https://github.com/acme/demo", "path": "README.md", "max_chars": 20}, {}
    )
    assert file_result["kind"] == "file"
    assert file_result["repo"] == "acme/demo"
    assert file_result["ref"] == "main"
    assert "# Demo" in file_result["content"]
    assert file_result["truncated"] is True

    dir_result = module.run({"repo": "acme/demo", "path": "docs"}, {})
    assert dir_result["kind"] == "directory"
    assert {item["path"] for item in dir_result["entries"]} == {"docs/a.md", "docs/sub"}

    recursive = module.run({"repo": "acme/demo", "path": "docs", "recursive": True}, {})
    assert {item["path"] for item in recursive["entries"]} == {"docs/a.md", "docs/sub/b.ts"}


def test_read_public_repo_rejects_non_github_and_path_traversal(monkeypatch):
    catalog.clear_cache()
    package_dir, manifest = catalog.builtin_manifests()["read_public_repo"]
    module = catalog._load_module(package_dir, manifest, "read_public_repo")

    for bad in ("https://evil.example/acme/demo", "https://github.com/acme", "acme/demo/extra"):
        try:
            module.run({"repo": bad}, {})
        except module.RepoError as exc:
            assert exc.code == "REPO_HOST_UNSUPPORTED" or exc.code == "REPO_ARGS_INVALID"
        else:  # pragma: no cover
            raise AssertionError(f"应拒绝 repo={bad}")

    try:
        module.run({"repo": "acme/demo", "path": "../secret"}, {})
    except module.RepoError as exc:
        assert exc.code == "REPO_ARGS_INVALID"
    else:  # pragma: no cover
        raise AssertionError("应拒绝路径穿越")


async def test_write_resume_docx_and_download(client, monkeypatch, tmp_path):
    from app.config import settings

    monkeypatch.setattr(settings, "ARTIFACT_DIR", str(tmp_path / "artifacts"))
    catalog.clear_cache()
    tool = (await client.post("/api/tools", json=builtin_payload("resume_docx", "write_resume_docx"))).json()
    assert tool["paramsSchema"]["required"] == ["content"]

    content = (
        "# 周龙飞\n\n"
        "前端开发工程师｜13800138000｜zhou@example.com\n\n"
        "## 工作经历\n\n"
        "- **Shopee**：生活缴费、票务与视频会员前端开发\n"
        "- 定制 ESLint 插件，把高频坑点变成静态检查规则\n\n"
        "## 项目\n\n"
        "1. agentFlow：Agent 编排平台，支持 Skill 包与工具调用\n"
    )
    result = (
        await client.post(
            f"/api/tools/{tool['id']}/test",
            json={"args": {"content": content, "filename": "周龙飞_前端开发_简历"}},
        )
    ).json()
    assert result["ok"] is True, result
    payload = result["result"]
    assert payload["downloadUrl"].startswith("/api/artifacts/")
    assert payload["fileName"].endswith(".docx")
    assert payload["format"] == "docx"

    text, truncated = extract_text(payload["fileName"], __import__("pathlib").Path(payload["path"]).read_bytes())
    assert truncated is False
    assert "周龙飞" in text
    assert "Shopee" in text
    assert "ESLint" in text

    download = await client.get(payload["downloadUrl"])
    assert download.status_code == 200
    assert "wordprocessingml.document" in download.headers["content-type"]
    assert "attachment" in download.headers["content-disposition"]

    listing = (await client.get("/api/artifacts")).json()
    assert listing[0]["fileName"] == payload["fileName"]
    assert listing[0]["format"] == "Word"
