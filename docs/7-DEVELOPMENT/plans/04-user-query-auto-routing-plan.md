# Open Notebook 用户询问自动路由计划

## 目标

让用户只输入问题，系统根据问题和当前上下文自动选择现有处理链路：

- `ask`：跨知识库检索、多路研究并综合回答。
- `chat`：在 Notebook、Source 或已有会话中延续上下文。
- `search`：只查找相关资料、标题、关键词或原文证据。
- `other`：导航、创建内容、Transformation、播客等非问答意图；首期只给出建议，不自动执行有副作用的操作。

这不是新增一个“万能 Agent”，而是在现有 Ask、Chat、Search 之上增加一个薄路由层。用户显式选择的模式始终优先于自动判断。

## 当前实现

| 能力 | 当前入口 | 适用场景 | 现有限制 |
|---|---|---|---|
| Ask | `POST /search/ask`、`open_notebook/graphs/ask.py` | 跨 Source/Note 检索并综合答案 | 无会话历史；固定走向量检索；需要 Embedding 模型 |
| Chat | `POST /chat/execute`、`open_notebook/graphs/chat.py` | 围绕选定 Notebook 内容连续追问 | 需要 Notebook/Source 上下文和 Session |
| Search | `POST /search` | 返回 BM25 或向量检索结果 | 用户需要手动选择 text/vector，不生成最终答案 |
| Other | 各自页面和 API | Transformation、Podcast、保存 Note、导航 | 没有统一意图入口，部分操作会修改数据 |

前端搜索页当前用 `ask/search` 两个 Tab 让用户手动选择；Notebook Chat 则是独立入口。自动路由的价值是减少用户理解产品内部模式的成本，而不是替换这些手动入口。

## 路由边界

| 用户意图 | 路由 | 示例 |
|---|---|---|
| 查找资料或原文位置，不要求总结 | `search` | “哪些资料提到了 BM25？”“找到 React.memo 那段代码” |
| 跨资料解释、比较、归纳，需要检索后生成答案 | `ask` | “BM25 和向量检索应该怎么选？” |
| 依赖上一轮对话、代词或当前 Notebook/Source | `chat` | “继续解释第二点”“这里为什么不用 pgvector？” |
| 创建、修改、导航或当前不支持的动作 | `other` | “把答案保存成 Note”“帮我生成播客” |

关键约束：只有请求携带 `session_id`、`notebook_id` 或 `source_id` 时才能自动路由到 Chat；全局入口缺少对话上下文时，默认在 Ask 与 Search 之间选择。

## 最小路由策略

按以下顺序判断，前一步得出结果后立即停止：

1. **用户显式选择**：URL、Tab 或请求中的 `mode` 直接生效。
2. **会话上下文**：已有 Session，且问题包含“继续、上面、它、第二点”等承接信号，路由到 Chat。
3. **确定性规则**：包含“查找、哪些资料、原文、在哪里、标题”等定位意图，路由到 Search；明显的创建、修改、播放、导航请求归为 Other。
4. **小模型判定**：仅对规则无法确定的请求调用现有默认 Chat 模型，要求返回结构化的 `route/confidence/reason`。
5. **低置信度回退**：无上下文时回退 Ask；有会话上下文时回退 Chat，并在界面展示本次选择，允许用户一键切换。

不要让分类模型直接执行工具或修改数据。`other` 只返回建议动作和目标页面，二次确认后仍调用现有业务入口。

## 请求与响应

路由请求只增加判断必需的信息：

```typescript
type QueryRoute = 'ask' | 'chat' | 'search' | 'other'

type RouteRequest = {
  query: string
  explicit_mode?: QueryRoute
  origin: 'global' | 'notebook' | 'source'
  notebook_id?: string
  source_id?: string
  session_id?: string
  has_history: boolean
}

type RouteDecision = {
  route: QueryRoute
  confidence: number
  reason: string
  decided_by: 'explicit' | 'rule' | 'model' | 'fallback'
}
```

`reason` 用于调试和面试演示，不把模型的长推理过程返回前端。

## 后端改造

