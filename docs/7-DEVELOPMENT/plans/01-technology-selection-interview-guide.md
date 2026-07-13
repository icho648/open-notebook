# Open Notebook 技术选型：面试阐述版

> 目标：用最短时间讲清楚为什么这样选、替代方案是什么，以及这些选择如何服务“隐私优先、可自托管”的产品定位。

## 30 秒项目介绍

Open Notebook 是一个可自托管的 AI 研究助手：用户导入 PDF、网页、音视频等资料，系统完成内容抽取、全文与向量检索、基于资料的问答、知识加工和播客生成。架构是 Next.js 前端、FastAPI API、SurrealDB 数据层和后台 Worker；通过 Docker Compose 让个人用户也能在一台服务器上部署，同时允许接入云模型或 Ollama 等本地模型。

## 60 秒选型主线

1. **Next.js + FastAPI，而不是全栈 Next.js**：项目的 AI、音视频、文档解析生态主要在 Python，独立 API 又能被 Web 之外的客户端复用。
2. **SurrealDB，而不是业务库加独立向量库**：Notebook、Source、Note、关系、全文和向量检索可以放在同一数据边界里，个人部署少维护服务，也避免跨库同步。
3. **LangGraph + 后台命令队列**：聊天和内容处理是多步骤、长耗时工作流；状态图负责流程，Worker 负责把耗时任务移出 HTTP 请求。
4. **Esperanto + OpenAI-compatible 接口**：统一云模型与本地模型，减少供应商锁定，同时保留数据不出服务器的可能。
5. **Docker Compose**：目标不是先做复杂集群，而是让普通用户用两个核心容器就能部署；出现真实容量或高可用需求后再拆分。

## 先讲约束，再讲技术

面试时不要把选型讲成框架清单。这个项目的约束顺序是：

1. **隐私与自托管**：核心数据和凭据可以留在用户自己的机器。
2. **AI 生态以 Python 为主**：文档解析、Embedding、STT/TTS 和工作流都要复用成熟生态。
3. **个人部署优先**：首期宁可单机简单，也不提前引入多套数据库和中间件。
4. **模型可替换**：云模型、本地模型和 OpenAI-compatible 服务需要走统一边界。
5. **长任务不能阻塞 HTTP**：内容抽取、Embedding、Transformation 和 Podcast 必须可排队、重试和观察状态。

因此这里追求的不是每个维度都最强，而是**在隐私、能力和运维成本之间得到当前阶段的最优组合**。

## 技术栈与替代方案

以下选型与项目已记录的决策一致：模型访问（LLM/Embedding/TTS/STT）经 Esperanto、内容提取（文件/URL/音视频）经 content-core、播客音频生成经 podcast-creator，本仓只做知识层（[ADR-002](../decisions/ADR-002-external-libraries.md)）；核心 provider-agnostic，引入某供应商独家能力需另起 PDR（[PDR-002](../decisions/PDR-002-provider-agnostic-core.md)）；长任务走后台 Worker，队列实现是可替换细节（[ADR-004](../decisions/ADR-004-background-workers.md)）。

