# agentFlow · AgentFlow Studio

多用户 Web 端 Agent 编排平台。每个账号拥有自己的 Agent 库、Flow、运行记录、工具 / MCP / 知识库和 LLM Key；Flow v2 只用六类编排节点引用 Agent，运行过程通过 SSE 实时展示 token、工具调用、审批与指标。

当前状态：**Flow v2 + 前端切换 + 步骤 5 收尾已完成**。后端 140 条测试通过，前端 `tsc --noEmit` 与 `vite build` 通过，真实 DeepSeek 网关已跑通单 Agent、知识库 Agent、零变量 Agent、两 Agent 串联，以及 plan/verify 工程化执行与无 `history` 变量的多轮记忆；项目学习 Agent 已用真实 run 端到端产出 HTML 诊断报告，并验证代码驱动的步骤进度、运行中补充排队、任务停止与清空队列。

---

## 目录

```text
agentflow-backend/    FastAPI + SQLite + LangGraph
agentflow-frontend/   React + TypeScript + Vite + React Flow
PACKAGING.md          依赖锁定、打包产物与部署方式
docs/
  public-deployment-plan.md   公网部署（域名/备案/Nginx/预算）
  agent-refactor-plan.md    v2 最终实施记录与边界
  acceptance.md             v2 验收命令与检查表
  tool-mcp-extension-guide.md  新增工具 / MCP 与环境变量配置流程
  resource-package-architecture.md  资源包目录、导入验证与多人化边界
```

---

## 核心口径

- **账号与租户**：手机号 + 密码注册/登录；密码 8–128 位且必须同时包含字母、数字和符号；HttpOnly 会话 Cookie；登录后可修改密码并吊销其他旧会话；所有业务表带 `owner_id`，跨账号访问统一 404。Agent / Flow / Run / 会话 / 版本 / 工具 / MCP / 知识库默认私有，不先做分享或公开只读。
- **LLM Key 按用户**：项目级 `LLM_API_KEY` 已移除；每个账号在自己的「模型设置」里配置，Key 加密后存该用户自己的 `settings` 行，未配置时运行会被 409 拦下。
- **Agent 是账号内可复用资源**：`AgentCreate {name, description, variables, prompt{system,template}, resources, model, output}`。流程节点只存 `agentId`；运行使用「当前保存的版本」，发布只负责生成不可变快照与版本绑定。
- **Agent 文档与 Skill 资源**：资源类型扩展为 `tool / mcp / knowledge / file / skill`。文档支持 PDF、Word（.docx / .doc）、Markdown、TXT，上传后抽取文本，按 owner 存库；提示词用 `@file[别名]` 注入。Skill 支持单个 SKILL.md 或包含 SKILL.md 的 zip，zip 只读文本、不执行脚本；提示词用 `@skill[别名]` 注入。公共 Skill 对所有账号只读可见、可挂载、可运行，只有创建者能编辑或删除。
- **Agent 可以零变量**：`variables=[]` 合法。新建 Agent 默认零变量；Agent 直聊时用户消息会追加到模板末尾，不会静默丢弃。_这是步骤 5 前取消的限制。_
- **Flow v2 只有六类节点**：`start / agent / condition / loop / human / end`。`dslVersion=2`；旧 DSL 在 update / publish / validate / run 四个入口返回 `422 FLOW_DSL_LEGACY`。

