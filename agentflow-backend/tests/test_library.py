"""Agent 文件库 / Skill 库：解析、owner 隔离、公共 Skill 与运行注入。"""
from __future__ import annotations

import io
import zipfile

import httpx
import pytest

from app.main import app
from app.engine import agent_runner
from app.services import auth_repo, document_parser, skill_parser
from app.services.llm import LLMDelta

BASE_AGENT = {
    "name": "带资料 Agent",
    "description": "",
    "variables": [{"key": "query", "type": "string", "required": True}],
    "prompt": {"system": "", "template": "回答：{{query}}"},
    "resources": [],
    "model": {"name": "", "temperature": 0.2, "maxTokens": 256, "maxToolRounds": 1},
    "output": {"description": "", "schema": None},
}


def _docx_bytes(text: str) -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", xml)
    return buffer.getvalue()


def _pdf_bytes(text: str) -> bytes:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"",
    ]
    content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET\n".encode()
    objects[4] = f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"endstream"

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, 1):
        offsets.append(len(out))
        out.extend(f"{index} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    out.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode())
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


async def _other_user(phone: str) -> httpx.AsyncClient:
    user = await auth_repo.create_user(phone, "Other-pass-123!")
    token, _ = await auth_repo.create_session(user.id)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    http.cookies.set(auth_repo.SESSION_COOKIE, token)
    return http


async def _fake_stream(*_args, **_kwargs):
    yield LLMDelta(text="你好，这是测试回答。", delta_tokens=4, delta_completion_tokens=3)


def test_document_parser_supports_pdf_docx_markdown():
    text, truncated = document_parser.extract_text("notes.md", "# 标题\n\n正文".encode())
    assert text == "# 标题\n\n正文"
    assert truncated is False

    text, _ = document_parser.extract_text("report.docx", _docx_bytes("Word 正文"))
    assert text == "Word 正文"

    text, _ = document_parser.extract_text("report.pdf", _pdf_bytes("Hello PDF"))
    assert "Hello PDF" in text

    with pytest.raises(document_parser.DocumentParseError) as exc:
        document_parser.extract_text("legacy.doc", b"\xd0\xcf\x11\xe0not-a-docx")
    assert "有效的 Word" in str(exc.value)


def test_skill_parser_reads_frontmatter_and_full_zip_folder():
    parsed = skill_parser.parse_skill_file(
        "SKILL.md",
        "---\nname: 写作助手\ndescription: 帮助润色\n---\n\n按步骤执行。".encode(),
    )
    assert parsed.name == "写作助手"
    assert parsed.description == "帮助润色"
    assert parsed.content == "按步骤执行。"
    assert parsed.files[0].path == "SKILL.md"
    assert "name:" not in parsed.content

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "pkg/SKILL.md",
            "---\nname: 打包助手\ndescription: 读参考文件\n---\n\n先读 references/guide.md。".encode(),
        )
        archive.writestr("pkg/scripts/run.py", b"print('must not execute')")
        archive.writestr("pkg/references/guide.md", "# 指南\n逐步执行。".encode())
        archive.writestr("pkg/assets/logo.bin", b"\x00\x01\x02")
    parsed = skill_parser.parse_skill_file("skill.zip", buffer.getvalue())
    assert parsed.name == "打包助手"
    assert parsed.folder_name == "pkg"
    assert parsed.content == "先读 references/guide.md。"
    assert parsed.file_count == 4
    assert {item.path for item in parsed.files} == {
        "SKILL.md",
        "scripts/run.py",
        "references/guide.md",
        "assets/logo.bin",
    }
    assert next(item for item in parsed.files if item.path == "scripts/run.py").content
    assert next(item for item in parsed.files if item.path == "assets/logo.bin").is_text is False


def test_skill_parser_requires_top_level_skill_md():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("pkg/README.md", b"no skill here")
    with pytest.raises(skill_parser.SkillParseError) as exc:
        skill_parser.parse_skill_file("skill.zip", buffer.getvalue())
    assert "SKILL.md" in str(exc.value)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("pkg/skill.md", b"# lower case")
    with pytest.raises(skill_parser.SkillParseError) as exc:
        skill_parser.parse_skill_file("skill.zip", buffer.getvalue())
    assert "大小写" in str(exc.value)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("pkg/nested/SKILL.md", b"# too deep")
    with pytest.raises(skill_parser.SkillParseError) as exc:
        skill_parser.parse_skill_file("skill.zip", buffer.getvalue())
    assert "一层" in str(exc.value)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("pkg/SKILL.md", b"# valid")
        archive.writestr("../evil.txt", b"bad")
    with pytest.raises(skill_parser.SkillParseError) as exc:
        skill_parser.parse_skill_file("skill.zip", buffer.getvalue())
    assert "非法路径" in str(exc.value)


