# Open Notebook 中文查询适配计划

## 目标

提升中文和中英混合资料的检索召回，同时保留现有英文、代码符号和精确关键词搜索能力。最终让 Ask、Search 和自动路由都能基于同一套可评估的检索能力工作。

本计划不把“中文支持”简单等同于更换 Embedding 模型。问题分为两层：

1. BM25 前的 Analyzer 没有中文分词，精确关键词可能无法形成有效 Token。
2. Ask 当前只走向量检索，虽然能召回同义表达，但可能漏掉错误码、API 名和原文术语。

## 当前实现与根因

`open_notebook/database/migrations/1.surrealql` 当前定义：

```surrealql
DEFINE ANALYZER my_analyzer
TOKENIZERS blank,class,camel,punct
FILTERS snowball(english), lowercase;
```

- `blank/class/camel/punct` 适合英文和代码，但不会提供可靠的中文词语切分。
- `snowball(english)` 只处理英文词干，不会建立中文同义关系。
- `fn::text_search` 使用 BM25 搜索 Source 标题/全文、Chunk、Insight 和 Note。
- `open_notebook/graphs/ask.py` 的 `provide_answer()` 固定调用 `vector_search()`，没有融合 BM25。
- 前端 `/search` 让用户手动选择 text 或 vector，没有 `auto/hybrid`。

因此根因不是 BM25 不能处理中文，而是 BM25 只能给已有 Token 排序；如果 Analyzer 没有把中文切成可检索单元，再好的排序公式也无法召回。

## 选定方案

采用“**先测分词，再补中文索引，最后做混合召回**”的渐进方案：

```text
中文/混合查询
   ├─ 中文 BM25：命中术语、原文和专有名词
   └─ Vector：召回同义表达和自然语言改写
             ↓
        按排名做 RRF 融合
             ↓
        去重、Top K、返回证据
```

不直接把 BM25 分数与余弦相似度相加，因为两者量纲不同；首期使用应用层 Reciprocal Rank Fusion：

```text
RRF(document) = Σ 1 / (k + rank)
```

RRF 只依赖每路结果的排名，容易解释、测试和回滚，不需要新增重排模型。

## 阶段 0：建立中文检索基线

在改索引前，先用 `search::analyze()` 记录当前 Analyzer 对以下文本的输出：

- 纯中文：`如何优化组件重复渲染`
- 中英混合：`React 组件为什么重复 render`
- 代码符号：`useEffect dependency array`
- 专有名词：`BM25 与向量检索`
- 标点与全角字符：`RAG：检索增强生成（Retrieval-Augmented Generation）`

准备约 40 条中文查询及人工相关结果，覆盖：精确术语、同义改写、长问题、中英混输、标题命中、Chunk 命中、无答案问题。记录：

- Recall@5：相关资料是否进入前五。
- MRR：第一个相关结果排在多前。
- Answer Evidence Coverage：Ask 最终答案是否引用到人工标注证据。
- p50/p95 延迟与每次查询的 Embedding/LLM 调用次数。

没有基线就不更换 Analyzer，避免“索引变大但效果不可证明”。

## 阶段 1：查询归一化

在进入文本与向量检索前复用一个轻量归一化函数：

- 使用 Python 标准库 `unicodedata.normalize("NFKC", query)` 统一全角/半角字符。
- 合并多余空白，保留原始英文大小写以供日志与展示使用。
- 不删除 `+/#/./_/-` 等代码和版本号常用字符。
- 索引文本与查询使用一致的归一化规则。

首期不做同义词词典和拼音转换；真实评估证明有收益后再增加。

## 阶段 2：增加中文 Analyzer 与并行索引

通过下一条数据库 Migration（当前序号应为 `23.surrealql`；截至撰写时最新为 `22.surrealql`，实施前重新确认）新增中文 Analyzer，不直接覆盖已有 `my_analyzer`：

```surrealql
DEFINE ANALYZER cjk_analyzer
TOKENIZERS class
FILTERS lowercase, ngram(2,3);
```

实施前必须通过 `search::analyze()` 验证 SurrealDB 当前版本的实际输出。`ngram(2,3)` 的目的不是语言学分词，而是让连续中文产生可匹配的二元/三元片段，例如“向量、量检、检索”。

随后为以下字段建立并行中文全文索引：

- `source.title`
- `source.full_text`
- `source_embedding.content`
- `source_insight.content`
- `note.title`
- `note.content`

新增 `fn::text_search_zh`，保留现有 `fn::text_search` 作为英文/代码路径和回滚入口。迁移同时提供 `_down` 文件，避免升级后无法恢复。该 migration 遵循 [ADR-006](../decisions/ADR-006-migration-granularity.md)：一个 PR 一个 migration、按合并顺序编号、merge 后不压缩合并；不要为了"整洁"把多个 schema 变更事后 squash 成一个。

### 为什么首期不用 jieba

jieba 的词语边界通常比字符 ngram 更自然，但会增加应用层预分词、用户词典、索引与查询一致性，以及 SurrealDB 中如何保存分词文本等维护成本。先用数据库已有 ngram 验证收益；只有索引膨胀或误匹配无法接受时，再引入 jieba 或其它中文分词器。