- **Agent 直聊历史默认注入**：不要求 Agent 声明 `history` 变量；每轮自动带入最近 6 轮 / 3000 字，有 `history` 变量时仍走模板注入，避免重复。
- **Agent 工程化执行（可选）**：`model.planEnabled` 先出结构化计划，`model.verifyEnabled` 在执行后做确定性验收（必含项、产物存在性、DOCX 正文可解析、工具全失败、计划允许的工具集、产物策略与数量）；计划里的 `allowed_tools` 会真正过滤 Act 阶段工具，空数组表示禁止调用工具，`artifact_policy=none` 时禁止落盘。验收不通过会把错误回给模型自动修复一轮，失败轮次的产物不并入最终交付。计划 JSON 两次解析失败会退回确定性兜底计划。计划和验收结果写入 run outputs 的 `_plan` / `_verification`，过程文本写入 `_narration`，避免终态只保留最后一段。
- **对话执行过程可视化**：Agent 计划额外产出与 `steps` 等长的 `step_tools`（该步主要使用的工具，纯思考/归纳步骤留空）。运行时 `_act_loop` 按真实的工具调用推进步骤：调用前把对应步骤置为 `running`，调用成功置 `completed`，工具报错置 `failed`；最终回答时只把没有工具要求或工具确实已执行的剩余步骤收尾，计划里要求工具但从未执行的步骤保留为 `failed`。模型不接触任何“进度上报工具”，进度是代码事实而不是模型自述。Agent 运行时发出 `agent_phase`（thinking / planning / acting / verifying / done）、`plan`（含每步初始状态）、`plan_step`（步骤状态与说明）、`tool_call` / `tool_result`、`verification` 事件；前端 `AgentRunProcess` 把这些事件渲染为可折叠过程卡：运行时显示当前动作、步骤清单、完成计数和工具调用，结束后自动收起；历史会话从 `run.outputs` 还原 `ChatMessage.process`，同样可展开复核。
- **对话同会话串行 + 运行中补充队列**：`POST /chat/conversations/{id}/turns` 先取得会话级锁。会话没有活跃 run 时直接创建新一轮；已有 pending / running / waiting_human 的 run 时不再返回 409，而是把消息写入 `chat_queue`（每会话最多 5 条 pending），当前 run 落终态后由执行器回调自动串行派发下一条。前端运行中输入框保持可编辑，发送按钮变为「排队」，消息立即显示「排队中」；服务端 `conversation_messages` 会把 pending 队列合并成 `status=queued` 的用户消息，刷新页面也不丢。排队是“本轮结束后的下一轮”，不会注入正在执行的 LLM 上下文。
- **停止与取消**：聊天页运行中显示「停止」。`POST /chat/conversations/{id}/cancel` 先取消该会话全部 pending 队列，再对当前 run 发协作式取消令牌；1.2 秒内没退栈就强制取消协程，并由 API 兜底写 `cancelled` 终态。正在执行的单次工具调用无法瞬时打断，会等它返回或协程被取消。服务启动时把上一个进程遗留的非终态 run 落 `failed`，并恢复 pending 队列。
- **发送限流与防抖**：前端 300ms 重入防抖 + `sendLockRef`；后端按用户维度做令牌桶，容量 8、每分钟补 12 条，超出返回 `429 CHAT_RATE_LIMITED` 与 `Retry-After`。限流在入队前执行，排队消息也占额度。当前令牌桶是单进程内存实现，多 worker 需换 Redis 共享计数；会话锁同理仍是单进程内存锁。
- **R6.0 版本管理**：草稿层（`agents` / `flows`）可编辑；发布层（`agent_versions` / `flow_versions`）只追加、不可变。发布时记录配置指纹、工具/MCP/知识库指纹、启动时固定的代码 commit，并绑定各 Agent 节点的发布版本。发布不检查内容是否有改动（同配置可再发一版）；版本名必填、说明可留空。自动保存不产生版本；Flow 首次发布从 v1 → v2。
  - **运行口径**：始终使用当前保存的草稿；`runs.manifest_json` 同时记录发布指针与当前指纹，两者不一致时 `version_mode=draft`，评测默认只认 `published`。
  - **回滚口径**：把发布指针指回历史版本 + 该版本快照写回草稿，不新增版本、不删除历史、不改任何 Agent 版本号；后续发布按 `MAX(version)+1` 继续。
  - **升级兼容**：后端启动时对存量 Agent / v2 Flow 登记一次基线 v1（`note=基线导入`），只跑一次。
  - **暂不做**：版本 diff（本期先提供每个版本的完整配置快照）。
- **R6 质量评价**：单次 run 先算结果 / 轨迹 / 资源 / 系统四组共 14 个确定性指标（总权重 100），再按证据归因到 `flow / agent / resource / runtime / model`；硬失败直接判 F。每次评测把压缩后的结构化 trace（节点、工具、资源指纹、产物、plan、verification、timeline）和版本清单写入 `eval_results`，版本对比按 `targetVersion + versionMode + configHash` 分组。入口 `/eval`；点记录「详情」会以独立弹窗打开评测详情，默认进入「结构化 Trace」，顶部展示轨迹组 6 项指标（完整度 / 工具正确率 / 步骤效率 / 计划遵循 / 循环风险 / 时延），下方是过程事件时间线；按 Esc、点遮罩或右上角关闭。设计口径与限制见 `docs/quality-evaluation-design.md`。
- **项目学习 Agent**：`scripts/create_project_learning_agent.py` 幂等创建「项目学习 Agent」，挂载 `search_interview_experiences`、`inspect_local_project`、`read_public_repo`、`render_learning_report`。面经工具分别解析牛客站内搜索与 360 搜索里的小红书公开卡片，返回原始 URL 和“搜索摘要”标注；项目工具只读、限制在 `AGENTFLOW_PROJECT_ROOTS` 内并跳过密钥/数据/构建产物；报告工具只收结构化字段，负责 HTML 模板、转义和响应式/打印样式。工具定义在 `resources/builtin_tools/<name>/{manifest.json,tool.py}`，测试见 `tests/test_project_learning.py`。
- **Agent 节点显式映射**：`{agentId, inputMap}`；`inputMap` 支持 `{{start.x}}`、`{{<nodeId>.output.field}}`、`{{<nodeId>.text}}`、`{{nodes.<nodeId>.output.field}}`。必填变量未映射会在运行前被 `FLOW_INVALID` 拦截并定位到节点。
- **对话历史按作用域隔离**：`agentId + flowId + nodeId`；Agent 库直聊只有 `agentId`。每轮创建一条 `targetType=agent` 的 run。
- **Run 统一目标**：`runs.targetType=flow|agent` + `targetId`；运行历史、回放、统计都按目标展示。
- **旧 DSL 不迁移、不做前后兼容**：旧流程只用于回放；不备份、不自动迁移。

