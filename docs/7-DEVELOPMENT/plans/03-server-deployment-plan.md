# Open Notebook 单用户服务器部署改造计划

## 目标

把 Open Notebook 部署在一台公网 Linux 服务器上，个人通过手机、Windows 和 Mac 浏览器访问；应用、SurrealDB 和 RocksDB 都运行在服务器，不要求任何个人电脑常驻。

本计划不把”服务器部署”误写成”多用户 SaaS”：首期仍是一个用户、一个实例、一个数据库，只做生产安全、持久化、备份和多端访问（与 [PDR-001](../decisions/PDR-001-single-user-first.md) 一致：单用户优先，但数据模型与部署边界不预先排除未来多用户）。

## 目标架构

```text
手机 / Windows / Mac 浏览器
              │
          HTTPS :443
              │
          Caddy 反向代理
              │ Docker 私有网络
       Open Notebook :8502
        ├─ Next.js
        ├─ FastAPI :5055
        └─ Worker
              │
        SurrealDB :8000
              │
     RocksDB 持久卷 + /app/data 持久卷
```

公网只开放 `22`（或自定义 SSH 端口）、`80` 和 `443`。`5055`、`8000` 不对公网开放。

当前 Open Notebook 不是三个独立应用容器：`Dockerfile` 通过 Supervisor 在同一个应用容器里运行 Next.js `:8502`、FastAPI `:5055` 和 `surreal-commands` Worker。服务器版只需要在这个现有边界前增加 Caddy，不拆微服务。

## 现状与缺口

当前 `docker-compose.yml` 已能启动 Open Notebook 与 SurrealDB，但偏向本地零配置：

- API 端口 `5055` 仍直接映射到宿主机公网；SurrealDB 的 `8000` 已绑定 `127.0.0.1`，生产环境仍应只走容器私有网络。
- 数据库默认账号可能回退到 `root/root`。
- 加密密钥示例是固定占位值。
- `CORS_ORIGINS` 默认允许任意来源。
- 镜像使用 `v1-latest` 和 `surrealdb:v2` 浮动标签，不利于可回滚部署。
- 缺少完整的生产 healthcheck、备份和恢复流程。
- 上传文件、播客产物和 LangGraph SQLite checkpoint 都在 `/app/data`，必须持久化和一起备份。
- `/health` 当前只返回固定的 `{"status":"healthy"}`，不能证明 SurrealDB、Migration 或 Worker 已经可用。
- `OPEN_NOTEBOOK_PASSWORD` 未配置时认证中间件会直接放行；生产环境不能只修改数据库密码。

## 代码证据地图

| 部署事实 | 代码证据 | 改造含义 |
|---|---|---|
| 单应用镜像三进程 | `Dockerfile`、`supervisord.conf` | Caddy 只代理 8502；Next.js 再把 `/api/*` 转到容器内 5055 |
| 本地持久化 | `open_notebook/config.py` | 上传文件与 LangGraph checkpoint 位于 `/app/data` |
| 数据库存储 | `docker-compose.yml` | SurrealDB 使用 RocksDB `/mydata`，当前直接暴露 8000 |
| 运行时 API 地址 | `frontend/src/app/config/route.ts`、`frontend/next.config.ts` | `API_URL` 是浏览器可访问地址，`INTERNAL_API_URL` 是 Next.js 到 FastAPI 的内部地址 |
| 认证边界 | `api/auth.py`、`api/main.py` | 单共享密码；`/docs`、`/openapi.json` 当前在免认证列表中 |
| 凭据加密 | `open_notebook/utils/encryption.py` | 加密密钥丢失会导致数据库内 Provider 凭据无法解密 |

## 选型

| 项目 | 选择 | 理由 |
|---|---|---|
| 操作系统 | Ubuntu/Debian LTS | Docker 文档和运维资料多；不在 Windows Server 原生运行 |
| 运行方式 | Docker Compose | 单服务器最简单；当前项目已有镜像和 Compose |
| HTTPS 入口 | Caddy | 配置短、自动申请和续期证书；不需要为单站点引入复杂网关 |
| 数据库 | 现有 SurrealDB + RocksDB | 数据与应用都在服务器；个人规模无需拆 PostgreSQL/Qdrant |
| AI 模型 | 首期云 API；可选远程/同机 Ollama | 云 API 不要求 GPU；隐私要求提高后再部署本地模型 |
| 文件 | 服务器持久卷 | 单实例足够；多副本前再迁移 MinIO/S3 |
| 发布 | 固定版本镜像 + 手动滚动升级 | 比自动追随 `latest` 更可控；验证稳定后再自动化 |

