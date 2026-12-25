# WeKnora 后端能力迁移到 memory-service 详细开发方案

> 状态：方案评审稿，未开发  
> 目标项目：`D:/codepy/memory-service`  
> 参考项目：`D:/codepy/weknora`，按 `VERSION` / `CHANGELOG.md` 的 0.2.8 为准  
> 用户明确要求：**只做后端，不做前端；功能不砍；代码要像人写的，直接、简单、好理解，不过度设计。**

---

## 0. 对“简单明了”的准确理解

本项目里的“简单明了”不是“少做功能”，而是：

1. **功能要完整**：WeKnora 后端已有的核心能力，预计都要在 memory-service 中有对应实现。
2. **代码要直接**：一个功能就是一条直线流程，不为了“优雅”绕很多层。
3. **不搞过度抽象**：不引入 DI 容器、插件框架、复杂策略模式、重型 ORM、新的任务框架。
4. **沿用现有风格**：沿用 `app/config.py`、`app/db.py`、`app/api/routes.py`、`app/schemas.py`、`app/outbox/*` 的写法。
5. **能读能改**：一个新功能最好能在 2～3 个文件里看完整条链路。
6. **命名直白**：`create_kb`、`ingest_document`、`hybrid_search`、`rerank_chunks`、`rag_chat`、`agent_chat` 这类名字，不用绕弯。

换句话说：**功能按 WeKnora 对齐，代码按 memory-service 的朴素 Python 风格写。**

---

## 1. 技术边界

### 1.1 保留的技术栈

| 组件 | 用途 | 现有基础 |
|---|---|---|
| FastAPI | HTTP API 框架 | `app/main.py`、`app/api/routes.py` |
| asyncmy | MySQL 异步访问 | `app/db.py` 连接池、原生 SQL |
| Redis | 短期会话、限流、任务辅助状态 | `app/redis_client.py`、`app/memory/short_term.py` |
| Qdrant | 向量召回 | `app/db.py`、`app/memory/long_term.py` |
| OpenAI SDK | 调 DeepSeek / DashScope / 兼容模型 | `app/services/chat_service.py`、`app/memory/embeddings.py` |
| Pydantic / pydantic-settings | 配置和请求校验 | `app/config.py`、`app/schemas.py` |
| Outbox | 本地异步任务 | `app/outbox/repository.py`、`app/outbox/worker.py` |
| Prometheus + JSON 日志 | 指标和日志 | `app/observability.py` |

### 1.2 允许新增的最小依赖

只新增一个：

- `openpyxl`：读取 `.xlsx`。CSV/JSON 用标准库即可。

### 1.3 明确不引入

| 不引入 | 原因 |
|---|---|
| Go / Gin / dig / gRPC | memory-service 是 Python FastAPI 项目 |
| SQLAlchemy / Alembic | 现有项目直接写 DDL 和 SQL，保持一致 |
| Celery / Asynq | 现有 Outbox 已能承载异步任务 |
| Neo4j | 用户指定 MySQL + Redis + Qdrant；GraphRAG 用 MySQL 轻量替代 |
| DuckDB | 用户指定 MySQL + Redis + Qdrant；数据分析用 MySQL 动态表替代 |
| MinIO / COS | 一期输入是 JSON / CSV / XLSX，不需要图片对象存储 |
| SSE 流式 | 用户已确认问答接口为同步 JSON |
| 前端 | 用户明确不用管前端 |

---

## 2. WeKnora 功能全景

WeKnora 0.2.8 后端功能可归为 18 类：

1. 文档解析：PDF、Word、TXT、Markdown、图片 OCR/Caption、CSV/XLSX、网页 URL。
2. 分块：按原文顺序，表格/图片作为原子单元，带 overlap。
3. 文件存储：local / MinIO / COS / dummy。
4. 知识库：文档库、FAQ 库、在线录入、文件夹导入、URL 导入、标签、复制、删除。
5. FAQ：问答对、相似问、负面问题、优先级、批量导入、导出、标签。
6. 索引：Embedding 批量计算、向量索引、关键词索引、标签状态同步、索引复制。
7. 检索：向量检索、BM25/关键词检索、RRF 融合、跨库检索、@知识库/@文件。
8. 查询理解：查询改写、查询扩展、停用词、低召回补召回。
9. 重排：Rerank 模型、组合分、FAQ 加分、MMR 去冗余。
10. 上下文加工：chunk 合并、邻居扩展、FAQ 答案回填、图片信息合并、Prompt 模板。
11. 问答：普通 RAG、纯对话、多轮对话、Fallback、SSE 流式、停止生成。
12. Agent：ReACT 循环、工具调用、反思、上下文压缩、最终答案综合生成。
13. Agent 工具：thinking、todo_write、grep_chunks、knowledge_search、list_knowledge_chunks、query_knowledge_graph、get_document_info、database_query、data_analysis、data_schema、web_search、web_fetch。
14. MCP：Stdio / HTTP Streamable / SSE 工具接入。
15. Web 搜索：Provider 抽象、DuckDuckGo、联网内容压缩成引用。
16. 数据分析：CSV/Excel 载入 DuckDB，LLM 生成只读 SQL。
17. 模型体系：Chat / Embedding / Rerank 接口，13 类 Provider，Ollama，OpenAI 兼容，模型共享。
18. 平台能力：多租户、认证鉴权、异步任务、自动迁移、可观测、评测、SDK/MCP Server。

---

## 3. WeKnora 功能与本次开发功能一一对照

