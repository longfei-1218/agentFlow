# AgentFlow 自用 Agent / Flow 配置建议

> 整理日期：2026-11-29
> 面向目标：**求职** + **学习前后端 / Agent 技术**
> 依据：当前仓库真实能力（v2 画布只有 6 类节点，Agent 层很强，Flow 层偏编排）

---

## 0. 先明确平台边界（决定推荐形态）

- 画布只有 6 类节点：`start / agent / condition / loop / human / end`。
- 提示词、模型、工具、MCP、知识库、文件、Skill **全部收进 Agent 资源里**，画布上没有独立的 LLM / 工具 / 知识节点。
- 条件分支是真执行（白名单 AST：`{{a}} >= 0.75` 可以，函数调用不行），condition 必须连 `true` 和 `false` 两条边。
- loop 支持 `body` 回边 + `exitCondition`，`maxRounds` 1–32；**不支持并行 fan-out**，没有定时触发和 webhook。
- `human` 节点是**审批 / 暂停**，只给出 `approved` 布尔值，**不能用来收自由文本答案**——面试问答请用 Agent 直聊。
- 知识检索是 BM25 + MMR，不是向量库；文档解析支持 PDF / DOCX / MD / TXT，**不支持 HTML**。
- 当前库现状：已有「求职 Agent」「工程化验收 Agent」，2 个 Skill（`career-ops`、`interview-coach`），2 个工具（`read_public_repo`、`write_resume_docx`），**0 条 Flow、0 个 MCP、0 个知识库**。

结论：你的玩法应该是 **“重 Agent、轻 Flow”** ——把能力配在 Agent 里，用 Flow 做 2–4 步的串联、评分分支和迭代。

---

## 1. 推荐配置的 Agent（6 个）

| 编号 | Agent | 用途 | 关键配置 | 状态 |
|---|---|---|---|---|
| A1 | **求职 Agent（已有）** | 岗位筛选、JD 匹配、简历定制、投递跟踪 | 补挂 `career-ops` Skill（当前只挂了 `interview-coach`）；保留 `read_public_repo` + `write_resume_docx`；保持 `planEnabled/verifyEnabled=true` | 微调即可 |
| A2 | **JD 解析与评分 Agent** | 把 JD 拆成硬要求/加分项，输出可比较的分数 | 输出 JSON Schema：`{"score": number, "must_haves": [], "gaps": [], "keywords": []}`；温度调低；资源挂 `@file[jd]` 或 `@mcp[parse_document]` | 新建 |
| A3 | **简历定制 Agent** | 按 JD 重写简历并生成 docx | 资源挂你的真实简历文件 + `@tool[write_resume_docx]`；prompt 明确“不得编造经历，只能重组真实事实”；输出 docx 产物 | 新建 |
| A4 | **面试教练 Agent** | 预测问题、模拟追问、生成面试复盘报告 | 挂 `interview-coach` Skill；先到 `/tools` 页面把 `render_interview_repo` 从内置工具注册进来；输出 HTML 报告 | 新建 |
| A5 | **开源项目导读 Agent** | 学 React / FastAPI / LangGraph 的真实源码 | 挂 `read_public_repo`；prompt 固定输出三段：“架构分层 → 关键文件 → 建议阅读顺序”；可指定仓库/分支 | 新建 |
| A6 | **Agent 技术拆解 Agent** | 搞懂 Function Calling、plan/verify、SSE、checkpointer、LangGraph 状态机 | 挂新知识库（上传 md/txt/PDF 笔记）+ 可挂 `read_public_repo` 对照源码；要求“先给概念，再给本仓库对应文件与行号” | 新建 |

> A2 的 **JSON 输出是 Flow 分支的前提**：condition 表达式读的是 `{{节点ID.output.score}}`，所以 A2 必须稳定输出数字，不能只在自然语言里写“匹配度 80%”。

---

## 2. 推荐配置的 Flow（4 条）

### F1 投递前质检流水线（最值得先做）

