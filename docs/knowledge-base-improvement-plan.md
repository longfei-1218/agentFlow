# AgentFlow 知识库改进方案

> 整理日期：2026-11-29
> 范围：`app/api/knowledge.py`、`app/services/knowledge_repo.py`、`knowledge_rag.py`、`document_parser.py`、`app/resources/knowledge_store.py`、前端 `KnowledgePage.tsx`
> 现状：功能链路已打通，但当前库里 **0 个知识库 / 0 篇文档 / 0 个 chunk**，正是改结构的最好时机。

---

## 0. 先校准你提的三点

| 你的判断 | 实际情况 | 结论 |
|---|---|---|
| ① 增加搜索功能 | **已有基础版**：`POST /api/knowledge/{kb_id}/search`，前端有“召回测试”面板（`KnowledgePage.tsx:287-339`）。但只是单库 BM25 + 可选 MMR，无阈值、无高亮、无分页、无跨库、无语义 | 不是从零做，是**增强**：先补低成本的阈值/高亮/分页，再做跨库，最后才考虑向量 |
| ② 支持上传文件 | **KB 侧完全没有**：唯一写入方式是 `POST .../documents` 传 `content` 字符串（`knowledge.py:72-82`）。好消息是 `document_parser.py:194-225` 已支持 PDF / DOCX / DOC / MD / TXT，只是被隔壁文件库 `/api/files` 用着（`api/library.py:23-37`） | **投入产出比最高**：复用解析器，加一个 multipart 端点 + 前端按钮即可 |
| ③ 浏览知识库内容 | **后端已返回全文**：`GET .../documents` 的 `KBDocument` 含 `content`（`knowledge_repo.py:216-233`）；前端文档列表只渲染标题、块数、删除按钮（`KnowledgePage.tsx:263-285`），点了看不到正文；也没有单文档端点 | **小改即可**：加 `GET .../documents/{doc_id}` + 前端抽屉/预览 |

一句话：**你感觉“没有”的三件事，本质上是“后端有零件、前端没接线”或“零件在隔壁模块没复用”。** 所以整体工作量比想象中小。

---

## 1. 现有架构与数据链路

```
前端 /knowledge
  ├─ 创建 KB（name/chunkSize/overlap）
  ├─ 添加文档（粘贴文本）──> POST /knowledge/{kb}/documents
  └─ 召回测试 ────────────> POST /knowledge/{kb}/search
                                  │
后端 knowledge_repo ── chunk_text（句读切分 + overlap）
                                  │
                  ┌───────────────┴───────────────┐
                  ▼                               ▼
        SQLite（kb_documents / kb_chunks）   data/resources/users/<owner>/knowledge/<kb_id>/
                  │                               manifest.json + documents/<doc_id>.md
                  ▼
        BM25 + MMR（knowledge_rag.py）
                  │
                  ▼
        Agent @kb[别名] → 拼进 prompt（agent_runner.py:285-328）
```

关键事实：

- 三张表：`knowledge_bases` / `kb_documents` / `kb_chunks`（`init.sql:145-182`）；`kb_chunks.id = {doc_id}_{seq}`。
- 文件目录是**可读源数据**，SQLite 是**检索索引**；两边靠 `doc_id` 对应。
- 检索每次把该库全部 chunk `SELECT` 进内存再分词（`knowledge_repo.py:262-270`），代码注释自己写了“几千块以内适用”。
- 中文分词是**字符 bigram**（`knowledge_rag.py:57-65`），不是真分词；没有停用词、同义词、语义向量。
- `embedding_model` 字段目前只是标签，默认 `bm25-local`，**没有任何 embedding 调用**（`models/knowledge.py:21、32`）。

---

## 2. P0：最值得先做的 6 项（高价值 / 中小改动）

### P0-1 KB 文件上传（对应你的②）

新增端点：

```http
POST /api/knowledge/{kb_id}/files
Content-Type: multipart/form-data
字段：file（必填）、title（可选，默认文件名）
```

实现要点：

1. 复用 `document_parser.extract_text(filename, data)`（`document_parser.py:194-225`），得到 `text, truncated`。
2. 当前上限：20 MB 文件 / 60,000 字符抽取文本，超限会截断——**响应里必须把 `truncated` 明确返回给前端并提示**，否则用户以为全文入库了。
3. 解析成功后调用现有 `knowledge_repo.add_document(kb_id, title, text)`，自动切块、写文件、刷新计数。
4. 错误码沿用 `DOC_*`（格式不支持、空文件、依赖缺失、扫描件无文本层）。