> 说明：  
> **完整实现** = 在 memory-service 做可直接使用的后端功能。  
> **简化实现** = 功能保留，但不做 WeKnora 里的重基础设施或多套后端。  
> **不做** = 与用户已确认边界冲突，或属于前端/周边组件。  
> **待确认** = 需要用户补充信息后才能定实现。

| # | WeKnora 功能 | WeKnora 实现 | 本次是否开发 | memory-service 方案 |
|---:|---|---|---|---|
| 1 | PDF 解析 | DocReader PDFParser，可选 MinerU 版面解析 | 不做 | 用户指定输入为 JSON/CSV/XLSX，不引入 PDF 解析链 |
| 2 | Word/DOCX 解析 | Docx2Parser / DocParser | 不做 | 同上 |
| 3 | TXT / Markdown | TextParser / MarkdownParser | 简化实现 | 提交内容里支持纯文本/Markdown 字符串；不做独立文件解析服务 |
| 4 | 图片 OCR / VLM Caption | ImageParser + OCR + VLM + 对象存储 | 不做 | 用户指定输入不含图片；不引入 MinIO/COS |
| 5 | URL 网页导入 | WebParser / parse_url | 待确认 | 可加 `web_fetch` 工具抓取网页正文；是否支持 URL 直接入库需确认 |
| 6 | CSV / XLSX 解析 | CSVParser / ExcelParser | 完整实现 | `app/rag/parsers.py`，CSV 用标准库，XLSX 用 openpyxl，按行转文本并建 MySQL 数据表 |
| 7 | JSON 导入 | 主要靠在线录入/API，非重点格式 | 新增实现 | `json.load`，支持对象数组；每个对象转 `key: value` 文本 |
| 8 | 文件夹导入 | Web 端递归上传 | 不做 | 属于前端/批量上传流程；后端提供单文档 API |
| 9 | 在线录入 | Web 编辑知识 | 简化实现 | API 直接提交 `content` 文本 |
| 10 | 分块 | 原子单元 + chunk_size + overlap | 完整实现 | `app/rag/chunker.py`，文本按段落和字符数切；表格按行转文本后再切 |
| 11 | 表格/图片原子分块 | 表格和图片不拆开 | 简化实现 | 表格行作为原子 unit；图片不做 |
| 12 | 文件存储 | local/MinIO/COS/dummy | 不做 | 一期不保存原始二进制文件；只保存解析后的文本、行数据和元数据 |
| 13 | 知识库 CRUD | REST API + 多租户 | 完整实现 | `knowledge_bases` 表 + `/knowledge-bases` 接口 |
| 14 | 文档 CRUD | Knowledge 表 + 状态机 | 完整实现 | `documents` 表 + `/documents` 接口 |
| 15 | Chunk CRUD | Chunk 表 + 索引同步 | 完整实现 | `chunks` 表 + `/chunks` 只读/管理接口 |
| 16 | 标签管理 | tags 表 + 标签检索过滤 | 简化实现 | `metadata.tags` JSON + Qdrant payload 过滤；不做独立标签表 |
| 17 | 知识库复制 | 异步克隆 KB 和索引 | 简化实现 | `POST /knowledge-bases/{id}/copy`，复制元数据、文档、chunk；共享 embedding，不重算向量 |
| 18 | FAQ 知识库 | 独立 FAQ 索引 + 迭代检索 + 负面问题 | 完整实现 | `faqs` 表，FAQ 也写入 chunk collection，`source_type=faq`；做 FAQ 加分和负面词过滤 |
| 19 | FAQ 批量导入 | Redis 进度 + 断点续传 | 简化实现 | API 批量传 FAQ 数组，Outbox 逐条索引；任务状态复用 `/tasks/{id}` |
| 20 | FAQ 二级标签优先 | FAQ 标签优先级策略 | 简化实现 | FAQ 存 `tags` JSON，检索按 tag 命中加分 |
| 21 | 向量检索 | pgvector/ES/Qdrant | 完整实现 | 固定 Qdrant，独立 chunk collection |
| 22 | 关键词检索 | BM25/pg_search/jieba | 简化实现 | MySQL FULLTEXT（ngram 或 LIKE fallback），不做多引擎 |
| 23 | RRF 融合 | score = Σ 1/(60+rank) | 完整实现 | `app/rag/hybrid.py`，K=60 |
| 24 | 多知识库检索 | SearchTargets 并发 | 完整实现 | 请求传 `knowledge_base_ids`，Qdrant filter `kb_id in [...]` |
| 25 | @知识库/@文档 | 前端 @ 提及 | 简化实现 | API 传 `knowledge_base_ids` / `document_ids`，不做前端 @ 交互 |
| 26 | 指定文档直接加载 | 最多 50 chunk | 简化实现 | `document_ids` 存在时直接按 document_id 拉 chunk，上限可配置 |
| 27 | 查询改写 | LLM 改写 + 历史配对 | 完整实现 | `app/rag/rewrite.py`，复用 Redis 历史，失败回退原问题 |
| 28 | 查询扩展 | 低召回本地扩展 | 完整实现 | `app/rag/expand.py`，去停用词、标点切分、最多 5 个变体 |
| 29 | 停用词 | 中英内置 + 自定义 | 完整实现 | 配置里放停用词列表 |
| 30 | 低召回补召回 | 降低关键词阈值并发补召回 | 简化实现 | 低召回时跑一次关键词放宽检索 |
| 31 | Rerank 模型 | Jina/阿里/智谱等 | 完整实现 | 外部 rerank API adapter |
| 32 | 组合分 | 0.6 模型分 + 0.3 召回分 + 0.1 来源分 | 完整实现 | `app/rag/rerank.py` 保留同公式 |
| 33 | MMR 去冗余 | token Jaccard, λ=0.7 | 完整实现 | `app/rag/rerank.py` 里简单实现 |
| 34 | Chunk 合并 | 重叠区间合并 + 邻居扩展 | 完整实现 | `app/rag/merge.py`，按 StartAt/EndAt 合并 |
| 35 | FAQ 答案回填 | 从 metadata 回填答案 | 完整实现 | FAQ chunk metadata 存 answer |
| 36 | Fallback | fixed / model 两种策略 | 完整实现 | 检索为空时按配置返回固定文案或让 chat model 直接答 |
| 37 | Prompt 模板 | ContextTemplate 占位符 | 完整实现 | 配置里放 `{{query}}/{{contexts}}/{{current_time}}/{{current_week}}` 模板 |
| 38 | 普通 RAG 问答 | rag_stream + SSE | 完整实现，但同步 | `POST /rag/chat` 同步返回 answer + references |
| 39 | 多轮对话 | 历史消息 + 查询改写 | 完整实现 | Redis 短期会话，复用 existing ShortTermMemory |
| 40 | SSE 流式 | EventBus + StreamManager | 不做 | 用户已确认同步 JSON |
| 41 | 停止生成 | StreamManager stop | 不做 | 同步接口无需停止生成 |
| 42 | 会话标题生成 | 异步生成标题 | 简化实现 | 在第一次 chat 后同步生成 title，写入 Redis；不做独立事件 |
| 43 | ReACT Agent | 多轮 thought/tool/observe | 完整实现 | `app/agent/engine.py`，同步返回 steps |
| 44 | Agent 反思 | ReflectionEnabled | 简化实现 | 每轮工具调用后可选一次 LLM 反思，默认关 |
| 45 | Agent 上下文压缩 | token 预算裁剪 | 简化实现 | 超预算时保留 system + 最近 user + 最近工具结果 |
| 46 | 内置工具 12 类 | thinking/todo_write/grep_chunks/... | 按数据相关实现 | 保留数据相关 8 类；thinking/todo_write 不做；graph 用 MySQL 简化 |
| 47 | MCP 工具 | Stdio/HTTP/SSE | 简化实现 | 只做 HTTP/SSE 远程 MCP client；不做 Stdio 进程管理 |
| 48 | WebSearch | DuckDuckGo Provider | 完整实现 | Provider 配置 + httpx；有 key 才启用 |
| 49 | WebFetch | Agent 工具抓网页 | 完整实现 | `web_fetch` 工具，URL 安全校验 |
| 50 | 数据分析 | DuckDB + 只读 SQL | 替代实现 | CSV/XLSX/JSON 导入 MySQL 动态表，LLM 生成只读 SQL |
| 51 | 模型管理 UI | Web 配置 + 连通性测试 | 不做 | 无前端；提供配置化注册表和 `/models` 只读接口 |
| 52 | 多模型供应商 | 13 家 Provider | 简化实现 | 配置化 model registry，统一 OpenAI-compatible adapter |
| 53 | Ollama | 本地模型 | 待确认 | 若提供 Ollama base_url，可纳入 OpenAI-compatible |
| 54 | 多租户 | tenant 表、API Key、配额 | 简化实现 | 沿用 `CurrentUser.user_id` 隔离；不新增租户 CRUD |
| 55 | JWT + API Key | 双认证 | 简化实现 | 沿用现有 JWT Bearer；不加 API Key 体系 |
| 56 | 异步任务 | Asynq 多队列 | 替代实现 | 复用 Outbox，不做多优先级队列 |
| 57 | 自动迁移 | golang-migrate | 简化实现 | 沿用 `app/db.py` 的 `CREATE TABLE IF NOT EXISTS` |
| 58 | 可观测性 | OTel + Jaeger | 简化实现 | 沿用 Prometheus 指标 + JSON 日志，不接 Jaeger |
| 59 | 评测体系 | BLEU/ROUGE/MRR 等 | 不做 | 属于周边工具，非后端运行能力 |
| 60 | Go SDK | client/ | 不做 | 语言栈不同 |
| 61 | Python MCP Server | 把 WeKnora 暴露为 MCP Server | 待确认 | 本次默认开发 MCP client；如需对外暴露 memory-service，再单独做 |
| 62 | 微信对话开放平台 | 外部集成 | 不做 | 与本项目无关 |
| 63 | Web UI | Vue 前端 | 不做 | 用户明确不要前端 |