```
start(resume, jd, role)
  → A2 JD评分
  → condition: {{jd_1.output.score}} >= 0.75
      true  → A3 简历定制 → loop(≤3轮, 回边到A2, exit: score>=0.85) → human(确认投递内容) → end
      false → A4 面试準備/补缺口建议 → end
```

配置要点：

- A2 的 `inputMap` 把 `{{start.jd}}` 传进去；A3 的 `inputMap` 把 `{{start.resume}}` 和 `{{jd_1.output.must_haves}}` 传进去。
- loop 节点 `body` 出口回指 A2，`done` 出口接 human；`exitCondition` 用 `{{jd_1.output.score}} >= 0.85`。
- condition 的 `false` 边一定要连，否则校验不通过。
- human 只能让你点“确认/取消”，不能现场改简历文字；要改就回到 A3 再跑一轮。

### F2 面试弹药包生成

```
start(jd, resume) → A2 JD评分 → A4 面试教练 → end(outputs: interview_1.output.text)
```

- A4 调 `render_interview_repo` 生成 HTML 报告，落盘到 `data/artifacts/users/<owner>/`。
- 注意：Flow 运行的产物**目前不会自动出现在聊天下载卡片**，要去 `/api/artifacts` 或产物页面看；想让它直接出卡片需要小改 `graph_runner.py` 的 agent 节点。

### F3 源码学习闭环

```
start(repo, topic) → A5 开源项目导读 → A6 技术拆解 → end
```

- 这是你边学前端/Agent 边攒笔记的主线。把 `repo` 设为 `facebook/react`、`fastapi/fastapi`、`langchain-ai/langgraph`，`topic` 填“Fiber 调度”“依赖注入”“条件边实现”。
- 想迭代理解，可在 A6 后加 condition + loop 回边到 A5，最多 3 轮。

### F4 每周学习复盘（手动触发）

```
start(notes) → A6 技术拆解 → end(输出 markdown 复盘提纲)
```

- 平台没有定时触发，所以这是“你贴笔记 → 它整理”的手动流程。
- 复盘结果先留在对话里；要落盘可让 A6 调 `write_resume_docx` 之外的写文件工具（当前没有通用 md 落盘工具，需要小改）。

---

## 3. 落地顺序

| 阶段 | 做什么 | 验收 |
|---|---|---|
| P0 | 给「求职 Agent」补挂 `career-ops`；新建 A2、A3；搭 F1 | 跑一次 F1，看 condition 是否按分数分支、loop 是否退出、human 能否暂停后续跑、docx 是否生成 |
| P1 | 注册 `render_interview_repo`；注册 `parse-document` MCP 并设 `AGENTFLOW_DOC_ROOTS`；搭 F2 | HTML 面试报告能打开；JD/简历 PDF 能被解析 |
| P2 | 建 Agent 技术知识库（md/txt/PDF）；新建 A5、A6；搭 F3、F4 | 提问时 `@kb[...]` 能检索到笔记；A5 能读出指定仓库源码 |

---

## 4. 最容易踩的坑

1. **condition 读不到分数**：A2 没输出 JSON Schema，`{{jd_1.output.score}}` 解析失败 → 报 `CONDITION_INVALID`。
2. **human 当输入框用**：它只返回 approved 布尔，不能收面试答案；面试模拟请用 Agent 直聊。
3. **想.canvas 上放知识库节点**：v2 没有，知识库只能挂在 Agent 资源里用 `@kb[...]` 引用。
4. **HTML 资料直接传知识库**：解析不支持，先把 `learning/*.html` 转成 md/txt。
5. **并行 fan-out**：不支持，别画“同时调用两个 Agent 再合并”。
6. **定时抓岗位**：没有定时/webhook 节点，只能手动运行。
7. **Flow 产物不显示在聊天卡片**：当前是已知小缺口，产物文件本身在。

---

## 5. 一句话建议

先把 **A2（评分）+ A3（简历 docx）+ F1（带阈值分支和迭代的投递质检）** 做出来——它同时练到你的求职主线和 Agent 编排核心（变量映射、JSON 输出、条件边、循环、人工审批），是这套平台最能体现价值的一条流程。
