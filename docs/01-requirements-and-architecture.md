# 01. 需求规格与系统架构总览

## 1. 项目定位与边界

### 1.1 问题背景
个人在日常学习与工作中同时接收来自多个微信群（课程群、班级群、实验室群、项目群）、钉钉、超星学习通等平台的通知。这些通知普遍存在以下痛点：
- **高度碎片化**：一条完整通知常拆分成 3–5 条连发消息，或藏在通知长截图、群公告、引用回复、腾讯文档/问卷星小程序卡片中。
- **跨群重复与事后变更**：同一则通知会在 3–4 个群被重复转发；发送者常在数小时后补充“截止时间延后到周五晚 8 点”或“活动取消”。
- **高噪声与高漏报风险**：日常水群消息极多，容易把真正的 DDL（Deadline）淹没。
- **Linux 微信生态的封号风险**：传统网页版 `itchat` 已失效，逆向 iPad 协议（如 Gewechat 等）大面积停更且主力号面临极高风控封号风险。

### 1.2 核心目标（First Branch vs Future Branches）
- **First Branch（本期范围）**：
  1. 建立**平台无关的多源消息接入核心（Noticer Core）**，同时支持 **Push（实时推送）** 与 **Pull（定时轮询）** 两种采集范式。
  2. 实现首个生产级采集 Sidecar：`noticer-wechat-bridge`——在远程 Linux 主机上通过 Docker 运行官方 Linux 微信 4.x（Xvfb/noVNC），采用**纯只读 WCDB/SQLCipher WAL 文件监听**获取白名单会话消息，不篡改协议、不主动经个微发消息，最大化保障主力账号安全。
  3. 实现**混合 AI 提取流水线**：会话白名单与精细子规则初筛 → 滑动时间窗聚合 → 文本/视觉模型分离的 OpenAI 兼容推理（支持隐私正则脱敏）→ 跨群语义去重 & 改期自动更新 → 基于置信度的双轨分流（高置信直入待办，中低置信入收件箱待确认）。
  4. 实现与同主机 **Muse（基于官方 iLink / ClawBot）的双向解耦集成**：早晚定时汇总、临期/紧急待办强提醒、微信掉线告警由 Noticer 触发 Muse 送达微信；用户也可在微信里直接向 Muse 查询、勾选完成或审核待办；并内置 SMTP/通用 Webhook 备用兜底通道。
  5. 提供**轻量移动端自适应 Web 看板**（Vue 3 + Tailwind）与**只读 ICS 日历订阅**（可导入 Apple/Google 日历与滴答清单等）。
- **Future Branches（架构预留、本期不实现具体采集器）**：
  - 钉钉采集器（Push：Stream 模式 / 群机器人 / 应用回调）
  - 超星学习通采集器（Pull：定时轮询作业/通知/考试 DDL）
  - IMAP 邮箱 / RSS / QQ 等其他消息源
- **明确非目标（Non-Goals）**：
  - 不做多租户 SaaS、不做企业级 RBAC 权限体系。
  - 首期不做通过个人微信客户端主动发消息/自动回复群聊功能（坚持只读以保账号安全）。
  - 首期不做 PDF/Word 大文档深度解析与语音 ASR 转写（仅结构化标记“含附件/语音需查看”并保留来源证据）。

---

## 2. 功能与非功能需求清单

### 2.1 功能需求矩阵