@pytest.mark.asyncio
async def test_agent_reads_skill_package_files_on_demand(client, monkeypatch):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "job/SKILL.md",
            "---\nname: 求职包\ndescription: 读参考\n---\n\n需要时读 references/guide.md。".encode(),
        )
        archive.writestr("job/references/guide.md", "这是包内参考内容。".encode())
    upload = await client.post(
        "/api/skills",
        files={"file": ("job.zip", buffer.getvalue(), "application/zip")},
        data={"is_public": "true"},
    )
    assert upload.status_code == 201, upload.text
    skill_id = upload.json()["id"]

    payload = {
        **BASE_AGENT,
        "prompt": {"system": "", "template": "@skill[job]\n{{query}}"},
        "resources": [{"kind": "skill", "id": skill_id, "alias": "job"}],
    }
    created = await client.post("/api/agents", json=payload)
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]

    seen: list[list[dict]] = []

    async def fake_stream(_config, messages, **_kwargs):
        seen.append(messages)
        if not any(item.get("role") == "tool" for item in messages):
            yield LLMDelta(
                tool_calls=[
                    {
                        "id": "call_skill",
                        "name": "read_skill_file",
                        "arguments": '{"skill":"job","path":"references/guide.md"}',
                    }
                ],
                delta_tokens=4,
                delta_completion_tokens=3,
            )
            return
        yield LLMDelta(text="已读取包内参考。", delta_tokens=4, delta_completion_tokens=3)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", fake_stream)
    run = await client.post(f"/api/agents/{agent_id}/run", json={"variables": {"query": "执行"}})
    assert run.status_code == 200, run.text
    assert run.json()["text"] == "已读取包内参考。"
    assert "references/guide.md" in seen[0][-1]["content"]
    assert any(item.get("path") == "references/guide.md" for item in run.json()["toolCalls"])


@pytest.mark.asyncio
async def test_upload_full_skill_folder_zip(client):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "career-ops/SKILL.md",
            "---\nname: 求职助手\ndescription: 读模式文件\n---\n\n先读 references/modes.md。".encode(),
        )
        archive.writestr("career-ops/references/modes.md", "模式一：评估 JD".encode())
        archive.writestr("career-ops/scripts/run.js", "console.log('not executed')".encode())
    upload = await client.post(
        "/api/skills",
        files={"file": ("career-ops.zip", buffer.getvalue(), "application/zip")},
        data={"is_public": "true"},
    )
    assert upload.status_code == 201, upload.text
    skill_id = upload.json()["id"]
    assert upload.json()["fileCount"] == 3
    detail = await client.get(f"/api/skills/{skill_id}")
    assert detail.status_code == 200, detail.text
    data = detail.json()
    assert data["name"] == "求职助手"
    assert {item["path"] for item in data["files"]} == {
        "SKILL.md",
        "references/modes.md",
        "scripts/run.js",
    }
    assert "模式一" in next(item for item in data["files"] if item["path"] == "references/modes.md")["content"]