Next.js 官方同样建议自托管时在应用前使用反向代理：[Self-hosting](https://nextjs.org/docs/app/guides/self-hosting)。

## 需要新增的部署文件

实施时只新增最少文件：

1. `docker-compose.server.yml`：生产端口、私有网络、healthcheck、固定镜像版本、持久卷和 secrets。
2. `Caddyfile`：域名到 Open Notebook `8502` 的反向代理，并设置上传大小与长请求超时。
3. `.env.server.example`：只列变量名和安全说明，不包含真实密钥。
4. `scripts/backup.sh` 与 `scripts/restore.sh`：一致的备份格式和恢复入口。

不新增 Kubernetes、Terraform、Redis、对象存储或多用户服务。

## Compose 改造要求

### 网络与端口

- Caddy 加入 `public` 与 `private` 网络；Open Notebook 和 SurrealDB 只加入 `private`。
- SurrealDB 删除 `8000:8000` 公网映射。
- Open Notebook 删除 `5055:5055`；`8502` 仅对 Caddy 暴露，或绑定 `127.0.0.1`。
- 数据库凭据通过环境文件或 Docker secrets 注入，不写入 Compose。

### 持久化

- SurrealDB：持久化 `/mydata`。
- Open Notebook：持久化 `/app/data`，覆盖上传、SQLite checkpoint、播客产物，以及 opt-in 启用的 Docling/Crawl4AI 运行时下载缓存（容量影响见容量建议）。
- Caddy：持久化证书数据与配置。
- 为卷设置清晰稳定的名字，避免因 Compose 项目目录改名创建空卷。

### 稳定性

- 固定 Open Notebook 与 SurrealDB 的精确版本标签。
- 保留 `/health` 作为 Liveness；新增 Readiness 检查数据库连接与 Migration 状态。数据库连通性可复用 `api/routers/config.py` 的 `check_database_health()`（仅 `RETURN 1`，不查 migration），migration 状态需另查 `_sbl_migrations`。`GET /api/capabilities` 可作为 opt-in 运行时（Docling/Crawl4AI）可用性的运维探针，但运行时缺失属于降级而非未就绪，不应据此让实例 NotReady。Worker 通过命令心跳或测试任务单独验证，不能由 API 存活代替。
- 给 SurrealDB、API/UI 添加 healthcheck；应用等待数据库健康后启动。
- 使用 `restart: unless-stopped`。
- 设置合理的 CPU、内存和日志轮转上限，避免 FFmpeg/STT 或日志占满服务器。

## 生产配置

必须配置：

```dotenv
API_URL=https://notebook.example.com
INTERNAL_API_URL=http://localhost:5055
CORS_ORIGINS=https://notebook.example.com
OPEN_NOTEBOOK_PASSWORD=<至少 20 位随机值>
OPEN_NOTEBOOK_ENCRYPTION_KEY=<独立随机值>
SURREAL_USER=<非默认值>
SURREAL_PASSWORD=<独立随机值>
SURREAL_NAMESPACE=open_notebook
SURREAL_DATABASE=open_notebook
```

约束：

- 密码与加密密钥不能相同。
- 加密密钥单独离线备份；丢失后数据库中的 AI Provider 凭据无法解密。
- CORS 只允许正式域名。
- 不使用 `.env.example` 中已失效的 `BASIC_AUTH_*` 作为保护手段；当前代码读取的是 `OPEN_NOTEBOOK_PASSWORD`。
- 不在 Git、Shell history、日志或截图中暴露 secrets。
- `/docs`、`/openapi.json` 是否公网开放需要显式决定；个人生产实例默认由反向代理限制。
- Docling/Crawl4AI 等 opt-in 重型运行时通过 `OPEN_NOTEBOOK_ENABLE_DOCLING`、`OPEN_NOTEBOOK_ENABLE_CRAWL4AI`、`CRAWL4AI_API_URL` 按需启用；首次启动会联网安装并缓存到 `/app/data`。不需要文档 OCR 或 JS 渲染抓取时保持关闭，镜像更小、启动更快（[ADR-007](../decisions/ADR-007-optin-runtimes.md)）；离线/气隙环境无法完成首次安装，应保持关闭并在 `GET /api/capabilities` 中确认其不可用。

## 实施步骤

### 阶段 1：服务器基线

- 准备域名、固定公网 IP、Linux 用户与 SSH key。
- 安装 Docker Engine 与 Compose plugin。
- 防火墙仅开放 SSH、80、443；禁用密码 SSH 登录和 root 远程登录。
- 创建独立部署目录和只允许部署用户读取的 secrets 文件。

### 阶段 2：安全部署

- 使用生产 Compose 启动 SurrealDB、Open Notebook 和 Caddy。
- 首次启动后在容器私有网络检查 FastAPI `:5055/health`、数据库迁移和 Caddy 证书；公网仍只暴露前端域名。
- 从公网确认只能访问 HTTPS 域名，不能访问 `:5055` 和 `:8000`。
- 登录后完成 Notebook、上传、搜索、Chat 和模型凭据的端到端验证。

### 阶段 3：备份与恢复

- 每日使用 SurrealDB 的数据库感知导出或一致性快照备份数据库，再备份 `/app/data`；不要在数据库持续写入时直接复制 RocksDB 目录并假设它可恢复。
- 数据库导出与 `/app/data` 备份记录同一批次 ID 和时间点，避免 Source 记录存在但上传文件缺失。
- 保存部署配置和镜像版本，但不把 secrets 与普通备份放在同一位置。
- 定期执行恢复演练：在临时目录启动同版本容器，恢复数据并验证 Notebook、上传文件、聊天和凭据。
- 备份成功以“可恢复”为准，不以“脚本退出码为 0”为准。

### 阶段 4：升级与回滚

- 升级前记录当前镜像标签并完成备份。
- 先阅读版本说明和数据库 migration；拉取固定目标版本后重启。
- 验证健康检查和核心用户流程，再更新部署记录。
- 失败时回滚应用镜像；若新版本已执行不可逆 migration，则按对应版本文档恢复数据库备份，不能只回滚容器。

### 阶段 5：手机与 Windows 验收

- Windows Chrome/Edge、iPhone Safari、Android Chrome 均通过同一域名访问。
- 检查侧栏、上传、来源列表、Notebook 三栏、聊天输入和设置页在 360/390/768px 下可用。
- 长时间 Chat、视频转写和文件上传不会被代理默认超时中断。
- Ask 的 SSE 流式响应能够逐块到达浏览器，反向代理没有把完整回答缓冲到最后一次性返回。

## 运维最小集

- `docker compose ps`：服务状态。
- FastAPI `:5055/health`：仅从容器/服务器内部执行的应用存活检查。
- `docker stats`：CPU/内存异常。
- 宿主机磁盘告警：RocksDB、上传、临时音视频和日志都可能增长。
- Caddy 访问日志与应用错误日志：设置轮转，不记录 Authorization 和模型密钥。
- 记录 API/Worker 重启次数、任务队列深度、任务失败率、磁盘余量和备份最后成功时间。
- 每月检查镜像安全更新；先测试再升级，不自动追随 `latest`。

## 容量建议

普通文本/PDF、调用云模型的个人实例可以从 `2 vCPU / 4 GB RAM / 40 GB SSD` 起步；大量本地视频转写建议至少 `4 vCPU / 8 GB RAM`，磁盘按视频临时文件留余量。启用 Docling 会额外占用多百 MB 到数 GB 的 ML 栈与模型缓存，Crawl4AI 会捆绑一个 Chromium 浏览器，应在 `/app/data` 磁盘与内存预算中预留；具体规格以真实文件和任务耗时压测为准。

如果同机运行 Ollama、Speaches 或大型 Whisper 模型，AI 推理会成为主要资源消耗，应单独评估 GPU、显存与模型大小，不能沿用 Web 应用规格。

## 后续升级触发条件

只有出现以下情况才增加复杂度：

- **对象存储**：需要 API/Worker 多副本，或单机文件备份过慢。
- **独立 Worker**：视频/STT 任务明显拖慢普通任务。
- **数据库 HA**：无法接受单机故障恢复时间。
- **Kubernetes**：确实需要多节点调度、自动恢复和滚动发布。
- **多用户架构**：出现独立账号、团队空间和数据隔离需求；届时增加 `tenant_id/owner_id`、JWT/RLS 和请求级凭据，不与本计划混做。

## 验收清单

- [ ] HTTPS 有效，HTTP 自动跳转 HTTPS。
- [ ] 服务器重启后服务自动恢复，数据仍存在。
- [ ] 公网无法连接 5055、8000。
- [ ] 默认数据库密码和示例加密密钥均已替换。
- [ ] CORS 只允许正式域名。
- [ ] 手机与 Windows 浏览器可完成核心流程。
- [ ] 100MB 以内上传和长耗时 AI 请求不被代理提前断开。
- [ ] 每日异机备份存在，并成功完成一次全量恢复演练。
- [ ] 镜像版本可追溯，升级失败有明确回滚路径。
- [ ] Liveness、Readiness 和 Worker 可用性是三个独立检查。
- [ ] Ask SSE 经 Caddy 后仍能持续流式返回。
- [ ] 备份包含数据库、`/app/data`、镜像版本和加密密钥恢复说明，并完成恢复演练。

## 面试表达

### 30 秒回答

这个项目当前是单用户、单数据库、单应用镜像，镜像里由 Supervisor 运行 Next.js、FastAPI 和 Worker，所以我没有把它改造成 Kubernetes 或微服务。服务器部署只在现有容器前增加 Caddy，把 FastAPI 和 SurrealDB 留在私有网络，并补齐共享密码、凭据加密、Readiness、数据库一致性备份和恢复演练。扩容只有在多用户、共享存储或单机故障恢复时间真的不满足时才启动。

### 高频追问

**为什么不能只备份 RocksDB 目录？** 数据库仍在写入时直接复制文件可能得到不一致状态；应使用数据库感知导出或受控快照，并与 `/app/data` 使用同一批次标识。

**为什么要区分 Liveness 和 Readiness？** 进程活着不代表数据库、Migration 和 Worker 可用；混在一个健康检查里会导致代理把请求发给尚未准备好的实例。

**为什么不用 Kubernetes？** 当前只有单实例和个人访问，没有多节点调度、自动故障切换或多团队运维需求；Compose 的部署、备份和回滚成本更低。

**如何证明部署可靠？** 用重启恢复、端口暴露扫描、SSE/上传端到端测试、异机备份和完整恢复演练证明，而不是只看容器状态为 Running。
