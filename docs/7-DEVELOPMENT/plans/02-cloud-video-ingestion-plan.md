# Open Notebook 云端视频解析：选型与改造计划

## 结论

Open Notebook 已经具备视频基础链路，不应重写：

- 上传视频：`content-core` 调用 FFmpeg 抽取最佳音轨，再调用配置的 STT。
- YouTube：优先通过 `youtube-transcript-api` 获取字幕，以 `pytubefix` 字幕回退；当前没有“无字幕后下载音频并 STT”的链路。
- 时间戳：`content-core` 已返回 YouTube transcript 的 `text/start/duration`，但 `open_notebook/graphs/source.py` 保存 Source 时只保留 URL、文件路径和全文，metadata 被丢弃。
- 长耗时处理：已有 `surreal-commands` Worker、重试和任务状态。
- 后续知识处理：已有 chunk、embedding、全文/向量检索、Transformation 和 Chat。

需要增加的是：**保留已有时间戳、Bilibili 等平台适配、字幕/音频分级回退、云端临时文件治理和可跳转的引用**。

推荐栈：

```text
现有 Next.js / FastAPI
        ↓
现有 surreal-commands Worker
        ↓
content-core + 新增 yt-dlp 平台入口
        ↓
字幕优先 ──失败──> 下载音频 → FFmpeg → Esperanto STT
        ↓
带时间戳 transcript → SurrealDB → chunk/embedding/summary/chat
```