---

## 环境与启动

要求 **Python 3.12.10**、**Node 22.23.2 / npm 10.9.8**（版本分别锁在 `.python-version`、`.nvmrc`），后端 8000、前端 5173。依赖与打包口径见 `PACKAGING.md`。

首次准备：

```powershell
cd agentflow-backend
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt

cd ..\agentflow-frontend
npm install
```

两个终端：

```powershell
cd agentflow-backend
.venv\Scripts\python.exe -m uvicorn app.main:app --reload --reload-dir app --port 8000
```

```powershell
cd agentflow-frontend
npm run dev
```

健康检查：`GET http://localhost:8000/api/health` → `{"status":"ok","version":"1.1"}`。

> 不要在已有 `.venv` 上重跑 `python -m venv`，否则会把解释器换掉但保留旧依赖，典型报错 `ImportError: cannot import name 'Self' from 'typing'`。需要换版本时先删除 `.venv` 再重建。

---

## 页面

| 路由 | 用途 |
|---|---|
| `/login` `/register` | 手机号注册 / 登录；登录后进入自己的工作台 |
| `/agents` | Agent 库：新建、编辑、对话、删除；卡片显示变量数与资源徽标 |
| `/agents/:id` | Agent 编辑器：变量、system/template、资源导入、模型、输出契约 |
| `/agents/:id/chat` | Agent 直聊或流程节点作用域对话；支持 `?flowId=&nodeId=` |
| `/flows` | Flow 列表：新建、复制、删除、导入导出 |
| `/flows/:id` | Flow v2 画布：六类节点、Agent 下拉与 inputMap、运行输入 |
| `/versions` | 版本管理：Agent / 流程切换、版本时间线、配置快照、指纹与 commit、按版本回滚 |
| `/runs` | 运行历史：按 Flow / Agent 目标筛选 |
| `/runs/:id` | 回放：事件时序、节点耗时、审批卡 |
| `/tools` `/mcp` `/knowledge` `/skills` `/eval` | 工具、MCP、知识库、Skill 管理、评测页 |

模型设置：右上角填 Base URL / 默认模型 / API Key，只作用于当前账号；Key 加密后存库并只回脱敏预览，不再读取 `.env` 的 `LLM_API_KEY`。未配置时运行 Agent 流程会返回 409 `LLM_NOT_CONFIGURED`。本地加密密钥默认在 `agentflow-backend/data/.secret.key`（已被 Git 忽略），备份数据库时不要把这个密钥一起对外分发；生产环境可用 `LLM_ENCRYPTION_KEY` 环境变量替代。

---

## API 速览

**Auth**

- `POST /api/auth/register`、`POST /api/auth/login`、`POST /api/auth/logout`
- `POST /api/auth/change-password`：校验当前密码和新密码策略，成功后吊销所有旧会话并给当前浏览器换发新 Cookie
- `GET /api/auth/me`
- 业务 API 未登录统一 `401`；跨账号私有资源统一 `404`；公共 Skill 越权编辑返回 `403`

**Agent**

- `GET/POST /api/agents`
- `GET/PUT/DELETE /api/agents/{id}`
- `POST /api/agents/validate`、`POST /api/agents/{id}/validate`
- `POST /api/agents/{id}/run`（同步调试）、`POST /api/agents/{id}/runs`（202 + SSE）
- `POST /api/agents/{id}/publish`（body `{name, note?}`；版本名必填，快照 + 指纹 + commit）
- `GET /api/agents/{id}/versions`、`GET .../versions/{version}`、`GET .../publish-state`
- `POST /api/agents/{id}/rollback`：发布指针回退，不产生新版本

