# 08. 仓库目录规范、开发里程碑与验收清单

## 1. Monorepo 推荐目录结构

在进入代码开发阶段后，建议在 `E:\AI-Projects\Noticer` 下采用清晰的 Monorepo 结构，保持 `noticer-core`、`noticer-web`、`bridges/wechat-linux` 与 `cli` 边界清晰、可独立测试与容器构建：

```text
Noticer/
├── docs/                                  # 架构与详尽开发文档（本目录）
│   ├── README.md
│   ├── 01-requirements-and-architecture.md
│   ├── 02-domain-model-and-database.md
│   ├── 03-ingestion-protocol-and-wechat-sidecar.md
│   ├── 04-ai-extraction-pipeline.md
│   ├── 05-api-and-frontend-spec.md
│   ├── 06-linux-deployment-and-ops.md
│   ├── 07-muse-integration-runbook.md
│   └── 08-implementation-roadmap.md
├── backend/                               # noticer-core (Python 3.12 / FastAPI)
│   ├── pyproject.toml                     # uv / poetry 依赖与 ruff / mypy / pytest 配置
│   ├── Dockerfile                         # 多阶段构建（内嵌 frontend/dist 静态产物）
│   ├── alembic.ini
│   ├── alembic/versions/
│   ├── app/
│   │   ├── main.py                        # FastAPI 入口、生命周期、APScheduler 启动、静态路由托管
│   │   ├── config.py                      # Pydantic Settings 与环境变量校验
│   │   ├── db/
│   │   │   ├── session.py                 # SQLite WAL PRAGMA 钩子与 async engine
│   │   │   ├── models.py                  # 13 张核心表 SQLAlchemy 2.0 ORM 模型
│   │   │   └── security.py                # Argon2id / JWT / Fernet 配置加密 / HMAC 验签
│   │   ├── schemas/                       # 全局枚举与 Pydantic v2 请求/响应契约
│   │   ├── api/
│   │   │   ├── auth.py                    # /api/v1/auth/*
│   │   │   ├── todos.py                   # /api/v1/todos/* 与 /api/v1/media/*
│   │   │   ├── channels.py                # /api/v1/channels/* 与 /api/v1/adapters/*
│   │   │   ├── settings.py                # /api/v1/settings/* 与 /api/v1/logs/*
│   │   │   ├── ics.py                     # /ics/{ics_token}/todos.ics
│   │   │   ├── agent.py                   # /api/v1/agent/*（Muse 专属）
│   │   │   └── internal_ingest.py         # /internal/v1/*（Sidecar 接入）
│   │   ├── services/
│   │   │   ├── ingestion.py               # 幂等落库、撤回联动
│   │   │   ├── rule_engine.py             # Stage 1 确定性规则初筛
│   │   │   ├── aggregator.py              # Stage 2 滑动时间窗聚合
│   │   │   ├── multimodal.py              # Stage 3 表情包过滤、VLM/OCR、附件占位
│   │   │   ├── redaction.py               # Stage 4 正则隐私脱敏
│   │   │   ├── llm_client.py              # Stage 5 OpenAI 兼容客户端、重试、日志
│   │   │   ├── extractor.py               # Prompt 组装、活跃待办上下文注入、JSON 自修复
│   │   │   ├── todo_router.py             # Stage 6 RapidFuzz 二次去重、置信度分流、审计
│   │   │   ├── notifier.py                # Muse Webhook 签名推送、Outbox 文件兜底、SMTP 降级
│   │   │   └── digest_builder.py          # 早晚日报与临期倒计时文案生成器
│   │   ├── adapters/
│   │   │   ├── base.py                    # BasePullAdapter 抽象基类（为学习通/邮箱预留）
│   │   │   └── registry.py                # 平台适配器注册表
│   │   └── tasks/
│   │       ├── scheduler.py               # 早晚报、DDL 倒计时、适配器心跳巡检
│   │       ├── retention.py               # 30 天 TTL 原始消息与媒体清理
│   │       └── backup.py                  # 每日 SQLite 在线热备 + 7 份轮转
│   └── tests/
│       ├── unit/                          # 规则、窗口、脱敏、去重、ICS、签名单元测试
│       ├── integration/                   # FastAPI + 临时 SQLite 端到端链路测试
│       └── golden_dataset/                # 真实脱敏中文群通知黄金评测集（50+ 样本）
├── frontend/                              # noticer-web (Vue 3 + Vite + TS + Tailwind)
│   ├── package.json
│   ├── vite.config.ts
│   └── src/
│       ├── api/                           # 类型化 HTTP 客户端
│       ├── stores/                        # Pinia 状态（auth / todos / channels / settings）
│       ├── views/                         # BoardView / InboxView / ChannelsView / SettingsView / LoginView
│       └── components/                    # TodoCard / EvidenceDrawer / RuleDrawer / StatusBadge
├── bridges/
│   ├── wechat-linux/                      # First Branch: noticer-wechat-bridge
│   │   ├── Dockerfile                     # Ubuntu 22.04/24.04 + 锁定版本 Linux 微信 4.x + Xvfb/noVNC
│   │   ├── supervisord.conf
│   │   └── bridge/
│   │       ├── daemon.py                  # 主循环、心跳、白名单同步、:8090 控制 API
│   │       ├── key_manager.py             # WCDB/SQLCipher 4 密钥提取与校验缓存
│   │       ├── wcdb_reader.py             # 只读 SQLCipher 4 + Schema 自适应 + 水位游标
│   │       ├── watcher.py                 # inotify WAL 监听 + 5s 兜底轮询
│   │       ├── parser.py                  # 文本/公告/引用/卡片/XML/图片 .dat 解密解析
│   │       └── outbox.py                  # 本地 SQLite 断网缓存与退避重投
│   ├── dingtalk/                          # (预留占位 README + 契约模板)
│   └── chaoxing/                          # (预留占位 README + BasePullAdapter 骨架)
├── cli/                                   # noticer-cli（供远程主机 Muse 直接调用）
│   ├── pyproject.toml
│   └── noticer_cli/main.py
├── deploy/
│   ├── docker-compose.yml
│   ├── docker-compose.lowmem.yml
│   ├── Caddyfile
│   ├── .env.example
│   └── scripts/
│       ├── preflight-check.sh
│       ├── init-secrets.sh
│       └── restore-db.sh
└── muse/
    ├── webhook_bridge_example.py          # Muse 侧 HMAC 验签 + iLink/ClawBot 推送桥接参考实现
    └── skills/noticer-assistant/SKILL.md  # 可直接装入 Muse 的双向交互 Skill
```

