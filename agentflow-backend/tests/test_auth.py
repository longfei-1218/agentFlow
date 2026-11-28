"""手机号账号、会话 Cookie 与跨用户隔离。"""
import httpx
import pytest

from app.main import app
from app.services import auth_repo

BASE_AGENT = {
    "name": "私有 Agent",
    "description": "只属于 A",
    "variables": [{"key": "query", "label": "问题", "type": "string", "required": True}],
    "prompt": {"system": "你是测试助手。", "template": "回答：{{query}}"},
    "resources": [],
    "model": {"name": "", "temperature": 0.2, "maxTokens": 512, "maxToolRounds": 2},
    "output": {
        "description": "纯文本",
        "schema": {
            "type": "object",
            "required": ["text"],
            "properties": {"text": {"type": "string"}},
        },
    },
}


async def _new_logged_in_client(phone: str, password: str = "Other-pass-123!") -> httpx.AsyncClient:
    user = await auth_repo.create_user(phone, password)
    token, _expires = await auth_repo.create_session(user.id)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    http.cookies.set(auth_repo.SESSION_COOKIE, token)
    return http


@pytest.mark.asyncio
async def test_unauthenticated_business_api_returns_401(client):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        response = await http.get("/api/agents")
        assert response.status_code == 401


@pytest.mark.asyncio
async def test_register_login_logout_roundtrip(client):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        registered = await http.post(
            "/api/auth/register",
            json={"phone": "13900139000", "password": "Register-pass-123!"},
        )
        assert registered.status_code == 201, registered.text
        assert registered.json()["phoneMasked"] == "139****9000"
        assert auth_repo.SESSION_COOKIE in http.cookies

        me = await http.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["phone"] == "13900139000"

        logout = await http.post("/api/auth/logout")
        assert logout.status_code == 204
        assert (await http.get("/api/auth/me")).status_code == 401

        login = await http.post(
            "/api/auth/login",
            json={"phone": "13900139000", "password": "Register-pass-123!"},
        )
        assert login.status_code == 200, login.text
        assert (await http.get("/api/agents")).status_code == 200

        wrong = await http.post(
            "/api/auth/login",
            json={"phone": "13900139000", "password": "wrong-password"},
        )
        assert wrong.status_code == 401


@pytest.mark.asyncio
async def test_register_rejects_duplicate_and_invalid_phone(client):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        first = await http.post(
            "/api/auth/register",
            json={"phone": "13700137000", "password": "Register-pass-123!"},
        )
        assert first.status_code == 201

        duplicate = await http.post(
            "/api/auth/register",
            json={"phone": "13700137000", "password": "Another-pass-123!"},
        )
        assert duplicate.status_code == 409

        invalid = await http.post(
            "/api/auth/register",
            json={"phone": "12345", "password": "Another-pass-123!"},
        )
        assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_agents_are_private_across_users(client):
    created = await client.post("/api/agents", json=BASE_AGENT)
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]

    other = await _new_logged_in_client("13600136000")
    try:
        listed = await other.get("/api/agents")
        assert listed.status_code == 200
        assert listed.json() == []

        assert (await other.get(f"/api/agents/{agent_id}")).status_code == 404
        assert (await other.put(f"/api/agents/{agent_id}", json=BASE_AGENT)).status_code == 404
        assert (await other.delete(f"/api/agents/{agent_id}")).status_code == 404
        assert (await other.post(f"/api/agents/{agent_id}/runs", json={"variables": {"query": "hi"}})).status_code == 404

        # A 自己仍然能看
        assert (await client.get(f"/api/agents/{agent_id}")).status_code == 200
    finally:
        await other.aclose()


