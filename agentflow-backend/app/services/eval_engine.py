"""质量评价引擎：确定性指标、主因归因与结构化 trace。

设计原则：
1. 先看结果是否成立，再看轨迹是否经济，最后看资源/版本是否可复现；
2. 每个扣分都要有证据（事件、工具、产物、版本指纹），不做模型自评；
3. trace 把 token 事件合并成 assistant_text，避免一个 run 几千条事件无法审计；
4. 归因只在有证据时给出，success 且无异常时明确返回 none。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from app.engine.agent_runner import _find_artifact_file, _read_artifact_text
from app.models.eval import (
    Attribution,
    EvaluationResult,
    EvaluationSignal,
    MetricDefinition,
    MetricScore,
    Rubric,
    StructuredTrace,
    TraceArtifact,
    TraceNode,
    TraceResource,
    TraceTimelineItem,
    TraceTool,
    TraceVersion,
)
from app.models.run import Run, RunEvent
from app.services.event_bus import utc_now

RUBRIC_VERSION = "v1.0"

METRICS: list[MetricDefinition] = [
    MetricDefinition(
        id="result.task_success",
        group="result",
        name="任务成功",
        description="run 终态为 succeeded，且存在非空最终回答/输出。",
        weight=15,
        threshold="硬门禁：失败直接判 F",
        hard_gate=True,
    ),
    MetricDefinition(
        id="result.answer_quality",
        group="result",
        name="回答完整度",
        description="最终回答长度与可读性；20 字以上为满分，空回答为 0。",
        weight=10,
        threshold="≥ 20 字",
    ),
    MetricDefinition(
        id="result.artifact_quality",
        group="result",
        name="产物质量",
        description="计划要求产物时必须有可读文件；计划禁止产物时不得落盘；DOCX/HTML/MD/TXT 解析正文。",
        weight=10,
        threshold="required 时 1 份且正文可读",
        hard_gate=True,
    ),
    MetricDefinition(
        id="result.verification",
        group="result",
        name="确定性验收",
        description="Agent 的 verify 节点是否通过；Flow 没有 verify 时按终态成功计。",
        weight=10,
        threshold="verification.ok = true",
        hard_gate=True,
    ),
    MetricDefinition(
        id="trajectory.completeness",
        group="trajectory",
        name="轨迹完整度",
        description="是否有 run_started、终态事件、节点开始/完成；缺一段即扣分。",
        weight=7,
        threshold="start + terminal + node 完整",
    ),
    MetricDefinition(
        id="trajectory.tool_accuracy",
        group="trajectory",
        name="工具正确率",
        description="tool_result 成功数 / tool_call 总数；没有工具调用视为满分。",
        weight=7,
        threshold="≥ 0.95",
    ),
    MetricDefinition(
        id="trajectory.step_efficiency",
        group="trajectory",
        name="步骤效率",
        description="实际 steps 与配置上限的比值；越接近上限越差。",
        weight=5,
        threshold="≤ 上限的 50%",
    ),
    MetricDefinition(
        id="trajectory.plan_adherence",
        group="trajectory",
        name="计划遵循",
        description="开启 plan 的 Agent 是否产出计划；计划允许工具集是否被越界调用。",
        weight=7,
        threshold="计划存在且无越界",
    ),
    MetricDefinition(
        id="trajectory.loop_risk",
        group="trajectory",
        name="重复/循环风险",
        description="同一工具同一参数重复调用、同一节点重复进入的比例。",
        weight=2,
        threshold="重复率 = 0",
    ),
    MetricDefinition(
        id="trajectory.latency",
        group="trajectory",
        name="时延",
        description="run 总耗时；60s 内满分，300s 以上为 0。",
        weight=2,
        threshold="≤ 60s",
    ),
    MetricDefinition(
        id="resource.health",
        group="resource",
        name="资源健康度",
        description="清单里 missing 的资源、工具调用失败率；知识库无命中也会拖低。",
        weight=8,
        threshold="无 missing / 无失败",
    ),
    MetricDefinition(
        id="resource.coverage",
        group="resource",
        name="资源使用覆盖",
        description="声明了工具/知识库却完全没用，或计划禁用工具却调用，都会被识别。",
        weight=7,
        threshold="声明资源有合理使用",
    ),
    MetricDefinition(
        id="system.cost_efficiency",
        group="system",
        name="成本效率",
        description="单次运行成本与 token 消耗；成功但成本过高会拉低系统分。",
        weight=5,
        threshold="≤ $0.03 / 30k tokens",
    ),
    MetricDefinition(
        id="system.reproducibility",
        group="system",
        name="版本可复现",
        description="manifest 是否带 configHash、发布版本、代码 commit、资源指纹与 published/draft 标记。",
        weight=5,
        threshold="manifest 字段齐全",
    ),
]

GRADE_BANDS = {"A": 90, "B": 80, "C": 70, "D": 60, "F": 0}

DIMENSIONS = [
    {"id": "flow", "name": "流程", "description": "节点拓扑、变量绑定、条件/循环、人工审批"},
    {"id": "agent", "name": "Agent", "description": "提示词、计划、工具选择、回答与修复轮"},
    {"id": "resource", "name": "资源", "description": "工具/MCP/知识库/文件/Skill 的可用性、指纹与调用"},
    {"id": "runtime", "name": "运行时", "description": "执行器、取消、卡死、模型配置与服务状态"},
    {"id": "model", "name": "模型", "description": "LLM 网关、模型名称、上游错误与限流"},
]


def rubric() -> Rubric:
    return Rubric(
        version=RUBRIC_VERSION,
        description="结果 45 + 轨迹 30 + 资源 15 + 系统 10；硬门禁失败直接判 F。",
        metrics=METRICS,
        grade_bands=GRADE_BANDS,
        dimensions=DIMENSIONS,
    )


def _iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _duration_ms(start: str | None, end: str | None) -> int:
    left, right = _iso(start), _iso(end)
    if not left or not right:
        return 0
    return max(0, int((right - left).total_seconds() * 1000))


def _truncate(value: Any, limit: int = 400) -> Any:
    if isinstance(value, str):
        return value if len(value) <= limit else f"{value[:limit]}…（{len(value)} 字）"
    if isinstance(value, list):
        items = [_truncate(item, limit) for item in value[:20]]
        if len(value) > 20:
            items.append(f"…共 {len(value)} 项")
        return items
    if isinstance(value, dict):
        return {str(key): _truncate(item, limit) for key, item in list(value.items())[:20]}
    return value


def _text_from_outputs(outputs: dict[str, Any] | None) -> str:
    if not outputs:
        return ""
    for key in ("text", "answer", "result", "output"):
        value = outputs.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    # Flow outputs 可能是 {"a1.text": "..."} 的自定义结构
    for value in outputs.values():
        if isinstance(value, str) and value.strip():
            return value.strip()
    return json.dumps(_truncate(outputs, 800), ensure_ascii=False)


def _artifacts_from(run: Run, events: list[RunEvent]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def add(item: Any) -> None:
        if not isinstance(item, dict):
            return
        name = str(item.get("fileName") or item.get("filename") or "").strip()
        if not name:
            return
        name = name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if any(existing.get("fileName") == name for existing in found):
            return
        found.append(
            {
                "fileName": name,
                "bytes": int(item.get("bytes") or 0),
                "format": str(
                    item.get("format")
                    or (name.rsplit(".", 1)[-1] if "." in name else "file")
                ),
                "downloadUrl": str(item.get("downloadUrl") or item.get("download_url") or ""),
                "path": str(item.get("path") or ""),
            }
        )

    outputs = run.outputs or {}
    for item in outputs.get("_artifacts") or []:
        add(item)
    for event in events:
        if event.type == "tool_result":
            add(event.payload.get("result"))
        elif event.type == "run_completed":
            for item in event.payload.get("artifacts") or []:
                add(item)
            result = event.payload.get("result")
            if isinstance(result, dict):
                add(result)
    return found


def _plan_of(run: Run, events: list[RunEvent]) -> dict[str, Any]:
    outputs = run.outputs or {}
    if isinstance(outputs.get("_plan"), dict):
        return outputs["_plan"]
    for event in reversed(events):
        if event.type == "plan" and isinstance(event.payload, dict):
            return event.payload
    for event in reversed(events):
        if event.type == "run_completed" and isinstance(event.payload.get("plan"), dict):
            return event.payload["plan"]
    return {}


def _verification_of(run: Run, events: list[RunEvent]) -> dict[str, Any]:
    outputs = run.outputs or {}
    if isinstance(outputs.get("_verification"), dict):
        return outputs["_verification"]
    for event in reversed(events):
        if event.type == "verification" and isinstance(event.payload, dict):
            return event.payload
    for event in reversed(events):
        if event.type == "run_completed" and isinstance(event.payload.get("verification"), dict):
            return event.payload["verification"]
    return {}


def _resource_list(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    raw = manifest.get("resources") or {}
    kind_map = {
        "tools": "tool",
        "mcp": "mcp",
        "knowledge": "knowledge",
        "files": "file",
        "skills": "skill",
    }
    result: list[dict[str, Any]] = []
    if isinstance(raw, dict):
        for kind, items in raw.items():
            for item in items or []:
                if isinstance(item, dict):
                    result.append({"kind": kind_map.get(str(kind), str(kind)), **item})
    elif isinstance(raw, list):
        result = [item for item in raw if isinstance(item, dict)]
    return result


def _build_version(run: Run) -> TraceVersion:
    manifest = run.manifest or {}
    code = manifest.get("code") or {}
    return TraceVersion(
        target_version=run.target_version,
        version_mode=run.version_mode,
        config_hash=str(manifest.get("configHash") or ""),
        published_hash=manifest.get("publishedHash"),
        code_commit=code.get("commit"),
        code_branch=code.get("branch"),
        llm=manifest.get("llm") or {},
        execution=manifest.get("execution") or {},
        resources=manifest.get("resources") or {},
        agent_refs=manifest.get("agentRefs") or [],
    )


def build_trace(run: Run, events: list[RunEvent]) -> StructuredTrace:
    version = _build_version(run)
    plan = _plan_of(run, events)
    verification = _verification_of(run, events)
    output_text = _text_from_outputs(run.outputs)
    duration = _duration_ms(run.started_at, run.finished_at)

    timeline: list[TraceTimelineItem] = []
    nodes: dict[str, TraceNode] = {}
    tools: dict[str, TraceTool] = {}
    tool_args_by_name: dict[str, set[str]] = {}
    pending_text: dict[str, dict[str, Any]] = {}
    token_event_count = 0
    artifacts = _artifacts_from(run, events)

    def node_for(node_id: str | None) -> TraceNode:
        key = node_id or "run"
        if key not in nodes:
            nodes[key] = TraceNode(node_id=key)
        return nodes[key]

    def flush_text() -> None:
        for node_id, block in list(pending_text.items()):
            if not block.get("text", "").strip():
                pending_text.pop(node_id, None)
                continue
            node = node_for(node_id)
            node.text_chars += len(block["text"])
            timeline.append(
                TraceTimelineItem(
                    seq=block["startSeq"],
                    end_seq=block["endSeq"],
                    at=block["at"],
                    type="assistant_text",
                    category="llm",
                    node_id=None if node_id == "run" else node_id,
                    title="模型输出",
                    summary=block["text"][:200],
                    data={
                        "text": block["text"][:2000],
                        "chars": len(block["text"]),
                        "tokens": block.get("tokens", 0),
                        "cost": round(block.get("cost", 0.0), 6),
                        "truncated": len(block["text"]) > 2000,
                    },
                )
            )
            pending_text.pop(node_id, None)

    for event in events:
        payload = event.payload or {}
        node = node_for(event.node_id)
        if event.type == "token":
            token_event_count += 1
            text = str(payload.get("text") or "")
            block = pending_text.setdefault(
                event.node_id or "run",
                {"text": "", "startSeq": event.seq, "endSeq": event.seq, "at": event.created_at, "tokens": 0, "cost": 0.0},
            )
            block["text"] += text
            block["endSeq"] = event.seq
            block["tokens"] += int(payload.get("deltaTokens") or payload.get("delta_tokens") or 0)
            block["cost"] += float(payload.get("cost") or 0.0)
            node.tokens += int(payload.get("deltaTokens") or payload.get("delta_tokens") or 0)
            node.cost += float(payload.get("cost") or 0.0)
            continue

        flush_text()

        if event.type == "node_started":
            node.status = "running"
            node.started_at = event.created_at
            timeline.append(
                TraceTimelineItem(
                    seq=event.seq,
                    at=event.created_at,
                    type="node_started",
                    category="lifecycle",
                    node_id=event.node_id,
                    title=f"节点开始 · {payload.get('name') or event.node_id}",
                    summary=str(payload.get("name") or ""),
                    data=_truncate(payload),
                )
            )
        elif event.type == "node_completed":
            node.status = "done"
            node.ended_at = event.created_at
            node.duration_ms = _duration_ms(node.started_at, node.ended_at)
            if payload.get("error"):
                node.error = str(payload["error"])
            timeline.append(
                TraceTimelineItem(
                    seq=event.seq,
                    at=event.created_at,
                    type="node_completed",
                    category="lifecycle",
                    node_id=event.node_id,
                    title=f"节点完成 · {event.node_id}",
                    summary=json.dumps(_truncate(payload, 160), ensure_ascii=False),
                    status="error" if payload.get("error") else "ok",
                    data=_truncate(payload),
                )
            )
        elif event.type == "tool_call":
            name = str(payload.get("tool") or payload.get("name") or "unknown")
            tool = tools.setdefault(name, TraceTool(tool=name, alias=payload.get("alias")))
            tool.calls += 1
            node.tool_calls += 1
            args = payload.get("args") or {}
            digest = hashlib.sha1(
                json.dumps(args, ensure_ascii=False, sort_keys=True, default=str).encode()
            ).hexdigest()[:10]
            seen = tool_args_by_name.setdefault(name, set())
            if digest in seen:
                tool.duplicate_calls += 1
            seen.add(digest)
            timeline.append(
                TraceTimelineItem(
                    seq=event.seq,
                    at=event.created_at,
                    type="tool_call",
                    category="tool",
                    node_id=event.node_id,
                    title=f"调用工具 · {name}",
                    summary=f"{name} {json.dumps(_truncate(args, 120), ensure_ascii=False)}",
                    data={"tool": name, "args": _truncate(args, 400), "alias": payload.get("alias")},
                )
            )
        elif event.type == "tool_result":
            name = str(payload.get("tool") or payload.get("name") or "unknown")
            tool = tools.setdefault(name, TraceTool(tool=name, alias=payload.get("alias")))
            ok = bool(payload.get("ok", True))
            if ok:
                tool.successes += 1
            else:
                tool.failures += 1
                node.tool_failures += 1
            result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
            tool.latency_ms += int(payload.get("latencyMs") or result.get("latencyMs") or 0)
            if result.get("fileName"):
                tool.resource_id = tool.resource_id or str(result.get("fileName"))
            summary = "成功"
            if result.get("fileName"):
                summary = f"{result.get('fileName')} · {result.get('bytes') or 0} bytes"
            elif payload.get("error"):
                summary = str(payload.get("error"))
            timeline.append(
                TraceTimelineItem(
                    seq=event.seq,
                    at=event.created_at,
                    type="tool_result",
                    category="tool",
                    node_id=event.node_id,
                    title=f"工具结果 · {name}",
                    summary=summary[:200],
                    status="ok" if ok else "error",
                    data={"tool": name, "ok": ok, "result": _truncate(result, 300), "error": payload.get("error")},
                )
            )
        elif event.type == "knowledge_retrieved":
            hits = payload.get("hits")
            hit_count = len(hits) if isinstance(hits, list) else int(payload.get("hitCount") or 0)
            timeline.append(
                TraceTimelineItem(
                    seq=event.seq,
                    at=event.created_at,
                    type="knowledge_retrieved",
                    category="knowledge",
                    node_id=event.node_id,
                    title="知识库检索",
                    summary=f"命中 {hit_count} 条 · topScore={payload.get('topScore', '—')}",
                    status="ok" if hit_count else "empty",
                    data={"hits": _truncate(hits or [], 200), "topScore": payload.get("topScore"), "tookMs": payload.get("tookMs")},
                )
            )
        elif event.type in {"plan", "plan_retry", "verification"}:
            timeline.append(
                TraceTimelineItem(
                    seq=event.seq,
                    at=event.created_at,
                    type=event.type,
                    category=event.type,
                    node_id=event.node_id,
                    title={"plan": "生成计划", "plan_retry": "计划重试", "verification": "确定性验收"}[event.type],
                    summary=(
                        str(payload.get("goal") or "")[:160]
                        if event.type == "plan"
                        else f"ok={payload.get('ok')} · errors={len(payload.get('errors') or [])}"
                        if event.type == "verification"
                        else str(payload.get("reason") or "")
                    ),
                    status="ok" if payload.get("ok", True) else "error",
                    data=_truncate(payload, 300),
                )
            )
        elif event.type in {"agent_phase", "plan_step"}:
            timeline.append(
                TraceTimelineItem(
                    seq=event.seq,
                    at=event.created_at,
                    type=event.type,
                    category="progress",
                    node_id=event.node_id,
                    title=(
                        f"步骤 {payload.get('step')}/{payload.get('total')} · {payload.get('title') or ''}"
                        if event.type == "plan_step"
                        else f"阶段 · {payload.get('phase') or ''}"
                    ),
                    summary=str(payload.get("note") or payload.get("message") or "")[:200],
                    status=(
                        "error"
                        if payload.get("status") == "failed"
                        else "ok"
                        if payload.get("status") == "completed"
                        else "running"
                    ),
                    data=_truncate(payload, 200),
                )
            )
        elif event.type == "human_required":
            node.status = "waiting_human"
            timeline.append(
                TraceTimelineItem(
                    seq=event.seq,
                    at=event.created_at,
                    type="human_required",
                    category="human",
                    node_id=event.node_id,
                    title="等待人工审批",
                    summary=str(payload.get("message") or ""),
                    data=_truncate(payload),
                )
            )
        elif event.type == "run_started":
            timeline.append(
                TraceTimelineItem(
                    seq=event.seq,
                    at=event.created_at,
                    type="run_started",
                    category="lifecycle",
                    title="运行开始",
                    summary=f"engine={payload.get('engine')} · versionMode={payload.get('versionMode')}",
                    data=_truncate(payload, 200),
                )
            )
        elif event.type == "run_completed":
            node.status = "done"
            node.ended_at = event.created_at
            timeline.append(
                TraceTimelineItem(
                    seq=event.seq,
                    at=event.created_at,
                    type="run_completed",
                    category="lifecycle",
                    title="运行完成",
                    summary=f"tokens={payload.get('tokens')} · cost={payload.get('cost')}",
                    status="ok",
                    data=_truncate(payload, 250),
                )
            )
        elif event.type == "run_failed":
            node.status = "error"
            node.ended_at = event.created_at
            timeline.append(
                TraceTimelineItem(
                    seq=event.seq,
                    at=event.created_at,
                    type="run_failed",
                    category="error",
                    node_id=event.node_id,
                    title="运行失败",
                    summary=str(payload.get("error") or "")[:200],
                    status="error",
                    data=_truncate(payload, 300),
                )
            )
        else:
            timeline.append(
                TraceTimelineItem(
                    seq=event.seq,
                    at=event.created_at,
                    type=event.type,
                    category="other",
                    node_id=event.node_id,
                    title=event.type,
                    summary=json.dumps(_truncate(payload, 120), ensure_ascii=False),
                    data=_truncate(payload, 200),
                )
            )
    flush_text()

    resource_items = _resource_list(run.manifest or {})
    trace_resources: list[TraceResource] = []
    for item in resource_items:
        kind = str(item.get("kind") or "")
        name = str(item.get("name") or "")
        alias = str(item.get("alias") or "")
        calls = sum(
            tool.calls
            for tool_name, tool in tools.items()
            if (name and tool_name == name) or (alias and tool_name == alias) or (alias and tool_name.startswith(alias + "."))
        )
        failures = sum(
            tool.failures
            for tool_name, tool in tools.items()
            if (name and tool_name == name) or (alias and tool_name == alias) or (alias and tool_name.startswith(alias + "."))
        )
        used = calls > 0
        if kind == "knowledge":
            used = any(event.type == "knowledge_retrieved" and event.payload.get("hits") for event in events)
        trace_resources.append(
            TraceResource(
                kind=kind,
                id=str(item.get("id") or ""),
                name=name,
                alias=alias,
                fingerprint=item.get("fingerprint"),
                missing=bool(item.get("missing")),
                used=used,
                calls=calls,
                failures=failures,
            )
        )

    trace_tools: list[TraceTool] = []
    for name, tool in tools.items():
        matched = next(
            (
                resource
                for resource in trace_resources
                if resource.name == name or resource.alias == name or (resource.alias and name.startswith(resource.alias + "."))
            ),
            None,
        )
        if matched:
            tool.resource_id = matched.id
            tool.alias = tool.alias or matched.alias
        trace_tools.append(tool)

    trace_artifacts: list[TraceArtifact] = []
    for item in artifacts:
        name = str(item["fileName"])
        path = _find_artifact_file(item)
        exists = path is not None
        readable = bool(_read_artifact_text(path)) if path else False
        trace_artifacts.append(
            TraceArtifact(
                file_name=name,
                bytes=int(item.get("bytes") or (path.stat().st_size if path else 0)),
                format=str(item.get("format") or ""),
                exists=exists,
                readable=readable,
                download_url=str(item.get("downloadUrl") or ""),
            )
        )

    engine = ""
    for event in events:
        if event.type == "run_started":
            engine = str(event.payload.get("engine") or "")
            break
    if not engine:
        engine = str((run.manifest or {}).get("kind", ""))

    return StructuredTrace(
        run_id=run.id,
        target_type=run.target_type,
        target_id=run.target_id,
        status=run.status.value,
        engine=engine,
        started_at=run.started_at,
        finished_at=run.finished_at,
        duration_ms=duration,
        input=_truncate(run.inputs, 400),
        output_text=output_text[:4000],
        output_keys=sorted((run.outputs or {}).keys()),
        error=run.error,
        version=version,
        nodes=list(nodes.values()),
        tools=trace_tools,
        resources=trace_resources,
        artifacts=trace_artifacts,
        plan=plan,
        verification=verification,
        timeline=timeline,
        event_count=len(events),
        token_event_count=token_event_count,
    )


def _signal(code: str, dimension: str, severity: int, message: str, **evidence: Any) -> EvaluationSignal:
    return EvaluationSignal(
        code=code,
        dimension=dimension,  # type: ignore[arg-type]
        severity=severity,
        message=message,
        evidence=evidence,
    )


def _failed_event(events: list[RunEvent]) -> dict[str, Any]:
    for event in reversed(events):
        if event.type == "run_failed":
            return event.payload
    return {}


def _node_is_agent(node_id: str | None, manifest: dict[str, Any]) -> bool:
    if not node_id:
        return False
    return any(str(ref.get("nodeId")) == node_id for ref in manifest.get("agentRefs") or [])


def _attribution(
    run: Run,
    trace: StructuredTrace,
    verification: dict[str, Any],
    events: list[RunEvent],
    metrics: list[MetricScore],
) -> Attribution:
    signals: list[EvaluationSignal] = []
    failed = _failed_event(events)
    code = str(failed.get("code") or "")
    node_id = failed.get("nodeId")
    manifest = run.manifest or {}
    execution = manifest.get("execution") or {}

    if run.status.value != "succeeded":
        if code in {"FLOW_VAR_UNBOUND", "FLOW_VAR_INVALID", "FLOW_INPUT_MISSING", "GRAPH_RECURSION_LIMIT", "CONDITION_INVALID"}:
            signals.append(_signal("FLOW_FAILED", "flow", 5, f"流程执行失败：{code}", nodeId=node_id))
        elif code.startswith("AGENT_") or _node_is_agent(node_id, manifest):
            signals.append(_signal("AGENT_FAILED", "agent", 5, f"Agent 执行失败：{code or run.error}", nodeId=node_id))
        elif code.startswith("LLM_") and code != "LLM_NOT_CONFIGURED":
            signals.append(_signal("MODEL_FAILED", "model", 5, f"模型调用失败：{code}", model=(manifest.get("llm") or {}).get("model")))
        elif code in {"RUN_CANCELLED"}:
            signals.append(_signal("RUN_CANCELLED", "runtime", 2, "运行被取消"))
        elif code == "LLM_NOT_CONFIGURED":
            signals.append(_signal("MODEL_NOT_CONFIGURED", "runtime", 5, "LLM 未配置"))
        else:
            signals.append(_signal("RUN_FAILED", "runtime", 4, f"运行失败：{run.error or code or '未知错误'}"))
    else:
        if verification and not verification.get("ok", True):
            for error in verification.get("errors") or []:
                dimension = "resource" if any(word in str(error) for word in ("产物", "文件", "工具")) else "agent"
                signals.append(
                    _signal("VERIFICATION_FAILED", dimension, 4, f"验收失败：{error}", attempt=verification.get("attempt"))
                )

    for tool in trace.tools:
        if tool.failures:
            severity = 4 if tool.calls and tool.failures >= tool.calls else 2
            signals.append(
                _signal(
                    "TOOL_FAILED",
                    "resource",
                    severity,
                    f"工具 {tool.tool} 失败 {tool.failures}/{tool.calls} 次",
                    tool=tool.tool,
                    calls=tool.calls,
                    failures=tool.failures,
                )
            )
        if tool.duplicate_calls:
            signals.append(
                _signal(
                    "TOOL_DUPLICATE",
                    "agent",
                    2,
                    f"工具 {tool.tool} 重复调用 {tool.duplicate_calls} 次",
                    tool=tool.tool,
                    duplicateCalls=tool.duplicate_calls,
                )
            )

    for resource in trace.resources:
        if resource.missing:
            signals.append(
                _signal(
                    "RESOURCE_MISSING",
                    "resource",
                    5,
                    f"资源缺失：{resource.kind}/{resource.name or resource.alias or resource.id}",
                    resourceId=resource.id,
                )
            )
        allowed = trace.plan.get("allowed_tools")
        if (
            resource.kind == "tool"
            and not resource.used
            and not (isinstance(allowed, list) and (resource.name not in allowed and resource.alias not in allowed))
        ):
            signals.append(
                _signal(
                    "TOOL_NOT_USED",
                    "resource",
                    2,
                    f"计划允许但从未调用工具：{resource.name or resource.alias}",
                    resourceId=resource.id,
                )
            )
        if resource.kind == "knowledge" and not resource.used and run.target_type == "agent":
            signals.append(
                _signal(
                    "KNOWLEDGE_NO_HIT",
                    "resource",
                    3,
                    f"知识库未命中：{resource.name or resource.alias}",
                    resourceId=resource.id,
                )
            )

    verification_errors = verification.get("errors") or []
    if any("计划不允许" in str(error) or "计划要求不调用" in str(error) for error in verification_errors):
        signals.append(_signal("PLAN_VIOLATED", "agent", 4, "执行阶段调用了计划未允许的工具"))
    if run.status.value == "succeeded" and execution.get("planEnabled") and not trace.plan:
        signals.append(_signal("PLAN_MISSING", "agent", 3, "Agent 已开启计划，但本轮没有可解析的计划"))
    if run.status.value == "succeeded" and execution.get("verifyEnabled") and not trace.verification:
        signals.append(_signal("VERIFY_MISSING", "agent", 3, "Agent 已开启验收，但没有验收结果"))

    artifact_metric = next((item for item in metrics if item.id == "result.artifact_quality"), None)
    if run.status.value == "succeeded" and artifact_metric and artifact_metric.score == 0:
        signals.append(_signal("ARTIFACT_INVALID", "resource", 4, "产物缺失或不可读", artifacts=[item.file_name for item in trace.artifacts]))
    if (
        run.status.value == "succeeded"
        and artifact_metric
        and artifact_metric.score > 0
        and len(trace.artifacts) > max(1, int(trace.plan.get("artifact_count") or 1))
        and (
            str(trace.plan.get("artifact_policy") or "") == "required"
            or trace.plan.get("artifact_required") is True
        )
    ):
        signals.append(
            _signal(
                "ARTIFACT_COUNT_MISMATCH",
                "agent",
                2,
                f"产物数量超出计划：{len(trace.artifacts)} 份",
                artifacts=[item.file_name for item in trace.artifacts],
            )
        )

    step_metric = next((item for item in metrics if item.id == "trajectory.step_efficiency"), None)
    if step_metric and step_metric.score < 0.4:
        signals.append(_signal("STEP_NEAR_LIMIT", "agent", 2, "步骤接近配置上限，存在循环或反复试错"))
    cost_metric = next((item for item in metrics if item.id == "system.cost_efficiency"), None)
    if cost_metric and cost_metric.score < 0.4:
        signals.append(_signal("COST_HIGH", "agent", 1, "单次运行成本/token 偏高"))
    if not trace.version.config_hash or not trace.version.code_commit:
        signals.append(_signal("VERSION_MANIFEST_INCOMPLETE", "runtime", 2, "运行清单缺少 configHash 或代码 commit"))

    if not signals and run.status.value != "succeeded":
        signals.append(_signal("UNCLASSIFIED_FAILURE", "runtime", 3, "失败但没有可归因的结构化信号"))

    dimension_weights = {dim["id"]: 0 for dim in DIMENSIONS}
    for signal in signals:
        # 运行已失败时，覆盖率/成本这类“过程质量”信号不是失败原因，不参与主因竞争
        if run.status.value != "succeeded" and signal.code in {"TOOL_NOT_USED", "COST_HIGH"}:
            continue
        if signal.dimension in dimension_weights:
            dimension_weights[signal.dimension] += signal.severity
    total = sum(dimension_weights.values())
    soft_codes = {"TOOL_FAILED", "TOOL_NOT_USED", "COST_HIGH"}
    soft_only = bool(signals) and all(
        signal.code in soft_codes and signal.severity <= 2 for signal in signals
    )
    if total and not soft_only:
        primary, weight = max(dimension_weights.items(), key=lambda item: item[1])
        confidence = round(weight / total, 2)
        label = next((dim["name"] for dim in DIMENSIONS if dim["id"] == primary), primary)
        summary = f"主因：{label}（{confidence:.0%}）；" + "；".join(signal.message for signal in signals[:3])
    elif total:
        primary, weight, confidence = "none", 0, 0.0
        label = "无阻断"
        summary = "结果成立，仅有轻微信号，未构成阻断：" + "；".join(signal.message for signal in signals[:3])
    else:
        primary, weight, confidence = "none", 0, 0.0
        label = "无阻断"
        summary = "结果成立，未发现需要归因的阻断信号"
    return Attribution(
        primary_dimension=primary,  # type: ignore[arg-type]
        primary_label=label,
        confidence=confidence,
        summary=summary,
        dimensions=[
            {"id": key, "weight": value, "share": round(value / total, 2) if total else 0}
            for key, value in dimension_weights.items()
        ],
        signals=signals,
    )


def evaluate_run(run: Run, events: list[RunEvent]) -> EvaluationResult:
    trace = build_trace(run, events)
    plan = trace.plan
    verification = trace.verification
    output_text = trace.output_text
    duration = trace.duration_ms
    manifest = run.manifest or {}
    execution = manifest.get("execution") or {}

    policy = str(plan.get("artifact_policy") or ("required" if plan.get("artifact_required") else "optional"))
    expected_count = int(plan.get("artifact_count") or (1 if policy == "required" else 0))
    if policy == "required":
        expected_count = max(1, expected_count)
    existing_artifacts = [item for item in trace.artifacts if item.exists]
    artifact_count = len(existing_artifacts)
    artifact_readable = all(item.readable for item in existing_artifacts) if existing_artifacts else False
    if policy == "required":
        if artifact_count < expected_count:
            artifact_score = 0.0
        elif not artifact_readable:
            artifact_score = 0.5
        elif artifact_count > expected_count:
            artifact_score = 0.6
        else:
            artifact_score = 1.0
    elif policy == "none":
        artifact_score = 0.0 if trace.artifacts else 1.0
    else:
        artifact_score = 1.0 if not trace.artifacts or artifact_readable else 0.5

    completed_nodes = [node for node in trace.nodes if node.status in {"done", "error"}]
    terminal = any(event.type in {"run_completed", "run_failed"} for event in events)
    started = any(event.type == "run_started" for event in events)
    completeness = (0.4 if started else 0) + (0.3 if terminal else 0) + (0.3 if completed_nodes else 0)

    calls = sum(tool.calls for tool in trace.tools)
    successes = sum(tool.successes for tool in trace.tools)
    tool_accuracy = successes / calls if calls else 1.0

    steps = 0
    for event in events:
        if event.type == "run_completed":
            steps = max(steps, int(event.payload.get("steps") or 0))
        elif event.type == "node_completed":
            steps = max(steps, int(event.payload.get("steps") or 0))
    max_steps = int(execution.get("maxToolRounds") or 10) if run.target_type == "agent" else 25
    step_efficiency = max(0.0, 1.0 - min(1.0, steps / max(1, max_steps)))

    plan_expected = bool(execution.get("planEnabled")) or bool(plan)
    plan_violation = any("计划" in str(error) for error in (verification.get("errors") or []))
    if not plan_expected:
        plan_adherence = 1.0
    elif not plan:
        plan_adherence = 0.5
    elif plan_violation:
        plan_adherence = 0.0
    else:
        plan_adherence = 1.0

    duplicates = sum(tool.duplicate_calls for tool in trace.tools)
    duplicate_ratio = duplicates / calls if calls else 0.0
    repeated_nodes = len([node for node in trace.nodes if node.node_id != "run" and node.status == "running"])
    loop_risk = max(0.0, 1.0 - duplicate_ratio - (0.2 if repeated_nodes else 0))

    if duration <= 60_000:
        latency = 1.0
    elif duration <= 180_000:
        latency = 0.7
    elif duration <= 300_000:
        latency = 0.4
    else:
        latency = 0.0

    missing_resources = len([item for item in trace.resources if item.missing])
    failed_calls = sum(tool.failures for tool in trace.tools)
    failure_ratio = failed_calls / calls if calls else 0.0
    resource_health = max(0.0, 1.0 - min(0.75, missing_resources * 0.3) - min(0.5, failure_ratio * 0.7))

    declared_tools = [item for item in trace.resources if item.kind == "tool"]
    knowledge = [item for item in trace.resources if item.kind == "knowledge"]
    allowed = plan.get("allowed_tools")
    eligible_tools = declared_tools
    if isinstance(allowed, list):
        eligible_tools = [
            item
            for item in declared_tools
            if item.name in allowed or item.alias in allowed
        ]
    if allowed == []:
        coverage = 1.0
    elif eligible_tools:
        used_tools = [item for item in eligible_tools if item.used]
        coverage = 0.5 + 0.5 * len(used_tools) / len(eligible_tools)
    elif knowledge:
        used_knowledge = [item for item in knowledge if item.used]
        coverage = 0.5 + 0.5 * len(used_knowledge) / len(knowledge)
    else:
        coverage = 1.0

    cost = float(run.cost_estimate or 0.0)
    if cost <= 0.01:
        cost_score = 1.0
    elif cost <= 0.03:
        cost_score = 0.8
    elif cost <= 0.08:
        cost_score = 0.5
    else:
        cost_score = 0.2
    if run.token_usage > 30_000:
        cost_score = max(0.0, cost_score - 0.2)

    reproducibility = 0.0
    reproducibility += 0.35 if trace.version.config_hash else 0
    reproducibility += 0.15 if run.target_version > 0 else 0
    reproducibility += 0.2 if trace.version.code_commit else 0
    reproducibility += 0.15 if trace.version.resources else 0
    reproducibility += 0.15 if run.version_mode == "published" else 0.05

    task_success = 1.0 if run.status.value == "succeeded" and bool(output_text.strip()) else 0.0
    answer_quality = 1.0 if len(output_text) >= 20 else (0.6 if output_text.strip() else 0.0)
    if verification:
        verification_score = 1.0 if verification.get("ok") else 0.0
    else:
        verification_score = 1.0 if run.status.value == "succeeded" else 0.0

    scores = {
        "result.task_success": task_success,
        "result.answer_quality": answer_quality,
        "result.artifact_quality": artifact_score,
        "result.verification": verification_score,
        "trajectory.completeness": completeness,
        "trajectory.tool_accuracy": tool_accuracy,
        "trajectory.step_efficiency": step_efficiency,
        "trajectory.plan_adherence": plan_adherence,
        "trajectory.loop_risk": loop_risk,
        "trajectory.latency": latency,
        "resource.health": resource_health,
        "resource.coverage": coverage,
        "system.cost_efficiency": cost_score,
        "system.reproducibility": reproducibility,
    }

    metric_scores: list[MetricScore] = []
    for definition in METRICS:
        score = max(0.0, min(1.0, scores.get(definition.id, 0.0)))
        if score >= 0.8:
            status = "pass"
        elif score >= 0.5:
            status = "warn"
        else:
            status = "fail"
        detail = ""
        if definition.id == "result.artifact_quality":
            detail = f"policy={policy} expected={expected_count} actual={artifact_count} readable={artifact_readable}"
        elif definition.id == "trajectory.tool_accuracy":
            detail = f"{successes}/{calls}"
        elif definition.id == "trajectory.step_efficiency":
            detail = f"{steps}/{max_steps} steps"
        elif definition.id == "trajectory.latency":
            detail = f"{duration} ms"
        elif definition.id == "resource.coverage":
            detail = f"eligibleTools={len(eligible_tools)} knowledge={len(knowledge)} calls={calls}"
        elif definition.id == "system.cost_efficiency":
            detail = f"cost=${cost:.4f} tokens={run.token_usage}"
        metric_scores.append(
            MetricScore(
                id=definition.id,
                group=definition.group,
                name=definition.name,
                score=round(score, 3),
                weight=definition.weight,
                points=round(score * definition.weight, 2),
                status=status,  # type: ignore[arg-type]
                detail=detail,
            )
        )

    overall = round(sum(item.points for item in metric_scores), 1)
    hard_failures: list[str] = []
    if run.status.value != "succeeded":
        hard_failures.append("RUN_NOT_SUCCESS")
    if verification and not verification.get("ok"):
        hard_failures.append("VERIFICATION_FAILED")
    if policy == "required" and artifact_score == 0:
        hard_failures.append("REQUIRED_ARTIFACT_INVALID")
    if not output_text.strip():
        hard_failures.append("EMPTY_ANSWER")

    if hard_failures:
        grade = "F"
        passed = False
    else:
        grade = (
            "A" if overall >= 90 else "B" if overall >= 80 else "C" if overall >= 70 else "D" if overall >= 60 else "F"
        )
        passed = overall >= 70

    groups: dict[str, float] = {}
    for group in ("result", "trajectory", "resource", "system"):
        group_metrics = [item for item in metric_scores if item.group == group]
        weight = sum(item.weight for item in group_metrics)
        groups[group] = round(sum(item.points for item in group_metrics) / weight * 100, 1) if weight else 0.0

    attribution = _attribution(run, trace, verification, events, metric_scores)
    return EvaluationResult(
        id=f"eval_{hashlib.sha1((run.id + utc_now()).encode()).hexdigest()[:12]}",
        run_id=run.id,
        target_type=run.target_type,
        target_id=run.target_id,
        target_version=run.target_version,
        version_mode=run.version_mode,
        config_hash=trace.version.config_hash,
        code_commit=trace.version.code_commit,
        rubric_version=RUBRIC_VERSION,
        overall_score=overall,
        grade=grade,  # type: ignore[arg-type]
        passed=passed,
        hard_failures=hard_failures,
        metrics=metric_scores,
        groups=groups,
        attribution=attribution,
        trace=trace,
        created_at=utc_now(),
    )
