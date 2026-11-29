"""质量评价：指标权重、trace 压缩、硬门禁、归因与 API 回环。"""
import orjson
import pytest

from app.database import db
from app.models.run import Run, RunEvent, RunStatus
from app.services.eval_engine import evaluate_run, rubric
from app.services.event_bus import event_bus
from app.services.tenancy import require_owner

T0 = "2026-11-29T00:00:00+00:00"
T1 = "2026-11-29T00:00:40+00:00"


def _run(**overrides) -> Run:
    base = dict(
        id="run_eval",
        target_type="agent",
        target_id="agent_test",
        target_version=3,
        version_mode="published",
        status=RunStatus.SUCCEEDED,
        inputs={"query": "写一份简历"},
        outputs={"text": "这是最终回答，包含候选人的项目经历、技能栈和联系方式，长度足够触发满分。"},
        manifest={
            "kind": "agent",
            "configHash": "cfg_abc",
            "publishedHash": "cfg_abc",
            "code": {"commit": "0f313e9", "branch": "main"},
            "llm": {"model": "deepseek-flash", "temperature": 0.2},
            "execution": {"planEnabled": True, "verifyEnabled": True, "maxToolRounds": 10},
            "resources": {"tools": [{"id": "tool_1", "name": "write_resume_docx", "alias": "resume_docx", "fingerprint": "fp1"}]},
            "agentRefs": [],
        },
        token_usage=5000,
        cost_estimate=0.004,
        started_at=T0,
        finished_at=T1,
    )
    base.update(overrides)
    return Run(**base)


def _event(seq: int, type_: str, node_id: str | None = None, payload: dict | None = None) -> RunEvent:
    return RunEvent(
        id=f"ev_{seq}",
        run_id="run_eval",
        seq=seq,
        type=type_,
        node_id=node_id,
        payload=payload or {},
        created_at=T0,
    )


def _success_events() -> list[RunEvent]:
    return [
        _event(1, "run_started", payload={"engine": "agent"}),
        _event(2, "node_started", "agent", {"name": "Agent 执行"}),
        _event(3, "token", "agent", {"text": "这是最终", "deltaTokens": 100}),
        _event(4, "token", "agent", {"text": "回答。"}),
        _event(5, "plan", "agent", {"goal": "生成简历", "steps": ["读取素材", "撰写"], "artifact_policy": "optional"}),
        _event(6, "tool_call", "agent", {"tool": "write_resume_docx", "args": {"title": "简历"}}),
        _event(7, "tool_result", "agent", {"tool": "write_resume_docx", "ok": True, "result": {"fileName": "resume.docx", "bytes": 1200}}),
        _event(8, "verification", "agent", {"ok": True, "errors": [], "warnings": []}),
        _event(9, "node_completed", "agent", {"steps": 2}),
        _event(10, "run_completed", payload={"tokens": 300, "cost": 0.004, "steps": 2}),
    ]


def test_rubric_weights_sum_to_100() -> None:
    data = rubric()
    assert data.version == "v1.0"
    assert sum(metric.weight for metric in data.metrics) == 100
    assert {metric.id for metric in data.metrics} >= {
        "result.task_success",
        "trajectory.plan_adherence",
        "resource.health",
        "system.reproducibility",
    }


def test_success_run_compresses_tokens_and_gets_high_grade() -> None:
    result = evaluate_run(_run(), _success_events())

    assert result.grade in {"A", "B"}
    assert result.passed is True
    assert result.hard_failures == []
    assert result.attribution.primary_dimension in {"none", "agent"}
    assert result.trace.token_event_count == 2
    assistant_items = [item for item in result.trace.timeline if item.type == "assistant_text"]
    assert len(assistant_items) == 1
    assert assistant_items[0].data["text"] == "这是最终回答。"
    assert assistant_items[0].end_seq == 4
    assert result.trace.event_count == 10


def test_required_artifact_missing_is_hard_failure() -> None:
    events = _success_events()
    events[4] = _event(5, "plan", "agent", {"goal": "生成简历", "artifact_policy": "required", "artifact_count": 1})
    run = _run(outputs={"text": "回答完成，但文件并没有生成，长度足够。"})
    result = evaluate_run(run, events)

    assert result.grade == "F"
    assert result.passed is False
    assert "REQUIRED_ARTIFACT_INVALID" in result.hard_failures
    artifact_metric = next(item for item in result.metrics if item.id == "result.artifact_quality")
    assert artifact_metric.score == 0
    assert any(signal.code == "ARTIFACT_INVALID" for signal in result.attribution.signals)


def test_agent_failure_is_attributed_to_agent() -> None:
    run = _run(
        status=RunStatus.FAILED,
        outputs=None,
        error="验收未通过",
        token_usage=900,
        cost_estimate=0.001,
    )
    events = [
        _event(1, "run_started", payload={"engine": "agent"}),
        _event(2, "node_started", "agent", {"name": "Agent 执行"}),
        _event(3, "run_failed", "agent", {"code": "AGENT_VERIFY_FAILED", "error": "验收未通过"}),
    ]
    result = evaluate_run(run, events)

    assert result.grade == "F"
    assert "RUN_NOT_SUCCESS" in result.hard_failures
    assert result.attribution.primary_dimension == "agent"
    assert result.attribution.confidence > 0
    assert any(signal.code == "AGENT_FAILED" for signal in result.attribution.signals)


