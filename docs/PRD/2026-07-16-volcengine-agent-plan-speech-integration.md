# 火山方舟 Agent Plan 模型接入 PRD

- 状态：可交付实施
- 版本或基线：四模态接入基线（模型发现边界修订）
- 最后实质更新：2026-07-21
- 本次变化：模型发现不再探测未文档化的 Agent Plan 推理 `/models`；当前凭证返回 `ark-code-latest` Language 候选与三个稳定 Embedding/TTS/STT 候选，并支持手工输入。未来实时发现必须使用独立 AK/SK 调用官方 `ListArkAgentPlanModel` 管控面接口。

## 核心摘要

- 问题：已开通火山方舟 Agent Plan 的 Open Notebook 用户，当前只能按语音接入计划使用套餐，无法用同一凭证配置套餐内的语言模型和向量模型。
- 目标：让一份 Agent Plan 凭证同时服务 Language、Embedding、TTS 与 ASR，并可在既有凭证、模型、默认模型、播客和 Source 流程中发现、验证和调用。
- 边界：扩展既有 provider 能力，不创建火山专属业务流程；不修改 Esperanto、content-core、podcast-creator，不新增数据库迁移或 Python 运行时依赖。
- 完成标志：数据库凭证和部署级环境变量均可驱动四类模型；语言/向量走 Agent Plan 专用 OpenAI 兼容入口，语音走各自专用协议；成功和失败均可观察且不泄密。

## 1. 问题、用户与依据