---

## 2. 分阶段开发里程碑（M0 – M5）

每个里程碑具备独立可验证的交付产物（Exit Criteria），确保不堆积集成风险：

| 阶段 | 目标与核心开发内容 | 退出验收标准（Exit Criteria） |
| :--- | :--- | :--- |
| **M0：工程骨架与数据底座** | 搭建 Monorepo、SQLAlchemy 2.0 全部 13 张表与 Alembic 初始迁移、SQLite WAL 连接钩子、Fernet 配置加密、Argon2id/JWT 认证、Caddy 安全配置模板 | `pytest` 通过迁移与鉴权单测；`/api/v1/health` 正常返回；单用户登录、改密与 `token_version` 吊销生效 |
| **M1：接入协议、规则引擎与模拟注入** | 实现 `/internal/v1/*` 全部接入接口、Stage 1 规则引擎、Stage 2 滑动时间窗聚合器、撤回处理器，并编写 **Mock 微信消息注入器** | 可用 Mock 脚本模拟群聊连发、撤回、图片上传，精准触发规则放行/过滤与 75s 窗口合并，幂等重试零重复 |
| **M2：混合 AI 流水线与待办引擎** | 实现 Stage 3–6：表情包预筛 + VLM 图片提取 + 正则脱敏 + OpenAI 兼容客户端 + 核心 Prompt/JSON 自修复 + RapidFuzz 二次去重 + 置信度分流 + ICS 日历订阅 + 30 天 TTL 清理与热备 | 在 **50+ 样本中文群通知黄金数据集**上达到：有效 DDL 召回率 `>= 95%`、跨群重复建单率 `< 5%`、DDL 改期识别准确率 `>= 90%`；ICS 文件通过 RFC 5545 校验并可导入手机日历 |
| **M3：轻量 Vue 3 Web 看板** | 完成待办看板、原文溯源抽屉、待确认收件箱、频道白名单与子规则配置、系统设置（模型测试/推送测试/ICS 重置/微信状态卡片），编译产物内嵌 `noticer-core` | 移动端（375px 视口）与桌面端均无布局错位；全流程可在浏览器完成配置、审收件箱、改待办与查看原图证据 |
| **M4：Muse 双向集成与推送闭环** | 实现 `Notifier`（HMAC 签名 Webhook + Outbox 文件模式 + SMTP 降级）、APScheduler 早晚报与 24h/2h 倒计时提醒、`/api/v1/agent/*`、`noticer-cli` 及 `muse/skills/noticer-assistant/SKILL.md` | 触发早晚报、紧急待办、改期通知与模拟掉线告警均能通过 Muse 经 iLink/ClawBot 送达；模拟 Muse 返回 503 时自动降级 SMTP；通过微信让 Muse 查/增/勾完成/审收件箱闭环通过 |
| **M5：Linux 微信只读 Sidecar 与线上验收** | 构建 `noticer-wechat-bridge` Docker 镜像（锁定版本 Linux 微信 4.x + Xvfb/noVNC + `KeyManager` + WCDB WAL 监听 + XML/`.dat` 解析 + 白名单隐私闸门 + 三层心跳巡检），完成远程 Linux 主机实机联调与 72 小时稳定性烤机 | 宿主机按 `06`/`07` 文档一键启动；SSH 隧道扫码登录后持续稳定监听真实测试群 72 小时零崩溃、零内存泄漏；人为退出微信后 2 分钟内收到 Muse 掉线告警 |