前端（`KnowledgePage.tsx:246-261`）：在“添加文档”文本框旁加“上传文件”按钮，支持拖拽，显示格式/大小限制和解析状态。

> 注意：不要复用 `/api/files` 的文件库路径——那份文件进的是 `agent_files` 表，只服务 `@file[...]`，不会进 KB（`api/library.py:23-37`）。

### P0-2 文档正文浏览（对应你的③）

新增：

```http
GET /api/knowledge/{kb_id}/documents/{doc_id}  → KBDocumentDetail{ id, title, content, chunk_count, created_at, chunks:[{seq,text}] }
```

前端：文档列表行可点击，右侧抽屉显示标题 + 正文 + 分块列表；支持复制文本。

后端 `kb_documents.content` 已经存了全文（`init.sql:162-170`），所以这个端点基本只是查询 + 组装 chunk，风险很低。

### P0-3 搜索增强的低成本部分（对应你的①）

在 `KBSearchRequest`（`models/knowledge.py:56-64`）加字段并在 `knowledge_repo.search` 落实：

| 改动 | 说明 |
|---|---|
| `score_threshold: float = 0` | 当前只有 `score > 0`（`knowledge_rag.py:140`），导致“沾一个字就命中”；加阈值后前端可调 |
| `highlights: bool = false` | 命中 token 位置回填，前端 `<mark>` 高亮；命中词来自 `tokenize()` 的结果 |
| `offset / limit` | 文档列表和检索结果分页；`top_k` 上限从 20 提到 100 |
| `doc_id` 过滤 | 只看某篇文档的命中 |
| 命中返回补 `docId` | 现在 hit 只有 `title / seq / score / text`，无法跳到文档详情 |

### P0-4 改切块参数后重切已有 chunk（D1）

`update_kb` 现在只改 `name/chunk_size/overlap`（`knowledge_repo.py:122-139`），历史 chunk 仍按旧参数切，检索行为与配置不一致——这是个**沉默的正确性 bug**。

方案：新增 `POST /api/knowledge/{kb_id}/rechunk`，按新参数遍历 `kb_documents.content` 重新生成 `kb_chunks`，在一个事务里完成；前端改参数后提示“需要重切 N 篇文档”。

### P0-5 `@kb` 注入的 token 预算（D2）

`agent_runner.py:310-316` 把命中块无裁剪拼进 prompt。极端情况 `top_k=20 × chunk_size=2000 = 4 万字符`，可能撑爆上下文。

方案：在拼接时按字符/估算 token 截断，超出时追加提示“（已截断 N 块）”，并把 `truncated` 记进 `knowledge_calls`。这是**成本与稳定性**问题，不只是体验问题。

### P0-6 引用来源回显（D3）

`knowledge_calls` 已经记录了 `alias/kbId/query/hits/topScore/totalChunks/tookMs`（`agent_runner.py:317-328`），但前端完全不展示；命中里也没有 `docId`。

方案：让 hit 带 `docId/seq`，聊天消息渲染“引用来源”小卡片，点击跳到文档详情。P0-2 和 P0-3 做完这个就顺了。

---

## 3. P1：体验与一致性（中价值 / 中改动）

| 改进 | 依据 | 说明 |
|---|---|---|
| 文档编辑 / 重命名 / 删除后重切 | 无 `PUT .../documents/{doc_id}`（`knowledge.py:18-103`） | 改正文后必须同步重切，否则索引与正文不一致 |
| chunk 级浏览 | `kb_chunks` 有 `seq/text` 但前端看不到 | 列表展示每块，支持定位到检索命中 |
| 上传去重与增量更新（B5） | 现在同名文档会重复入库 | 按文件 hash 覆盖同名文档，避免重复 chunk |
| 跨库 / 全局检索（A1） | `search` 强制单 `kb_id`（`knowledge_repo.py:260`） | 新增 `POST /api/knowledge/search`，支持 `kb_ids[]`，结果带 kbId |
| KB 导入 / 导出（D5） | 已有 manifest + md 目录结构（`knowledge_store.py:26-44`） | zip 导出/导入，便于备份和迁移；MCP 已有类似导入可参考 |
| 更多格式（B3） | `document_parser.py:19` 不支持 HTML/CSV/XLSX/PPT | **优先加 HTML**（你的 `learning/*.html` 就能直接入库），其次 CSV/XLSX |
| 文档列表分页 / 标题搜索 / 排序 | `GET .../documents` 一次全量返回（`knowledge_repo.py:216`） | 文档多了以后必需 |
| 写顺序一致性（D6） | `add_document` 先写文件后写 DB（`knowledge_repo.py:193-211`） | DB 失败会留孤儿 `.md`；`delete_kb` 目录删除失败被静默忽略（155 行） |
| `delete_document` 补 `kb_id` 条件（D7） | `knowledge_repo.py:248` 的 chunk 删除只带 doc_id | 防御性修复，目前靠事务回滚兜底 |
| 检索质量评测（D9） | 只有排序冒烟测试（`tests/test_knowledge.py:24-63`） | 建一个小 query→期望文档 的回归集，算 recall@k / MRR |

