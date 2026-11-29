# 质量评价体系（R6）

> 目标：每次运行都能回答三个问题——结果是否成立、轨迹是否健康、出问题该找谁；同时把本次运行用了哪一版配置、哪些资源、哪段代码写成可比较的结构化 trace。

## 1. 设计边界

- 只做**确定性评测**：所有指标来自 run 状态、事件、产物文件、manifest，不依赖模型自评。
- 单次 run 先算指标，再按证据做归因；同一 run 可重复评测，查询取最新一条。
- 评测只读取已落库事件，不重跑 Agent；避免评测本身产生额外 token。
- Flow 与 Agent 共用一套指标，差异只在“有没有 verification / plan / Agent 发布版本”。

## 2. 指标与权重

总分 100，四组共 14 个指标，分为结果、轨迹、资源、系统四组。

| 指标 | 分组 | 权重 | 判定方式 | 硬门禁 |
|---|---|---:|---|---|
| `result.task_success` | 结果 | 15 | run 终态 succeeded 且最终输出非空 | 是 |
| `result.answer_quality` | 结果 | 10 | 最终回答 ≥20 字满分；为空 0 | 否 |
| `result.artifact_quality` | 结果 | 10 | required：产物存在且正文可读、数量符合计划；optional：无产物或可读；none：出现产物直接 0 | 是（required 缺失） |
| `result.verification` | 结果 | 10 | Agent 的 `_verification.ok`；Flow 无 verify 时按成功终态 | 是 |
| `trajectory.completeness` | 轨迹 | 7 | run_started 0.4 + 终态 0.3 + 节点完成 0.3 | 否 |
| `trajectory.tool_accuracy` | 轨迹 | 7 | 工具成功数 / 调用数；无调用记 1 | 否 |
| `trajectory.step_efficiency` | 轨迹 | 5 | `1 - steps / 上限`；Agent 上限取 `maxToolRounds`，Flow 取 25 | 否 |
| `trajectory.plan_adherence` | 轨迹 | 7 | 开 plan 必须有计划；计划工具越界直接 0 | 否 |
| `trajectory.loop_risk` | 轨迹 | 2 | 同工具同参数重复调用比例 + 节点重复进入 | 否 |
| `trajectory.latency` | 轨迹 | 2 | ≤60s 满分，≤180s 0.7，≤300s 0.4，超时 0 | 否 |
| `resource.health` | 资源 | 8 | manifest 资源 missing 每个 -0.3；工具失败率按 0.7 折算 | 否 |
| `resource.coverage` | 资源 | 7 | 计划允许的工具中被使用比例；知识库同理；计划禁用工具时记 1 | 否 |
| `system.cost_efficiency` | 系统 | 5 | 成本分段：≤$0.01 满分，≤$0.03 0.8，≤$0.08 0.5；token >30k 再扣 0.2 | 否 |
| `system.reproducibility` | 系统 | 5 | configHash 0.35 + 发布版本 0.15 + code commit 0.2 + 资源指纹 0.15 + published 0.15 | 否 |

分组分 = 组内加权得分 / 组内权重 × 100，便于看出“结果好但轨迹差”。

## 3. 评级与门禁

- 总分 = `Σ(指标得分 × 权重)`。
- A ≥ 90，B ≥ 80，C ≥ 70，D ≥ 60，F < 60。
- `passed = overall >= 70 且无硬失败`。
- 硬失败存在时 grade 直接 F。硬失败码：
  - `RUN_NOT_SUCCESS`：非 succeeded（失败、取消、等待人工均算）。
  - `VERIFICATION_FAILED`：验收节点 `ok=false`。
  - `REQUIRED_ARTIFACT_INVALID`：计划要求产物但实际缺失或不可读。
  - `EMPTY_ANSWER`：最终输出为空。

注意：`result.task_success` 与 `result.verification` 的定义有重叠，但硬失败只取一次，避免同一原因重复降级；指标分仍会分别扣。

## 4. 归因

输出 `primaryDimension / primaryLabel / confidence / dimensions / signals`。

| 维度 | 触发信号 |
|---|---|
| `flow` | `FLOW_VAR_UNBOUND`、`FLOW_VAR_INVALID`、`FLOW_INPUT_MISSING`、`GRAPH_RECURSION_LIMIT`、`CONDITION_INVALID`、非 Agent 节点失败 |
| `agent` | `AGENT_VERIFY_FAILED`、`AGENT_OUTPUT_INVALID`、`AGENT_EMPTY_ANSWER`、计划缺失/越界/必含项错误、步骤接近上限、重复调用、产物数量超出计划 |
| `resource` | 工具失败、资源 missing、知识库零命中、产物缺失/不可读、计划允许但从未调用 |
| `model` | `LLM_*`（`LLM_NOT_CONFIGURED` 除外） |
| `runtime` | `RUN_CANCELLED`、`LLM_NOT_CONFIGURED`、长时间未终态、manifest 缺 configHash / commit |

置信度公式：主维度信号严重度之和 / 全部参与竞争信号的严重度之和。注意它是“证据占比”，不是概率。

归因降噪规则：

- 成功且只有 `TOOL_FAILED`（低严重度）、`TOOL_NOT_USED`、`COST_HIGH` 时，主因记 `none`，保留 signals 但不夸大。
- 运行失败时，`TOOL_NOT_USED`、`COST_HIGH` 不参与主因竞争，避免“取消运行”被归因为资源未使用。
- 运行失败时，不生成计划缺失、验收缺失、产物缺失类信号；这些是结果质量问题，不是失败原因。
- 成功但产物数量超出计划、计划缺失、验收缺失，仍会进入主因，因为它们代表可改进的 Agent 行为。