| 模块 | 需求编号 | 详细要求 |
| :--- | :--- | :--- |
| **采集与过滤** | FR-01 | 支持从 Linux 微信容器同步会话/群聊/联系人列表，用户在 Web 看板勾选加入监听白名单 |
| | FR-02 | 每个白名单会话可独立配置监听策略：全员监听 / 仅指定发件人 / 仅群公告 / 含 `@所有人` / 关键词正则命中 |
| | FR-03 | 解析文本、群公告、引用回复（附带被引用原文）、小程序/链接卡片（标题/描述/URL）、图片（VLM/OCR 提取）；PDF/Word/语音记录占位提示 |
| | FR-04 | 微信容器心跳巡检与掉线检测：进程异常、WCDB 密钥失效、掉线等待扫码时在 2 分钟内触发告警推送 |
| **AI 提取与去重** | FR-05 | 滑动时间窗聚合（默认 60–90 秒），将同会话内连续拆分发言合并为一个语义批次再调用 LLM |
| | FR-06 | 支持独立配置文本 LLM 与视觉 VLM（统一 OpenAI 兼容协议，支持 DeepSeek/Qwen/硅基流动/本地 Ollama），支持发送前可配置正则脱敏 |
| | FR-07 | 跨群语义去重：同一事项被多群转发时合并到已有 Todo 并追加来源记录，不重复建项 |
| | FR-08 | 变更追踪：识别“DDL 延后/地点更改/取消”等补充消息，自动更新已有 Todo 字段并写入 `todo_revisions` 审计日志 |
| | FR-09 | 置信度分流：置信度 `>= 0.80`（可配）自动进入 `todo` 正式列表；`0.45 ~ 0.79` 进入 `pending_confirm` 待确认收件箱；`< 0.45` 标记为非待办忽略 |
| **待办与看板** | FR-10 | 轻量移动端自适应 Web 看板：待办视图（按 DDL/优先级/状态筛选）、收件箱一键通过/编辑/忽略、原文溯源抽屉、规则/模型/推送配置页、微信状态页 |
| | FR-11 | 完整待办生命周期：`pending_confirm` → `todo` → `in_progress` → `done` / `ignored` / `cancelled`，支持手动新增与编辑 |
| | FR-12 | 提供标准 RFC 5545 只读 **ICS 日历订阅 URL**（独立 256-bit 随机 Token，可一键重置），包含未完成且带 DDL 的待办 |
| **推送与 Muse 联动** | FR-13 | 每日早晚定时汇总推送（默认 `08:30` 与 `21:00`，可配置）、高优/24h 内临期新待办即时推送、DDL 倒计时提醒（默认提前 24h 与 2h）、待办改期通知 |
| | FR-14 | 通过本地签名 Outbound Webhook 推送给同主机 Muse，由 Muse 经 iLink/ClawBot 发往用户微信；推送失败或 Muse 不可达时自动降级到备用通道（SMTP/通用 Webhook） |
| | FR-15 | 暴露本地 Agent REST API 与 `noticer-cli`，配合《Muse 专属执行文档》支持用户在微信直接让 Muse 查待办、勾完成、审收件箱 |
| **数据运维** | FR-16 | 原始消息正文与下载图片缓存默认保留 30 天自动清理（保留 Todo 的最小来源摘要快照）；结构化待办永久保留 |
| | FR-17 | 每日凌晨执行 SQLite 在线热备份（`.backup` API），本地轮转保留最近 7 份快照 |

### 2.2 非功能需求指标

| 维度 | 目标指标 | 实现保障 |
| :--- | :--- | :--- |
| **账号安全性** | 个人微信零协议注入、零主动群发 | 仅使用官方 Linux 微信 4.x 客户端 + 只读本地 WCDB WAL；下行消息走官方合规 iLink/ClawBot（经 Muse） |
| **端到端延迟** | 微信消息落盘 → 聚合窗口结束 → 待办入库 `< 2 分钟`（不含用户自定义聚合等待时间时 `< 15 秒`） | `inotify`/轮询 WAL 亚秒级感知 + 异步队列 + 超时控制 |
| **资源占用** | 推荐 `2C 4GB` 流畅运行；`2C 2GB` 主机在开启 Swap 与内存限额下可稳定运行 | `noticer-core` 约 120–250MB RAM（SQLite 零额外 DB 容器）；微信容器可限额 `1.0–1.5GB` |
| **可靠性与幂等** | 容器重启不丢消息、不重复建待办、不重复发提醒 | Sidecar 本地 SQLite 持久化游标 + Core `(platform, external_msg_id)` 唯一约束 + 推送幂等键 |
| **公网安全性** | 零裸奔：私密聊天与桌面微信绝不暴露在无保护公网 | `noVNC` 仅听 `127.0.0.1`；Caddy 强制 HTTPS 并拦截 `/internal/*` 与 `/api/v1/agent/*`；JWT + Argon2id |

