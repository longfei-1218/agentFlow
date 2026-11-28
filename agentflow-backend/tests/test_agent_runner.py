"""AgentRunner：变量渲染、强制工具、输出 schema、plan/verify。"""
from types import SimpleNamespace
import zipfile

import pytest

from app.engine import agent_runner
from app.models.agent import Agent, AgentCreate
from app.services.chat_repo import answer_text
from app.services.llm import LLMConfig, LLMDelta

CONFIG = LLMConfig(base_url="http://test", api_key="sk-test", model="fake-model")


def make_agent(**overrides) -> Agent:
    payload = {
        "name": "测试",
        "prompt": {"system": "你是助手", "template": "回答：{{query}}"},
        "variables": [{"key": "query", "type": "string"}],
    }
    payload.update(overrides)
    return Agent(
        id="agent_test",
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        **AgentCreate(**payload).model_dump(by_alias=True),
    )


def fake_text_stream(answer: str = "你好。"):
    async def stream(config, messages, **kwargs):
        yield LLMDelta(delta_tokens=3, delta_prompt_tokens=3, cost=0.00001)
        yield LLMDelta(text=answer, delta_tokens=2, delta_completion_tokens=2, cost=0.00002)
        yield LLMDelta(usage={"totalTokens": 5})

    return stream


