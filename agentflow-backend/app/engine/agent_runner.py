"""AgentRunner：单 Agent 的唯一执行入口。

流程节点、单 Agent 对话、Agent 调试都走这里，避免出现两套 prompt/工具/知识库语义。
"""
import json
import re
import html
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import orjson

from app.config import settings
from app.models.agent import (
    Agent,
    AgentResource,
    AgentRunResult,
    parse_resource_tokens,
)
from app.services import (
    agent_file_repo,
    knowledge_repo,
    llm,
    mcp_client,
    mcp_repo,
    skill_repo,
    tool_repo,
    tool_runner,
)
from app.services.agent_service import normalize_variables

EmitFn = Callable[[str, dict[str, Any]], Awaitable[None]]
VAR_RE = re.compile(r"{{(\w+)}}")
FUNC_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]")


class AgentRunError(RuntimeError):
    def __init__(self, message: str, code: str = "AGENT_ERROR") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class BoundTool:
    fc_name: str
    display_name: str
    kind: str  # tool | mcp | skill
    description: str
    parameters: dict[str, Any]
    tool: Any = None
    server: Any = None
    mcp_tool: str = ""
    alias: str = ""
    skill_files: dict[str, list[dict]] | None = None

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.fc_name,
                "description": self.description or f"调用 {self.display_name}",
                "parameters": self.parameters,
            },
        }


@dataclass
class AgentUsage:
    tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: float = 0.0
    usage: dict | None = None
    steps: int = 0
    model: str = ""


@dataclass
class RoundResult:
    text: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    finish_reason: str | None = None
    reasoning: str = ""


def _safe_func_name(raw: str, prefix: str, used: set[str]) -> str:
    base = f"{prefix}{FUNC_NAME_RE.sub('_', raw).strip('_')}"[:56]
    if not base or base == prefix:
        base = f"{prefix}tool"
    name = base
    index = 2
    while name in used:
        name = f"{base}_{index}"[:64]
        index += 1
    used.add(name)
    return name


def _render_vars(template: str, variables: dict[str, Any]) -> str:
    def repl(match: re.Match) -> str:
        key = match.group(1)
        if key not in variables:
            return match.group(0)
        value = variables[key]
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    return VAR_RE.sub(repl, template)


def _coerce_json_text(text: str) -> Any:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?", "", cleaned, flags=re.IGNORECASE).strip()
        cleaned = re.sub(r"```$", "", cleaned).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                pass
        raise


def _validate_schema(data: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """够用即可的 JSON Schema 校验：type/properties/required/items/enum。"""
    problems: list[str] = []
    expected = schema.get("type")
    if expected == "object":
        if not isinstance(data, dict):
            return [f"{path} 应为 object"]
        properties = schema.get("properties") or {}
        for key in schema.get("required") or []:
            if key not in data:
                problems.append(f"{path}.{key} 缺失")
        for key, child in properties.items():
            if key in data and isinstance(child, dict):
                problems.extend(_validate_schema(data[key], child, f"{path}.{key}"))
    elif expected == "array":
        if not isinstance(data, list):
            return [f"{path} 应为 array"]
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(data):
                problems.extend(_validate_schema(item, item_schema, f"{path}[{index}]"))
    elif expected == "string":
        if not isinstance(data, str):
            problems.append(f"{path} 应为 string")
    elif expected == "number":
        if not isinstance(data, (int, float)) or isinstance(data, bool):
            problems.append(f"{path} 应为 number")
    elif expected == "integer":
        if not isinstance(data, int) or isinstance(data, bool):
            problems.append(f"{path} 应为 integer")
    elif expected == "boolean":
        if not isinstance(data, bool):
            problems.append(f"{path} 应为 boolean")
    if "enum" in schema and data not in schema["enum"]:
        problems.append(f"{path} 不在 enum 里")
    return problems


def _skill_manifest(files: list[dict]) -> str:
    if not files:
        return "（空包）"
    lines = []
    for item in files:
        path = str(item.get("path") or "")
        if path == "SKILL.md":
            continue
        size = int(item.get("size_bytes") or 0)
        kind = "文本" if item.get("is_text", True) else "二进制"
        lines.append(f"- {path}（{size:,} 字节，{kind}）")
    return "\n".join(lines) if lines else "（只有 SKILL.md）"


def _skill_reader_tool(skill_files: dict[str, list[dict]]) -> BoundTool:
    aliases = list(skill_files.keys())
    return BoundTool(
        fc_name="read_skill_file",
        display_name="读取 Skill 包内文件",
        kind="skill",
        description=(
            "读取已挂载 Skill 包内的文本文件。SKILL.md 已直接注入，无需重复读取；"
            "当 SKILL.md 指向 references/、assets/ 等文件时，用这个工具按需读取。脚本只能读取，不能执行。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "skill": {
                    "type": "string",
                    "description": "Skill 资源别名",
                    "enum": aliases,
                },
                "path": {
                    "type": "string",
                    "description": "Skill 包内的相对路径，如 references/rules.md",
                },
            },
            "required": ["skill", "path"],
        },
        skill_files=skill_files,
    )