---

## 3. 系统总体架构

### 3.1 分层逻辑架构

```mermaid
flowchart TB
    subgraph ExternalSources["外部消息源（多平台扩展）"]
        WX["个人微信（First Branch）"]
        DT["钉钉（预留：Push Stream/Webhook）"]
        CX["学习通（预留：Pull 定时轮询）"]
    end

    subgraph SidecarLayer["采集 Sidecar 层（解耦进程/容器）"]
        WXB["noticer-wechat-bridge\nLinux微信4.x + Xvfb/noVNC + WCDB WAL只读"]
        DTB["dingtalk-adapter（预留）"]
        CXB["chaoxing-poller（预留）"]
    end

    subgraph Core["noticer-core（Python 3.12 / FastAPI 单体核心）"]
        ING["Ingestion Gateway\n/internal/v1/ingest + 幂等校验"]
        RULE["规则初筛引擎\n白名单 / 发件人 / 公告 / 关键词"]
        WIN["滑动时间窗聚合器\n60-90s 连续消息合并"]
        AI["混合 AI 流水线\n脱敏 + VLM/OCR + LLM提取 + 去重改期"]
        SVC["Todo & Inbox 领域服务\n置信度分流 + 审计日志"]
        SCHED["APScheduler 调度中心\n早晚报 / DDL倒计时 / TTL清理 / 热备"]
        NOTIFY["Notifier 分发器\nWebhook签名推送 + 重试 + 备用降级"]
        API["API & 静态前端托管\nWeb JWT API / ICS / Agent API"]
        DB[("SQLite WAL\nnoticer.db + 本地媒体缓存")]
    end

    subgraph HostIntegration["同主机 Muse 与外网入口"]
        MUSE["Muse Agent（远程主机常驻）\n持有官方 iLink / ClawBot 连接"]
        FALLBACK["备用通道（SMTP / 通用 Webhook）"]
        CADDY["Caddy 2 HTTPS 反向代理"]
        USER_WEB["用户手机/PC 浏览器 & 日历订阅"]
        USER_WX["用户微信（ClawBot 对话窗）"]
    end

    WX --> WXB
    DT -.-> DTB
    CX -.-> CXB

    WXB -->|"HTTP POST NormalizedMessage\nDocker 内网"| ING
    DTB -.->|"同协议 Push"| ING
    CXB -.->|"同协议 Pull->Push"| ING

    ING --> DB
    ING --> RULE --> WIN --> AI --> SVC --> DB
    SCHED --> DB
    SCHED --> NOTIFY
    SVC -->|"紧急/改期事件"| NOTIFY

    NOTIFY -->|"HMAC 签名 Webhook\n127.0.0.1 / host.docker.internal"| MUSE
    NOTIFY -.->|"失败自动降级"| FALLBACK
    MUSE -->|"官方 iLink / ClawBot\n主动推送"| USER_WX
    USER_WX -->|"微信问 Muse 查/改待办"| MUSE
    MUSE -->|"本地 Agent API / CLI"| API

    USER_WEB -->|"HTTPS 443"| CADDY --> API --> DB
```

### 3.2 容器部署与网络隔离拓扑

