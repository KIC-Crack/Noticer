# Noticer 架构与详尽开发文档

> **Noticer** 是一款面向个人自部署（Linux）的**多平台智能消息聚合与待办管家**。首期（First Branch）聚焦以接近零封号风险的只读方式接入**个人微信**，通过「规则初筛 + 滑动窗口聚合 + 混合 AI 多模态理解 + 语义去重与改期追踪」将群聊和私聊中的碎片通知提炼为结构化待办，并与同主机上的 **Muse（经腾讯官方 iLink / ClawBot 通道）** 实现双向推送与交互，同时提供轻量移动端自适应 Web 看板与只读 ICS 日历订阅。

---

## 1. 文档总目录

| 编号 | 文档 | 核心内容 | 适用读者 |
| :--- | :--- | :--- | :--- |
| 01 | [需求规格与系统架构总览](./01-requirements-and-architecture.md) | 产品边界、功能与非功能需求、分层架构、Docker 容器拓扑、网络与端口矩阵、端到端时序流、状态机与安全架构 | 全体开发者 / 架构师 |
| 02 | [核心领域模型与数据库设计](./02-domain-model-and-database.md) | 领域实体关系（ER）、全局枚举契约、SQLite (WAL) 13 张业务表完整 DDL、索引策略、PostgreSQL 兼容迁移方案、30 天 TTL 清理与每日在线热备 | 后端开发者 |
| 03 | [统一多平台接入协议与微信 Sidecar 详设](./03-ingestion-protocol-and-wechat-sidecar.md) | `NormalizedMessage` 统一契约、Push/Pull 双模接入协议、钉钉/学习通预留扩展架构、Linux 官方微信 4.x Docker（Xvfb/noVNC + WCDB/SQLCipher WAL 只读监听 + 密钥提取 + 掉线巡检）详尽设计 | 后端 / Sidecar 开发者 |
| 04 | [混合 AI 提取流水线与 Prompt 规范](./04-ai-extraction-pipeline.md) | 白名单与子规则引擎、滑动时间窗聚合算法、图片 VLM/OCR 与附件/语音占位处理、OpenAI 兼容抽象与正则隐私脱敏、结构化提取/去重/改期 Prompt 模板与 JSON Schema、置信度分流机制 | AI / 后端开发者 |
| 05 | [REST API、CLI 与轻量 Web 看板规范](./05-api-and-frontend-spec.md) | 完整 REST API 契约（Web JWT / 内部 Sidecar / Muse Agent / ICS 订阅）、错误码体系、`noticer-cli` 设计、Vue 3 + Vite + TypeScript + Tailwind 移动端自适应看板页面与状态流 | 前端 / 后端开发者 |
| 06 | [Linux Docker 部署、安全加固与运维手册](./06-linux-deployment-and-ops.md) | `docker-compose.yml` 生产编排、Caddy HTTPS 与 `noVNC` 零裸奔加固、主机硬件自检脚本、2GB 低配 Swap/cgroups 调优、备份恢复、健康巡检与故障排查 SOP | 运维 / 部署人员 / Muse |
| 07 | [Muse 专属对接与自动化执行文档](./07-muse-integration-runbook.md) | **专为远程主机 Muse Agent 编写的机器可执行 Runbook**：环境探测、Noticer 部署与验收、Outbound Push Webhook → iLink/ClawBot 推送桥接（严格规避 `getupdates` 独占锁）、微信双向查/改/审待办 Skill/工具契约 | **远程主机 Muse Agent** / 运维 |
| 08 | [仓库目录规范、开发里程碑与验收清单](./08-implementation-roadmap.md) | Monorepo 工程目录结构、6 个可落地开发阶段（M0–M5）、单元测试/集成测试/黄金数据集评估策略、First Branch 上线验收清单 | 开发者 / 项目管理 |
| 09 | [v0.1 代码审计缺口与整改实施方案](./09-v0.1-gap-remediation-plan.md) | 基于 v0.1 源码实测的 P0/P1/P2 缺口清单（Linux 微信 4.x WCDB 多库/密钥/图片解密、脚本 Shebang、无域名远程访问、Muse 推送超时降级与体验优化）及 3 批次落地计划 | 开发者 / 运维 |
| 10 | [无 Docker 原生部署与无公网 IP/域名远程访问实施方案](./10-non-docker-and-nat-traversal-spec.md) | 针对 Muse 远程主机无法运行 Docker 且无公网 IP/域名的完整替代架构：单进程双端口零 Caddy 硬隔离、用户态 `supervisord`/`systemd --user` 原生部署、Tailscale(含无 root 用户态)/Cloudflare/国内穿透方案、以及微信采集器本机原生 vs 分离节点双模式 | 开发者 / 运维 / **Muse Agent** |

