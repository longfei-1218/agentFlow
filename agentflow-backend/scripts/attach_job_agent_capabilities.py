"""给「求职 Agent」挂载公开仓库读取与简历 DOCX 生成能力。

可重复执行：已存在的内置工具会复用，Agent 资源按 alias 去重。
用法：
    .venv\\Scripts\\python.exe scripts\\attach_job_agent_capabilities.py
"""
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import db
from app.models.agent import (
    AgentCreate,
    AgentModelConfig,
    AgentPrompt,
    AgentResource,
)
from app.models.tool import ToolCreate
from app.services import agent_repo, tenancy, tool_repo

OWNER_ID = os.environ.get("AGENTFLOW_OWNER_ID", "usr_4bab987574f2")
AGENT_ID = os.environ.get("AGENTFLOW_AGENT_ID", "agent_493a3d48d0df")

TOOLS = [
    ToolCreate(
        name="read_public_repo",
        kind="builtin",
        builtin="read_public_repo",
        description="读取公开 GitHub 仓库：列目录、递归文件树、读文本文件内容；不需要 clone",
        risk="medium",
        timeout_ms=60000,
        retries=0,
        idempotency="key",
        idempotency_ttl_s=300,
    ),
    ToolCreate(
        name="write_resume_docx",
        kind="builtin",
        builtin="write_resume_docx",
        description="把修改后的完整简历正文保存为可下载的 Word(.docx) 产物",
        risk="low",
        timeout_ms=30000,
        retries=0,
        idempotency="none",
    ),
]

RESOURCE_ALIASES = {
    "read_public_repo": "github",
    "write_resume_docx": "resume_docx",
}

CAPABILITY_TEXT = (
    "\n\n【工具能力】\n"
    "1. 当用户给出 GitHub 仓库链接、或需要核实仓库里的真实代码/README/目录结构时，"
    "必须先调用 read_public_repo 读取真实文件，不要凭仓库名猜测内容。"
    "需要多个文件时先列目录/递归树，再按需读取关键文件；引用时说明文件路径。\n"
    "2. 当用户要求修改简历并需要文件产物时，先基于 @file 中的真实简历事实生成完整修订稿，"
    "再调用 write_resume_docx 保存为 Word(.docx)。content 必须是完整简历正文（Markdown 标题/要点），"
    "不得用省略号省略经历；filename 用「姓名_岗位_简历」。工具会返回 downloadUrl，"
    "最终回答里说明已生成的文件名，并提示用户点击下载卡片。\n"
    "3. 不允许编造仓库内容、简历事实、学历或项目经历；无法读取时明确说明原因。"
)


async def ensure_tool(spec: ToolCreate) -> str:
    existing = await tool_repo.list_tools()
    for tool in existing:
        if tool.name == spec.name and tool.builtin == spec.builtin:
            return tool.id
    created = await tool_repo.create_tool(spec)
    print(f"created tool {created.name}: {created.id}")
    return created.id


async def main() -> None:
    await db.connect()
    owner_token = tenancy.set_current_owner(OWNER_ID)
    try:
        tool_ids = {spec.name: await ensure_tool(spec) for spec in TOOLS}
        agent = await agent_repo.get_agent(AGENT_ID, owner_id=OWNER_ID)

        resources = list(agent.resources)
        for name, tool_id in tool_ids.items():
            alias = RESOURCE_ALIASES[name]
            if any(item.kind == "tool" and item.id == tool_id for item in resources):
                continue
            resources.append(AgentResource(kind="tool", id=tool_id, alias=alias))
            print(f"attach {name} as @tool[{alias}]")

        system = agent.prompt.system
        if "read_public_repo" not in system:
            system = system.rstrip() + CAPABILITY_TEXT
        template = agent.prompt.template
        if "write_resume_docx" not in template:
            template = template.rstrip() + (
                "\n\n需要核实公开仓库时调用 read_public_repo；"
                "需要生成可下载的简历文件时调用 write_resume_docx。"
            )

        payload = AgentCreate(
            name=agent.name,
            description=agent.description,
            variables=agent.variables,
            prompt=AgentPrompt(system=system, template=template),
            resources=resources,
            model=AgentModelConfig(
                name=agent.model.name,
                temperature=agent.model.temperature,
                max_tokens=max(agent.model.max_tokens, 8192),
                max_tool_rounds=max(agent.model.max_tool_rounds, 10),
            ),
            output=agent.output,
        )
        updated = await agent_repo.update_agent(AGENT_ID, payload, owner_id=OWNER_ID)
        print(
            f"updated agent {updated.id}: resources={len(updated.resources)}, "
            f"maxToolRounds={updated.model.max_tool_rounds}, maxTokens={updated.model.max_tokens}"
        )
        for item in updated.resources:
            print(f"  - {item.kind} {item.alias} {item.id}")
    finally:
        tenancy.reset_current_owner(owner_token)
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