---

## 4. 逐功能详细方案

### 4.1 知识库、文档、分块

#### 功能

- 创建、查询、删除知识库。
- 知识库可指定默认 embedding model、rerank model、chunk_size、chunk_overlap。
- 文档入库后异步解析、分块、embedding、写 Qdrant。
- 文档状态：`pending` → `indexing` → `ready` / `failed` / `deleted`。

#### 实现

- MySQL 表：`knowledge_bases`、`documents`、`chunks`。
- Qdrant collection：独立 collection，例如 `weknora_chunks_prod_1024`。
- 分块逻辑：
  - 普通文本：按 `\n\n` 分段，段内按字符长度切，带 overlap。
  - CSV/XLSX：每行转 `列名: 值`，整行作为一个 unit。
  - JSON：每个对象转 `key: value` 多行文本。
- 不做二进制文件长期存储，原始内容存在 MySQL 文本/JSON 中即可。

### 4.2 JSON / CSV / XLSX 解析

#### JSON

支持：

```json
[
  {"title": "A", "content": "..."},
  {"title": "B", "content": "..."}
]
```

也支持对象里带 `text` / `content` / `question` / `answer` 的常见字段。

#### CSV / XLSX

- 第一行作为表头。
- 每行生成一个 chunk。
- 同时创建 MySQL 数据表 `dataset_<short_doc_id>`，用于数据分析。
- 表字段全部按字符串处理，避免类型推断错误；数值分析时 SQL 里 cast。

