"""Run / RunEvent 契约：对齐技术文档 4.2 与 SSE 协议 7.2。"""
from enum import Enum
from typing import Any, Literal

from pydantic import Field

from app.models.flow import CamelModel

EventType = Literal[
    "run_started", "node_started", "node_completed",
    "token", "tool_call", "tool_result",
    # R5：知识库检索命中（hits / topScore / tookMs），前端日志里单独标一条
    "knowledge_retrieved",
    # 工程化执行：计划节点、计划重试与确定性验收节点
    "plan", "plan_retry", "verification",
    # 对话过程展示：阶段状态与计划步骤进度
    "agent_phase", "plan_step",
    "human_required", "run_completed", "run_failed",
]


class RunStatus(str, Enum):
    """注意：不用 enum.StrEnum（3.11+），这里退成 str+Enum 以兼容 Python 3.10。"""

    PENDING = "pending"
    RUNNING = "running"
    WAITING_HUMAN = "waiting_human"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Run(CamelModel):
    id: str
    target_type: Literal["flow", "agent"] = "flow"
    target_id: str
    # 本次运行对应的发布版本（Agent 运行也记），0 = 从未发布
    target_version: int = 0
    # published = 当前保存内容与发布指针一致；draft = 跑的是未发布改动
    version_mode: Literal["published", "draft"] = "published"
    status: RunStatus
    inputs: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] | None = None
    state: dict[str, Any] = Field(default_factory=dict)
    # 运行期版本清单：配置指纹 / Agent 版本 / 工具指纹 / 代码 commit
    manifest: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    token_usage: int = 0
    cost_estimate: float = 0.0
    started_at: str | None = None
    finished_at: str | None = None
    conversation_id: str | None = None


class RunEvent(CamelModel):
    id: str
    run_id: str
    seq: int
    type: EventType
    node_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class RunCreate(CamelModel):
    inputs: dict[str, Any] = Field(default_factory=dict)