## 5. 结构化 trace

一次 run 的事件数量可能上千条（其中绝大多数是逐 token 事件）。`StructuredTrace` 先压缩再由 API 返回。

顶层字段：

```
schemaVersion / runId / targetType / targetId / status / engine
startedAt / finishedAt / durationMs
input / outputText / outputKeys / error
version / nodes / tools / resources / artifacts
plan / verification / timeline
eventCount / tokenEventCount
```

`version` 是跨版本比较的核心：

```
targetVersion / versionMode / configHash / publishedHash
codeCommit / codeBranch
llm { model, temperature, maxTokens, planEnabled, verifyEnabled, maxToolRounds }
execution { planEnabled, verifyEnabled, maxToolRounds, maxTokens, temperature }
resources { tools / mcp / knowledge / files / skills }（含 fingerprint、missing）
agentRefs（Flow 中每个 Agent 节点的版本与执行配置）
```

事件压缩规则：

- `token` 事件按 `nodeId` 聚合为一条 `assistant_text`，保留 `seq`、`endSeq`、合并后的文本长度、token、成本。
- 其余事件保留 `seq / at / type / category / nodeId / title / summary / status / data`。
- 分类：`lifecycle / llm / tool / knowledge / plan / verification / human / error`。
- 工具参数与结果只保留截断后的摘要，避免 trace 体积不可控。

`nodes / tools / resources / artifacts` 是从事件推导出的聚合视图，用于直接回答“哪个节点慢、哪个工具失败、哪个资源没用上、产物是否可读”。

## 6. 版本对比

同一 `targetType + targetId` 下按 `targetVersion + versionMode + configHash` 分组，不能只按版本号合并：

- 同一版本号在发布后被改草稿，会产生不同 configHash，必须分开比较。
- 每条版本记录包含：runCount、evaluatedCount、avgScore、passRate、grade 分布、主因分布、最新运行时间、代表 run、资源清单。
- 代表 run 优先取“最近一次已评测”的 run，前端可直接打开它的结构化 trace。

## 7. 持久化

表 `eval_results` 只追加，不更新：

```
id / owner_id / run_id
target_type / target_id / target_version / version_mode
config_hash / code_commit / rubric_version
overall_score / grade / passed
hard_failures_json / metrics_json / groups_json
attribution_json / trace_json / created_at
```

索引：`(owner_id, run_id)` 与 `(owner_id, target_type, target_id, created_at DESC)`。

历史问题：`database.py._migrate()` 原先每次启动都 `DROP eval_results`，已删除；`eval_results` 已加入租户表清单。

## 8. API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/eval/rubric` | 指标定义、权重、门禁、评级带、维度 |
| POST | `/api/eval/runs/{run_id}` | 评测单次 run；body `{persist: true}` |
| GET | `/api/eval/runs/{run_id}` | 该 run 最新评测，无则 404 |
| GET | `/api/eval/runs/{run_id}/trace` | 只返回结构化 trace |
| GET | `/api/eval/results` | 最新评测列表；支持 targetType / targetId / grade / limit |
| GET | `/api/eval/summary` | 通过率、均分、grade / 主因 / 分组 / 硬失败分布 |
| GET | `/api/eval/versions/{target_type}/{target_id}` | 版本聚合与代表 run |

运行未结束时 POST 返回 409，避免把未完成 run 当作失败样本。

## 9. 前端

`/eval` 页面包含：

- 概览卡：已评测数、通过率、均分、硬失败次数。
- Grade 分布与分组均分 / 主因分布。
- 运行表：runId、目标、版本、状态、总分/Grade、主因、评测时间、评价/重新评价/详情。
- 详情：四组得分、指标明细、归因 signals、版本清单、资源与产物、结构化 trace 时间线。
- 版本对比：按 configHash 分组的 run 数、均分、通过率、Grade、主因、资源，并可打开代表 run 的 trace。

## 10. 当前限制

- 指标阈值先用工程口径，尚未用历史 run 做分布校准；建议积累 30+ 条评测后，按 P50/P90 重新校准 `step_efficiency`、`latency`、`cost_efficiency`。
- `answer_quality` 目前是长度启发式，不做 LLM judge；后续如引入 Judge，应使用异模型族并记录 judge 版本，否则不可复现。
- `file / skill` 是注入型资源，没有天然“调用”事件，不进入 `resource.coverage` 分母，只记录指纹与 missing。
- 历史 run 的 manifest 如果没有 `execution`，`plan_adherence` 会按“未开启 plan”处理；这是清单缺失，不应反推当前 Agent 配置补齐。
- 同一 run 的重复评测保留全部行，列表和汇总取最新；如果需要“评测历史曲线”，需要另开 `/api/eval/runs/{run_id}/history`。

## 11. 已验收样本

| run | 场景 | 结果 |
|---|---|---|
| `run_474df080` | 单文件 DOCX 产物 | 89.5 / B / 通过；结果组 100，工具 1/2 成功（首次 content 过短失败后重试），主因 `none`，保留 `TOOL_FAILED` 信号 |
| `run_8c0f7ec7` | 生成 2 份 DOCX，超出计划 1 份 | 89.8 / B / 通过；`ARTIFACT_COUNT_MISMATCH`，主因 `agent` |
| `run_4d83b76d` | 用户取消 | F；硬失败 `RUN_NOT_SUCCESS / EMPTY_ANSWER`，主因 `runtime` |
| 单测 | required 缺产物 | F；`REQUIRED_ARTIFACT_INVALID`，主因 `resource` |
| 单测 | `FLOW_VAR_UNBOUND` | F；主因 `flow` |