```mermaid
flowchart LR
    subgraph PublicNet["公网 Internet"]
        BROWSER["手机/PC 浏览器 & 日历App"]
        SSH_CLIENT["管理员 SSH / Tailscale"]
    end

    subgraph LinuxHost["Muse 远程 Linux 主机"]
        subgraph HostNet["宿主机 127.0.0.1 本地回环"]
            MUSE_PROC["Muse Runtime + iLink/ClawBot\nWebhook Receiver :18790"]
            NOVNC_PORT["127.0.0.1:16080 -> noVNC"]
            CORE_LOCAL["127.0.0.1:8000 -> noticer-core"]
        end

        subgraph DockerNet["Docker 隔离网桥 noticer-net"]
            CADDY_C["caddy:2\n0.0.0.0:80/443"]
            CORE_C["noticer-core\n:8000"]
            WX_C["noticer-wechat-bridge\n:8090(health) / :6080(noVNC)"]
        end

        subgraph Volumes["宿主机持久化卷 /opt/noticer/data"]
            V_DB["core/noticer.db + backups/"]
            V_MEDIA["core/media_cache/ (30天TTL)"]
            V_WX["wechat/xwechat_files/ + cursor.db"]
        end
    end

    BROWSER -->|"HTTPS 443"| CADDY_C
    CADDY_C -->|"放行 / /api/v1/* /ics/*\n拒绝 /internal/* /api/v1/agent/*"| CORE_C
    SSH_CLIENT -->|"SSH -L 16080:127.0.0.1:16080"| NOVNC_PORT --> WX_C
    WX_C -->|"Docker 内网 POST :8000/internal/v1/*"| CORE_C
    CORE_C -->|"host.docker.internal:18790"| MUSE_PROC
    MUSE_PROC -->|"127.0.0.1:8000/api/v1/agent/*"| CORE_LOCAL --> CORE_C

    CORE_C --- V_DB
    CORE_C --- V_MEDIA
    WX_C --- V_WX
```

### 3.3 端口与网络访问权限矩阵

| 服务 | 容器端口 | 宿主机绑定 | 允许访问方 | 鉴权方式 |
| :--- | :--- | :--- | :--- | :--- |
| `caddy` | `80`, `443` | `0.0.0.0:80/443` | 公网浏览器、日历 App | TLS 1.2/1.3 + 路由白名单拦截 |
| `noticer-core` | `8000` | `127.0.0.1:8000` | Caddy（Docker 内网）、同主机 Muse、本地 CLI | 分路径鉴权：Web JWT / Adapter Bearer / Muse Bearer / ICS Token |
| `noticer-wechat-bridge` (noVNC) | `6080` | `127.0.0.1:16080` | 仅 SSH 隧道或 Tailscale 管理员 | noVNC 密码 + 回环隔离（严禁绑定 `0.0.0.0`） |
| `noticer-wechat-bridge` (控制 API) | `8090` | 不映射（仅 Docker 内网） | 仅 `noticer-core` | `X-Bridge-Secret` 请求头 |
| Muse Webhook Receiver | — | `127.0.0.1:18790`（或 Docker 网桥网关 IP） | 仅 `noticer-core` | `X-Noticer-Signature` HMAC-SHA256 |

---

## 4. 端到端核心时序流

### 4.1 微信群通知 → 结构化待办 → Muse 即时/定时推送