async def _build_prompt_and_resources(
    agent: Agent,
    variables: dict[str, Any],
    *,
    emit: EmitFn | None,
) -> tuple[str, list[BoundTool], set[str], list[dict]]:
    """展开 @kb、收集工具候选、返回渲染后的用户提示词。"""
    resources_by_alias = {res.alias: res for res in agent.resources}
    bound: list[BoundTool] = []
    used_names: set[str] = set()
    force_names: set[str] = set()
    knowledge_calls: list[dict] = []
    skill_files: dict[str, list[dict]] = {}

    # Tool 资源：无论是否 @，都作为 FC 候选
    for res in agent.resources:
        if res.kind != "tool":
            continue
        try:
            tool = await tool_repo.get_tool(res.id)
        except tool_repo.ToolNotFound as exc:
            raise AgentRunError(str(exc), code="AGENT_RESOURCE_MISSING") from exc
        if not tool.enabled:
            raise AgentRunError(f"工具「{tool.name}」已停用", code="AGENT_RESOURCE_MISSING")
        fc_name = _safe_func_name(tool.name, "tool_", used_names)
        bound.append(
            BoundTool(
                fc_name=fc_name,
                display_name=tool.name,
                kind="tool",
                description=tool.description,
                parameters=tool.params_schema,
                tool=tool,
                alias=res.alias,
            )
        )

    # MCP 资源：探测一次工具清单，把选中工具也作为 FC 候选
    for res in agent.resources:
        if res.kind != "mcp":
            continue
        try:
            server = await mcp_repo.get_server(res.id)
        except mcp_repo.MCPServerNotFound as exc:
            raise AgentRunError(str(exc), code="AGENT_RESOURCE_MISSING") from exc
        if not server.enabled:
            raise AgentRunError(f"MCP Server「{server.name}」已停用", code="AGENT_RESOURCE_MISSING")
        try:
            tools, _ = await mcp_client.probe_tools(server)
        except mcp_client.MCPError as exc:
            raise AgentRunError(str(exc), code=exc.code) from exc
        by_name = {item.name: item for item in tools}
        missing = [name for name in res.tools if name not in by_name]
        if missing:
            raise AgentRunError(
                f"MCP Server「{server.name}」缺少导入的工具: {missing}",
                code="AGENT_RESOURCE_MISSING",
            )
        for name in res.tools:
            info = by_name[name]
            fc_name = _safe_func_name(f"{res.alias}_{name}", "mcp_", used_names)
            bound.append(
                BoundTool(
                    fc_name=fc_name,
                    display_name=f"{server.name}.{name}",
                    kind="mcp",
                    description=info.description,
                    parameters=info.input_schema or {"type": "object", "properties": {}},
                    server=server,
                    mcp_tool=name,
                    alias=res.alias,
                )
            )

    prompt = agent.prompt.template
    try:
        tokens = parse_resource_tokens(prompt)
    except ValueError as exc:
        raise AgentRunError(str(exc), code="AGENT_PROMPT_RESOURCE_UNKNOWN") from exc
    for token in tokens:
        if token.kind == "kb":
            res = resources_by_alias.get(token.alias)
            if res is None or res.kind != "knowledge":
                raise AgentRunError(
                    f"@kb[{token.alias}] 没有对应的知识库资源",
                    code="AGENT_PROMPT_RESOURCE_UNKNOWN",
                )
            query = str(variables.get(res.query_var) or "").strip()
            if not query:
                raise AgentRunError(
                    f"知识库「{token.alias}」的检索变量 {res.query_var} 为空",
                    code="AGENT_INPUT_MISSING",
                )
            try:
                result = await knowledge_repo.search(
                    res.id, query, top_k=res.top_k, rerank=res.rerank
                )
            except knowledge_repo.KBNotFound as exc:
                raise AgentRunError(str(exc), code="AGENT_RESOURCE_MISSING") from exc
            context = "\n\n".join(
                f"[{index + 1}] {hit.title} #chunk{hit.seq}（score {hit.score}）\n{hit.text}"
                for index, hit in enumerate(result.hits)
            )
            if not context:
                context = f"（知识库「{token.alias}」未命中任何片段）"
            prompt = prompt.replace(f"@kb[{token.alias}]", context)
            record = {
                "alias": token.alias,
                "kbId": res.id,
                "query": query,
                "hits": len(result.hits),
                "topScore": result.hits[0].score if result.hits else 0,
                "totalChunks": result.total_chunks,
                "tookMs": result.took_ms,
            }
            knowledge_calls.append(record)
            if emit:
                await emit("knowledge_retrieved", record)

        elif token.kind == "tool":
            matches = [item for item in bound if item.kind == "tool" and item.alias == token.alias]
            if not matches:
                raise AgentRunError(
                    f"@tool[{token.alias}] 没有对应的工具资源",
                    code="AGENT_PROMPT_RESOURCE_UNKNOWN",
                )
            force_names.add(matches[0].fc_name)
            prompt = prompt.replace(f"@tool[{token.alias}]", "")

        elif token.kind == "mcp":
            matches = [
                item
                for item in bound
                if item.kind == "mcp"
                and item.alias == token.alias
                and item.mcp_tool == token.tool
            ]
            if not matches:
                raise AgentRunError(
                    f"@mcp[{token.alias}.{token.tool}] 没有对应的 MCP 工具",
                    code="AGENT_PROMPT_RESOURCE_UNKNOWN",
                )
            force_names.add(matches[0].fc_name)
            prompt = prompt.replace(f"@mcp[{token.alias}.{token.tool}]", "")

        elif token.kind == "file":
            res = resources_by_alias.get(token.alias)
            if res is None or res.kind != "file":
                raise AgentRunError(
                    f"@file[{token.alias}] 没有对应的文件资源",
                    code="AGENT_PROMPT_RESOURCE_UNKNOWN",
                )
            try:
                file, content = await agent_file_repo.get_file_content(res.id)
            except agent_file_repo.AgentFileNotFound as exc:
                raise AgentRunError(str(exc), code="AGENT_RESOURCE_MISSING") from exc
            header = f"【文件：{file.filename}（{file.text_chars} 字"
            header += "，已截断" if file.truncated else ""
            header += "）】"
            prompt = prompt.replace(
                f"@file[{token.alias}]", f"{header}\n{content}\n【文件结束】"
            )

        elif token.kind == "skill":
            res = resources_by_alias.get(token.alias)
            if res is None or res.kind != "skill":
                raise AgentRunError(
                    f"@skill[{token.alias}] 没有对应的 Skill 资源",
                    code="AGENT_PROMPT_RESOURCE_UNKNOWN",
                )
            try:
                skill, content, files = await skill_repo.get_skill_package(res.id)
            except skill_repo.SkillNotFound as exc:
                raise AgentRunError(str(exc), code="AGENT_RESOURCE_MISSING") from exc
            extra_files = [item for item in files if item.get("path") != "SKILL.md"]
            if extra_files:
                skill_files[token.alias] = files
            prompt = prompt.replace(
                f"@skill[{token.alias}]",
                (
                    f"【Skill：{skill.name}】\n{content}\n"
                    f"【Skill 包内文件（{len(files)} 个）】\n{_skill_manifest(files)}\n"
                    "需要读取包内 references / assets 等文本文件时，调用 read_skill_file；"
                    "包内脚本只能读取，不能执行。\n【Skill 结束】"
                ),
            )

    if skill_files:
        bound.append(_skill_reader_tool(skill_files))

    return _render_vars(prompt, variables).strip(), bound, force_names, knowledge_calls


async def _stream_round(
    config: llm.LLMConfig,
    messages: list[dict],
    *,
    tools: list[dict] | None,
    tool_choice: str | dict | None,
    model: str,
    temperature: float,
    max_tokens: int,
    usage: AgentUsage,
    emit: EmitFn | None = None,
    stop: Callable[[], bool] | None = None,
) -> RoundResult:
    text_parts: list[str] = []
    tool_calls: list[dict] = []
    reasoning_parts: list[str] = []
    finish: str | None = None
    if stop and stop():
        raise AgentRunError("用户取消", code="RUN_CANCELLED")
    try:
        async for delta in llm.stream_completion(
            config,
            messages,
            model=model or None,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
            tool_choice=tool_choice,
        ):
            if stop and stop():
                raise AgentRunError("用户取消", code="RUN_CANCELLED")
            if delta.text:
                text_parts.append(delta.text)
                if emit:
                    await emit(
                        "token",
                        {
                            "text": delta.text,
                            "deltaTokens": delta.delta_tokens,
                            "cost": delta.cost,
                        },
                    )
            if delta.reasoning:
                reasoning_parts.append(delta.reasoning)
            if delta.tool_calls:
                tool_calls = delta.tool_calls
            if delta.finish_reason:
                finish = delta.finish_reason
            usage.tokens += delta.delta_tokens
            usage.prompt_tokens += delta.delta_prompt_tokens
            usage.completion_tokens += delta.delta_completion_tokens
            usage.cost += delta.cost
            if delta.usage:
                usage.usage = delta.usage
    except llm.LLMError as exc:
        raise AgentRunError(str(exc), code=exc.code) from exc
    usage.steps += 1
    return RoundResult(
        text="".join(text_parts),
        tool_calls=tool_calls,
        finish_reason=finish,
        reasoning="".join(reasoning_parts),
    )