---

## 3. 测试与 AI 质量评估策略

### 3.1 测试金字塔
1. **单元测试（`backend/tests/unit/`，零外部网络）**：
   - 规则引擎全部 7 级优先级分支覆盖。
   - 滑动窗口顺延、180s 硬上限、20 条封窗与中途撤回剥离。
   - 隐私正则脱敏（手机号/身份证/银行卡/自定义规则）与云端/本地端点判别。
   - RapidFuzz 二次去重、优先级自动校准、HMAC 签名与防重放时间戳校验、RFC 5545 ICS 生成。
   - 微信 XML 解析单测（覆盖 `local_type` 1/3/34/49-5/49-6/49-19/49-33/49-57/49-87/10002 的真实样本 Fixture）。
2. **集成测试（`backend/tests/integration/`）**：
   - 使用临时 SQLite WAL + Mock LLM HTTP Server + Mock Muse Webhook Server 跑通从 `/internal/v1/ingest/messages` → AI 分流 → `/api/v1/todos` → Webhook 推送 → `/api/v1/agent/todos/{id}/complete` 的完整闭环。
3. **AI 提取黄金数据集评估（`backend/tests/golden_dataset/`）**：
   - 维护 50+ 条典型中文校园/职场微信群真实脱敏样本（包含：单人连发 4 条拆分通知、老师学生问答确认时间、通知长截图、腾讯文档/问卷星卡片、3 个群转发同一通知、事后发消息延迟 DDL、通知取消、水群“收到/哈哈哈/表情包”、PDF 附件通知、模糊时间“下周中”）。
   - 每次修改 Prompt 或切换默认大模型前运行评估脚本，量化输出**召回率、精确率、时间换算准确率、去重/改期准确率与单批平均 Token 成本**。

---

## 4. First Branch 上线最终验收清单

交付到远程 Linux 主机并投入个人日常使用前，必须全部勾选通过：

- [ ] **账号安全**：`noticer-wechat-bridge` 仅使用官方 Linux 微信只读 WCDB，零主动发消息代码；`noVNC` 确认仅绑定 `127.0.0.1:16080`。
- [ ] **公网边界**：公网访问 `https://<domain>/internal/v1/*` 与 `/api/v1/agent/*` 均返回 `403`；Web 看板强制 HTTPS 且登录失败 5 次触发限流。
- [ ] **隐私边界**：验证非白名单私聊消息在 Sidecar 原地丢弃，Core 数据库与媒体目录均无记录。
- [ ] **真实采集链路**：测试群发送文本、引用回复、小程序卡片、通知长图与 PDF 附件，均正确提取并展示原文溯源（PDF 正确标注 `requires_manual_check=true`）。
- [ ] **去重与改期**：在两个白名单群转发同一通知，仅生成 1 条待办且 `source_count=2`；随后发送“截止延后一天”，原待办 DDL 自动更新且收到 Muse 改期推送。
- [ ] **Muse 双向闭环**：未抢占 iLink 独占锁；早晚报与掉线告警经 Muse 送达微信；在微信直接对话 Muse 成功完成查待办、勾完成与审收件箱；断开 Muse 接收器时备用通道成功兜底。
- [ ] **日历与运维**：手机自带日历成功订阅 ICS 链接；30 天 TTL 清理任务与每日 SQLite 在线热备（含恢复演练）均验证通过；24 小时内存占用处于目标上限内无 OOM。

---

## 5. 后续分支（Future Branches）接入速查

当需要接入**钉钉**或**超星学习通**时，开发者仅需按以下 3 步增量扩展，**无需改动 Core 主干与前端看板**：
1. 在 `platform_adapters` 注册新平台条目（生成独立 `ADAPTER_TOKEN`）。
2. **钉钉（Push）**：在 `bridges/dingtalk/` 实现 Stream 模式监听服务，将消息映射为 `NormalizedMessage` 并 POST 至 `/internal/v1/ingest/messages`。
3. **超星学习通（Pull）**：在 `backend/app/adapters/chaoxing.py` 继承 `BasePullAdapter`，实现 `sync_channels()`、`poll()`、`health_check()` 并在 `registry.py` 注册轮询 Cron；Web 看板的频道页、待办页、Muse 推送与 ICS 日历将自动原生呈现新平台待办。