def test_flow_failure_is_attributed_to_flow() -> None:
    run = _run(target_type="flow", target_id="flow_1", manifest={"kind": "flow", "configHash": "cfg_f", "code": {"commit": "abc"}})
    run.status = RunStatus.FAILED
    events = [
        _event(1, "run_started", payload={"engine": "flow"}),
        _event(2, "node_started", "n1", {"name": "条件分支"}),
        _event(3, "run_failed", "n1", {"code": "FLOW_VAR_UNBOUND", "error": "变量未绑定"}),
    ]
    result = evaluate_run(run, events)

    assert result.attribution.primary_dimension == "flow"
    assert any(signal.code == "FLOW_FAILED" for signal in result.attribution.signals)


def test_missing_resource_and_artifact_go_to_resource() -> None:
    run = _run(
        outputs={"text": "回答了问题但没有产物，长度足够。"},
        manifest={
            "kind": "agent",
            "configHash": "cfg_abc",
            "code": {"commit": "0f313e9"},
            "execution": {"planEnabled": True, "maxToolRounds": 10},
            "resources": {
                "tools": [
                    {"id": "tool_1", "name": "write_resume_docx", "alias": "resume_docx", "missing": True}
                ]
            },
        },
    )
    events = _success_events()
    events[4] = _event(5, "plan", "agent", {"goal": "生成简历", "artifact_policy": "required"})
    result = evaluate_run(run, events)

    assert result.attribution.primary_dimension == "resource"
    codes = {signal.code for signal in result.attribution.signals}
    assert "RESOURCE_MISSING" in codes
    assert "ARTIFACT_INVALID" in codes


def test_cancelled_run_is_attributed_to_runtime() -> None:
    run = _run(status=RunStatus.CANCELLED, outputs=None, error="用户取消", token_usage=0, cost_estimate=0)
    events = [
        _event(1, "run_started", payload={"engine": "agent"}),
        _event(2, "node_started", "agent", {"name": "Agent 执行"}),
        _event(3, "run_failed", "agent", {"code": "RUN_CANCELLED", "error": "用户取消", "cancelled": True}),
    ]
    result = evaluate_run(run, events)

    assert result.grade == "F"
    assert result.attribution.primary_dimension == "runtime"


@pytest.mark.asyncio
async def test_eval_api_roundtrip_persists_and_aggregates(client) -> None:
    run_id = "run_eval_api"
    manifest = {
        "kind": "agent",
        "configHash": "cfg_api",
        "publishedHash": "cfg_api",
        "code": {"commit": "0f313e9"},
        "execution": {"planEnabled": True, "verifyEnabled": True, "maxToolRounds": 10},
    }
    await db.execute(
        "INSERT INTO runs (id, owner_id, target_type, target_id, target_version, version_mode, "
        "manifest_json, status, inputs_json, outputs_json, state_json, token_usage, cost, started_at, finished_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run_id,
            require_owner(),
            "agent",
            "agent_api",
            2,
            "published",
            orjson.dumps(manifest).decode(),
            "succeeded",
            orjson.dumps({"query": "测试"}).decode(),
            orjson.dumps({"text": "这是通过 API 评测的回答，长度足够触发回答分。"}).decode(),
            "{}",
            2000,
            0.002,
            T0,
            T1,
        ),
    )
    await event_bus.emit(run_id, "run_started", payload={"engine": "agent"})
    await event_bus.emit(run_id, "node_started", "agent", {"name": "Agent 执行"})
    await event_bus.emit(run_id, "plan", "agent", {"goal": "回答", "allowed_tools": []})
    await event_bus.emit(run_id, "verification", "agent", {"ok": True, "errors": []})
    await event_bus.emit(run_id, "node_completed", "agent", {"steps": 0})
    await event_bus.emit(run_id, "run_completed", payload={"tokens": 500, "steps": 0})

    response = await client.post(f"/api/eval/runs/{run_id}", json={"persist": True})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["runId"] == run_id
    assert payload["grade"] in {"A", "B", "C"}
    assert payload["trace"]["tokenEventCount"] == 0

    latest = await client.get(f"/api/eval/runs/{run_id}")
    assert latest.status_code == 200
    assert latest.json()["id"] == payload["id"]

    trace = await client.get(f"/api/eval/runs/{run_id}/trace")
    assert trace.status_code == 200
    assert trace.json()["runId"] == run_id

    summary = await client.get("/api/eval/summary")
    assert summary.status_code == 200
    assert summary.json()["total"] == 1

    # 同一 run 允许重复评测，但列表与汇总只取最新一条
    again = await client.post(f"/api/eval/runs/{run_id}", json={"persist": True})
    assert again.status_code == 200
    results = await client.get("/api/eval/results")
    assert len(results.json()) == 1
    assert results.json()[0]["id"] == again.json()["id"]

    versions = await client.get("/api/eval/versions/agent/agent_api")
    assert versions.status_code == 200
    rows = versions.json()["versions"]
    assert rows and rows[0]["evaluatedCount"] == 1
    assert rows[0]["configHash"] == "cfg_api"


@pytest.mark.asyncio
async def test_eval_api_404_when_not_evaluated(client) -> None:
    response = await client.get("/api/eval/runs/run_missing")
    assert response.status_code == 404