@pytest.mark.asyncio
async def test_all_resource_lists_and_flows_are_scoped(client):
    created_flow = await client.post(
        "/api/flows",
        json={
            "name": "A 的私有流程",
            "nodes": [
                {"id": "start_1", "type": "start", "position": {"x": 0, "y": 0}, "config": {}},
                {"id": "end_1", "type": "end", "position": {"x": 200, "y": 0}, "config": {}},
            ],
            "edges": [{"id": "e1", "source": "start_1", "target": "end_1"}],
        },
    )
    assert created_flow.status_code == 201, created_flow.text
    flow_id = created_flow.json()["id"]

    await client.post("/api/knowledge", json={"name": "A 的知识库"})

    other = await _new_logged_in_client("13400134000")
    try:
        assert (await other.get("/api/flows")).json() == []
        assert (await other.get(f"/api/flows/{flow_id}")).status_code == 404
        assert (await other.delete(f"/api/flows/{flow_id}")).status_code == 404
        assert (await other.post(f"/api/flows/{flow_id}/run", json={"inputs": {}})).status_code == 404
        assert (await other.get("/api/runs")).json() == []
        assert (await other.get("/api/tools")).json() == []
        assert (await other.get("/api/mcp-servers")).json() == []
        assert (await other.get("/api/knowledge")).json() == []
        assert (await other.get("/api/versions")).json() == []
    finally:
        await other.aclose()


@pytest.mark.asyncio
async def test_register_password_policy_and_change_password(client):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        # 没有符号的密码不能注册
        weak = await http.post(
            "/api/auth/register",
            json={"phone": "13300133000", "password": "Weakpass123"},
        )
        assert weak.status_code == 422

        registered = await http.post(
            "/api/auth/register",
            json={"phone": "13300133000", "password": "Register-pass-123!"},
        )
        assert registered.status_code == 201, registered.text
        old_token = http.cookies.get(auth_repo.SESSION_COOKIE)
        assert old_token

        wrong_current = await http.post(
            "/api/auth/change-password",
            json={"currentPassword": "wrong-pass-123!", "newPassword": "Better-pass-456#"},
        )
        assert wrong_current.status_code == 400

        weak_new = await http.post(
            "/api/auth/change-password",
            json={"currentPassword": "Register-pass-123!", "newPassword": "Weakpass123"},
        )
        assert weak_new.status_code == 422

        unchanged = await http.post(
            "/api/auth/change-password",
            json={
                "currentPassword": "Register-pass-123!",
                "newPassword": "Register-pass-123!",
            },
        )
        assert unchanged.status_code == 422

        changed = await http.post(
            "/api/auth/change-password",
            json={
                "currentPassword": "Register-pass-123!",
                "newPassword": "Better-pass-456#",
            },
        )
        assert changed.status_code == 204, changed.text
        new_token = http.cookies.get(auth_repo.SESSION_COOKIE)
        assert new_token and new_token != old_token
        assert (await http.get("/api/auth/me")).status_code == 200

        # 改密前签发的旧 Cookie 立即失效
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as old:
            old.cookies.set(auth_repo.SESSION_COOKIE, old_token)
            assert (await old.get("/api/auth/me")).status_code == 401

        # 旧密码不能登录，新密码可以
        old_login = await http.post(
            "/api/auth/login",
            json={"phone": "13300133000", "password": "Register-pass-123!"},
        )
        assert old_login.status_code == 401
        new_login = await http.post(
            "/api/auth/login",
            json={"phone": "13300133000", "password": "Better-pass-456#"},
        )
        assert new_login.status_code == 200, new_login.text


@pytest.mark.asyncio
async def test_llm_key_is_private_per_user(client):
    await client.put("/api/settings/llm", json={"apiKey": "sk-owner-a-1234"})
    a = (await client.get("/api/settings/llm")).json()
    assert a["hasApiKey"] is True
    assert a["apiKeyPreview"] == "sk-o…1234"

    other = await _new_logged_in_client("13500135000")
    try:
        b = (await other.get("/api/settings/llm")).json()
        assert b["hasApiKey"] is False
        assert b["configured"] is False
        assert b["source"] == "none"
    finally:
        await other.aclose()