---

## 2. 推荐阅读路径

### 路径 A：人类开发者（从零编码实现 First Branch）
1. 先读 [01-requirements-and-architecture.md](./01-requirements-and-architecture.md) 建立全局架构、端口与安全边界心智。
2. 再读 [02-domain-model-and-database.md](./02-domain-model-and-database.md) 锁定数据库 DDL 与全局枚举常量。
3. 并行推进三大核心模块实现：
   - 采集层：[03-ingestion-protocol-and-wechat-sidecar.md](./03-ingestion-protocol-and-wechat-sidecar.md)
   - AI 引擎：[04-ai-extraction-pipeline.md](./04-ai-extraction-pipeline.md)
   - 接口与前端：[05-api-and-frontend-spec.md](./05-api-and-frontend-spec.md)
4. 参考 [06-linux-deployment-and-ops.md](./06-linux-deployment-and-ops.md) 与 [08-implementation-roadmap.md](./08-implementation-roadmap.md) 完成容器化打包与端到端验收。

### 路径 B：远程主机 Muse Agent（部署与双向联动）
1. **直接从 [07-muse-integration-runbook.md](./07-muse-integration-runbook.md) 开始执行**。该文档已内联环境探测命令、配置契约、Webhook 签名验签逻辑、iLink/ClawBot 推送约束与 CLI/API 查改指令。
2. 如需调整宿主机内存限制、Caddy 反代或排障，查阅 [06-linux-deployment-and-ops.md](./06-linux-deployment-and-ops.md)。

---

## 3. 核心技术栈与全局约定一览

| 层次 | 选型与约定 |
| :--- | :--- |
| **后端核心 (`noticer-core`)** | Python 3.12 + FastAPI + Pydantic v2 + SQLAlchemy 2.0 (async) + Alembic + APScheduler 3.x + httpx |
| **持久化存储** | SQLite 3（`WAL` 模式 + `busy_timeout=5000` + `foreign_keys=ON`），ORM 层保持 PostgreSQL 15+ 迁移兼容 |
| **微信采集 Sidecar (`noticer-wechat-bridge`)** | Docker（Ubuntu 22.04/24.04 x86_64）+ Linux 官方微信 4.x + Xvfb + TigerVNC/noVNC + `wcdb-key-tool` 密钥提取 + `inotify`/`fanotify` WAL 只读监听 + `pysqlcipher3`/SQLCipher 4 解析器 |
| **AI 推理与多模态** | 统一 OpenAI-Compatible HTTP Client（文本模型与视觉模型独立配置，默认 DeepSeek/Qwen/硅基流动，原生兼容本地 Ollama） |
| **前端看板 (`noticer-web`)** | Vue 3 (Composition API) + Vite + TypeScript + Tailwind CSS + Pinia，编译静态产物由 `noticer-core` 或 Caddy 托管 |
| **推送与双向交互主通道** | 同主机 **Muse**（经腾讯官方 **iLink / ClawBot** 协议送达个人微信，Noticer 不直接建立 iLink 长轮询）；备用通道：SMTP 邮件 / 通用 Webhook |
| **反向代理与安全** | Caddy 2（自动 HTTPS + 拦截 `/internal/*` 与 `/api/v1/agent/*` 外网访问）；`noVNC` 严格绑定 `127.0.0.1:16080`；Web 看板采用单用户 Argon2id + JWT；ICS 订阅采用独立可重置长随机 Token |
| **时区与时间标准** | 数据库统一存 UTC ISO-8601（带 `Z` 或统一 UTC Timestamp），LLM 推理、前端展示与日报调度统一按 `NOTICER_TIMEZONE`（默认 `Asia/Shanghai`）换算 |