- 目标用户与情境：自行部署 Open Notebook、已开通火山方舟 Agent Plan，希望用套餐统一承担聊天、向量化、播客语音合成和音视频转录的用户。
- 当前问题：已有实现只把 `volcengine_agent_plan` 声明为 TTS/STT provider，凭证表单不展示模型 API Base URL，发现和模型工厂也没有 Language/Embedding 路径。
- 事实与来源：
  - Open Notebook 要求隐私优先、provider 可选择且核心保持 provider-agnostic。来源：[`VISION.md`：Principles](../../VISION.md#principles)与 [PDR-002：Decision](../7-DEVELOPMENT/decisions/PDR-002-provider-agnostic-core.md#decision)。
  - Agent Plan 官方产品页明确包含语言、视觉和向量化模型。来源：[Agent Plan 产品页](https://www.volcengine.com/activity/agentplan?infrom=100001.100.204)。
  - Agent Plan 官方文档导航提供“接入向量化模型”和“接入语音模型”。来源：[Agent Plan 接入文档](https://www.volcengine.com/docs/82379/2516286?lang=zh)与[接入向量化模型](https://www.volcengine.com/docs/82379/2375464?lang=zh)。
  - Agent Plan 内置 `doubao-embedding-vision`，并提供 embedding API。来源：[火山引擎 Agent Plan 发布说明](https://developer.volcengine.com/articles/7641541852197945380)。
  - Agent Plan 个人版语言模型通过专用 Base URL `https://ark.cn-beijing.volces.com/api/plan/v3` 接入，可使用 `doubao-seed-2.0-pro` 或套餐支持的其它文本模型。来源：[火山引擎 Agent Plan 接入示例](https://developer.volcengine.com/articles/7639255813172772906)。
  - 官方未文档化 Agent Plan 推理 Base URL 下的 `GET /models`；模型枚举使用管控面 `ListArkAgentPlanModel`：`POST /?Action=ListArkAgentPlanModel&Version=2024-01-01`，以 AK/SK 进行 HMAC-SHA256 签名，并从 `Result.Datas[].ModelID` 读取结果。来源：[官方接口文档](https://www.volcengine.com/docs/82379/2546385?lang=zh)与[官方 OpenAPI 定义](https://api.volcengine.com/api/common/explorer/api-swagger?ServiceCode=ark&Version=2024-01-01&APIVersion=2024-01-01&ActionName=ListArkAgentPlanModel)。
  - 当前有效 Agent Plan Bearer Key 调用上述管控面 action 实测返回 404，而 Embedding 连接测试成功；这只证明当前凭证不能用于该枚举调用，不代表火山引擎没有模型列表接口。因此当前产品不发起远端模型枚举。
  - TTS 与 ASR 使用不同传输协议、固定资源 ID 和 `X-Api-Key` 鉴权。来源：[原始接入计划：已确认的产品边界](/Users/icho/Desktop/06-volcengine-agent-plan-speech-integration-plan.md:12)、[Agent Plan 语音接入说明](https://www.volcengine.com/docs/82379/2516286?lang=zh)、[豆包语音合成 API](https://www.volcengine.com/docs/6561/1598757?lang=zh)及[豆包流式语音识别 API](https://www.volcengine.com/docs/6561/1354869?lang=zh)。
- **已确认决策 1**：内部 provider 名称为 `volcengine_agent_plan`，界面名称为“火山方舟 Agent Plan”，能力为 Language、Embedding、TTS、STT。
- **已确认决策 2**：一份 Agent Plan API Key 服务四类模型。Language/Embedding 使用 Bearer 鉴权和专用 Base URL；TTS/STT 使用 `X-Api-Key` 和各自 endpoint。
- **已确认决策 3**：当前模型发现不得请求 Agent Plan 推理 `/models` 或复用 Bearer API Key 调用管控面；展示 `ark-code-latest` Language 候选与稳定 Embedding/TTS/STT 候选，并允许用户手工输入其它官方支持的 Language 模型名。未来实时发现必须新增独立 AK/SK 凭证并调用 `ListArkAgentPlanModel`。
- **已确认决策 4**：Language 默认候选为 `ark-code-latest`，Embedding 首批官方候选为 `doubao-embedding-vision`；语音候选保持 `doubao-seed-tts-2.0` 与 `doubao-seed-asr-2.0`。
- **已确认决策 5**：音色继续由既有 Speaker Profile 文本字段承载；不增加音色目录或新的 Speaker 数据模型。
- **已确认决策 6**：不修改或升级三个上游库；兼容缺口在 Open Notebook 内通过本地 adapter 解决。
- **已确认决策 7**：Agent Plan 的三个官方 URL 是 provider 默认值，不是表单预填值。创建或编辑时，未配置覆盖值的输入框保持为空并通过 placeholder 展示默认值；保存空值不复制官方地址，运行时由 provider 使用官方默认值。API Key placeholder 使用 `ark-...`。

## 2. 目标结果与成功标准

- **目标 1**：一份凭证覆盖四类模型。
  - 成功信号：同一凭证可关联 Language、Embedding、TTS、STT 模型，且每个调用使用该模型关联的凭证配置。
- **目标 2**：模型配置入口准确而易用。
  - 成功信号：凭证表单展示专用 Base URL 和语音 endpoint；发现结果可直接注册正确类型；默认模型选择器在窄列中不与相邻字段重叠。
- **目标 3**：四条调用链使用正确协议，并保持可诊断与安全。
  - 成功信号：Language/Embedding 使用 Agent Plan 专用 OpenAI 兼容接口，TTS/STT 使用专用语音协议；错误被分类且不泄露 Key、鉴权头、用户内容或完整服务正文。
- **目标 4**：扩展不破坏现有 provider 与自托管边界。
  - 成功信号：其它 provider、localhost/私有 IP 配置、现有模型发现和语音工作流回归通过。

## 3. 范围与产品行为

### 范围内

1. provider 注册表把 `volcengine_agent_plan` 暴露为 Language、Embedding、TTS、STT。
2. 凭证创建和编辑表单展示 Base URL、TTS endpoint、STT endpoint；三个官方 URL 只作为 placeholder，不写入空白表单。未保存覆盖值时输入框保持为空，已保存自定义值时显示实际值；API Key placeholder 使用 `ark-...`。
3. 未配置 Base URL 覆盖值时，provider 使用官方默认 `https://ark.cn-beijing.volces.com/api/plan/v3`；部署级可通过 `VOLCENGINE_AGENT_PLAN_BASE_URL` 显式覆盖。
4. 使用显式凭证发现时不发起远端模型枚举请求；展示 `ark-code-latest`、`doubao-embedding-vision`、`doubao-seed-tts-2.0`、`doubao-seed-asr-2.0` 四个稳定候选，并允许手工注册其它 Language 模型名。
5. 没有可用 Key 时采用相同的四个稳定候选和手工注册行为，不伪造账号范围内的实时 Language 清单。
6. Language 通过 OpenAI 兼容 Chat Completions 调用；Embedding 通过 OpenAI 兼容 Embeddings 调用；两者使用 `Authorization: Bearer <key>`。
7. TTS 使用官方单向流式 HTTP 协议、固定 `seed-tts-2.0` 资源 ID；STT 使用官方 WebSocket 单流协议、固定 `volc.seedasr.sauc.duration` 资源 ID。
8. 凭证测试保持轻量且不掩盖具体模型验证：凭证级连接测试验证已有测试模型路径；模型级连接测试分别验证所注册的四类模型。
9. 多份凭证并存时，模型关联凭证优先；未关联数据库凭证时才允许回退部署级环境变量。显式空值不得继承另一份数据库凭证或进程中的请求级残留。
10. Base URL/TTS endpoint 接受 HTTP(S)，STT endpoint 接受 WS(S)；保留 self-hosted 所需的 localhost/私有 IP，只拒绝非法协议、非法 hostname、链路本地和云元数据目标。
11. 默认模型选择器中的模型名和 provider 名可截断但不得溢出所在列或覆盖相邻选择器；完整值仍可通过下拉选项读取。

### 非目标

1. 不新增图片生成、视频生成、联网搜索 Harness 或其它 Agent Plan 专属业务入口。
2. 不承诺固定、完整或永不变化的 Language 模型名单。
3. 不实现多模态图片/视频输入的向量化 UI；本轮只满足 Open Notebook 现有文本 Embedding 接口。
4. 不新增音色目录、语音参数编辑器、实时字幕或流式播放产品形态。
5. 不修改或升级 Esperanto、content-core、podcast-creator，不引入 provider 插件系统。

## 4. 产品不变量与硬约束

### 产品不变量

1. Provider-agnostic：通用聊天、向量化、播客和 Source 流程不得依赖火山 provider 才能工作。
2. 秘密安全：API Key 加密保存；API、日志、错误和验收证据不得返回明文 Key 或鉴权头。
3. 异步优先：数据库、模型、HTTP/WebSocket 和图执行均使用异步路径。
4. 凭证隔离：所选模型关联的凭证必须决定 Key、Base URL 和 endpoint；并发任务不得串用配置。
5. SSRF 边界：所有用户可配置 URL 在保存时和调用前均经过协议与目标校验。
6. 套餐边界：Agent Plan 专用 Key 的默认模型入口必须是 `/api/plan/v3`，不得静默回退到普通 `/api/v3`。

### 硬约束

1. Language/Embedding 使用 Bearer 鉴权；TTS/STT 使用 `X-Api-Key`，两者不得混用。
2. Embedding 模型 `doubao-embedding-vision` 必须按 Embedding 注册，不能因未知名称默认归入 Language。
3. TTS/ASR 候选模型名不得被误作服务资源 ID。
4. 音频转换复用现有 ffmpeg；不新增 Python 运行时依赖。
5. 变更须符合仓库工程、测试、i18n 和错误分类规范，不得以削弱安全或错误要求换取通过。

## 5. 验收标准

- [ ] **AC-01**：创建或编辑“火山方舟 Agent Plan”凭证时，可看到 API Key、Base URL、TTS endpoint、STT endpoint；API Key placeholder 为 `ark-...`；三个 URL 在未配置覆盖值时输入值为空、placeholder 显示对应官方默认值且保存时不复制 placeholder，已保存自定义值时显示实际值，清空自定义值后 provider 使用对应官方默认值。
- [ ] **AC-02**：provider 元数据和界面徽标同时声明 Language、Embedding、TTS、STT；同一凭证可被四类模型关联。
- [ ] **AC-03**：有有效 Key 时，发现流程不发起远端模型枚举请求，返回分类正确的 `ark-code-latest`、`doubao-embedding-vision`、`doubao-seed-tts-2.0`、`doubao-seed-asr-2.0` 四个稳定候选，并允许用户手工注册其它官方支持的 Language 模型名。
- [ ] **AC-04**：无 Key 时不返回伪造的远端 Language 清单，但可展示相同的四个稳定候选；用户可手工注册其它官方支持的模型名。
- [ ] **AC-05**：Language 模型测试和真实聊天向 `{base_url}/chat/completions` 发起异步 Bearer 请求，并使用模型关联凭证或部署级回退配置；响应可被既有 LangChain 流程消费。
- [ ] **AC-06**：Embedding 模型测试和文本向量化向 `{base_url}/embeddings` 发起异步 Bearer 请求，返回与输入顺序一致的向量；`doubao-embedding-vision` 不会被误识别为 Language。
- [ ] **AC-07**：TTS 凭证/模型测试获得非空音频；播客生成可使用所选火山 TTS 模型与 Speaker Profile 音色完成，并正确处理 PCM/WAV/MP3。（对应既有语音契约）
- [ ] **AC-08**：STT 模型测试完成真实短音频请求；音频或视频 Source 选择所关联火山 STT 模型后得到转录，显式语种和自动识别分别生效。（对应既有语音契约）
- [ ] **AC-09**：同一 provider 存在多份凭证时，四类模型均使用各自关联的 Key、Base URL 或 endpoint；移除关联数据库凭证后，配置了部署级环境变量的链路可回退运行。
- [ ] **AC-10**：自定义 HTTP(S) Base URL/TTS endpoint 与 WS(S) STT endpoint 可保存并调用；localhost/私有 IP 可用；协议错配、`file://`、非法 hostname、链路本地和云元数据目标被拒绝。
- [ ] **AC-11**：鉴权、权限、配额/限流、网络、模型/音色、协议、超时与空响应失败可区分；结果和日志不包含 Key、鉴权头、内部路径、完整服务正文或完整用户内容，可保留状态码、错误码和 `X-Tt-Logid` 等安全排障信息。
- [ ] **AC-12**：Language/Embedding 使用 Agent Plan 专用 `/api/plan/v3` 和 Bearer；TTS/STT 使用 `X-Api-Key`、各自固定资源 ID 与官方语音协议；不存在协议、鉴权或模型名/资源 ID 混用。
- [ ] **AC-13**：凭证、模型、聊天、向量化、播客和 Source 调用均遵循异步规则，音频转换复用现有 ffmpeg，未新增 Python 运行时依赖。
- [ ] **AC-14**：默认模型选择器在原问题对应的 1135×964 视口及更宽布局中，所选模型名/provider 文本位于自身列内，不与相邻选择器重叠；键盘、下拉选择和清除操作保持可用。
- [ ] **AC-15**：现有 provider 的凭证表单、发现、连接测试、URL 校验、聊天、向量化及语音工作流回归通过；未修改或升级三个上游库，火山 provider 未成为通用流程的必需依赖。
- [ ] **AC-16**：自动化测试、双轴审阅、修订复审和人工 smoke test 满足工作区规范，且未通过降低产品契约、安全或错误标准通过验收。

## 6. 演进与自治边界

### 实施 Agent 可自主决定

- 在仓库内选择 adapter、发现函数、类和测试替身的边界，只要满足本契约并保持现有调用者接口。
- 决定如何复用 Esperanto 的 OpenAI 兼容 Language/Embedding 实现，只要不修改上游包、运行时仍使用 Agent Plan 专用配置且错误被映射为项目类型。
- 选择模型发现的去重、排序和安全降级细节；新增必要的可翻译文案与窄列截断样式。
- 在 100–200ms 范围内选择 ASR 音频分包大小，并选择等价的短连接测试内容。

### 必须由人确认

- 改变任何目标、非目标、产品行为、不变量、硬约束或 AC。
- 修改、fork 或升级 Esperanto、content-core、podcast-creator，或新增依赖、数据库字段、Migration、provider 插件系统。
- 把普通 `/api/v3` 作为 Agent Plan 默认入口，改变四类鉴权方式、语音资源 ID、默认 endpoint、凭证优先级、秘密处理或 URL 安全边界。
- 当官方文档、真实响应或上游能力与本基线不一致时，任何改变用户可观察行为、套餐计费边界或验收结果的处理方案。
- 引入火山专属新产品能力或改变其它 provider 默认行为；结构性变化按 [PDR-002](../7-DEVELOPMENT/decisions/PDR-002-provider-agnostic-core.md) 判断是否新增 PDR/ADR。

### 变更生效

- 确认主体：产品负责人或仓库维护者。
- 确认记录：关联 issue/PR；产品方向或结构规则变化记录 PDR/ADR。
- 新基线：确认后修订本 PRD，保留仍有效编号，概括实质变化并更新状态。

不得为了迁就当前实现而静默降低验收标准。

## 补充信息

- 依赖与兼容性：Language/Embedding 调用使用 Agent Plan 专用 Base URL；当前模型发现不请求远端接口。未来若引入实时清单，必须为官方 `ListArkAgentPlanModel` 单独建模 AK/SK、HMAC 签名和 `Result.Datas[].ModelID` 响应，不得复用推理 Bearer Key。语音协议以原始计划引用的官方 TTS/ASR 文档为准。
- 主要风险：官方套餐模型清单和别名可能变化；Esperanto 私有模型工厂接缝可能随升级变化；进程级环境变量回退在多凭证并发中存在误选风险；真实 Agent Plan Embedding 兼容面需要 smoke test 验证。
- 实现提示：本地 adapter 的删除条件是 Esperanto 上游提供满足同一契约的正式 provider；这不改变本 PRD 的用户可观察行为。