### 4.3 混合检索

链路：

```text
query
→ 向量召回 TopN（Qdrant）
→ 关键词召回 TopN（MySQL FULLTEXT/LIKE）
→ RRF 融合
→ 候选集
```

细节：

- `candidate_k = top_k * 3`。
- RRF 公式：`score += 1 / (60 + rank)`。
- MySQL FULLTEXT 中文分词依赖 `ngram` parser；如果不可用，降级为 `LIKE`。
- 关键词支持 `user_id`、`kb_ids`、`document_ids`、`status` 过滤。

### 4.4 Rerank

链路：

```text
候选 chunks
→ 外部 rerank API
→ 得到 model_score
→ 组合分
→ MMR
→ TopK
```

组合分沿用 WeKnora：

```text
composite = 0.6 * model_score + 0.3 * recall_score + 0.1 * source_weight
composite *= position_prior
```

- `source_weight`：FAQ 可配置加分，web_search 结果默认 0.95。
- `position_prior`：按 chunk 在文档中的位置给 ±0.05 的小权重。
- MMR：`lambda=0.7`，用 token Jaccard 计算冗余。

### 4.5 FAQ

功能：

- 创建 FAQ：question、answer、similar_questions、tags。
- 删除 FAQ。
- FAQ 批量导入。
- FAQ 检索加分。
- FAQ 负面问题过滤：negative_questions 命中时降低或排除。
- FAQ 优先策略：FAQ 高分结果排在文档结果前。

实现：

- `faqs` 表保存结构化 FAQ。
- FAQ 同时写入 `chunks`，`source_type='faq'`，内容包含 question + similar questions。
- FAQ answer 存在 chunk metadata，检索结果里回填。

### 4.6 查询改写、扩展和低召回补召回

- 读取 Redis 最近 20 条消息，按 user/assistant 配对。
- 去 `<think>...</think>`。
- chat model 改写，temperature=0.3，max tokens=50，失败回退原问题。
- 低召回时：
  - 去停用词；
  - 提取引号短语；
  - 按标点切分；
  - 生成最多 5 个 query 变体；
  - 并发检索后合并去重。

### 4.7 RAG 问答

接口：`POST /api/v1/rag/chat`

流程：

1. 读 Redis 历史。
2. 可选 query rewrite。
3. hybrid search。
4. rerank。
5. merge chunks。
6. filter top_k。
7. 组装 prompt。
8. chat model 同步生成。
9. 写回 Redis 历史。
10. 返回：

```json
{
  "answer": "...",
  "session_id": "...",
  "references": [
    {
      "chunk_id": "...",
      "document_id": "...",
      "knowledge_base_id": "...",
      "title": "...",
      "score": 0.91,
      "content": "..."
    }
  ],
  "model_id": "deepseek-chat"
}
```

### 4.8 Agent 模式

接口：`POST /api/v1/agent/chat`

流程：

```text
问题 + 历史
→ chat model with tools
→ 如果有 tool_calls：
   执行工具
   把 tool_result 写回 messages
   继续下一轮
→ 到 MaxIterations 或模型不再调用工具
→ 用工具结果 + 问题生成最终答案
→ 返回 answer + steps + references
```

返回：

```json
{
  "answer": "...",
  "steps": [
    {
      "iteration": 1,
      "tool_name": "knowledge_search",
      "arguments": {},
      "result_summary": "...",
      "duration_ms": 120
    }
  ],
  "references": [],
  "model_id": "deepseek-chat"
}
```

不做 SSE，tool_call / tool_result 通过 `steps` 同步返回。

### 4.9 Agent 工具

| 工具 | 是否实现 | 说明 |
|---|---|---|
| knowledge_search | 是 | 调 hybrid search + rerank |
| grep_chunks | 是 | 在 chunk 正文里做关键词/正则过滤 |
| list_knowledge_chunks | 是 | 按 document_id 列 chunk |
| get_document_info | 是 | 查文档元信息 |
| data_schema | 是 | 返回 dataset 表和字段 |
| data_analysis | 是 | 执行只读 SQL |
| database_query | 是 | 查 dataset 表，等价于受限 data_analysis |
| web_search | 是 | Provider 可配置 |
| web_fetch | 是 | 抓网页正文，做 URL 安全校验 |
| query_knowledge_graph | 简化 | 查 MySQL 实体关系表，不做图遍历 |
| thinking | 否 | 纯展示型工具，不做 |
| todo_write | 否 | 纯展示型工具，不做 |

### 4.10 MCP 客户端

- 配置多个 MCP service：name、url、transport（http/sse）、token_env、enabled。
- 启动时或首次使用时拉取 tools/list。
- 把 MCP tool 转成 Agent tool。
- 调用时走 JSON-RPC `tools/call`。
- 不做 stdio 进程启动。

### 4.11 WebSearch / WebFetch