| 选型 | 为什么适合当前项目 | 对比方案 | 取舍 |
|---|---|---|---|
| Next.js 16 + React 19 + TypeScript | 适合复杂交互、响应式多端和服务端代理；类型系统保护大型前端重构 | Vue/Nuxt：同样可行；纯 SPA：部署更简单但运行时配置和代理能力弱 | 团队已有 React 生态，保留 |
| TanStack Query | 管理服务端状态、缓存、重试和失效，避免把异步数据塞进全局 Store | 手写 `useEffect`：代码少时可用，规模增大后容易出现竞态和重复缓存 | 与 API-first 架构匹配，[官方定位就是异步服务端状态管理](https://tanstack.com/query/docs/framework/react) |
| Zustand | 只管理主题、侧栏、当前选择等客户端状态，API 数据仍交给 Query | Redux：约束更强但样板更多；Context：频繁更新时边界容易混乱 | 当前状态规模下更轻量，[官方定位为小型、低样板状态库](https://zustand.docs.pmnd.rs/) |
| Tailwind CSS + Radix/shadcn 风格组件 | 快速统一视觉和无障碍基础，组件源码可控，不依赖封闭设计系统 | Ant Design/MUI：开箱更完整，但定制成本和视觉约束更强 | 适合开源、可定制产品 |
| FastAPI + Pydantic | Python AI 生态直接；自动 OpenAPI；异步适合等待数据库、模型和网络 I/O | NestJS：全栈 TS 一致，但会放弃现有 Python AI 生态；Django：功能完整但对当前 API/异步工作流偏重 | 保留；FastAPI 官方也建议对可等待的 I/O 使用 `async/await`：[文档](https://fastapi.tiangolo.com/async/) |
| SurrealDB + RocksDB | 一套引擎承载文档、图关系、全文、向量和事务，单机自托管简单 | PostgreSQL + pgvector：生态和 HA 更成熟；Qdrant + PostgreSQL：向量能力更专用但多一套同步与运维 | 当前阶段保留；SurrealDB 的多模型能力见[官方文档](https://surrealdb.com/docs/learn/data-models) |
| LangGraph | 用显式节点和状态表示提取、检索、模型调用、保存等流程；支持 checkpoint | 普通函数链：简单流程更合适；Temporal：分布式可靠性更强但过重 | AI 流程复杂度已足以使用状态图；其 checkpoint 语义见[官方文档](https://docs.langchain.com/oss/python/langgraph/persistence) |
| surreal-commands Worker | 复用 SurrealDB 保存任务，无需个人用户再部署 Redis | Celery + Redis：生态成熟、吞吐更高，但增加两个运维对象 | 当前保留；出现公平调度或吞吐瓶颈再换 |
| Esperanto / OpenAI-compatible | 统一 LLM、Embedding、STT、TTS；支持 OpenAI、Anthropic、Ollama、LM Studio 等 | 每家 SDK 直接接入：可使用独有能力，但业务代码会被供应商 API 渗透 | 用统一接口处理主路径，特殊能力只在确有需求时下沉 |
| content-core 2.x + FFmpeg | 复用现有文档、网页、YouTube、音视频抽取链路；2.x 经 `ContentCoreConfig` 暴露 URL/文档 engine 选择（`auto/simple/firecrawl/jina/crawl4ai` 与 `auto/docling/simple`） | 每种格式自行实现：可控但重复造轮子、维护站点适配成本高 | 保留并在边缘增加平台适配器；Docling/Crawl4AI 为 opt-in 运行时，按需启用 |
| Fernet | 用部署者掌握的密钥加密数据库中的模型凭据，简单且支持离线自托管 | KMS/Vault：轮换和审计更强，但个人部署成本高 | 单实例保留；SaaS 阶段再接 KMS |
| Docker Compose | 两个核心服务即可启动，跨 Linux/Windows/macOS，适合单服务器 | Kubernetes：支持调度与 HA，但对个人部署明显过度 | 服务器单实例仍用 Compose；达到多副本门槛再升级 |

## 代码证据地图

| 面试论点 | 代码证据 | 能说明什么 |
|---|---|---|
| 前后端分层 | `frontend/package.json`、`api/main.py`、`frontend/next.config.ts` | Next.js 负责 UI 和同源代理，FastAPI 承载领域 API 与 AI 工作流 |
| 模块化单体部署 | `Dockerfile`、`supervisord.conf` | 一个应用镜像内运行 Next.js、FastAPI 和 Worker，减少个人部署成本 |
| 长任务后台化 | `commands/source_commands.py`、`commands/embedding_commands.py` | Source 处理和 Embedding 通过 `surreal-commands` 排队、重试和跟踪状态 |
| 工作流显式化 | `open_notebook/graphs/source.py`、`open_notebook/graphs/ask.py` | LangGraph 表达抽取、Transformation 和多路检索/综合流程 |
| 多模型统一 | `open_notebook/ai/models.py`、`open_notebook/ai/provision.py` | 领域代码通过模型注册表和 Esperanto 使用不同 Provider |
| 一库多模型 | `open_notebook/database/migrations/1.surrealql` | SurrealDB 同时存业务记录、关系、BM25 索引和向量字段 |
| 单机数据边界 | `docker-compose.yml`、`open_notebook/config.py` | RocksDB、上传文件、Podcast 和 LangGraph checkpoint 都落在本机持久化范围 |

## 为什么不是“PostgreSQL + 独立向量数据库”

两种方案都属于行业常见做法，不存在”RAG 必须拆库”的规则。选择 SurrealDB 是项目已记录的决策（[ADR-001](../decisions/ADR-001-surrealdb.md)），下文是其面向面试的展开。

当前选择 SurrealDB 的核心理由是：

- Source、Note、Embedding 和它们之间的关系可以在同一事务边界内更新。
- 全文搜索与向量搜索不需要两套 ID、删除同步和备份流程。
- 对个人自托管而言，少一个 Qdrant/Elasticsearch 容器就是直接收益。

但这不是终身承诺。出现以下条件时，应重新评估 PostgreSQL + pgvector 或专用向量库：

- 向量达到百万级 chunk，ANN 索引压测不能满足目标延迟。
- 必须使用成熟的社区版多节点 HA、审计或数据库运维生态。
- 向量和业务数据的扩容节奏明显不同。
- 团队无法承担 SurrealDB 的版本和运维风险。

PostgreSQL 的行级安全与 HA 生态更成熟，pgvector 也支持 HNSW/IVFFlat；参考 [PostgreSQL RLS](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)、[PostgreSQL HA](https://www.postgresql.org/docs/current/high-availability.html) 和 [pgvector](https://github.com/pgvector/pgvector)。

## 与隐私、自托管定位的关系

- **数据主权**：数据库、上传文件和模型凭据都可以落在用户自己的服务器。
- **模型可替换**：既能调用云 API，也能通过 Ollama/Speaches 等自托管推理服务运行。
- **无强制 SaaS 依赖**：核心流程不依赖 Vercel、Supabase、Upstash 等托管服务。
- **需要诚实说明的边界**：自托管应用不等于数据绝不外发；选择云模型时，请求上下文仍会发送给对应供应商。

## 当前架构的真实短板

面试时主动讲这些，比只讲优点更有说服力：

1. 认证是单个共享密码，不是多用户身份系统。
2. 数据没有 `tenant_id/owner_id`，还不能安全隔离用户。
3. LangGraph checkpoint 与上传文件依赖本地磁盘，阻碍 API 横向扩容。
4. 模型凭据存在写入进程级环境变量的路径，并发租户下可能串用配置。
5. 当前向量搜索主要逐条计算 cosine similarity，未看到 ANN 向量索引；数据量上升后需要优化。
6. 数据迁移在 API 启动时执行，多副本启动前需要改成独立迁移任务。
7. BM25 Analyzer 偏英文和代码，中文查询需要单独分词/索引与评估，见 `05-chinese-search-adaptation-plan.md`。
8. Ask 固定走向量检索，Chat、Ask、Search 仍由用户手动选择，见 `04-user-query-auto-routing-plan.md`。

## 如何证明选型有效

面试中避免只说“开发体验好”，应给每个关键选择配一个可验证结果：

| 选择 | 验证指标 |
|---|---|
| FastAPI + Worker | 创建 Source 的 HTTP 返回时间、任务成功率、重试后成功率 |
| SurrealDB 一体化 | Source 删除后派生数据是否完整清理；全文/向量检索 Recall@K 与延迟 |
| LangGraph | 节点级耗时、失败节点可定位性、Ask 多路搜索的证据覆盖率 |
| 多 Provider | 同一流程切换云模型与本地模型是否只改配置；失败是否有清晰错误分类 |
| Docker Compose | 新机器启动时间、备份恢复时间、升级回滚成功率 |

如果项目还没有真实生产数据，要明确说这是计划中的验证方法，不把预期指标伪装成已经取得的结果。

## 常见追问

### 为什么前端不用 Server Actions 直接访问数据库？

因为内容处理、AI 工作流和任务队列都在 Python；独立 FastAPI 能维持清晰的 API 边界，也能复用给其他客户端。Next.js 只负责页面和同源代理。

### 为什么不用微服务？

当前没有独立扩缩容、团队边界或故障隔离证据。先保留模块化单体与独立 Worker，减少部署和分布式一致性成本。

### 这个架构能规模化吗？

代码层的异步 API、Worker 和数据库抽象提供了起点；当前部署仍是单节点。先解决租户隔离、共享存储、checkpoint 和迁移，再谈 API/Worker 多副本与数据库集群。

### 如果重新做一次，会改变什么？

不会先换框架；会更早建立请求级身份上下文、结构化时间戳 transcript、对象存储边界和可压测的向量索引。这些是规模化的真实边界，而不是技术栈名字。

## 面试收尾句

**这套架构不是把热门技术拼在一起，而是围绕“Python AI 能力、个人可自托管、模型可替换、长任务可恢复”四个约束做取舍；当多租户、共享存储或检索规模成为真实瓶颈时，再按指标拆分。**