MVP 不做逐帧视觉理解。NotebookLM 的 YouTube 输入同样只导入 transcript；先把语音型视频做好，投入产出比最高。[NotebookLM 官方帮助](https://support.google.com/notebooklm/answer/16215270)

## 代码证据与真实缺口

content-core 已升级到 2.x（`content-core>=2.0.4,<3`），处理器路径在 2.x 重构为子目录：video/audio 落在 `content_core/processors/media/`、youtube 落在 `content_core/processors/url/`；抽取配置改走 `ContentCoreConfig`（keyword-only），且 2.x 不再自动删除上传文件——`open_notebook/graphs/source.py` 已在边界处补回 `delete_source` 行为。

| 现状 | 代码证据 | 结论 |
|---|---|---|
| 上传视频抽音轨 | `content_core/processors/media/video.py`（依赖包） | FFprobe 选音轨、FFmpeg 转 MP3，现有能力可复用 |
| 长音频转写 | `content_core/processors/media/audio.py`（依赖包） | 超过 10 分钟会切段并并发 STT，但只拼接文本，没有句级时间戳 |
| YouTube 字幕 | `content_core/processors/url/youtube.py`（依赖包） | 主路径和字幕回退都存在，原始 transcript 已含时间戳 |
| 时间戳丢失 | `open_notebook/graphs/source.py` | `processed_state.metadata` 未写入 Source，问题在持久化边界，不在字幕提取器 |
| 后台处理 | `commands/source_commands.py`、`supervisord.conf` | Source 处理已有重试 Worker，不需要再引入 Celery/Redis（[ADR-004](../decisions/ADR-004-background-workers.md)：队列实现是可替换细节） |
| 检索引用 | `commands/embedding_commands.py`、`source_embedding` | Chunk 目前只有 `source/order/content/embedding`，无法映射回视频时间 |

面试中可以把这个案例讲成一次完整的链路诊断：**上游已经产生数据，但领域模型没有承接，最终用户仍看不到时间戳；修复应落在数据契约和持久化边界，而不是重复开发提取器。** 这与 [ADR-002](../decisions/ADR-002-external-libraries.md) 一致：文件、URL 和音视频的提取在 content-core 内完成，本仓只承接知识层的数据契约。

## 现有产品对比

| 产品 | 公开能力 | 技术/产品启示 | 不直接照搬的原因 |
|---|---|---|---|
| BibiGPT | 支持 Bilibili、YouTube、抖音、小红书、播客和本地文件；提供时间戳总结、章节、转写、问答、导出 | 平台覆盖、字幕优先、时间戳章节、内容再利用是最值得学习的产品闭环。[产品页](https://bibigpt.co/) | 当前商业版后端并未完整开源；v1 使用 Next.js/Vercel Edge、Upstash、OpenAI-compatible，适合 SaaS 快速上线，但会引入强托管依赖，不符合本项目“可完全自托管”。[v1 仓库](https://github.com/JimmyLv/BibiGPT-v1) |
| NotebookLM | 支持有字幕的公开 YouTube；只导入 transcript，不解析视频画面；回答和引用建立在来源文本上 | 证明 transcript-first 足以覆盖讲座、访谈、课程等主场景；来源引用比“炫技式看视频”更重要 | 只支持公开且有字幕的 YouTube，不能自托管，也不覆盖 Bilibili；无字幕视频需要另走 STT。[Google 官方说明](https://blog.google/innovation-and-ai/products/notebooklm-audio-video-sources/) |
| 当前 Open Notebook | 上传视频可抽音轨转写；YouTube 可提字幕；已接入 RAG、Transformation、Chat 和自托管 STT | 后端主链已经存在，改造成本最低 | 缺 Bilibili、时间戳持久化与引用、稳定平台回退和视觉信息补充 |

## 技术方案对比

### 平台内容获取

| 方案 | 优点 | 风险 | 选择 |
|---|---|---|---|
| 平台官方 API | 稳定、合规边界清晰 | Bilibili/YouTube 字幕权限不统一，通常需要 OAuth 或作者权限 | 有可用接口时优先 |
| `yt-dlp` | 同一 Python 工具覆盖 YouTube、Bilibili 和大量站点，可读取元数据、字幕和音频 | 站点变化会导致适配失效；云 IP、登录、Cookie、版权和平台条款需要治理；官方也明确不保证所有列出的站点始终可用。[支持列表](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md) | 作为平台适配层和音频回退，不作为不可替换的核心模型 |
| 自写站点爬虫 | 可针对业务优化 | 长期维护、反爬和合规成本最高 | 不选，除非 `yt-dlp` 对核心站点长期不可用 |
| 第三方 BibiGPT API | 平台覆盖快，几乎无解析研发 | 外部依赖、成本、隐私与限流不可控；API 仍处 beta。[API 文档](https://docs.bibigpt.co/en/api-reference/introduction) | 只作为可选 Provider，不作为默认主链 |

### 转写

| 方案 | 优点 | 缺点 | 使用场景 |
|---|---|---|---|
| 原平台字幕 | 最快、最便宜、天然有时间戳 | 可能缺失、语言不匹配或质量差 | 第一优先级 |
| 云 STT（经 Esperanto） | 无需 GPU，弹性好，当前项目已支持 | 内容外发、按量费用、供应商限制 | 默认云端部署 |
| Speaches + faster-whisper | 可自托管、OpenAI-compatible，切换成本低；Speaches 的 STT 基于 faster-whisper。[项目](https://github.com/speaches-ai/speaches) | CPU 慢，GPU 服务器成本高，需要管理模型 | 隐私优先或调用量稳定后启用 |

### 视频视觉理解

| 方案 | 适用内容 | 成本 | 决策 |
|---|---|---|---|
| 只处理 transcript | 访谈、课程、播客、会议 | 最低 | MVP |
| 场景切分 + OCR | PPT 课程、屏幕演示、带大量画面文字的视频 | 中等 | 第二阶段；按场景变化抽关键帧，不固定每 N 秒截帧 |
| 多模态模型直接理解视频/关键帧 | 无旁白演示、视觉推理 | 最高，模型与上传限制强 | 作为显式“视觉增强”选项，不默认执行 |

## 选定的数据流

1. API 创建 `Source` 和 `process_source` 任务，立即返回任务 ID。
2. Worker 识别输入类型：上传文件、YouTube、Bilibili 或普通 URL。普通 URL 已接入 content-core 2.x 的 engine 体系（`auto/simple/firecrawl/jina/crawl4ai`），按 `ContentSettings` 持久化设置选取，Crawl4AI 可本地或经 `CRAWL4AI_API_URL` 远程；视频平台走专用字幕/音频链路，不混入 URL engine。
3. 平台适配器读取 canonical URL、标题、时长、封面、字幕和章节。
4. 有字幕时把现有 `text/start/duration` 规范化为统一 segment；没有字幕时再通过平台适配器下载音轨。
5. FFmpeg 将音轨统一为 STT 可接受的格式；FFmpeg 是现有镜像依赖，无需新增媒体框架。[官方文档](https://ffmpeg.org/documentation.html)
6. 通过现有 Esperanto STT 接口调用云 STT 或 Speaches。
7. 保存结构化 segments：`text/start_ms/end_ms/language/origin/source`；YouTube 直接转换已有时间戳，STT 路径使用模型返回时间戳或至少保留音频分段范围。
8. 根据时间戳和语义边界生成 Markdown transcript、章节与摘要。
9. embedding chunk 保留 `start_ms/end_ms`，检索结果可以跳回视频位置。
10. 成功或失败后删除临时音视频；只保留用户明确要求保存的原文件。

## 最小数据模型变化

- 扩展 `Asset`：`kind`、`platform`、`external_id`、`canonical_url`、`duration_ms`、`thumbnail_url`；不要继续在 Pydantic 模型中丢弃 `content-core` metadata。
- 新增 `source_segment` 表：`source`、`order`、`start_ms`、`end_ms`、`text`、`language`、`origin`。
- `source_embedding` 增加可选 `start_ms/end_ms`，让检索引用带时间范围。
- 保留 `Source.full_text` 作为兼容的完整 Markdown transcript；现有 Chat/Transformation 无需改接口。
- 不把整段 transcript JSON 塞进 `Asset`，避免元数据字段无限膨胀。

## API 与前端变化

- 现有创建 Source API 继续接受 URL/文件，不新增一套视频专用入口。
- 任务状态增加可读阶段：`fetching_metadata`、`fetching_subtitle`、`downloading_audio`、`transcribing`、`summarizing`、`embedding`。
- Source 详情页增加 transcript 时间轴；点击 `[00:12:34]` 跳转到原平台播放器对应位置。
- 错误区分为：不支持平台、需要登录/不可访问、无字幕且未配置 STT、下载失败、转写失败。
- 对 URL 做 SSRF 校验；限制文件大小、视频时长、并发数和单任务超时。

## 云端部署选型

### 最小可用版

- Open Notebook 原有镜像：Next.js、FastAPI、Worker、FFmpeg；Docling/Crawl4AI 为 opt-in 运行时，按需通过 `OPEN_NOTEBOOK_ENABLE_DOCLING`/`OPEN_NOTEBOOK_ENABLE_CRAWL4AI` 启用，下载缓存落在 `/app/data`，`GET /api/capabilities` 报告实际可用性。
- SurrealDB/RocksDB：业务数据、segments、任务和 embeddings。
- `yt-dlp`：仅安装到 Open Notebook Worker 镜像。
- 云 STT：沿用 Esperanto 已支持 Provider，不新建 GPU 服务。
- 本地持久卷：保存上传文件和短期临时文件。

### 隐私增强版

- 增加一套 Speaches 容器和 faster-whisper 模型。
- STT 流量只走 Docker 私有网络。
- 服务器具备 GPU 时使用 GPU；低频场景先用 CPU 或云 STT，不提前购置 GPU。

### 规模化触发后再增加

- MinIO/S3：当 API/Worker 多副本或单机磁盘成为瓶颈时替代本地文件。
- 独立视频 Worker 队列：当视频任务拖慢普通 embedding/insight 任务时拆分。
- 专用向量库：只有 ANN 压测证明 SurrealDB 不满足要求时引入。
- Kubernetes：只有需要多节点调度和故障切换时引入。

## 实施阶段

### 阶段 1：补齐 transcript-first MVP

- 保留 content-core 现有 YouTube/上传视频实现。
- 先增加统一 segment 数据模型，把现有 YouTube metadata 中的时间戳持久化；不重复调用字幕服务。
- 让 STT 输出保留可获得的句级时间戳；Provider 不支持时至少保留 10 分钟音频分段范围并标记精度。
- 增加 Bilibili URL 识别；字幕优先，`yt-dlp` 音频回退。
- 生成带时间戳的 transcript、章节和摘要。
- 前端实现时间戳跳转与明确失败提示。

### 阶段 2：云端稳定性

- 视频下载与转写始终走后台 Worker。
- 增加时长、大小、并发、超时和临时文件清理限制。
- 记录每阶段耗时、字幕命中率、STT 回退率和失败原因。
- 为云 IP/平台变化准备可替换 extractor，不把 `yt-dlp` 数据结构泄漏到领域模型。

### 阶段 3：视觉增强

- 只对用户显式开启的视频做场景切分。
- 关键帧运行 OCR，结果以带时间戳 segment 合并进 RAG。OCR 依赖已 opt-in 启用的 Docling（[ADR-007](../decisions/ADR-007-optin-runtimes.md)，其 OCR 原本面向文档解析，此处复用于图像帧）；Docling 未启用时阶段 3 不执行，明确为可选增强而非默认链路。
- 只有 OCR 仍不足时才调用多模态模型分析关键帧。

## 验收标准

- 上传 MP4：能抽音轨、转写、生成时间戳章节并参与问答。
- 有字幕 YouTube：不下载音频，字幕和引用时间戳正确。
- 无字幕 YouTube：配置 STT 后自动回退；未配置时给出明确错误。
- 公开 Bilibili：字幕存在则直接使用，否则按策略回退音频。
- 同一 URL 重复导入不会无意重复下载；任务重试不会创建重复 segments。
- 删除 Source 后 segments、embeddings 和临时文件一起清理。
- 失败任务不会留下无限增长的音视频临时文件。
- 对两小时视频，HTTP 请求快速返回任务 ID，整个处理过程不阻塞 API。

量化记录：字幕直接命中率、音频回退率、时间戳覆盖率、每小时视频处理耗时、STT 成本、任务失败率、临时文件清理成功率，以及点击引用后跳转误差。

## 风险与边界

- 只处理用户有权访问和分析的内容；不绕过 DRM、付费墙或平台访问控制。
- `yt-dlp` 的站点适配会随平台变化而失效，需要固定版本、回归样本和升级机制。
- 云服务器 IP 可能被 YouTube/Bilibili 限制；Cookie 属于敏感凭据，不通过命令行或日志明文传递。
- transcript-first 无法理解纯视觉内容，这是明确产品边界，不用摘要质量掩盖。

## 面试表达

### 30 秒回答

我没有重写视频解析，而是先追踪现有数据流。项目已经能用 FFmpeg 抽音轨、用 STT 转写，也能从 YouTube 拿到带时间戳的字幕；真正的问题是 Source 保存时丢弃了 metadata，Chunk 也没有时间范围。我先把已有时间戳持久化并贯穿到检索引用，再补无字幕时的 `yt-dlp → FFmpeg → STT` 回退。这样复用原 Worker、RAG 和 Chat，只在平台适配与数据契约处扩展。

### 高频追问

**为什么不直接让多模态模型看完整视频？** 课程、访谈和会议的主要信息在语音中；全视频多模态成本高、上传限制多，也难做精确引用。先做 transcript-first，纯视觉内容再显式增强。

**为什么单独建 segment 表？** 时间戳片段需要独立排序、重建、删除和映射到 Chunk；把整段 JSON 塞进 Asset 会让元数据对象无限增长，也不利于查询。

**方案最大的风险是什么？** 平台下载规则会变化，云 IP 和 Cookie 也有合规与稳定性风险，所以 extractor 必须可替换、任务可重试、临时文件可清理，并保留字幕优先路径。

## 面试验收清单

- [ ] 能从代码说明时间戳在哪里产生、在哪里丢失、如何贯穿到检索引用。
- [ ] 能解释为什么复用 Worker，而不是增加 Celery/Redis。
- [ ] 能说清字幕、音频 STT、OCR、多模态四级能力的成本边界。
- [ ] 能用命中率、时间戳覆盖率、处理耗时、成本和失败率证明方案效果。