## 阶段 3：语言识别与混合召回

增加一个简单的 CJK 字符检测，不引入语言识别依赖：

```python
contains_cjk = bool(re.search(r"[\u3400-\u9fff]", query))
```

检索策略：

- 纯英文/代码查询：现有 BM25 + Vector。
- 中文或中英混合查询：中文 BM25 + Vector。
- 没有配置 Embedding 模型：只走对应 BM25，不让整个查询失败。
- BM25 查询失败：记录错误后保留 Vector 结果；Vector 失败时反向回退。

在 `open_notebook/domain/notebook.py` 增加一个 `hybrid_search()`，并发调用两路已有检索函数，按 `id` 去重后使用 RRF 排序。RRF 常量先固定在函数内，只有评估证明需要调节时才配置化。

## 阶段 4：接入现有链路

1. `open_notebook/graphs/ask.py`：把硬编码的 `vector_search()` 替换为 `hybrid_search()`。
2. `POST /search`：保留 `text/vector` 兼容模式，新增 `auto`；`auto` 根据查询语言和模型可用性选择 Hybrid 或 BM25。
3. 前端搜索页：默认 `auto`，高级选项继续允许用户查看和选择 text/vector。
4. Ask 的 Strategy 生成、SSE 协议和最终答案 Prompt 保持不变，只替换检索实现。
5. 自动路由 Plan 中的 Ask/Search 都复用这里的 `auto/hybrid` 能力，不复制语言判断。

首期不增加 Cross-Encoder 重排。只有 RRF 后 Recall 足够但前五排序仍明显不佳，且能接受额外模型延迟时再加入。

## 数据库与索引风险

- ngram 会显著增加 Token 和索引体积，需要记录 Migration 前后数据库大小与建索引时间。
- 单字查询无法被 `ngram(2,3)` 命中；产品输入应提示至少两个中文字符，或仅在真实需求出现时增加 unigram。
- 字符 ngram 可能产生无语义的共同片段，需要通过 MRR 和误匹配样本评估。
- 修改 Analyzer 后必须重建对应索引；不能假设旧索引会自动使用新规则。
- 当前全文高亮存在多字节文本 `position overflow` 回退逻辑；中文索引上线前必须加入长中文 Chunk 回归测试。
- 更换 Embedding 模型后仍需重建向量；这与 BM25 索引重建是两套生命周期。

## 测试与验收

### 最小自动化测试

- 查询归一化：全角、空白、中英文和代码符号。
- CJK 检测：纯中文、中英混合、纯英文和空输入。
- RRF：去重、同一文档多路命中、单路失败和稳定排序。
- API：无 Embedding 模型时 `auto` 正常返回 BM25 结果。
- Ask：中文问题能引用 Source/Note ID，SSE 流程不变。
- Migration：中文 Analyzer、索引和 Down Migration 可执行。

### 验收目标

- 中文标注集 Recall@5 相比当前基线提升至少 15 个百分点。
- 英文/代码查询 Recall@5 下降不超过 5 个百分点。
- 中文 Ask 的证据覆盖率明显高于当前向量单路基线。
- Hybrid p95 延迟不超过当前 Vector p95 的 1.5 倍。
- 无 Embedding 模型、单路检索失败和空结果都有可解释回退。
- 索引体积和重建耗时被记录，达到不可接受水平时可回滚中文索引。

## 面试表达

### 30 秒回答

中文搜索的问题不在 BM25 公式，而在分词。项目原 Analyzer 偏英文和代码，连续中文无法形成稳定词项；Ask 又只走向量检索，容易漏掉错误码和原文术语。我先用标注集和 `search::analyze()` 建立基线，再增加并行的中文 ngram 索引，用 BM25 负责精确关键词、向量负责语义改写，最后通过 RRF 按排名融合。这样不破坏原英文索引，也能量化召回、延迟和索引体积的取舍。

### 高频追问

**为什么不用纯向量检索？** 向量擅长语义，但精确术语、错误码、版本号和代码标识符通常由 BM25 更稳定地召回。

**为什么不直接相加两种分数？** BM25 与余弦相似度量纲不同，阈值和分布也不同；RRF 只依赖排名，首期更稳、更容易解释。

**为什么用 ngram 而不是专业分词？** ngram 能直接复用数据库能力，改动和回滚最小；代价是索引更大、误匹配更多，所以先用评估数据决定是否升级到 jieba。

**最重要的工程指标是什么？** 不只看最终回答主观质量，还要看 Recall@5、MRR、证据覆盖、p95 延迟和索引体积，确保优化可证明且没有破坏英文与代码检索。

## 验收清单

- [ ] 当前 Analyzer 的中文 Token 输出有基线记录。
- [ ] 中文评估集包含精确词、同义词、中英混合和无答案问题。
- [ ] 新中文索引与旧英文索引可以独立回滚。
- [ ] Ask 使用 Hybrid，Search 支持 Auto 且保留原模式。
- [ ] BM25 与 Vector 通过 RRF 融合，不直接相加原始分数。
- [ ] 无 Embedding 模型时中文搜索仍可用。
- [ ] 中文长 Chunk 不触发未处理的高亮异常。
- [ ] 指标、失败样本和设计取舍可以直接用于面试复盘。