@pytest.mark.asyncio
async def test_skill_detail_and_only_uploader_can_edit(client):
    upload = await client.post(
        "/api/skills",
        files={
            "file": (
                "SKILL.md",
                "---\nname: 平台规范\ndescription: 共享规范\n---\n\n旧内容".encode(),
                "text/markdown",
            )
        },
        data={"is_public": "true"},
    )
    assert upload.status_code == 201, upload.text
    skill_id = upload.json()["id"]

    detail = await client.get(f"/api/skills/{skill_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["content"] == "旧内容"
    assert detail.json()["isOwner"] is True
    assert detail.json()["fileCount"] == 1
    assert detail.json()["files"][0]["path"] == "SKILL.md"

    updated = await client.put(
        f"/api/skills/{skill_id}",
        json={
            "name": "平台规范 v2",
            "description": "更新后的描述",
            "content": "新内容：先核对事实。",
            "isPublic": True,
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "平台规范 v2"
    assert updated.json()["contentChars"] == len("新内容：先核对事实。")

    updated_detail = await client.get(f"/api/skills/{skill_id}")
    assert updated_detail.status_code == 200, updated_detail.text
    raw_skill = updated_detail.json()["files"][0]["content"]
    assert "name: 平台规范 v2" in raw_skill
    assert "新内容：先核对事实。" in raw_skill

    other = await _other_user("13300133005")
    try:
        other_detail = await other.get(f"/api/skills/{skill_id}")
        assert other_detail.status_code == 200, other_detail.text
        assert other_detail.json()["isOwner"] is False
        assert other_detail.json()["content"] == "新内容：先核对事实。"

        forbidden = await other.put(
            f"/api/skills/{skill_id}",
            json={
                "name": "越权改名",
                "description": "",
                "content": "不能改",
                "isPublic": True,
            },
        )
        assert forbidden.status_code == 403, forbidden.text
        assert "只有上传者" in forbidden.json()["message"]
    finally:
        await other.aclose()

    # 上传者把公共 Skill 收回私有后，其他账号既看不到列表，也读不到详情。
    private = await client.put(
        f"/api/skills/{skill_id}",
        json={
            "name": "平台规范 v2",
            "description": "",
            "content": "新内容：先核对事实。",
            "isPublic": False,
        },
    )
    assert private.status_code == 200, private.text
    other = await _other_user("13300133006")
    try:
        assert (await other.get("/api/skills")).json() == []
        assert (await other.get(f"/api/skills/{skill_id}")).status_code == 404
    finally:
        await other.aclose()

    assert (await client.delete(f"/api/skills/{skill_id}")).status_code == 204


@pytest.mark.asyncio
async def test_file_upload_is_owner_scoped_and_runs(client, monkeypatch):
    monkeypatch.setattr(agent_runner.llm, "stream_completion", _fake_stream)
    response = await client.post(
        "/api/files",
        files={"file": ("notes.md", "# 私有资料\n只属于 A".encode(), "text/markdown")},
    )
    assert response.status_code == 201, response.text
    file_id = response.json()["id"]
    assert response.json()["filename"] == "notes.md"
    assert (await client.get("/api/files")).json()[0]["id"] == file_id
    assert (await client.get("/api/resources")).json()["files"][0]["id"] == file_id

    other = await _other_user("13300133001")
    try:
        assert (await other.get("/api/files")).json() == []
        assert (await other.delete(f"/api/files/{file_id}")).status_code == 404
    finally:
        await other.aclose()

    payload = {
        **BASE_AGENT,
        "prompt": {"system": "", "template": "资料：@file[notes]\n问题：{{query}}"},
        "resources": [{"kind": "file", "id": file_id, "alias": "notes"}],
    }
    created = await client.post("/api/agents", json=payload)
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]

    run = await client.post(
        f"/api/agents/{agent_id}/run", json={"variables": {"query": "总结一下"}}
    )
    assert run.status_code == 200, run.text
    assert run.json()["text"] == "你好，这是测试回答。"

    # 跨账号即使知道 file_id，也不能把它挂到自己的 Agent
    other = await _other_user("13300133002")
    try:
        cross = await other.post("/api/agents", json=payload)
        assert cross.status_code == 422
        assert "@file[notes]" not in " ".join(
            item["message"] for item in cross.json()["detail"]["errors"]
        )
        # 具体错误应该是文件不存在
        assert "文件不存在" in str(cross.json())
    finally:
        await other.aclose()


@pytest.mark.asyncio
async def test_public_skill_is_visible_to_other_users_but_read_only(client, monkeypatch):
    monkeypatch.setattr(agent_runner.llm, "stream_completion", _fake_stream)
    upload = await client.post(
        "/api/skills",
        files={
            "file": (
                "SKILL.md",
                "---\nname: 公共润色\ndescription: 所有账号可挂载\n---\n\n先读再改。".encode(),
                "text/markdown",
            )
        },
        data={"is_public": "true"},
    )
    assert upload.status_code == 201, upload.text
    skill = upload.json()
    assert skill["name"] == "公共润色"
    assert skill["isPublic"] is True
    assert skill["isOwner"] is True

    other = await _other_user("13300133003")
    try:
        listed = await other.get("/api/skills")
        assert listed.status_code == 200
        assert listed.json()[0]["id"] == skill["id"]
        assert listed.json()[0]["isOwner"] is False
        assert (await other.delete(f"/api/skills/{skill['id']}")).status_code == 404

        payload = {
            **BASE_AGENT,
            "prompt": {"system": "", "template": "规则：@skill[polish]\n{{query}}"},
            "resources": [{"kind": "skill", "id": skill["id"], "alias": "polish"}],
        }
        created = await other.post("/api/agents", json=payload)
        assert created.status_code == 201, created.text
        agent_id = created.json()["id"]
        configured = await other.put(
            "/api/settings/llm",
            json={"baseUrl": "http://llm.test/v1", "apiKey": "sk-other-123456", "model": "test-model"},
        )
        assert configured.status_code == 200, configured.text
        run = await other.post(
            f"/api/agents/{agent_id}/run", json={"variables": {"query": "改这句话"}}
        )
        assert run.status_code == 200, run.text

        assert (await client.delete(f"/api/skills/{skill['id']}")).status_code == 204
        assert (await other.get("/api/skills")).json() == []
    finally:
        await other.aclose()


@pytest.mark.asyncio
async def test_private_skill_is_not_visible_to_other_owner(client):
    private = await client.post(
        "/api/skills",
        files={"file": ("SKILL.md", "# 私有 Skill\n只属于 A".encode(), "text/markdown")},
        data={"is_public": "false"},
    )
    assert private.status_code == 201, private.text
    skill_id = private.json()["id"]
    assert private.json()["isPublic"] is False

    other = await _other_user("13300133004")
    try:
        assert (await other.get("/api/skills")).json() == []
        payload = {
            **BASE_AGENT,
            "prompt": {"system": "", "template": "@skill[private]"},
            "resources": [{"kind": "skill", "id": skill_id, "alias": "private"}],
        }
        assert (await other.post("/api/agents", json=payload)).status_code == 422
    finally:
        await other.aclose()