- Provider 配置化，支持 OpenAI-compatible 搜索接口或可插拔 provider 名。
- `web_search`：返回 title、url、snippet。
- `web_fetch`：抓 URL，提取正文，做 URL 白名单/黑名单和长度限制。
- 无配置时工具注册但不启用，避免调用失败。

### 4.12 数据分析

不做 DuckDB，改用 MySQL：

1. CSV/XLSX/JSON 入库时创建 `dataset_<id>` 表。
2. 保存 schema 到 `dataset_tables`。
3. `data_schema` 工具返回表结构。
4. LLM 生成 SQL。
5. 只读校验：
   - 只允许 `SELECT` / `SHOW` / `DESCRIBE` / `EXPLAIN`；
   - 禁止分号后第二条语句；
   - 禁止 INSERT/UPDATE/DELETE/DROP/ALTER；
   - 强制 `LIMIT 200`；
   - 表名必须符合 `dataset_<hex>` 且属于当前 user。
6. 执行后返回 JSON 行。

### 4.13 轻量 GraphRAG

不引入 Neo4j：

- 文档入库后可选调用 LLM 提取实体和关系。
- MySQL 表：`entities`、`entity_relations`、`chunk_entities`。
- 查询时：
  - 从 query 中提取实体；
  - 按实体名查 `chunk_entities`；
  - 把命中的 chunk 作为一路召回结果；
  - 与向量/关键词结果一起 RRF 融合。
- 不做图遍历、度数权重、前端图谱展示。

### 4.14 异步任务

复用 Outbox，事件类型：

| event_type | 说明 |
|---|---|
| `index_document` | embedding 后写 Qdrant |
| `delete_document_vectors` | 删除文档向量 |
| `index_faq` | FAQ 向量化 |
| `delete_faq_vectors` | 删除 FAQ 向量 |
| `build_dataset_table` | 结构化数据建 MySQL 表 |
| `drop_dataset_table` | 删除结构化表 |
| `reindex_document` | 换 embedding model 后重索引 |
| `extract_entities` | 轻量实体关系抽取 |
| `copy_knowledge_base` | 知识库复制 |

worker 保持单进程循环，不做多队列优先级。

### 4.15 安全

- 沿用 JWT `CurrentUser`。
- 所有查询必须带 `user_id` 条件。
- Qdrant filter 必须带 `user_id`。
- 动态表名正则校验：`^dataset_[0-9a-f]{16}$`。
- SQL 只读校验。
- WebFetch URL 校验。
- API Key / token 只从环境变量读，不写数据库，不返回给前端。
- 不输出 prompt 和工具原始敏感参数到日志。

### 4.16 可观测

沿用现有指标：

- `REQ_COUNT`
- `REQ_LATENCY`
- `LLM_TOKENS`
- `EMBEDDING_TOKENS`

新增少量指标：

- `rag_retrieved_chunks`
- `rag_rerank_latency`
- `agent_tool_calls`
- `outbox_pending_count` 已有

日志字段增加：`user_id`、`session_id`、`kb_id`、`document_id`、`task_id`、`model_id`。

---

## 5. 框架目录设计

```text
D:/codepy/memory-service/
├── main.py                         # 保留，不承载业务
├── app/
│   ├── main.py                     # FastAPI lifespan + router
│   ├── config.py                   # 现有配置 + 模型注册表 + rag/agent 配置
│   ├── db.py                       # MySQL DDL + 连接池 + Qdrant collection
│   ├── schemas.py                  # 所有 Pydantic 请求/响应模型
│   ├── security.py                 # 现有 JWT
│   ├── observability.py            # 指标和 JSON 日志
│   ├── redis_client.py             # 现有 Redis
│   ├── api/
│   │   └── routes.py               # 现有 + 新接口
│   ├── services/
│   │   └── chat_service.py         # 现有记忆对话，保持不变
│   ├── memory/
│   │   ├── embeddings.py           # 现有 embedding，可复用
│   │   ├── short_term.py           # 现有短期会话
│   │   ├── long_term.py            # 现有长期记忆
│   │   ├── extractor.py
│   │   └── governance.py
│   ├── outbox/
│   │   ├── repository.py           # enqueue/claim/mark
│   │   └── worker.py               # 增加 RAG handlers
│   ├── models/
│   │   ├── registry.py             # 配置化多模型注册表
│   │   ├── chat_client.py          # chat model adapter
│   │   ├── embedding_client.py     # embedding adapter
│   │   └── rerank_client.py        # rerank adapter
│   ├── rag/
│   │   ├── parsers.py              # JSON/CSV/XLSX 解析
│   │   ├── chunker.py              # 切块
│   │   ├── store.py                # KB/doc/chunk MySQL CRUD
│   │   ├── indexer.py              # embedding + Qdrant upsert
│   │   ├── search.py               # Qdrant + MySQL 取正文
│   │   ├── hybrid.py               # 关键词 + 向量 + RRF
│   │   ├── rerank.py               # rerank + 组合分 + MMR
│   │   ├── merge.py                # chunk 合并
│   │   ├── rewrite.py              # 查询改写
│   │   ├── expand.py               # 查询扩展
│   │   ├── faq.py                  # FAQ 逻辑
│   │   ├── graph.py                # 轻量实体关系
│   │   └── chat.py                 # RAG 问答编排
│   ├── data_analysis/
│   │   ├── dataset.py              # 建表、写行、schema
│   │   └── sql_guard.py            # 只读 SQL 校验
│   ├── agent/
│   │   ├── engine.py               # ReACT loop
│   │   ├── tools.py                # 内置工具注册表
│   │   └── trace.py                # steps 记录
│   ├── mcp/
│   │   └── client.py               # HTTP/SSE MCP client
│   └── websearch/
│       ├── provider.py             # Provider 抽象
│       └── duckduckgo.py           # 或通用 API provider
├── scripts/
│   ├── gen_token.py                # 现有
│   └── run_worker.py               # 可选，启动 outbox worker
├── test_chat.py                    # 现有
├── test_rag.py                     # 新增端到端测试
└── requirements.txt                # 新增 openpyxl
```