def _collect_artifacts(value: Any, found: list[dict[str, Any]]) -> None:
    """从工具返回值里收集可下载产物，兼容 dict/JSON 字符串/嵌套列表。"""
    if isinstance(value, str):
        text = value.strip()
        if "downloadUrl" not in text and "download_url" not in text:
            return
        if text.startswith("{") or text.startswith("["):
            try:
                value = orjson.loads(text)
            except orjson.JSONDecodeError:
                return
        else:
            return
    if isinstance(value, dict):
        url = str(value.get("downloadUrl") or value.get("download_url") or "").strip()
        name = str(value.get("fileName") or value.get("filename") or "").strip()
        if url.startswith("/api/artifacts/") and name:
            item = {
                "fileName": name,
                "downloadUrl": url,
                "bytes": int(value.get("bytes") or 0),
                "format": str(value.get("format") or Path(name).suffix.lstrip(".") or "file"),
            }
            if not any(existing.get("downloadUrl") == url for existing in found):
                found.append(item)
        for item in value.values():
            _collect_artifacts(item, found)
    elif isinstance(value, list):
        for item in value:
            _collect_artifacts(item, found)


PLANNER_SYSTEM = """你是任务规划器，只负责把用户任务拆成可执行、可验收的计划。
不要调用工具，不要写最终回答，不要编造事实。
只输出一个 JSON 对象，不要 Markdown 代码块，不要前后解释。JSON 字段：
{
  "goal": "一句话目标",
  "steps": ["按顺序执行的步骤"],
  "step_tools": ["与 steps 等长的工具名；该步主要用哪个工具就填 function 名或 alias，纯思考/归纳/验收步骤填空字符串"],
  "must_include": ["最终产物正文或最终回答中必须逐字出现的短词（项目名、文件名、技术关键词等）"],
  "artifact_policy": "none|optional|required",
  "artifact_count": 1,
  "allowed_tools": ["本轮允许调用的工具 function/alias；空数组表示不允许调用任何工具"],
  "open_questions": ["执行前必须由用户确认、否则不能编造的问题"],
  "success_criteria": ["可人工复核的验收条件"]
}
规则：
- steps 最多 6 条，每条不超过 40 字；整个 JSON 不超过 800 字，禁止复述任务上下文或简历原文。
- step_tools 必须与 steps 等长；只能填“可用工具”清单里的 function 名或 alias，纯思考/归纳/验收步骤填 ""。
- must_include 只放能机械匹配的短词，不要把整句验收标准放进来；文件名、路径、扩展名不要放进去（它们不在产物正文里）。
- artifact_policy：用户只要文字回答时为 none；生成文件是目标时为 required；文件只是可选补充时为 optional。
- artifact_count：本轮应交付的产物数量，默认 1；用户明确要多份/多格式时才大于 1。
- allowed_tools 必须根据用户本轮原始消息判断；用户说“只回复/只输出/不要调用工具”时输出空数组。
- artifact_policy=required 时，must_include 必须是产物正文中必须出现的词。
- 用户没有明确授权的外部事实，不要放进 must_include；应列入 open_questions。
"""

ARTIFACT_HINT_RE = re.compile(
    r"(?i)(\bdocx\b|\bword\b|\bpdf\b|\bhtml\b|\bmarkdown\b|文件|下载|产物|附件)"
)

def _ensure_plan_state(plan: dict[str, Any]) -> tuple[list[str], list[str]]:
    """保证 steps / stepStates / stepNotes 三者长度一致，缺的补 pending。"""
    steps = _as_string_list(plan.get("steps"))
    states = plan.get("stepStates")
    if not isinstance(states, list) or len(states) != len(steps):
        states = ["pending"] * len(steps)
        plan["stepStates"] = states
    if not isinstance(plan.get("stepNotes"), dict):
        plan["stepNotes"] = {}
    return steps, states


def _set_plan_step(
    plan: dict[str, Any], index: int, status: str, note: str = ""
) -> dict[str, Any] | None:
    """代码驱动的步骤状态更新；同一状态重复上报直接去重。"""
    steps, states = _ensure_plan_state(plan)
    if not steps or index < 0 or index >= len(steps):
        return None
    if status not in {"running", "completed", "failed"}:
        return None
    if states[index] == "completed" and status != "completed":
        return None
    cleaned = re.sub(r"\s+", " ", note or "").strip()[:160]
    old_note = str((plan.get("stepNotes") or {}).get(str(index + 1)) or "")
    if states[index] == status and old_note == cleaned:
        return None
    states[index] = status
    notes = plan.get("stepNotes")
    if not isinstance(notes, dict):
        notes = {}
        plan["stepNotes"] = notes
    if cleaned:
        notes[str(index + 1)] = cleaned
    return {
        "step": index + 1,
        "total": len(steps),
        "title": steps[index],
        "status": status,
        "note": cleaned,
    }


async def _emit_plan_step(
    plan: dict[str, Any],
    index: int,
    status: str,
    note: str,
    emit: EmitFn | None,
) -> None:
    event = _set_plan_step(plan, index, status, note)
    if event and emit:
        await emit("plan_step", event)


def _active_step_index(plan: dict[str, Any]) -> int | None:
    _, states = _ensure_plan_state(plan)
    for index, state in enumerate(states):
        if state == "running":
            return index
    for index, state in enumerate(states):
        if state == "pending":
            return index
    return None


def _step_for_tool(plan: dict[str, Any], fc_name: str) -> int | None:
    """按计划里的 step_tools 找当前工具对应的步骤；找不到再退回当前步骤。"""
    steps, states = _ensure_plan_state(plan)
    tools = plan.get("stepTools")
    if isinstance(tools, list):
        for index, tool_name in enumerate(tools[: len(steps)]):
            if states[index] == "completed":
                continue
            if str(tool_name or "").strip() == fc_name:
                return index
    return _active_step_index(plan)


def _resolve_step_tools(
    plan: dict[str, Any], bound: list[BoundTool]
) -> list[str]:
    """把模型写的 function / alias / 展示名统一成 fc_name，非法值置空。"""
    steps = _as_string_list(plan.get("steps"))
    raw = _as_aligned_list(plan.get("step_tools") or plan.get("stepTools"))
    lookup: dict[str, str] = {}
    for item in bound:
        for key in (item.fc_name, item.alias, item.display_name):
            value = str(key or "").strip().lower()
            if value:
                lookup[value] = item.fc_name
    resolved: list[str] = []
    for index in range(len(steps)):
        value = raw[index].lower() if index < len(raw) else ""
        resolved.append(lookup.get(value, ""))
    plan["stepTools"] = resolved
    return resolved