1. 增加纯函数规则分类器，优先覆盖显式模式、上下文和高确定性关键词。
2. 增加 `POST /query/route`，规则无法决定时才调用默认 Chat 模型。
3. 校验模型输出必须属于允许的 Route；解析失败时走确定性回退。
4. 复用现有 Ask、Chat、Search API，不复制检索、会话或 SSE 实现。
5. 记录 `route/decided_by/confidence/origin/duration/manual_override`，不记录完整私密问题正文。

首期由前端根据 `RouteDecision` 调用现有接口。只有各链路需要统一流式协议时，才考虑增加聚合式 `POST /query`；当前不提前建设。

## 前端改造

1. 搜索页增加默认的 `Auto` 模式，保留 Ask/Search 手动 Tab。
2. Command Palette 默认传 `mode=auto`，显式点击 Ask/Search 时保持原行为。
3. Notebook/Source Chat 输入框传递当前 Session 和上下文，允许路由器识别连续追问。
4. 结果区显示“已选择 Ask / Chat / Search”及切换入口；用户切换后重新执行，但不重复调用路由模型。
5. `other` 只显示建议动作，例如“前往 Podcast 生成”，不自动创建或修改数据。
6. 新增文案同步覆盖 `zh-CN`、`en-US` 和项目要求的其它 locale。

## 测试与评估

先准备约 40 条可读的中文标注问题，至少覆盖：

- 全局知识问答、精确资料查找、连续追问。
- 中英文技术词混输、短问题、长问题和模糊问题。
- 创建 Note、生成 Podcast 等有副作用的 Other 请求。
- 缺少 Embedding 模型、缺少 Session、模型输出非法等失败场景。

最小测试集：

- 规则分类器表驱动单元测试。
- 路由 API 的模型解析失败与回退测试。
- 前端显式模式不会被自动路由覆盖的交互测试。
- Ask、Chat、Search 各一条端到端冒烟测试。

验收目标：高风险 Other 不被自动执行；显式模式 100% 保留；标注集路由准确率达到 90% 后再默认开启 Auto；记录混淆矩阵，重点观察 Ask 与 Chat 的误判。

## 实施阶段

### 阶段 1：规则路由

- 建立标注问题集和 Route 定义。
- 实现显式模式、上下文和关键词规则。
- 搜索页增加 Auto 与结果提示。
- 保持 Ask、Chat、Search 原接口不变。

### 阶段 2：模型兜底

- 只把规则无法判断的问题交给默认 Chat 模型。
- 增加结构化输出、超时、非法输出回退和路由日志。
- 根据误判样本补规则，不为少量边缘情况训练独立模型。

### 阶段 3：体验闭环

- 增加手动纠正与统计。
- 根据真实数据调整规则和置信度阈值。
- 只有 Other 需求稳定后，才设计带确认的动作执行协议。

## 面试表达

### 30 秒回答

我没有把所有问题都塞进一个 Agent，而是在现有 Ask、Chat、Search 之上增加了规则优先、模型兜底的轻量路由。显式选择和会话上下文最可靠，所以优先判断；只有模糊问题才调用模型分类。路由只决定调用哪条已有链路，不直接执行有副作用的动作，并通过置信度、人工切换和混淆矩阵持续验证效果。

### 高频追问

**为什么不全部用 LLM 分类？** 规则能零成本、低延迟地处理显式模式和会话上下文；全量调用模型会增加延迟、费用和不稳定性。

**为什么不直接合并 Ask 和 Chat？** Ask 是无状态的跨库研究流程，Chat 是带 Session 和用户选定上下文的连续对话；强行合并会让状态、引用范围和失败处理变得模糊。

**这个方案的代价是什么？** 规则需要根据真实误判维护，模型兜底仍有不确定性，因此必须保留用户覆盖、路由日志和离线评估集。

## 验收清单

- [ ] 显式选择 Ask/Chat/Search 时不会再次自动分类。
- [ ] 已有 Session 的连续追问稳定进入 Chat。
- [ ] 查找原文和资料列表的问题进入 Search。
- [ ] 跨知识库解释与比较问题进入 Ask。
- [ ] Other 不自动执行数据修改。
- [ ] 模型不可用、超时或输出非法时有确定性回退。
- [ ] 前端可看到并纠正路由结果。
- [ ] 标注集、混淆矩阵和路由日志可用于面试演示。