---

## 4. P2：规模与能力升级（大改，按需启动）

| 改进 | 触发条件 | 说明 |
|---|---|---|
| 向量 / 语义检索 + 混合检索（A2） | 字面检索明显找不到同义表述时 | `embedding_model` 字段预留了位置；需选 embedding 服务、向量表、召回融合 |
| FTS5 / 倒排索引 / 检索缓存（A6） | chunk 数上千、检索变慢时 | 现在每次全量读 + 分词，O(n)；FTS5 是 SQLite 内置方案，比上向量轻 |
| 中文分词质量（A7） | 召回噪声大时 | 停用词、同义词、繁简 / 全半角归一化、query 改写 |
| 大文件异步解析 + 进度（B6） | 经常传 >20MB 或扫描 PDF 时 | 当前硬上限 + 无 OCR；扫描件直接报 `DOC_EMPTY_TEXT` |
| 知识节点口径统一（D4） | 想在画布上直接用知识库时 | v2 节点注册表只有 6 类（`registry.py:117-148`），但页面文案和 `extra_nodes.py` 仍提 knowledge；要么补节点，要么清文案 |
| KB 版本指纹细化（D10） | 需要精确回滚时 | 发布指纹现在只用 docCount/chunkCount（`version_repo.py:143-151`），内容变化检测不到 |
| KB 分享 / 公开只读（D11） | 要给外部用户共用知识库时 | 当前按 owner 严格隔离（`tenancy.py`），是产品决策不是 bug |

---

## 5. 建议的落地顺序与验收

### 第一批（建议一次做完，1 个迭代）

1. P0-1 文件上传端点 + 前端按钮
2. P0-2 文档详情端点 + 正文抽屉
3. P0-3 阈值 / 高亮 / 分页 / docId 过滤
4. P0-6 引用来源回显

**验收**：

- 上传一个 PDF / DOCX / MD，文档列表出现标题、块数，点开能看到正文和 chunk。
- 搜索“某个词”，命中词有高亮；把 `score_threshold` 调高，弱相关结果消失。
- 在 Agent 里 `@kb[别名]` 提问，聊天页能点开引用来源，跳到对应文档。
- `pytest agentflow-backend/tests` 全绿，新增的上传/详情/搜索参数测试通过。

### 第二批

P0-4 重切 + P0-5 token 预算 + P1 的文档编辑、跨库搜索、导入导出、HTML 解析。

### 第三批

按需启动 P2。

---

## 6. 测试补充清单

现有测试：`tests/test_knowledge.py`（3 个）、`tests/test_resources.py:183-199`、`tests/test_auth.py:141-153`（仅 list 跨账号）、`tests/test_agents.py:65-74`、`tests/test_library.py:78-91`。

建议新增：

- `chunk_text` 纯函数测试：超长句硬切、overlap 钳制、空输入、多句打包边界（`knowledge_rag.py:21-54`）。
- `tokenize` / BM25 / MMR 测试：中文 bigram、英文、idf、全零分、Jaccard 去重。
- KB 文件上传链路：PDF / DOCX / MD / TXT 正向、不支持格式、>20MB、空文件、扫描 PDF 无文本层。
- `GET /documents/{doc_id}` 与 `PUT /documents/{doc_id}`。
- `POST /rechunk` 后 chunk 数量与内容变化。
- 按 id 的跨账号 GET / PUT / DELETE / search 越权测试（现在只测了 list）。
- `@kb` 注入断言：注入文本格式、未命中提示、`knowledge_calls` 记录、token 截断。
- 大库边界：topK=100、2000 字 chunk、60k 截断文档入库后的检索表现。

---

## 7. 一句话结论

你提的三点都对，但真正卡住体验的不是“从零造”，而是**把已有零件接起来**：`document_parser` 已在隔壁、`content` 已在库里、`BM25` 已能跑。先做「上传 + 浏览 + 搜索三件套（阈值/高亮/分页）+ 引用回显」，再用「重切一致性 + token 预算」堵住两个正确性坑，性价比最高。向量检索和跨库检索放到第二阶段，不要一上来就做。