def _append_narration(parts: list[str], text: str) -> None:
    """记录工具轮之间的可见文本；最终回答单独保存，不重复。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return
    if parts and parts[-1] == cleaned:
        return
    parts.append(cleaned)


def _as_string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _as_aligned_list(value: Any) -> list[str]:
    """保留空位，用于必须与 steps 下标对齐的 step_tools。"""
    if not isinstance(value, list):
        return []
    return [str(item).strip() if item is not None else "" for item in value]


def _normalize_plan(raw: dict[str, Any], prompt: str, raw_text: str = "") -> dict[str, Any]:
    goal = str(raw.get("goal") or raw.get("objective") or "").strip()
    if not goal:
        goal = re.sub(r"\s+", " ", raw_text or prompt).strip()[:240]
    artifact_required = raw.get("artifact_required")
    if not isinstance(artifact_required, bool):
        artifact_required = bool(ARTIFACT_HINT_RE.search(prompt))
    artifact_policy = str(
        raw.get("artifact_policy") or raw.get("artifactPolicy") or ""
    ).strip().lower()
    if artifact_policy not in {"none", "optional", "required"}:
        artifact_policy = "required" if artifact_required else "optional"
    if re.search(
        r"(不生成|不要生成|无需生成|不创建|不要创建|不调用.{0,12}(write_resume_docx|写入|生成文件))",
        raw_text,
    ):
        artifact_policy = "none"

    allowed_raw = raw.get("allowed_tools")
    if allowed_raw is None:
        allowed_raw = raw.get("allowedTools")
    allowed_tools: list[str] | None = None
    if isinstance(allowed_raw, list):
        allowed_tools = _as_string_list(allowed_raw)
    elif isinstance(allowed_raw, str) and allowed_raw.strip():
        allowed_tools = [part.strip() for part in re.split(r"[,，、]", allowed_raw) if part.strip()]
    if allowed_tools is None and re.search(
        r"(不调用任何工具|不要调用任何工具|不调用工具|无需调用工具|不调用 read_public_repo|不调用 write_resume_docx)",
        raw_text,
    ):
        allowed_tools = []

    artifact_count_raw = raw.get("artifact_count") or raw.get("artifactCount")
    try:
        artifact_count = int(artifact_count_raw)
    except (TypeError, ValueError):
        artifact_count = 1 if artifact_policy == "required" else 0
    artifact_count = max(0, min(artifact_count, 10))
    if artifact_policy == "required" and artifact_count == 0:
        artifact_count = 1
    if artifact_policy == "none":
        artifact_count = 0

    must_include = _drop_count_terms(
        _drop_filename_terms(
            _as_string_list(raw.get("must_include") or raw.get("mustInclude")),
            prompt,
        )
    )
    return {
        "goal": goal,
        "steps": _as_string_list(raw.get("steps")),
        "step_tools": _as_aligned_list(raw.get("step_tools") or raw.get("stepTools")),
        "must_include": must_include,
        "artifact_policy": artifact_policy,
        "artifact_required": artifact_policy == "required",
        "artifact_count": artifact_count,
        "allowed_tools": allowed_tools,
        "open_questions": _as_string_list(
            raw.get("open_questions") or raw.get("openQuestions")
        ),
        "success_criteria": _as_string_list(
            raw.get("success_criteria") or raw.get("successCriteria")
        ),
    }


def _drop_filename_terms(terms: list[str], task_text: str) -> list[str]:
    """must_include 校验的是产物正文；文件名/路径类词必然不在正文，直接剔除。"""
    filename_quoted = {
        item.strip()
        for item in re.findall(
            r"(?:命名|文件名(?:为|是)?|保存为|导出为)[：:]?[“\"]([^”\"\n]{2,60})[”\"]",
            task_text or "",
        )
        if item.strip()
    }
    kept: list[str] = []
    for term in terms:
        if term in filename_quoted:
            continue
        if re.search(r"\.(?:docx?|pdf|html?|md|txt|xlsx?|pptx?|csv)$", term, re.I):
            continue
        if "/" in term or "\\" in term:
            continue
        kept.append(term)
    return kept


def _drop_count_terms(terms: list[str]) -> list[str]:
    """“3 条要点”“五个建议”是数量要求，不是必须逐字出现的正文关键词。"""
    kept: list[str] = []
    for term in terms:
        if re.fullmatch(
            r"\s*[0-9一二三四五六七八九十百两]+\s*(?:条|个|项|点|份|页|段|张|种|步|轮)"
            r"[^\x00-\x7f]{0,6}\s*",
            term,
        ):
            continue
        kept.append(term)
    return kept


def _filter_bound_by_plan(
    bound: list[BoundTool], plan: dict[str, Any]
) -> list[BoundTool]:
    allowed = plan.get("allowed_tools")
    if allowed is None:
        return bound
    allowed_names = set(_as_string_list(allowed))
    if not allowed_names:
        return []
    return [item for item in bound if item.display_name in allowed_names]


def _resolve_allowed_tools(
    allowed: list[str] | None, bound: list[BoundTool]
) -> list[str] | None:
    if allowed is None:
        return None
    resolved: list[str] = []
    for item in allowed:
        raw = str(item).strip()
        if raw.lower() in {"none", "null", "无", "不调用工具", "不调用任何工具"}:
            continue
        lowered = raw.lower()
        match = next(
            (
                tool
                for tool in bound
                if lowered
                in {
                    tool.fc_name.lower(),
                    tool.display_name.lower(),
                    (tool.alias or "").lower(),
                    (getattr(tool.tool, "name", "") or "").lower(),
                }
            ),
            None,
        )
        resolved.append(match.display_name if match else raw)
    return resolved


def _plan_is_usable(plan: dict[str, Any]) -> bool:
    goal = str(plan.get("goal") or "").strip()
    return bool(goal) and not goal.startswith("{") and bool(plan.get("steps"))


def _fallback_plan(task_text: str) -> dict[str, Any]:
    """计划模型输出不可用时，用确定性极简计划兜底，保证后续步骤照常可执行、可验收。"""
    goal = re.sub(r"\s+", " ", task_text or "").strip()[:160] or "完成用户本轮任务"
    policy = "required" if ARTIFACT_HINT_RE.search(task_text or "") else "none"
    return {
        "goal": goal,
        "steps": ["理解本轮任务与约束", "执行任务并交付结果", "核对结果是否满足约束"],
        "must_include": [],
        "artifact_policy": policy,
        "artifact_required": policy == "required",
        "artifact_count": 1 if policy == "required" else 0,
        "allowed_tools": None,
        "open_questions": [],
        "success_criteria": ["有非空最终回答", "若有产物则文件可读"],
        "degraded": True,
    }


async def _make_plan(
    agent: Agent,
    prompt: str,
    task_text: str,
    bound: list[BoundTool],
    llm_config: llm.LLMConfig,
    *,
    model: str,
    usage: AgentUsage,
    stop: Callable[[], bool] | None,
    emit: EmitFn | None,
) -> dict[str, Any]:
    """Plan 节点：单独一次无工具模型调用，输出结构化计划；失败时重试一次再确定性兜底。"""
    tool_lines = "\n".join(
        f"- {item.display_name}（alias={item.alias or '-'}，function={item.fc_name}）"
        for item in bound
    ) or "（本轮没有可用工具）"
    system = PLANNER_SYSTEM
    if agent.prompt.system.strip():
        system = f"{agent.prompt.system.strip()}\n\n{PLANNER_SYSTEM}"
    base_content = (
        f"用户本轮原始消息（判断是否要生成文件、是否允许调用工具，以此为准）：\n{task_text.strip()}\n\n"
        f"完整任务上下文（只用于理解任务，不要复述）：\n{prompt.strip()}\n\n"
        f"可用工具：\n{tool_lines}\n\n"
    )
    plan: dict[str, Any] = {}
    for attempt in range(2):
        plan_messages = [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": (
                    base_content
                    + ("请只输出紧凑的计划 JSON。" if attempt == 0 else "上次输出不是完整 JSON。请只输出一个不超过 800 字的紧凑 JSON，不要复述任何上下文。")
                ),
            },
        ]
        result = await _stream_round(
            llm_config,
            plan_messages,
            tools=None,
            tool_choice=None,
            model=model,
            temperature=agent.model.temperature if attempt == 0 else 0,
            max_tokens=min(1536, max(512, agent.model.max_tokens)),
            usage=usage,
            emit=None,
            stop=stop,
        )
        try:
            parsed = _coerce_json_text(result.text)
            if isinstance(parsed, dict):
                candidate = _normalize_plan(parsed, task_text, result.text)
                if _plan_is_usable(candidate):
                    plan = candidate
                    break
        except (json.JSONDecodeError, ValueError):
            pass
        if attempt == 0:
            if emit:
                await emit("plan_retry", {"reason": "invalid_json"})

    if not plan:
        plan = _fallback_plan(task_text)
    plan["allowed_tools"] = _resolve_allowed_tools(plan.get("allowed_tools"), bound)
    steps = _as_string_list(plan.get("steps"))
    plan["stepStates"] = ["pending"] * len(steps)
    plan["stepNotes"] = {}
    _resolve_step_tools(plan, bound)
    if emit:
        await emit("plan", plan)
    return plan


def _plan_block(plan: dict[str, Any]) -> str:
    return (
        "【执行计划（内部）】\n"
        + json.dumps(plan, ensure_ascii=False, indent=2)
        + "\n\n执行要求：按 steps 顺序推进；优先使用 step_tools 指定的工具；must_include 的每一项必须出现在最终回答或产物正文；"
        "open_questions 未确认时不要编造，必须在最终回答里明确列出。"
        "\n\n步骤进度由运行时根据真实工具调用自动记录，你不需要、也没有进度上报工具；"
        "请把注意力放在真正执行步骤上，不要为了展示进度调用无关工具。"
    )


def _find_artifact_file(item: dict[str, Any]) -> Path | None:
    name = Path(str(item.get("fileName") or "")).name
    if not name:
        return None
    root = Path(settings.ARTIFACT_DIR).expanduser()
    try:
        root = root.resolve()
    except OSError:
        return None
    if not root.is_dir():
        return None
    for path in root.rglob(name):
        if path.is_file():
            return path
    return None


def _read_artifact_text(path: Path) -> str:
    suffix = path.suffix.lower()
    try:
        if suffix == ".docx":
            with zipfile.ZipFile(path) as archive:
                xml = archive.read("word/document.xml").decode("utf-8", errors="ignore")
            xml = xml.replace("</w:p>", "\n")
            chunks = re.findall(r"<w:t[^>]*>(.*?)</w:t>", xml, flags=re.S)
            return html.unescape("\n".join(chunks)).strip()
        if suffix in {".txt", ".md", ".html"}:
            text = path.read_text(encoding="utf-8", errors="ignore")
            if suffix == ".html":
                text = html.unescape(re.sub(r"<[^>]+>", " ", text))
            return text.strip()
    except (OSError, KeyError, zipfile.BadZipFile):
        return ""
    return ""


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", "", text or "").lower()


def _contains_term(haystack: str, term: str) -> bool:
    needle = _norm_text(term)
    return bool(needle) and needle in _norm_text(haystack)


def _verify_engineering(
    plan: dict[str, Any],
    answer: str,
    trace: list[dict],
    artifacts: list[dict[str, Any]],
    task_text: str,
) -> dict[str, Any]:
    """Verify 节点：不靠模型自检，做可复现的确定性检查。"""
    errors: list[str] = []
    warnings: list[str] = []
    checks: list[dict[str, Any]] = []

    if not answer.strip():
        errors.append("最终回答为空")
    checks.append({"name": "non_empty_answer", "ok": bool(answer.strip())})

    artifact_texts: list[str] = []
    for item in artifacts:
        name = str(item.get("fileName") or "")
        path = _find_artifact_file(item)
        if path is None:
            errors.append(f"产物文件不存在: {name or '(未命名)'}")
            checks.append({"name": "artifact_exists", "ok": False, "target": name})
            continue
        size = path.stat().st_size
        ok_size = size > 0
        if not ok_size:
            errors.append(f"产物文件为空: {name}")
        text = _read_artifact_text(path)
        if text:
            artifact_texts.append(text)
        elif path.suffix.lower() in {".docx", ".html", ".md", ".txt"}:
            errors.append(f"产物正文无法解析: {name}")
        checks.append(
            {"name": "artifact_exists", "ok": ok_size, "target": name, "bytes": size}
        )

    if artifacts:
        checks.append(
            {
                "name": "artifact_text",
                "ok": bool(artifact_texts),
                "artifacts": len(artifacts),
            }
        )

    # 同一工具只要有一次成功，就不算整体失败；全失败才算阻断
    tool_outcomes: dict[str, list[bool]] = {}
    for item in trace:
        tool = str(item.get("tool") or "")
        if not tool:
            continue
        tool_outcomes.setdefault(tool, []).append(bool(item.get("ok")))
    dead_tools = [name for name, values in tool_outcomes.items() if not any(values)]
    if dead_tools:
        errors.append(f"工具全部调用失败: {', '.join(dead_tools)}")
    checks.append({"name": "tool_calls", "ok": not dead_tools, "failed": dead_tools})

    allowed_tools = plan.get("allowed_tools")
    if allowed_tools is not None:
        allowed = set(_as_string_list(allowed_tools))
        used = set(tool_outcomes)
        extra = sorted(used - allowed)
        if extra:
            errors.append(f"计划不允许的工具被调用: {', '.join(extra)}")
        if not allowed and used:
            errors.append("计划要求不调用工具，但实际调用了工具")
        checks.append(
            {"name": "allowed_tools", "ok": not extra, "used": sorted(used), "allowed": sorted(allowed)}
        )

    must_include = _as_string_list(plan.get("must_include"))
    combined_text = "\n".join([answer] + artifact_texts)
    artifact_text = "\n".join(artifact_texts)
    artifact_policy = str(plan.get("artifact_policy") or "").lower()
    if artifact_policy not in {"none", "optional", "required"}:
        artifact_policy = "required" if plan.get("artifact_required") else "optional"
    for term in must_include:
        target_text = artifact_text if artifact_policy == "required" else combined_text
        ok = _contains_term(target_text, term)
        if not ok:
            where = "产物正文" if artifact_policy == "required" else "回答/产物"
            errors.append(f"必含项缺失（{where}）: {term}")
        checks.append({"name": "must_include", "target": term, "ok": ok})

    artifact_ok = bool(artifacts) and bool(artifact_texts)
    expected_count = max(0, int(plan.get("artifact_count") or 0))
    if artifact_policy == "required" and expected_count == 0:
        expected_count = 1
    count_ok = artifact_policy != "required" or len(artifacts) >= expected_count
    if artifact_policy == "required" and not count_ok:
        errors.append(f"产物数量不足: 期望 {expected_count}，实际 {len(artifacts)}")
    if artifact_policy == "none" and artifacts:
        errors.append("计划要求不生成文件，但实际生成了产物")
    if artifact_policy == "required" and not artifact_ok:
        errors.append("任务要求生成可下载产物，但没有可读的产物文件")
    if artifact_policy == "optional" and artifacts and not artifact_ok:
        errors.append("生成了产物但正文不可读")
    checks.append(
        {
            "name": "artifact_count",
            "expected": expected_count,
            "actual": len(artifacts),
            "ok": count_ok,
        }
    )
    checks.append(
        {
            "name": "artifact_policy",
            "policy": artifact_policy,
            "ok": (
                (artifact_policy != "none" or not artifacts)
                and (artifact_policy != "required" or artifact_ok)
                and (artifact_policy != "optional" or not artifacts or artifact_ok)
            ),
        }
    )

    open_questions = _as_string_list(plan.get("open_questions"))
    if open_questions:
        warnings.append(f"计划中有待确认问题: {'；'.join(open_questions)}")
    if plan.get("degraded"):
        warnings.append("计划 JSON 两次解析失败，已使用确定性兜底计划")

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
        "must_include": must_include,
    }


def _repair_prompt(verification: dict[str, Any]) -> str:
    lines = [f"- {item}" for item in verification.get("errors", [])]
    return (
        "【自动验收未通过】\n"
        + "\n".join(lines)
        + "\n\n请修正以上问题：必要时重新读取材料、重新调用写入/生成工具；"
        "修正后给出最终回答。不要解释验收过程，不要编造事实。"
    )


async def _execute_call(
    call: dict,
    bound: list[BoundTool],
    *,
    emit: EmitFn | None,
    trace: list[dict],
    artifacts: list[dict[str, Any]] | None = None,
) -> dict:
    name = str(call.get("name") or "")
    match = next((item for item in bound if item.fc_name == name), None)
    if match is None:
        error = f"模型调用了未导入的工具: {name}"
        trace.append({"tool": name, "ok": False, "error": error})
        return {"role": "tool", "tool_call_id": call.get("id"), "content": f"ERROR: {error}"}

    raw_args = call.get("arguments") or "{}"
    try:
        args = orjson.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
        if not isinstance(args, dict):
            raise ValueError("arguments 不是 JSON 对象")
    except (orjson.JSONDecodeError, ValueError, TypeError) as exc:
        error = f"参数不是合法 JSON: {exc}"
        if emit:
            await emit(
                "tool_call",
                {"tool": match.display_name, "args": raw_args, "source": match.kind, "alias": match.alias},
            )
            await emit("tool_result", {"tool": match.display_name, "ok": False, "error": error})
        trace.append({"tool": match.display_name, "ok": False, "error": error})
        return {"role": "tool", "tool_call_id": call.get("id"), "content": f"ERROR: {error}"}

    if emit:
        await emit(
            "tool_call",
            {"tool": match.display_name, "args": args, "source": match.kind, "alias": match.alias},
        )
    try:
        if match.kind == "tool":
            invocation = await tool_runner.invoke(match.tool, args, node_id="agent")
            content = (
                invocation.result
                if isinstance(invocation.result, str)
                else orjson.dumps(invocation.result).decode()
            )
            if artifacts is not None:
                _collect_artifacts(invocation.result, artifacts)
            result_payload = {
                "tool": match.display_name,
                "ok": True,
                "result": invocation.result,
                "latencyMs": invocation.latency_ms,
                "source": "tool",
            }
            trace.append(
                {
                    "tool": match.display_name,
                    "source": "tool",
                    "args": args,
                    "ok": True,
                    "latencyMs": invocation.latency_ms,
                }
            )
        elif match.kind == "skill":
            alias = str(args.get("skill") or "").strip()
            path = str(args.get("path") or "").strip().replace("\\", "/")
            package = (match.skill_files or {}).get(alias)
            file = next((item for item in (package or []) if item.get("path") == path), None)
            if file is None:
                error = f"Skill 包内没有文件: {alias}/{path}"
            elif not bool(file.get("is_text", True)):
                error = f"文件是二进制，不能作为文本读取: {alias}/{path}"
            else:
                content = f"【Skill 文件：{alias}/{path}】\n{file.get('content') or ''}\n【文件结束】"
                result_payload = {
                    "tool": match.display_name,
                    "ok": True,
                    "result": content,
                    "latencyMs": 0,
                    "source": "skill",
                }
                trace.append(
                    {
                        "tool": match.display_name,
                        "source": "skill",
                        "args": args,
                        "ok": True,
                        "path": path,
                    }
                )
                if emit:
                    await emit("tool_result", result_payload)
                return {"role": "tool", "tool_call_id": call.get("id"), "content": content}
            if emit:
                await emit(
                    "tool_result",
                    {"tool": match.display_name, "ok": False, "error": error, "source": "skill"},
                )
            trace.append(
                {
                    "tool": match.display_name,
                    "source": "skill",
                    "args": args,
                    "ok": False,
                    "error": error,
                }
            )
            return {"role": "tool", "tool_call_id": call.get("id"), "content": f"ERROR: {error}"}
        else:
            text, _, latency = await mcp_client.call_tool(match.server, match.mcp_tool, args)
            content = text
            result_payload = {
                "tool": match.display_name,
                "ok": True,
                "result": text,
                "latencyMs": latency,
                "source": "mcp",
            }
            trace.append(
                {
                    "tool": match.display_name,
                    "source": "mcp",
                    "args": args,
                    "ok": True,
                    "latencyMs": latency,
                }
            )
    except (tool_runner.ToolError, mcp_client.MCPError) as exc:
        error = str(exc)
        if emit:
            await emit(
                "tool_result",
                {"tool": match.display_name, "ok": False, "error": error, "source": match.kind},
            )
        trace.append({"tool": match.display_name, "ok": False, "error": error, "source": match.kind})
        return {"role": "tool", "tool_call_id": call.get("id"), "content": f"ERROR: {error}"}

    if emit:
        await emit("tool_result", result_payload)
    return {"role": "tool", "tool_call_id": call.get("id"), "content": content}


async def _act_loop(
    *,
    llm_config: llm.LLMConfig,
    agent: Agent,
    messages: list[dict],
    tools: list[dict] | None,
    bound: list[BoundTool],
    force_names: set[str],
    force_tool_choice: str | dict | None,
    model: str,
    usage: AgentUsage,
    emit: EmitFn | None,
    stop: Callable[[], bool] | None,
    trace: list[dict],
    artifacts: list[dict[str, Any]],
    called: set[str],
    rounds: int,
    narration_parts: list[str],
    plan: dict[str, Any] | None = None,
) -> tuple[str, int]:
    """Act 节点：现有工具调用循环，只负责执行，不管理计划/验收。"""
    forced_retry = 0
    while True:
        if stop and stop():
            raise AgentRunError("用户取消", code="RUN_CANCELLED")
        if agent.model.max_tool_rounds and rounds > agent.model.max_tool_rounds:
            raise AgentRunError(
                f"工具调用超过上限 maxToolRounds={agent.model.max_tool_rounds}",
                code="AGENT_TOOL_ROUND_LIMIT",
            )
        current_choice = force_tool_choice
        if force_names and force_names <= called:
            current_choice = "auto"
        result = await _stream_round(
            llm_config,
            messages,
            tools=tools,
            tool_choice=current_choice,
            model=model,
            temperature=agent.model.temperature,
            max_tokens=agent.model.max_tokens,
            usage=usage,
            emit=emit,
            stop=stop,
        )

        if not result.tool_calls:
            answer = result.text
            missing = force_names - called
            if missing and forced_retry < 1:
                forced_retry += 1
                names = ", ".join(
                    item.display_name for item in bound if item.fc_name in missing
                )
                _append_narration(narration_parts, result.text)
                messages.append({"role": "assistant", "content": result.text or ""})
                messages.append(
                    {
                        "role": "user",
                        "content": f"本轮还没有调用必须使用的工具：{names}。请先调用工具，再给出最终回答。",
                    }
                )
                continue
            if missing:
                raise AgentRunError(
                    f"强制工具未被调用: {missing}",
                    code="AGENT_FORCED_TOOL_NOT_CALLED",
                )
            if not answer.strip():
                if result.finish_reason == "length":
                    hint = f"回答达到 maxTokens={agent.model.max_tokens} 被截断"
                elif result.reasoning:
                    hint = "模型只返回了推理内容，没有最终答案"
                else:
                    hint = "模型没有返回任何文本"
                raise AgentRunError(f"空回答：{hint}", code="AGENT_EMPTY_ANSWER")
            if plan:
                steps, states = _ensure_plan_state(plan)
                step_tools = plan.get("stepTools")
                for index, state in enumerate(states):
                    if state not in {"pending", "running"}:
                        continue
                    tool_name = ""
                    if isinstance(step_tools, list) and index < len(step_tools):
                        tool_name = str(step_tools[index] or "")
                    if tool_name and tool_name not in called:
                        await _emit_plan_step(
                            plan,
                            index,
                            "failed",
                            f"未执行：{steps[index]}",
                            emit,
                        )
                    else:
                        await _emit_plan_step(
                            plan, index, "completed", f"已完成：{steps[index]}", emit
                        )
            return answer, rounds

        rounds += 1
        if agent.model.max_tool_rounds and rounds > agent.model.max_tool_rounds:
            raise AgentRunError(
                f"工具调用超过上限 maxToolRounds={agent.model.max_tool_rounds}",
                code="AGENT_TOOL_ROUND_LIMIT",
            )
        _append_narration(narration_parts, result.text)
        messages.append(
            {
                "role": "assistant",
                "content": result.text or None,
                "tool_calls": [
                    {
                        "id": call.get("id"),
                        "type": "function",
                        "function": {
                            "name": call.get("name"),
                            "arguments": call.get("arguments") or "{}",
                        },
                    }
                    for call in result.tool_calls
                ],
            }
        )
        round_steps: dict[int, list[bool]] = {}
        tool_names: dict[int, str] = {}
        for call in result.tool_calls:
            name = str(call.get("name") or "")
            called.add(name)
            step_index: int | None = None
            if plan:
                step_index = _step_for_tool(plan, name)
                if step_index is not None:
                    steps, states = _ensure_plan_state(plan)
                    if states[step_index] == "pending":
                        active = _active_step_index(plan)
                        if (
                            active is not None
                            and active != step_index
                            and states[active] == "running"
                        ):
                            await _emit_plan_step(
                                plan,
                                active,
                                "completed",
                                f"已完成：{steps[active]}",
                                emit,
                            )
                        await _emit_plan_step(
                            plan,
                            step_index,
                            "running",
                            f"正在执行：{steps[step_index]}",
                            emit,
                        )
            message = await _execute_call(
                call, bound, emit=emit, trace=trace, artifacts=artifacts
            )
            messages.append(message)
            if step_index is not None:
                failed = str(message.get("content") or "").startswith("ERROR:")
                round_steps.setdefault(step_index, []).append(not failed)
                tool_names.setdefault(step_index, name)

        if plan:
            steps, states = _ensure_plan_state(plan)
            for index, outcomes in round_steps.items():
                if all(outcomes):
                    await _emit_plan_step(
                        plan, index, "completed", f"已完成：{steps[index]}", emit
                    )
                else:
                    await _emit_plan_step(
                        plan,
                        index,
                        "failed",
                        f"执行失败：{tool_names.get(index) or '工具'}"
                        f"（{steps[index]}）",
                        emit,
                    )
            next_index = _active_step_index(plan)
            if next_index is not None and states[next_index] == "pending":
                await _emit_plan_step(
                    plan,
                    next_index,
                    "running",
                    f"准备执行：{steps[next_index]}",
                    emit,
                )


async def run_agent(
    agent: Agent,
    variables: dict[str, Any],
    *,
    llm_config: llm.LLMConfig | None = None,
    emit: EmitFn | None = None,
    stop: Callable[[], bool] | None = None,
    chat_text: str | None = None,
    chat_history: str | None = None,
    user_text: str | None = None,
    engineering: bool = False,
) -> AgentRunResult:
    try:
        values = normalize_variables(agent, variables)
    except ValueError as exc:
        raise AgentRunError(str(exc), code="AGENT_INPUT_MISSING") from exc

    if llm_config is None:
        from app.services.settings_repo import get_llm_config

        llm_config = await get_llm_config()
    if not llm_config.configured:
        raise AgentRunError("尚未配置 LLM API Key", code="LLM_NOT_CONFIGURED")

    model = agent.model.name or llm_config.model
    usage = AgentUsage(model=model)
    if emit:
        await emit(
            "agent_phase",
            {"phase": "thinking", "message": "正在理解你的问题，整理任务约束"},
        )
    prompt, bound, force_names, knowledge_calls = await _build_prompt_and_resources(
        agent, values, emit=emit
    )
    # 零变量 Agent 的对话：消息没有可填的变量，直接追加到模板末尾，
    # 否则固定提示词 Agent 在对话里会把用户这句话静默丢掉
    if chat_text and chat_text.strip():
        prompt = f"{prompt.rstrip()}\n\n用户消息：\n{chat_text.strip()}"
    if chat_history and chat_history.strip():
        prompt = (
            "【最近对话】\n"
            f"{chat_history.strip()}\n\n"
            "【本轮任务】\n"
            f"{prompt}"
        )

    messages: list[dict] = []
    if agent.prompt.system.strip():
        messages.append({"role": "system", "content": agent.prompt.system})
    messages.append({"role": "user", "content": prompt})

    trace: list[dict] = []
    artifacts: list[dict[str, Any]] = []
    called: set[str] = set()
    rounds = 0
    answer = ""
    narration_parts: list[str] = []
    plan: dict[str, Any] = {}
    verification: dict[str, Any] = {}
    task_text = (user_text or chat_text or prompt).strip()

    engineering_mode = bool(
        engineering and (agent.model.plan_enabled or agent.model.verify_enabled)
    )
    act_bound = bound
    if engineering_mode and agent.model.plan_enabled:
        if emit:
            await emit(
                "agent_phase",
                {"phase": "planning", "message": "正在把任务拆成可执行步骤"},
            )
        plan = await _make_plan(
            agent,
            prompt,
            task_text,
            bound,
            llm_config,
            model=model,
            usage=usage,
            stop=stop,
            emit=emit,
        )
        messages.append({"role": "user", "content": _plan_block(plan)})
        act_bound = _filter_bound_by_plan(bound, plan)
        if plan.get("allowed_tools") is not None:
            allowed_fc = {item.fc_name for item in act_bound}
            force_names = {name for name in force_names if name in allowed_fc}
        steps = _as_string_list(plan.get("steps"))
        if steps:
            # 进度由运行时根据真实工具调用推进，不再向模型暴露进度工具。
            await _emit_plan_step(
                plan, 0, "running", f"准备执行：{steps[0]}", emit
            )
        if emit:
            await emit(
                "agent_phase",
                {
                    "phase": "acting",
                    "message": "计划已生成，开始执行",
                    "totalSteps": len(_as_string_list(plan.get("steps"))),
                },
            )
    elif emit:
        await emit(
            "agent_phase",
            {"phase": "acting", "message": "已完成任务分析，开始处理"},
        )

    tools = [item.schema() for item in act_bound] if act_bound else None
    force_tool_choice: str | dict | None = "auto" if tools else None
    if force_names:
        if len(force_names) == 1:
            only = next(iter(force_names))
            force_tool_choice = {"type": "function", "function": {"name": only}}
        else:
            force_tool_choice = "required"

    attempts = 2 if engineering_mode and agent.model.verify_enabled else 1
    for attempt in range(attempts):
        artifact_start = len(artifacts)
        trace_start = len(trace)
        answer, rounds = await _act_loop(
            llm_config=llm_config,
            agent=agent,
            messages=messages,
            tools=tools,
            bound=act_bound,
            force_names=force_names,
            force_tool_choice=force_tool_choice,
            model=model,
            usage=usage,
            emit=emit,
            stop=stop,
            trace=trace,
            artifacts=artifacts,
            called=called,
            rounds=rounds,
            narration_parts=narration_parts,
            plan=plan,
        )
        if not (engineering_mode and agent.model.verify_enabled):
            break
        if emit:
            await emit(
                "agent_phase",
                {"phase": "verifying", "message": "正在核对结果与产物"},
            )
        pruned = 0
        if plan.get("artifact_policy") == "required":
            expected = max(1, int(plan.get("artifact_count") or 1))
            if len(artifacts) > expected:
                pruned = len(artifacts) - expected
                artifacts = artifacts[-expected:]
        verification = _verify_engineering(plan, answer, trace, artifacts, task_text)
        if pruned:
            verification.setdefault("warnings", []).append(
                f"模型重复生成了 {pruned} 个多余产物，已只保留最新 {len(artifacts)} 个用于交付"
            )
        verification["attempt"] = attempt + 1
        if emit:
            await emit("verification", verification)
        if verification["ok"]:
            break
        if attempt >= attempts - 1:
            detail = "；".join(verification.get("errors") or ["未知原因"])
            raise AgentRunError(
                f"确定性验收未通过：{detail}", code="AGENT_VERIFY_FAILED"
            )
        # 失败轮次的产物和轨迹不并入最终交付，避免修复成功后重复挂出旧文件
        del artifacts[artifact_start:]
        del trace[trace_start:]
        messages.append({"role": "assistant", "content": answer})
        messages.append({"role": "user", "content": _repair_prompt(verification)})

    if agent.output.schema_ is not None:
        try:
            data = _coerce_json_text(answer)
            problems = _validate_schema(data, agent.output.schema_)
            if problems:
                raise ValueError("; ".join(problems))
        except (json.JSONDecodeError, ValueError) as exc:
            # 只重试一次：把错误回给模型，要求纯 JSON
            messages.append({"role": "assistant", "content": answer})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "上一次输出不符合要求的 JSON schema："
                        f"{exc}。请只输出符合 schema 的 JSON，不要解释、不要代码块。"
                    ),
                }
            )
            retry = await _stream_round(
                llm_config,
                messages,
                tools=None,
                tool_choice=None,
                model=model,
                temperature=agent.model.temperature,
                max_tokens=agent.model.max_tokens,
                usage=usage,
                emit=emit,
                stop=stop,
            )
            answer = retry.text
            try:
                data = _coerce_json_text(answer)
                problems = _validate_schema(data, agent.output.schema_)
                if problems:
                    raise ValueError("; ".join(problems))
            except (json.JSONDecodeError, ValueError) as exc2:
                raise AgentRunError(
                    f"输出不符合 JSON schema: {exc2}", code="AGENT_OUTPUT_INVALID"
                ) from exc2
        if not isinstance(data, dict):
            raise AgentRunError("输出 schema 要求 JSON 对象", code="AGENT_OUTPUT_INVALID")
        outputs = data
        text = data.get("text") if isinstance(data.get("text"), str) else answer
    else:
        outputs = {"text": answer}
        text = answer

    if emit:
        await emit(
            "agent_phase",
            {"phase": "done", "message": "已整理好回答"},
        )
    return AgentRunResult(
        agent_id=agent.id,
        outputs=outputs,
        text=text,
        narration="\n\n".join(narration_parts).strip(),
        plan=plan,
        verification=verification,
        tokens=usage.tokens,
        cost=round(usage.cost, 6),
        steps=usage.steps,
        model=model,
        tool_calls=trace,
        knowledge_calls=knowledge_calls,
        artifacts=artifacts,
    )