设计原则：

- `routes.py` 只做参数校验、限流、调用 service、返回响应。
- `rag/*` 每个文件只做一件事。
- 不建 service 基类，不做泛型仓储。
- 能直接写 SQL 就直接写 SQL。

---

## 6. 数据库设计

### 6.1 MySQL 新增表

#### knowledge_bases

```sql
CREATE TABLE IF NOT EXISTS knowledge_bases (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    name VARCHAR(128) NOT NULL,
    description TEXT NULL,
    kb_type VARCHAR(32) NOT NULL DEFAULT 'document',
    embedding_model_id VARCHAR(128) NOT NULL,
    rerank_model_id VARCHAR(128) NULL,
    config JSON NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at DOUBLE NOT NULL,
    updated_at DOUBLE NOT NULL,
    INDEX idx_kb_user (user_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

#### documents

```sql
CREATE TABLE IF NOT EXISTS documents (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    kb_id VARCHAR(36) NOT NULL,
    title VARCHAR(255) NOT NULL,
    source_type VARCHAR(32) NOT NULL,
    content_hash VARCHAR(64) NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'pending',
    chunk_count INT NOT NULL DEFAULT 0,
    metadata JSON NULL,
    created_at DOUBLE NOT NULL,
    updated_at DOUBLE NOT NULL,
    INDEX idx_doc_kb (kb_id, user_id, status),
    INDEX idx_doc_hash (user_id, content_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

#### chunks

```sql
CREATE TABLE IF NOT EXISTS chunks (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    kb_id VARCHAR(36) NOT NULL,
    document_id VARCHAR(36) NOT NULL,
    chunk_index INT NOT NULL,
    content TEXT NOT NULL,
    start_at INT NOT NULL DEFAULT 0,
    end_at INT NOT NULL DEFAULT 0,
    pre_chunk_id VARCHAR(36) NULL,
    next_chunk_id VARCHAR(36) NULL,
    source_type VARCHAR(32) NOT NULL DEFAULT 'document',
    metadata JSON NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at DOUBLE NOT NULL,
    updated_at DOUBLE NOT NULL,
    INDEX idx_chunk_doc (document_id, chunk_index),
    INDEX idx_chunk_kb (kb_id, user_id, status),
    FULLTEXT KEY ft_chunk_content (content)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

#### faqs

```sql
CREATE TABLE IF NOT EXISTS faqs (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    kb_id VARCHAR(36) NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    similar_questions JSON NULL,
    negative_questions JSON NULL,
    tags JSON NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at DOUBLE NOT NULL,
    updated_at DOUBLE NOT NULL,
    INDEX idx_faq_kb (kb_id, user_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

#### dataset_tables

```sql
CREATE TABLE IF NOT EXISTS dataset_tables (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    document_id VARCHAR(36) NOT NULL,
    table_name VARCHAR(64) NOT NULL,
    schema_json JSON NOT NULL,
    row_count INT NOT NULL DEFAULT 0,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at DOUBLE NOT NULL,
    INDEX idx_dataset_doc (document_id, user_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

#### entities / entity_relations / chunk_entities

用于轻量 GraphRAG：

```text
entities(id, user_id, kb_id, name, type, metadata, ...)
entity_relations(id, user_id, kb_id, from_entity, to_entity, relation, weight, ...)
chunk_entities(chunk_id, entity_id, user_id, kb_id, ...)
```

#### agent_runs

```text
id, user_id, session_id, question, answer, steps_json, references_json, model_id, created_at
```

### 6.2 Qdrant

独立 collection：

- collection：`weknora_chunks_prod_1024`
- vector size：由所选 embedding model 决定，默认 1024
- distance：Cosine

payload：

```json
{
  "user_id": "...",
  "kb_id": "...",
  "document_id": "...",
  "chunk_id": "...",
  "source_type": "document|faq|web",
  "status": "active",
  "embedding_model_id": "...",
  "tags": [],
  "updated_at": 0
}
```

payload index：`user_id`、`kb_id`、`document_id`、`status`、`source_type`。

---

## 7. 配置与模型

### 7.1 配置化模型注册表

配置示例：

```python
CHAT_MODELS = {
    "deepseek-chat": {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com",
        "api_key_env": "DEEPSEEK_API_KEY",
        "is_default": True,
    },
    "qwen-plus": {
        "provider": "openai-compatible",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "api_key_env": "DASHSCOPE_API_KEY",
    },
}

EMBEDDING_MODELS = {
    "text-embedding-v4": {
        "provider": "openai-compatible",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "api_key_env": "DASHSCOPE_API_KEY",
        "dim": 1024,
        "is_default": True,
    }
}

RERANK_MODELS = {
    "jina-reranker-v2": {
        "provider": "jina",
        "base_url": "https://api.jina.ai/v1",
        "api_key_env": "JINA_API_KEY",
        "is_default": True,
    }
}
```

### 7.2 需要的模型能力

| 能力 | 是否必须 | 用途 |
|---|---|---|
| Chat model | 必须 | RAG 回答、query rewrite、Agent、data analysis SQL |
| Embedding model | 必须 | 文档和 query 向量化 |
| Rerank model | 必须，按用户确认 | 对候选 chunk 外部重排 |
| WebSearch provider | 可选但功能需要 | web_search 工具 |
| MCP services | 可选但功能需要 | Agent 外部工具 |

### 7.3 模型相关配置

- `default_chat_model`
- `default_embedding_model`
- `default_rerank_model`
- `embedding_dim`
- `rerank_top_n`
- `rerank_threshold`
- `rag_top_k`
- `vector_threshold`
- `keyword_threshold`
- `chunk_size`
- `chunk_overlap`
- `max_context_chars`
- `web_search_provider`
- `mcp_services`

---

## 8. API 设计

所有接口沿用 `/api/v1` 前缀和现有 JWT Bearer 认证。

### 8.1 模型

| 方法 | 路径 | 功能 |
|---|---|---|
| GET | `/models` | 列出可用模型，按 chat/embedding/rerank 分组，不返回 key |
| GET | `/models/{model_id}` | 查看单个模型元信息 |

### 8.2 知识库

| 方法 | 路径 | 功能 |
|---|---|---|
| POST | `/knowledge-bases` | 创建知识库 |
| GET | `/knowledge-bases` | 列出我的知识库 |
| GET | `/knowledge-bases/{kb_id}` | 获取知识库详情 |
| PUT | `/knowledge-bases/{kb_id}` | 更新配置 |
| DELETE | `/knowledge-bases/{kb_id}` | 删除知识库 |
| POST | `/knowledge-bases/{kb_id}/copy` | 复制知识库 |
| GET | `/knowledge-bases/{kb_id}/stats` | 文档数、chunk 数、状态统计 |

### 8.3 文档

| 方法 | 路径 | 功能 |
|---|---|---|
| POST | `/knowledge-bases/{kb_id}/documents` | 提交文本/JSON/CSV/XLSX 内容 |
| GET | `/knowledge-bases/{kb_id}/documents` | 列出文档 |
| GET | `/documents/{doc_id}` | 获取文档详情 |
| DELETE | `/documents/{doc_id}` | 删除文档 |
| POST | `/documents/{doc_id}/reindex` | 重新索引 |
| GET | `/documents/{doc_id}/chunks` | 列出 chunk |
| DELETE | `/chunks/{chunk_id}` | 删除单个 chunk |

### 8.4 FAQ

| 方法 | 路径 | 功能 |
|---|---|---|
| POST | `/knowledge-bases/{kb_id}/faqs` | 创建单条 FAQ |
| POST | `/knowledge-bases/{kb_id}/faqs/batch` | 批量导入 FAQ |
| GET | `/knowledge-bases/{kb_id}/faqs` | 列出 FAQ |
| PUT | `/faqs/{faq_id}` | 更新 FAQ |
| DELETE | `/faqs/{faq_id}` | 删除 FAQ |
| POST | `/faqs/search` | 单独搜索 FAQ |

### 8.5 检索和问答

| 方法 | 路径 | 功能 |
|---|---|---|
| POST | `/search` | 原始检索，返回候选和分数 |
| POST | `/search/hybrid` | 混合检索 + rerank |
| POST | `/rag/chat` | 普通 RAG 同步问答 |
| POST | `/agent/chat` | Agent 同步问答 |
| POST | `/web-search` | 单独联网搜索 |

### 8.6 数据分析

| 方法 | 路径 | 功能 |
|---|---|---|
| GET | `/datasets` | 列出结构化数据集 |
| GET | `/datasets/{dataset_id}/schema` | 获取表和字段 |
| POST | `/datasets/{dataset_id}/query` | 执行只读 SQL |
| POST | `/datasets/{dataset_id}/ask` | 自然语言问数据 |

### 8.7 会话和任务

| 方法 | 路径 | 功能 |
|---|---|---|
| GET | `/sessions/{session_id}/messages` | 读取会话消息 |
| DELETE | `/sessions/{session_id}` | 删除会话 |
| GET | `/tasks/{task_id}` | 查询 Outbox 任务状态 |

### 8.8 MCP

| 方法 | 路径 | 功能 |
|---|---|---|
| GET | `/mcp/services` | 列出配置的 MCP 服务 |
| GET | `/mcp/tools` | 列出所有可用 MCP 工具 |
| POST | `/mcp/services/{service_id}/test` | 测试 MCP 服务连通性 |

### 8.9 现有接口保留

- `POST /chat`：现有长期记忆聊天，不改。
- `POST /memories`：现有长期记忆写入，不改。
- `POST /memories/search`：现有长期记忆搜索，不改。
- `GET /healthz`、`GET /metrics`：保留。

---

## 9. 核心流程

### 9.1 文档入库

```mermaid
flowchart LR
    A[POST document] --> B[parse JSON/CSV/XLSX]
    B --> C[write documents/chunks MySQL]
    C --> D[enqueue index_document]
    D --> E[worker embedding]
    E --> F[upsert Qdrant]
    F --> G[mark document ready]
    C --> H[enqueue build_dataset_table]
    H --> I[create dataset MySQL table]
```

### 9.2 RAG 问答

```mermaid
flowchart LR
    A[question] --> B[query rewrite]
    B --> C[vector search]
    B --> D[keyword search]
    C --> E[RRF]
    D --> E
    E --> F[rerank API]
    F --> G[merge chunks]
    G --> H[prompt]
    H --> I[chat model]
    I --> J[answer + references]
```

### 9.3 Agent 问答

```mermaid
flowchart LR
    A[question] --> B[chat model with tools]
    B --> C{tool_calls?}
    C -->|no| D[final answer]
    C -->|yes| E[execute tools]
    E --> F[append tool_result]
    F --> B
    B --> G[max iterations]
    G --> H[summarize tool results]
```

---

## 10. 需要你提供的数据和配置

### 10.1 基础设施

请确认这些是否已可用，若已有 `.env` 则按现有：

| 配置 | 说明 |
|---|---|
| MySQL host/port/user/password/database | 现有 `ai_memory_db` 是否继续使用 |
| Redis host/port | 现有 Redis 是否复用 |
| Qdrant host/port | 现有 Qdrant 是否复用 |
| JWT secret | 现有即可 |
| OpenAPI docs 是否需要 | 默认不强制 |

### 10.2 模型

请提供或确认：

| 类型 | 需要内容 |
|---|---|
| Chat model | provider、base_url、api_key、model_id；至少一个 |
| Embedding model | provider、base_url、api_key、model_id、dimension；至少一个 |
| Rerank model | provider、base_url、api_key、model_id；至少一个 |
| 可选更多模型 | 每个模型的 model_id 和用途 |
| 是否用 Ollama | 如用，请提供 base_url 和模型名 |

### 10.3 外部工具

| 功能 | 需要内容 |
|---|---|
| WebSearch | provider、api_key、base_url、max_results |
| WebFetch | 是否允许访问公网、URL 白名单/黑名单 |
| MCP | service name、url、transport(http/sse)、token、需要暴露的 tools |

### 10.4 业务数据

| 数据 | 说明 |
|---|---|
| 知识库名称 | 例如产品手册、规章制度 |
| JSON/CSV/XLSX 文件 | 用于导入测试 |
| 表头说明 | 哪些列是标题、正文、时间、标签；不提供就全部按普通列处理 |
| FAQ 数据 | question、answer、similar_questions、tags |
| user_id 规则 | 沿用现有 JWT 的 sub，还是指定固定测试用户 |
| session_id 规则 | 客户端传，还是服务端生成 |

### 10.5 可接受的默认参数

如果你不特别指定，我按以下默认值：

```text
chunk_size = 800
chunk_overlap = 100
rag_top_k = 5
vector_threshold = 0.0
keyword_threshold = 0.0
rerank_top_n = 20
rerank_threshold = 0.0
max_context_chars = 12000
max_iterations = 6
web_search_max_results = 5
sql_limit = 200
```

---

## 11. 开发阶段与验收标准

### 阶段 1：基础

- 配置扩展。
- 新增表 DDL。
- Qdrant chunk collection 初始化。
- 模型注册表和 client。
- `/models` 接口。

验收：服务能启动，模型列表可见，Qdrant collection 存在。

### 阶段 2：入库

- JSON/CSV/XLSX parser。
- chunker。
- document/chunk store。
- Outbox index/delete handler。

验收：提交文档后，MySQL 有 chunk，Qdrant 有向量，任务状态可查。

### 阶段 3：检索

- Qdrant search。
- MySQL keyword search。
- hybrid + RRF。
- rerank adapter。
- FAQ search。

验收：`/search/hybrid` 能返回排序后的 chunk 和分数。

### 阶段 4：RAG 问答

- query rewrite / expand。
- merge。
- prompt template。
- `/rag/chat`。

验收：能回答基于知识库的问题，并返回 references。

### 阶段 5：结构化数据分析

- dataset table。
- data_schema。
- SQL guard。
- `/datasets/query`、`/datasets/ask`。

验收：CSV/XLSX 上传后能用自然语言问统计问题。

### 阶段 6：Agent + MCP + WebSearch

- tool registry。
- ReACT engine。
- MCP client。
- WebSearch/WebFetch。
- `/agent/chat`。

验收：Agent 能调用 knowledge_search、data_analysis、web_search，并返回 steps。

### 阶段 7：轻量 GraphRAG

- entity extraction。
- MySQL entity tables。
- entity search 参与 RRF。

验收：含实体的问题能召回相关 chunk，并标记 entity source。

### 阶段 8：测试与收尾

- `test_rag.py` 端到端脚本。
- README 增加接口说明。
- 日志和指标补齐。

验收：脚本能跑通 create KB → ingest → search → rag chat → agent chat。

---

## 12. 明确不做 / 待确认清单

### 明确不做

- 前端。
- SSE 流式。
- PDF/Word/图片解析。
- MinIO/COS 文件存储。
- Go SDK。
- 微信对话开放平台。
- BLEU/ROUGE 评测体系。
- thinking/todo_write 展示型工具。
- MCP Stdio 进程启动。

### 待你确认

1. URL 是否要直接入库，还是只作为 `web_fetch` 工具使用。
2. 是否需要把 memory-service 自身暴露为 MCP Server。
3. 轻量 GraphRAG 是否接受 MySQL 替代 Neo4j。
4. WebSearch 用哪个 provider。
5. 是否已有 rerank API 的 base_url / key / model_id。
6. user_id / session_id 是否沿用现有规则。

---

## 13. 最终确认

如果你确认这版方案，请回复：

```text
确认开发
```

我收到后再开始写代码。届时我会严格按本方案实现：**功能对齐 WeKnora，代码保持 memory-service 的直接风格，不做额外抽象。**