```mermaid
sequenceDiagram
    autonumber
    participant Group as 微信群通知
    participant WX as noticer-wechat-bridge
    participant Core as noticer-core
    participant LLM as OpenAI兼容 Text/VLM
    participant DB as SQLite (WAL)
    participant Muse as Muse (iLink/ClawBot)
    participant User as 用户微信/浏览器

    Group->>WX: 群内连发 2 条文字 + 1 张通知截图
    WX->>WX: WAL 变更触发 -> SQLCipher 只读解密 + 增量游标推进
    WX->>Core: POST /internal/v1/ingest/messages (含图片二进制/引用)
    Core->>DB: 幂等写入 raw_messages（去重 external_msg_id）
    Core->>Core: 规则初筛（命中白名单 + 子规则）
    Core->>DB: 放入滑动时间窗批次 message_batches（等待 75s 静默）
    Note over Core: 75 秒内收到第 2、3 条，合并到同一批次并顺延窗口（上限 180s）
    Core->>LLM: 若含图片 -> 先调用 VLM/OCR 提取图内文本
    Core->>DB: 检索近 14 天活跃待办摘要（供去重与改期对照）
    Core->>LLM: 正则脱敏 -> 发送聚合文本 + 活跃待办上下文 -> JSON Schema 输出
    LLM-->>Core: 返回动作（create/update/merge_source/ignore）+ 置信度

    alt 动作=create 且 置信度 >= 0.80
        Core->>DB: 创建 Todo(status=todo) + 写入 todo_sources
        opt 优先级=urgent 或 DDL < 24h
            Core->>Muse: POST Outbound Webhook (event=urgent_todo_created, HMAC签名)
            Muse->>User: 经官方 iLink/ClawBot 推送紧急待办卡片
        end
    else 置信度 0.45 ~ 0.79
        Core->>DB: 创建 Todo(status=pending_confirm) 进入收件箱
    else 动作=update（如 DDL 改期）
        Core->>DB: 更新原 Todo + 写入 todo_revisions + 追加 todo_sources
        Core->>Muse: POST Outbound Webhook (event=todo_updated)
        Muse->>User: 推送“待办已自动更新”通知
    end

    Note over Core,Muse: 每日 08:30 / 21:00 调度触发早晚报
    Core->>DB: 汇总今日/临期/收件箱待确认条目
    Core->>Muse: POST Outbound Webhook (event=daily_digest_morning)
    Muse->>User: 经 iLink/ClawBot 送达结构化每日汇总
```

### 4.2 待办生命周期状态机

```mermaid
stateDiagram-v2
    [*] --> pending_confirm: AI 提取（置信度 0.45~0.79）
    [*] --> todo: AI 提取（置信度 >= 0.80）或手动新建

    pending_confirm --> todo: 用户/Muse 一键确认通过
    pending_confirm --> ignored: 用户/Muse 一键忽略（误报）

    todo --> in_progress: 用户开始处理
    todo --> done: 用户/Muse 标记完成
    todo --> cancelled: AI 识别“通知取消”或用户取消
    todo --> ignored: 用户事后标记无需处理

    in_progress --> done: 标记完成
    in_progress --> todo: 退回待办
    in_progress --> cancelled: 取消

    done --> todo: 重新打开
    ignored --> todo: 误删恢复
    cancelled --> todo: 恢复待办
```

---

## 5. 架构关键设计决策记录（ADR 摘要）

| ADR | 决策 | 放弃的方案 | 核心理由 |
| :--- | :--- | :--- | :--- |
| **ADR-01** | 微信采集独立为 Docker Sidecar，经标准 HTTP API 推给 Core | Core 进程直接读取微信 DB | ① 微信 GUI 容器依赖 Xvfb/ptrace/特定 Debian 库，与核心服务隔离可避免污染；② 迫使多平台 Ingestion 协议从 Day 1 接受实战验证，未来接钉钉/学习通零侵入 |
| **ADR-02** | 微信容器坚持纯只读 WCDB/SQLCipher WAL，不做主动回复 | Pad 协议 / Hook / AT-SPI2 模拟发消息 | 2025–2026 年腾讯对非官方协议打击严厉；只读官方 Linux 客户端接近零封号风险，而下行通知天然交给官方合规的 Muse iLink/ClawBot 通道 |
| **ADR-03** | Noticer 经同主机 Muse 推送 iLink，绝不直连 iLink `getupdates` | Noticer 内置第二套 iLink Client | 腾讯 iLink 对单微信号 `getupdates` 实施独占锁，双实例会互相踢下线且破坏 `context_token` 上下文 |
| **ADR-04** | 默认使用 SQLite WAL 单文件库，ORM 保持 PostgreSQL 兼容 | 首期部署 PostgreSQL + Redis | 单用户场景 SQLite WAL 轻松支撑万级日消息与毫秒级查询，节省 300–500MB 内存并实现“复制单文件即备份” |
| **ADR-05** | 滑动时间窗聚合 + 活跃待办上下文注入 LLM | 逐条消息无状态调 LLM | 群通知普遍拆条发送且跨群转发，聚合 + 上下文注入可将重复建单率降低 80% 以上，同时原生支持“DDL 改期自动更新” |
