"""Agent 对话：会话隔离、历史回灌、每轮 Agent Run。"""
import asyncio

import pytest

from app.api import chat as chat_api
from app.engine import agent_runner
from app.services.llm import LLMDelta
from app.services.run_manager import run_manager
from app.services.run_repo import fail_stale_runs
from helpers import create_flow, edge, node, wait_for_status


async def _agent(client, name: str, template: str = "{{query}}"):
    payload = {
        "name": name,
        "description": name,
        "variables": [
            {"key": "query", "type": "string", "required": True},
            {"key": "history", "type": "string", "required": False, "default": ""},
        ],
        "prompt": {"system": f"你是 {name}", "template": template},
        "resources": [],
        "model": {"name": "fake", "temperature": 0},
        "output": {"description": "", "schema": None},
    }
    response = await client.post("/api/agents", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
async def test_chat_turn_creates_agent_run_and_messages(client, monkeypatch):
    async def stream(config, messages, **kwargs):
        yield LLMDelta(text=f"回复：{messages[-1]['content']}", delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    agent = await _agent(client, "聊天")
    conv = (
        await client.post(
            "/api/chat/conversations",
            json={"agentId": agent["id"], "title": "测试会话"},
        )
    ).json()
    turn = (
        await client.post(
            f"/api/chat/conversations/{conv['id']}/turns",
            json={"content": "你好", "variables": {}},
        )
    ).json()
    await wait_for_status(client, turn["runId"], {"succeeded"})

    detail = (await client.get(f"/api/chat/conversations/{conv['id']}")).json()
    assert detail["agentId"] == agent["id"]
    assert detail["flowId"] is None and detail["nodeId"] is None
    assert [item["role"] for item in detail["messages"]] == ["user", "assistant"]
    assert detail["messages"][1]["content"].startswith("回复：你好")


@pytest.mark.asyncio
async def test_chat_history_is_scoped_and_replayed(client, monkeypatch):
    seen: list[str] = []

    async def stream(config, messages, **kwargs):
        seen.append(messages[-1]["content"])
        yield LLMDelta(text=f"第{len(seen)}轮回答", delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    agent = await _agent(client, "历史", "历史：{{history}}\\n问题：{{query}}")
    conv = (
        await client.post(
            "/api/chat/conversations", json={"agentId": agent["id"]}
        )
    ).json()
    first = (
        await client.post(
            f"/api/chat/conversations/{conv['id']}/turns",
            json={"content": "第一问"},
        )
    ).json()
    await wait_for_status(client, first["runId"], {"succeeded"})
    second = (
        await client.post(
            f"/api/chat/conversations/{conv['id']}/turns",
            json={"content": "第二问"},
        )
    ).json()
    await wait_for_status(client, second["runId"], {"succeeded"})
    assert "用户：第一问" in seen[-1]
    assert "助手：第1轮回答" in seen[-1]

    other_agent = await _agent(client, "别的")
    other = (
        await client.post(
            "/api/chat/conversations", json={"agentId": other_agent["id"]}
        )
    ).json()
    mine = (
        await client.get(
            "/api/chat/conversations", params={"agent_id": agent["id"]}
        )
    ).json()
    assert {item["id"] for item in mine} == {conv["id"]}
    assert other["id"] not in {item["id"] for item in mine}


@pytest.mark.asyncio
async def test_chat_history_injected_without_history_variable(client, monkeypatch):
    """没有 history 变量的 Agent 也要拿到最近会话，避免多轮失忆。"""
    seen: list[str] = []

    async def stream(config, messages, **kwargs):
        seen.append(messages[-1]["content"])
        yield LLMDelta(text=f"第{len(seen)}轮回答", delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    response = await client.post(
        "/api/agents",
        json={
            "name": "无历史变量",
            "description": "固定提示词",
            "variables": [],
            "prompt": {"system": "你是固定角色", "template": "请回答用户。"},
            "resources": [],
            "model": {"name": "fake", "temperature": 0},
            "output": {"description": "", "schema": None},
        },
    )
    assert response.status_code == 201, response.text
    agent = response.json()
    conv = (
        await client.post("/api/chat/conversations", json={"agentId": agent["id"]})
    ).json()
    first = (
        await client.post(
            f"/api/chat/conversations/{conv['id']}/turns",
            json={"content": "第一问"},
        )
    ).json()
    await wait_for_status(client, first["runId"], {"succeeded"})
    second = (
        await client.post(
            f"/api/chat/conversations/{conv['id']}/turns",
            json={"content": "第二问"},
        )
    ).json()
    await wait_for_status(client, second["runId"], {"succeeded"})

    assert "【最近对话】" in seen[-1]
    assert "用户：第一问" in seen[-1]
    assert "助手：第1轮回答" in seen[-1]


@pytest.mark.asyncio
async def test_zero_variable_agent_chat_appends_message(client, monkeypatch):
    """零变量 Agent 不再 422，本轮消息追加到固定提示词末尾。"""
    seen: list[str] = []

    async def stream(config, messages, **kwargs):
        seen.append(messages[-1]["content"])
        yield LLMDelta(text="固定 Agent 已回复", delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    response = await client.post(
        "/api/agents",
        json={
            "name": "零变量",
            "description": "固定提示词",
            "variables": [],
            "prompt": {"system": "你是固定角色", "template": "请保持角色设定。"},
            "resources": [],
            "model": {"name": "fake", "temperature": 0},
            "output": {"description": "", "schema": None},
        },
    )
    assert response.status_code == 201, response.text
    agent = response.json()
    conv = (
        await client.post("/api/chat/conversations", json={"agentId": agent["id"]})
    ).json()
    turn = (
        await client.post(
            f"/api/chat/conversations/{conv['id']}/turns",
            json={"content": "你好"},
        )
    )
    assert turn.status_code == 202, turn.text
    await wait_for_status(client, turn.json()["runId"], {"succeeded"})
    assert seen[-1] == "请保持角色设定。\n\n用户消息：\n你好"


@pytest.mark.asyncio
async def test_chat_turn_queues_second_send_and_runs_after_active(client, monkeypatch):
    gate = asyncio.Event()

    async def stream(config, messages, **kwargs):
        await gate.wait()
        yield LLMDelta(text="慢回答", delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    agent = await _agent(client, "串行")
    conv = (
        await client.post("/api/chat/conversations", json={"agentId": agent["id"]})
    ).json()
    first = await client.post(
        f"/api/chat/conversations/{conv['id']}/turns",
        json={"content": "第一条"},
    )
    assert first.status_code == 202, first.text

    second = await client.post(
        f"/api/chat/conversations/{conv['id']}/turns",
        json={"content": "第二条"},
    )
    assert second.status_code == 202, second.text
    assert second.json()["queued"] is True
    assert second.json()["queuePosition"] == 1

    detail = (await client.get(f"/api/chat/conversations/{conv['id']}")).json()
    users = [item for item in detail["messages"] if item["role"] == "user"]
    assert users[0]["status"] is None
    assert users[1]["status"] == "queued"

    gate.set()
    await wait_for_status(client, first.json()["runId"], {"succeeded"})
    for _ in range(100):
        detail = (await client.get(f"/api/chat/conversations/{conv['id']}")).json()
        assistants = [item for item in detail["messages"] if item["role"] == "assistant"]
        if len(assistants) == 2 and all(item["status"] == "succeeded" for item in assistants):
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError(f"排队消息未被调度：{detail['messages']}")
    assert [item["content"] for item in detail["messages"] if item["role"] == "user"] == [
        "第一条",
        "第二条",
    ]


@pytest.mark.asyncio
async def test_chat_cancel_stops_active_run_and_clears_queue(client, monkeypatch):
    gate = asyncio.Event()

    async def stream(config, messages, **kwargs):
        await gate.wait()
        yield LLMDelta(text="慢回答", delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    agent = await _agent(client, "取消")
    conv = (
        await client.post("/api/chat/conversations", json={"agentId": agent["id"]})
    ).json()
    first = await client.post(
        f"/api/chat/conversations/{conv['id']}/turns",
        json={"content": "会被取消"},
    )
    assert first.status_code == 202, first.text
    second = await client.post(
        f"/api/chat/conversations/{conv['id']}/turns",
        json={"content": "排队中被清理"},
    )
    assert second.status_code == 202 and second.json()["queued"] is True

    cancelled = await client.post(f"/api/chat/conversations/{conv['id']}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["clearedQueue"] == 1

    await wait_for_status(client, first.json()["runId"], {"cancelled"})
    detail = (await client.get(f"/api/chat/conversations/{conv['id']}")).json()
    assert [item["content"] for item in detail["messages"] if item["role"] == "user"] == [
        "会被取消"
    ]


@pytest.mark.asyncio
async def test_startup_recovers_queue_after_interrupted_run(client, monkeypatch):
    gate = asyncio.Event()

    async def stream(config, messages, **kwargs):
        await gate.wait()
        yield LLMDelta(text="恢复后的回答", delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    agent = await _agent(client, "重启恢复")
    conv = (
        await client.post("/api/chat/conversations", json={"agentId": agent["id"]})
    ).json()
    first = await client.post(
        f"/api/chat/conversations/{conv['id']}/turns",
        json={"content": "中断前的问题"},
    )
    assert first.status_code == 202, first.text
    second = await client.post(
        f"/api/chat/conversations/{conv['id']}/turns",
        json={"content": "重启后要继续的补充"},
    )
    assert second.json()["queued"] is True

    # 模拟进程退出：内存执行任务被清掉，但数据库里仍是 running。
    await run_manager.shutdown()
    assert await fail_stale_runs("服务重启，执行中断") >= 1
    gate.set()
    await chat_api.resume_pending_queues()

    for _ in range(100):
        detail = (await client.get(f"/api/chat/conversations/{conv['id']}")).json()
        assistants = [item for item in detail["messages"] if item["role"] == "assistant"]
        if len(assistants) == 2 and assistants[-1]["status"] == "succeeded":
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError(f"重启后队列未恢复：{detail['messages']}")
    assert [item["content"] for item in detail["messages"] if item["role"] == "user"] == [
        "中断前的问题",
        "重启后要继续的补充",
    ]


@pytest.mark.asyncio
async def test_chat_send_is_rate_limited_per_user(client, monkeypatch):
    async def stream(config, messages, **kwargs):
        yield LLMDelta(text="ok", delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    agent = await _agent(client, "限流")
    conv = (
        await client.post("/api/chat/conversations", json={"agentId": agent["id"]})
    ).json()
    statuses = []
    limited = None
    for index in range(10):
        response = await client.post(
            f"/api/chat/conversations/{conv['id']}/turns",
            json={"content": f"消息 {index}"},
        )
        statuses.append(response.status_code)
        if response.status_code == 429:
            limited = response
            break
        if response.json().get("runId"):
            await wait_for_status(client, response.json()["runId"], {"succeeded", "failed"})
    assert 429 in statuses
    assert limited is not None
    assert limited.json()["code"] == "CHAT_RATE_LIMITED"
    assert "Retry-After" in limited.headers


@pytest.mark.asyncio
async def test_flow_scoped_conversation_requires_agent_node(client):
    agent = await _agent(client, "节点")
    flow = await create_flow(
        client,
        [
            node("start_1", "start", variables=[]),
            node("a1", "agent", agentId=agent["id"], inputMap={}),
            node("end_1", "end", outputs=[]),
        ],
        [edge("e1", "start_1", "a1"), edge("e2", "a1", "end_1")],
    )
    ok = await client.post(
        "/api/chat/conversations",
        json={"agentId": agent["id"], "flowId": flow["id"], "nodeId": "a1"},
    )
    assert ok.status_code == 201, ok.text
    bad = await client.post(
        "/api/chat/conversations",
        json={"agentId": agent["id"], "flowId": flow["id"], "nodeId": "end_1"},
    )
    assert bad.status_code == 422
    assert bad.json()["code"] == "CHAT_SCOPE_INVALID"