**Agent 文件 / Skill**

- `GET/POST /api/files`：上传后返回文件元数据（不返回全文）；`DELETE /api/files/{id}` 仅 owner
- `GET/POST /api/skills`：列表包含自己的私有 Skill 和所有公共 Skill
- `GET /api/skills/{id}`：返回 Skill 详情与说明正文；公共 Skill 所有账号可读
- `PUT /api/skills/{id}`：仅创建者可改名称、描述、正文和公共/私有可见性；其他账号返回 403
- `DELETE /api/skills/{id}`：仅创建者
- `GET /api/resources`：overview 额外返回 `files` / `skills`

**Flow**

- `GET/POST /api/flows`、`GET/PUT/DELETE /api/flows/{id}`
- `POST /api/flows/{id}/validate`、`publish`、`run`
- `POST /api/flows/{id}/publish`：body `{name, note?}`，快照 + 绑定各节点 Agent 发布版本 + 工具指纹 + commit
- `GET /api/flows/{id}/versions`、`GET .../versions/{version}`、`GET .../publish-state`
- `POST /api/flows/{id}/rollback`：指针回退，不动 Agent 版本
- `GET /api/versions`：版本管理页资源列表；`GET /api/versions/{kind}/{id}/{version}`
- `GET /api/node-types`：只返回六类节点 Schema

**Chat**

- `POST/GET /api/chat/conversations`
- `GET/DELETE /api/chat/conversations/{id}`
- `POST /api/chat/conversations/{id}/turns`：202；空闲时返回 `{runId}`，运行中返回 `{queued:true, queueId, queuePosition, activeRunId}`；超限返回 429 `CHAT_RATE_LIMITED`
- `POST /api/chat/conversations/{id}/cancel`：停止当前 run 并清空 pending 队列，返回 `{status, cancelled, runId, clearedQueue}`

**Run**

- `GET /api/runs?target_type=&target_id=&flow_id=&agent_id=`
- `GET /api/runs/{id}`、`GET /api/runs/{id}/stats`、`GET /api/runs/{id}/events`
- `POST /api/runs/{id}/cancel`、`POST /api/runs/{id}/resume`

**Eval**

- `GET /api/eval/rubric`：指标定义、权重、门禁、评级带与归因维度
- `POST /api/eval/runs/{run_id}`：评测单次 run，body `{persist: true}`；未结束的 run 返回 409
- `GET /api/eval/runs/{run_id}`、`GET /api/eval/runs/{run_id}/trace`
- `GET /api/eval/results?target_type=&target_id=&grade=&limit=`
- `GET /api/eval/summary`、`GET /api/eval/versions/{target_type}/{target_id}`

---

## 验证

```powershell
cd agentflow-backend
.venv\Scripts\python.exe -m pytest
# 期望 97 passed

cd ..\agentflow-frontend
node node_modules\typescript\bin\tsc --noEmit
node node_modules\vite\bin\vite.js build
```

真实网关冒烟：

```powershell
cd agentflow-backend
.venv\Scripts\python.exe scripts\seed_v2_demo.py --smoke
```

详细验收命令、浏览器检查表和已知限制见 `docs/acceptance.md`。

---

## 已知限制

- 当前是手机号 + 密码账号，没有短信验证码、找回密码和登录失败锁定；登录后可修改密码，但忘记密码仍需后续接入短信服务或人工重置。公网发布前需要补短信服务与限流。
- 会话 Cookie 的 CSRF 依赖 `SameSite=Lax`；生产 HTTPS 必须设置 `AUTH_COOKIE_SECURE=true`。
- `inputMap` 只校验路径可解析，不限制只能引用直接上游。
- Agent 资源逐条添加，MCP 工具靠探测勾选，没有批量导入。
- 文档上传单文件上限 20 MB，抽取后最多保留 60k 字符；扫描版 PDF 需要先 OCR。公共 Skill 只共享说明文本，不执行 zip 内的脚本。
- 运行历史不支持按名称搜索。
- Agent 运行使用当前保存的配置；发布版本只用于快照与质量归因，本期不做版本 diff。
- 旧 DSL 只读回放，不支持编辑、发布、校验或运行。
- Flow v2 暂不支持并行扇出；分支用 condition 的 true/false 互斥边。
- 对话历史是近 6 轮 / 3000 字硬截断，不做摘要或向量记忆。