@pytest.mark.asyncio
async def test_run_agent_renders_variables(monkeypatch):
    captured: list[list[dict]] = []

    async def stream(config, messages, **kwargs):
        captured.append(messages)
        yield LLMDelta(text="收到了。", delta_tokens=2, delta_completion_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    result = await agent_runner.run_agent(
        make_agent(), {"query": "今天天气"}, llm_config=CONFIG
    )
    assert result.outputs == {"text": "收到了。"}
    assert captured[0][0]["role"] == "system"
    assert "回答：今天天气" in captured[0][1]["content"]


@pytest.mark.asyncio
async def test_run_agent_forces_tool_and_feeds_result_back(monkeypatch):
    tool = SimpleNamespace(
        id="tool_echo",
        name="echo",
        description="回显",
        params_schema={"type": "object", "properties": {"text": {"type": "string"}}},
        enabled=True,
    )

    async def get_tool(tool_id: str):
        assert tool_id == "tool_echo"
        return tool

    async def invoke(tool_arg, args, **kwargs):
        assert args == {"text": "hi"}
        return SimpleNamespace(result="echo:hi", latency_ms=4)

    calls = {"n": 0}

    async def stream(config, messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            assert kwargs["tool_choice"] == {
                "type": "function",
                "function": {"name": "tool_echo"},
            }
            yield LLMDelta(
                tool_calls=[
                    {"id": "call_1", "name": "tool_echo", "arguments": '{"text":"hi"}'}
                ]
            )
            return
        yield LLMDelta(text="工具结果已收到。", delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.tool_repo, "get_tool", get_tool)
    monkeypatch.setattr(agent_runner.tool_runner, "invoke", invoke)
    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)

    agent = make_agent(
        prompt={"system": "", "template": "{{query}} 然后 @tool[echo]"},
        resources=[{"kind": "tool", "id": "tool_echo", "alias": "echo"}],
    )
    result = await agent_runner.run_agent(agent, {"query": "开始"}, llm_config=CONFIG)
    assert result.text == "工具结果已收到。"
    assert result.tool_calls[0]["tool"] == "echo"
    assert result.tool_calls[0]["ok"] is True


@pytest.mark.asyncio
async def test_run_agent_retries_output_schema_once(monkeypatch):
    calls = {"n": 0}

    async def stream(config, messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            yield LLMDelta(text="这不是 JSON", delta_tokens=2, cost=0.00001)
            return
        yield LLMDelta(text='{"text":"合法输出"}', delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    agent = make_agent(
        output={
            "schema": {
                "type": "object",
                "required": ["text"],
                "properties": {"text": {"type": "string"}},
            }
        }
    )
    result = await agent_runner.run_agent(agent, {"query": "开始"}, llm_config=CONFIG)
    assert calls["n"] == 2
    assert result.outputs == {"text": "合法输出"}


@pytest.mark.asyncio
async def test_run_agent_raises_on_empty_answer(monkeypatch):
    async def stream(config, messages, **kwargs):
        yield LLMDelta(reasoning="我想了很久", delta_tokens=50, cost=0.0001)
        yield LLMDelta(finish_reason="length")

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    with pytest.raises(agent_runner.AgentRunError) as exc:
        await agent_runner.run_agent(make_agent(), {"query": "开始"}, llm_config=CONFIG)
    assert exc.value.code == "AGENT_EMPTY_ANSWER"
    assert "maxTokens" in str(exc.value)


@pytest.mark.asyncio
async def test_run_agent_raises_when_schema_still_invalid(monkeypatch):
    async def stream(config, messages, **kwargs):
        yield LLMDelta(text="还是不是 JSON", delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    agent = make_agent(output={"schema": {"type": "object", "required": ["text"]}})
    with pytest.raises(agent_runner.AgentRunError) as exc:
        await agent_runner.run_agent(agent, {"query": "开始"}, llm_config=CONFIG)
    assert exc.value.code == "AGENT_OUTPUT_INVALID"


@pytest.mark.asyncio
async def test_plan_and_verify_nodes_pass(monkeypatch):
    calls: list[list[dict]] = []

    async def stream(config, messages, **kwargs):
        calls.append(messages)
        if len(calls) == 1:
            yield LLMDelta(
                text='{"goal":"回答问题","steps":["直接回答"],"must_include":["验收结论"],"artifact_required":false,"open_questions":[],"success_criteria":["包含结论"]}',
                delta_tokens=5,
                cost=0.00001,
            )
            return
        yield LLMDelta(text="验收结论：可以交付。", delta_tokens=3, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    agent = make_agent(
        model={"name": "fake", "temperature": 0, "planEnabled": True, "verifyEnabled": True}
    )
    result = await agent_runner.run_agent(
        agent, {"query": "开始"}, llm_config=CONFIG, engineering=True
    )
    assert result.plan["goal"] == "回答问题"
    assert result.verification["ok"] is True
    assert result.verification["checks"]
    assert result.text == "验收结论：可以交付。"
    # 第一次是计划调用，第二次是 Act
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_plan_can_disable_tools_and_artifacts(monkeypatch):
    seen_tools: list = []

    async def stream(config, messages, **kwargs):
        seen_tools.append(kwargs.get("tools"))
        if len(seen_tools) == 1:
            yield LLMDelta(
                text='{"goal":"只回复","steps":["直接回答"],"must_include":["验收通过"],'
                '"artifact_policy":"none","allowed_tools":[],"open_questions":[],"success_criteria":[]}',
                delta_tokens=5,
                cost=0.00001,
            )
            return
        yield LLMDelta(text="验收通过", delta_tokens=3, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    agent = make_agent(
        model={"name": "fake", "temperature": 0, "planEnabled": True, "verifyEnabled": True}
    )
    result = await agent_runner.run_agent(
        agent, {"query": "只回复四个字"}, llm_config=CONFIG, engineering=True
    )
    assert result.plan["artifact_policy"] == "none"
    assert result.plan["allowed_tools"] == []
    assert result.verification["ok"] is True
    assert result.verification["checks"][-1]["policy"] == "none"
    # 计划禁止工具后，Act 阶段不应收到任何工具 schema
    assert seen_tools[0] is None and seen_tools[1] is None


def test_verify_rejects_artifact_when_policy_is_none(tmp_path):
    artifact = {"fileName": "unexpected.docx", "bytes": 10}
    plan = {"artifact_policy": "none", "allowed_tools": [], "must_include": []}
    verdict = agent_runner._verify_engineering(
        plan, "验收通过", [], [artifact], "只回复四个字"
    )
    assert verdict["ok"] is False
    assert any("不生成文件" in item for item in verdict["errors"])


def test_verify_rejects_tool_outside_plan_allowed_list():
    plan = {"artifact_policy": "optional", "allowed_tools": ["read_public_repo"]}
    trace = [{"tool": "write_resume_docx", "ok": True}]
    verdict = agent_runner._verify_engineering(plan, "完成", trace, [], "生成简历")
    assert verdict["ok"] is False
    assert any("计划不允许的工具" in item for item in verdict["errors"])


def test_plan_drops_filename_from_must_include():
    plan = agent_runner._normalize_plan(
        {
            "goal": "生成简历",
            "steps": ["生成"],
            "must_include": ["周龙飞", "周龙飞_终验", "resume.docx"],
            "artifact_policy": "required",
            "artifact_count": 1,
            "allowed_tools": ["write_resume_docx"],
        },
        "命名“周龙飞_终验”，导出 resume.docx",
    )
    assert plan["must_include"] == ["周龙飞"]
    assert plan["artifact_count"] == 1


def test_verify_requires_expected_artifact_count():
    plan = {"artifact_policy": "required", "artifact_count": 2, "must_include": []}
    verdict = agent_runner._verify_engineering(plan, "完成", [], [], "生成两份")
    assert verdict["ok"] is False
    assert any("产物数量不足" in item for item in verdict["errors"])


@pytest.mark.asyncio
async def test_verify_failure_triggers_one_repair(monkeypatch):
    calls = {"n": 0}

    async def stream(config, messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            yield LLMDelta(
                text='{"goal":"回答","steps":["回答"],"must_include":["必须出现"],"artifact_required":false,"open_questions":[],"success_criteria":[]}',
                delta_tokens=5,
                cost=0.00001,
            )
            return
        if calls["n"] == 2:
            yield LLMDelta(text="错误回答", delta_tokens=2, cost=0.00001)
            return
        yield LLMDelta(text="必须出现的结论", delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    agent = make_agent(
        model={"name": "fake", "temperature": 0, "planEnabled": True, "verifyEnabled": True}
    )
    result = await agent_runner.run_agent(
        agent, {"query": "开始"}, llm_config=CONFIG, engineering=True
    )
    assert calls["n"] == 3
    assert result.verification["ok"] is True
    assert result.text == "必须出现的结论"


@pytest.mark.asyncio
async def test_verify_failure_raises_after_repair(monkeypatch):
    calls = {"n": 0}

    async def stream(config, messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            yield LLMDelta(
                text='{"goal":"回答","steps":["回答"],"must_include":["不会出现"],"artifact_required":false,"open_questions":[],"success_criteria":[]}',
                delta_tokens=5,
                cost=0.00001,
            )
            return
        yield LLMDelta(text="错误回答", delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    agent = make_agent(
        model={"name": "fake", "temperature": 0, "planEnabled": True, "verifyEnabled": True}
    )
    with pytest.raises(agent_runner.AgentRunError) as exc:
        await agent_runner.run_agent(
            agent, {"query": "开始"}, llm_config=CONFIG, engineering=True
        )
    assert exc.value.code == "AGENT_VERIFY_FAILED"
    assert calls["n"] == 3


@pytest.mark.asyncio
async def test_tool_round_text_is_preserved_as_narration(monkeypatch):
    tool = SimpleNamespace(
        id="tool_echo",
        name="echo",
        description="回显",
        params_schema={"type": "object", "properties": {"text": {"type": "string"}}},
        enabled=True,
    )

    async def get_tool(tool_id: str):
        return tool

    async def invoke(tool_arg, args, **kwargs):
        return SimpleNamespace(result="echo:hi", latency_ms=4)

    calls = {"n": 0}

    async def stream(config, messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            yield LLMDelta(text="我先读取资料。", delta_tokens=2, cost=0.00001)
            yield LLMDelta(
                tool_calls=[
                    {"id": "call_1", "name": "tool_echo", "arguments": '{"text":"hi"}'}
                ]
            )
            return
        yield LLMDelta(text="最终结论。", delta_tokens=2, cost=0.00001)

    monkeypatch.setattr(agent_runner.tool_repo, "get_tool", get_tool)
    monkeypatch.setattr(agent_runner.tool_runner, "invoke", invoke)
    monkeypatch.setattr(agent_runner.llm, "stream_completion", stream)
    agent = make_agent(
        prompt={"system": "", "template": "{{query}} 然后 @tool[echo]"},
        resources=[{"kind": "tool", "id": "tool_echo", "alias": "echo"}],
    )
    result = await agent_runner.run_agent(agent, {"query": "开始"}, llm_config=CONFIG)
    assert result.narration == "我先读取资料。"
    assert result.text == "最终结论。"


def test_verify_docx_missing_must_include(monkeypatch, tmp_path):
    monkeypatch.setattr(agent_runner.settings, "ARTIFACT_DIR", str(tmp_path))
    user_dir = tmp_path / "users" / "u1"
    user_dir.mkdir(parents=True)
    path = user_dir / "resume.docx"
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>个人项目：AgentFlow</w:t></w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", xml)

    artifact = {"fileName": path.name, "bytes": path.stat().st_size}
    plan = {"artifact_required": True, "must_include": ["AgentFlow"]}
    verdict = agent_runner._verify_engineering(
        plan, "已完成简历。", [], [artifact], "请生成 Word 简历"
    )
    assert verdict["ok"] is True

    plan_missing = {"artifact_required": True, "must_include": ["不存在的项目"]}
    verdict = agent_runner._verify_engineering(
        plan_missing, "已完成简历。", [], [artifact], "请生成 Word 简历"
    )
    assert verdict["ok"] is False
    assert any("必含项缺失" in item for item in verdict["errors"])


def test_answer_text_keeps_intermediate_narration():
    outputs = {
        "text": "## 三、已生成文件",
        "_narration": "## 一、仓库读取\n\n## 二、简历策略",
    }
    text = answer_text(outputs)
    assert text.startswith("## 一、仓库读取")
    assert "## 三、已生成文件" in text

