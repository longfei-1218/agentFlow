"""质量评价契约：指标定义、归因、结构化 trace 与评测结果。

口径：
- 指标只做确定性计算，不依赖模型自评；
- 单次 run 先出 metrics，再按证据做 flow / agent / resource / runtime / model 归因；
- trace 是压缩后的结构化事件流，保留版本清单与资源指纹，供跨版本比较。
"""
from typing import Any, Literal

from pydantic import Field

from app.models.flow import CamelModel

MetricGroup = Literal["result", "trajectory", "resource", "system"]
MetricStatus = Literal["pass", "warn", "fail", "n/a"]
EvalDimension = Literal["flow", "agent", "resource", "runtime", "model", "none"]
EvalGrade = Literal["A", "B", "C", "D", "F"]


class MetricDefinition(CamelModel):
    id: str
    group: MetricGroup
    name: str
    description: str
    weight: float
    unit: str = "score"
    threshold: str = ""
    hard_gate: bool = False


class Rubric(CamelModel):
    version: str
    description: str
    metrics: list[MetricDefinition]
    grade_bands: dict[str, float]
    dimensions: list[dict[str, str]]


class MetricScore(CamelModel):
    id: str
    group: MetricGroup
    name: str
    score: float
    weight: float
    points: float
    status: MetricStatus
    detail: str = ""


class EvaluationSignal(CamelModel):
    code: str
    dimension: EvalDimension
    severity: int = Field(ge=1, le=5)
    message: str
    evidence: dict[str, Any] = Field(default_factory=dict)


class Attribution(CamelModel):
    primary_dimension: EvalDimension
    primary_label: str
    confidence: float
    summary: str
    dimensions: list[dict[str, Any]] = Field(default_factory=list)
    signals: list[EvaluationSignal] = Field(default_factory=list)


class TraceTimelineItem(CamelModel):
    seq: int
    end_seq: int | None = None
    at: str
    type: str
    category: str
    node_id: str | None = None
    title: str
    summary: str = ""
    status: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


class TraceNode(CamelModel):
    node_id: str
    status: str = "unknown"
    started_at: str | None = None
    ended_at: str | None = None
    duration_ms: int = 0
    tokens: int = 0
    cost: float = 0.0
    tool_calls: int = 0
    tool_failures: int = 0
    text_chars: int = 0
    error: str | None = None


class TraceTool(CamelModel):
    tool: str
    calls: int = 0
    successes: int = 0
    failures: int = 0
    duplicate_calls: int = 0
    latency_ms: int = 0
    resource_id: str | None = None
    alias: str | None = None


class TraceResource(CamelModel):
    kind: str
    id: str
    name: str = ""
    alias: str = ""
    fingerprint: str | None = None
    missing: bool = False
    used: bool = False
    calls: int = 0
    failures: int = 0


class TraceArtifact(CamelModel):
    file_name: str
    bytes: int = 0
    format: str = ""
    exists: bool = False
    readable: bool = False
    download_url: str = ""


class TraceVersion(CamelModel):
    target_version: int = 0
    version_mode: str = "published"
    config_hash: str = ""
    published_hash: str | None = None
    code_commit: str | None = None
    code_branch: str | None = None
    llm: dict[str, Any] = Field(default_factory=dict)
    execution: dict[str, Any] = Field(default_factory=dict)
    resources: dict[str, Any] = Field(default_factory=dict)
    agent_refs: list[dict[str, Any]] = Field(default_factory=list)


class StructuredTrace(CamelModel):
    schema_version: int = 1
    run_id: str
    target_type: Literal["flow", "agent"]
    target_id: str
    status: str
    engine: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int = 0
    input: dict[str, Any] = Field(default_factory=dict)
    output_text: str = ""
    output_keys: list[str] = Field(default_factory=list)
    error: str | None = None
    version: TraceVersion
    nodes: list[TraceNode] = Field(default_factory=list)
    tools: list[TraceTool] = Field(default_factory=list)
    resources: list[TraceResource] = Field(default_factory=list)
    artifacts: list[TraceArtifact] = Field(default_factory=list)
    plan: dict[str, Any] = Field(default_factory=dict)
    verification: dict[str, Any] = Field(default_factory=dict)
    timeline: list[TraceTimelineItem] = Field(default_factory=list)
    event_count: int = 0
    token_event_count: int = 0


class EvaluationResult(CamelModel):
    id: str
    run_id: str
    target_type: Literal["flow", "agent"]
    target_id: str
    target_version: int = 0
    version_mode: str = "published"
    config_hash: str = ""
    code_commit: str | None = None
    rubric_version: str
    overall_score: float
    grade: EvalGrade
    passed: bool
    hard_failures: list[str] = Field(default_factory=list)
    metrics: list[MetricScore] = Field(default_factory=list)
    groups: dict[str, float] = Field(default_factory=dict)
    attribution: Attribution
    trace: StructuredTrace
    created_at: str


class EvalRunRequest(CamelModel):
    persist: bool = True


class VersionEvalRow(CamelModel):
    version: int
    version_mode: str
    config_hash: str
    code_commit: str | None = None
    run_count: int = 0
    evaluated_count: int = 0
    avg_score: float = 0.0
    pass_rate: float = 0.0
    grades: dict[str, int] = Field(default_factory=dict)
    primary_dimensions: dict[str, int] = Field(default_factory=dict)
    latest_run_at: str | None = None
    representative_run_id: str | None = None
    resources: dict[str, Any] = Field(default_factory=dict)


class VersionEvalReport(CamelModel):
    target_type: Literal["flow", "agent"]
    target_id: str
    versions: list[VersionEvalRow]


class EvalSummary(CamelModel):
    total: int
    pass_rate: float
    avg_score: float
    grades: dict[str, int]
    dimensions: dict[str, int]
    groups: dict[str, float]
    hard_failures: dict[str, int]
