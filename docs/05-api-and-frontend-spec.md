# 05. REST API、CLI 与轻量 Web 看板规范

## 1. 接口安全域与鉴权矩阵

`noticer-core`（FastAPI，监听 `:8000`）对外统一提供四类接口域，权限与网络边界严格隔离：

| 安全域 | 路径前缀 | 允许来源 | 鉴权方式 | Caddy 公网策略 |
| :--- | :--- | :--- | :--- | :--- |
| **Web 用户 API** | `/api/v1/*`（不含 `/agent/*`） | 公网浏览器（HTTPS） | 单用户 Argon2id 登录签发 JWT（`HttpOnly; Secure; SameSite=Lax` Cookie，亦兼容 `Authorization: Bearer`），校验 `token_version` | 允许（强制 HTTPS） |
| **ICS 日历订阅** | `/ics/{ics_token}/todos.ics` | 手机/桌面日历 App | 路径内 256-bit 随机 Token（与 `auth_users.ics_token_hash` 常量时间比对），支持一键轮换 | 允许（强制 HTTPS） |
| **Muse Agent API** | `/api/v1/agent/*` | 仅同主机 Muse / 本地 CLI | `Authorization: Bearer <NOTICER_MUSE_API_TOKEN>`（独立密钥） | **强制 `403` 拦截** |
| **Sidecar 接入 API** | `/internal/v1/*` | 仅 Docker 内网采集器 | `Authorization: Bearer <ADAPTER_TOKEN>` | **强制 `403` 拦截** |

### 统一响应与错误规范
- 成功返回直接输出业务对象或分页结构 `{ "items": [...], "total": 42, "page": 1, "page_size": 20 }`。
- 失败返回统一结构：
  ```json
  {
    "error": {
      "code": "TODO_VERSION_CONFLICT",
      "message": "待办已被 AI 或其他终端更新，请刷新后重试",
      "details": {"current_version": 3}
    },
    "request_id": "01JDF8K9..."
  }
  ```
- **核心错误码**：`AUTH_INVALID_CREDENTIALS` (401)、`AUTH_RATE_LIMITED` (429，单 IP 15 分钟内连续失败 5 次锁定)、`AUTH_TOKEN_REVOKED` (401)、`FORBIDDEN_INTERNAL_ROUTE` (403)、`TODO_NOT_FOUND` (404)、`TODO_VERSION_CONFLICT` (409)、`VALIDATION_ERROR` (422)、`LLM_UPSTREAM_ERROR` (502)、`SIDECAR_UNREACHABLE` (503)。

---

## 2. Web 用户 REST API 详尽清单

### 2.1 认证与安全管理
| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| `POST` | `/api/v1/auth/login` | `{username, password}` 校验 Argon2id 哈希，写入 7 天滚动 JWT Cookie |
| `POST` | `/api/v1/auth/logout` | 清除 Cookie；传入 `{"all_devices": true}` 时递增 `token_version` 使全端会话失效 |
| `GET` | `/api/v1/auth/me` | 返回当前用户名、系统时区与首次引导完成状态 |
| `POST` | `/api/v1/auth/change-password` | 修改密码并自动递增 `token_version` |
| `POST` | `/api/v1/auth/ics-token/rotate` | 重新生成 256-bit ICS Token，**仅在本次响应明文返回一次完整订阅 URL**，旧链接立即失效 |

### 2.2 待办看板与收件箱（Todos & Inbox）
| 方法 | 路径 | 请求参数 / 核心请求体 | 响应与副作用 |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/todos/summary` | — | 返回计数：`{overdue, due_today, due_7d, inbox_pending, active_total, done_today}` |
| `GET` | `/api/v1/todos` | Query: `status`（支持逗号多选如 `todo,in_progress`）、`priority`、`category`、`due_before`、`due_after`、`requires_manual_check`、`q`（全文搜索标题/描述/群名）、`sort`（`due_asc` \| `priority_desc` \| `updated_desc`）、`page`、`page_size` | 分页返回 Todo 摘要列表（含 `source_count` 与最新一条来源群名） |
| `POST` | `/api/v1/todos` | `{title, description?, category?, tags?, due_at?, due_precision?, priority?, action_url?}` | 手动新建待办（`status="todo"`, `confidence=1.0`），写 `todo_revisions(actor="user_web")` |
| `GET` | `/api/v1/todos/{todo_id}` | — | 返回完整 Todo + `sources[]`（按时间排列的跨群来源、永久摘要快照、未过期时的原文正文与图片缩略图 URL `/api/v1/media/{raw_msg_id}`）+ `revisions[]`（变更审计时间线） |
| `PATCH` | `/api/v1/todos/{todo_id}` | `{version, title?, description?, due_at?, due_precision?, priority?, status?, category?, tags?, action_url?}` | 乐观锁校验 `version`，写入字段差异到 `todo_revisions` |
| `POST` | `/api/v1/todos/{todo_id}/confirm` | 可选内联修正 `{title?, due_at?, priority?, category?}` | 收件箱一键通过：`pending_confirm -> todo` |
| `POST` | `/api/v1/todos/{todo_id}/dismiss` | `{reason?}` | 收件箱一键忽略：`pending_confirm -> ignored` |
| `POST` | `/api/v1/todos/{todo_id}/complete` | — | 快捷完成：`status -> done`, `completed_at = NOW()` |
| `POST` | `/api/v1/todos/{todo_id}/reopen` | — | 重新打开：`done/ignored/cancelled -> todo`, `completed_at = NULL` |
| `GET` | `/api/v1/media/{raw_msg_id}` | — | 鉴权流式返回未过期本地图片缓存（已清理返回 `410 Gone`） |

### 2.3 监听频道、子规则与平台适配器
| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| `GET` | `/api/v1/adapters` | 返回所有注册/预留平台（`wechat_linux`, `dingtalk`, `chaoxing`）的在线状态、最后心跳时间、最后消息时间与近 10 条健康事件 |
| `POST` | `/api/v1/adapters/{platform}/sync-channels` | 触发指定 Sidecar 立即同步最新群聊/联系人列表 |
| `GET` | `/api/v1/channels` | Query: `platform`, `is_enabled`, `channel_type`, `q`；分页返回已发现会话列表 |
| `PATCH` | `/api/v1/channels/{channel_id}` | 开启/关闭白名单 `is_enabled`，更新 `alias_name`, `filter_mode`, `filter_rules`, `window_seconds`, `default_category`（保存后递增白名单版本号供微信 Sidecar 秒级感知） |

### 2.4 系统配置、推送规则与可观测性
| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| `GET` / `PUT` | `/api/v1/settings` | 读写文本模型配置、视觉模型配置、置信度阈值（`auto_accept_threshold=0.80`, `inbox_threshold=0.45`）、PII 脱敏开关与自定义正则、30 天留存天数、Muse Webhook URL/Secret、备用 SMTP/Webhook（GET 时所有 Secret 返回掩码） |
| `POST` | `/api/v1/settings/test-llm` | `{target: "text" | "vision"}` 发起最小 Prompt 探活，返回延迟与响应状态 |
| `POST` | `/api/v1/settings/test-notify` | `{channel: "muse_ilink" | "smtp" | "webhook"}` 发送一条测试推送并回显状态 |
| `GET` / `PUT` | `/api/v1/notification-rules` | 读写早晚报 Cron、临期阈值、倒计时提醒节点 `[24, 2]`、夜间静默时段、主备通道 |
| `GET` | `/api/v1/logs/llm` | 查询近 7/30 天 LLM 调用记录与聚合 Token 消耗统计 |
| `GET` | `/api/v1/logs/notifications` | 查询近期推送记录与失败重投状态 |
| `GET` | `/api/v1/health` | 公开极简健康检查（无敏感信息）：`{"status": "ok", "version": "0.1.0"}` |

---

## 3. 只读 ICS 日历订阅规范（RFC 5545）

- **端点**：`GET /ics/{ics_token}/todos.ics`（`Content-Type: text/calendar; charset=utf-8`）
- **生成规则**：
  - 筛选 `status IN ('todo', 'in_progress')` 且 `due_at IS NOT NULL` 的全部待办（及过去 7 天内已完成的待办，方便日历回溯）。
  - **为什么输出 `VEVENT` 而非仅 `VTODO`**：Apple Calendar、Google Calendar、小米/华为日历对订阅式 `VEVENT` 兼容性 100%，而多数日历客户端会忽略订阅源里的 `VTODO`。
  - 当 `due_precision == "exact_minute"`：`DTSTART` 设为 `due_at - 30min`，`DTEND` 设为 `due_at`，并附带提前 2 小时提醒的 `VALARM`。
  - 当 `due_precision == "exact_date"`：生成当日全天事件 `DTSTART;VALUE=DATE:YYYYMMDD`。
- **示例输出**：
  ```ics
  BEGIN:VCALENDAR
  VERSION:2.0
  PRODID:-//Noticer//Personal Todo Calendar//CN
  X-WR-CALNAME:Noticer 待办截止日历
  X-WR-TIMEZONE:Asia/Shanghai
  REFRESH-INTERVAL;VALUE=DURATION:PT30M
  BEGIN:VEVENT
  UID:todo-01JCX9A2B3C4D5E6F7G8H9J0K1@noticer.local
  DTSTAMP:20261201T082000Z
  DTSTART:20261205T152900Z
  DTEND:20261205T155900Z
  SUMMARY:[高优] 提交机器学习第三次实验报告
  DESCRIPTION:来源: 2026秋-机器学习课程群 (助教张老师)\n要求: 上传至课程平台\n状态: 待办
  CATEGORIES:课程作业
  BEGIN:VALARM
  ACTION:DISPLAY
  TRIGGER:-PT2H
  DESCRIPTION:Noticer 截止倒计时提醒：距离截止还有 2 小时
  END:VALARM
  END:VEVENT
  END:VCALENDAR
  ```

---

## 4. Muse 本地 Agent API 与 `noticer-cli` 规范

专供同主机 **Muse Agent** 在微信中响应用户自然语言指令（如“查今天待办”、“把实验报告勾掉”、“收件箱第一条确认通过”）而设计，强调**低 Token 紧凑 JSON** 与 **零歧义操作**。

### 4.1 Agent REST 端点（`http://127.0.0.1:8000/api/v1/agent/*`）

| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| `GET` | `/api/v1/agent/digest` | Query: `scope=today\|upcoming\|all`；返回预排版好的中文微信友好摘要文本（`markdown_text`）及结构化统计 |
| `GET` | `/api/v1/agent/todos` | Query: `status=todo,in_progress\|pending_confirm`, `q`, `limit=20`；返回短 ID（前 8 位或完整 ULID）、标题、本地格式 DDL、优先级、群名、人工核查提示 |
| `POST` | `/api/v1/agent/todos` | 允许用户在微信让 Muse 手动记一条待办（`actor="muse_agent"`） |
| `POST` | `/api/v1/agent/todos/{todo_id_or_prefix}/complete` | 支持传完整 ULID 或唯一前 8 位短 ID 标记完成 |
| `POST` | `/api/v1/agent/todos/{todo_id_or_prefix}/confirm` | 确认收件箱待办通过（支持附带修改 `due_at`/`title`） |
| `POST` | `/api/v1/agent/todos/{todo_id_or_prefix}/dismiss` | 忽略收件箱误报条目 |
| `GET` | `/api/v1/agent/status` | 返回微信 Sidecar 健康状态、最后收消息时间、今日提取数与待确认数 |
| `POST` | `/api/v1/agent/test-notify` | `{channel?: "muse_ilink" \| "smtp" \| "webhook"}` 专供 Muse/CLI 触发端到端推送联调自测（无需 Web 管理员密码） |

### 4.2 `noticer-cli` 命令行封装（供 Muse Shell/Skill 直接调用）
安装于宿主机 `/usr/local/bin/noticer-cli`（薄封装 Python 脚本，读取 `/opt/noticer/.env.agent` 中的 `NOTICER_AGENT_URL` 与 `NOTICER_MUSE_API_TOKEN`）：

```bash
noticer-cli status [--json]
noticer-cli test-notify [--channel muse_ilink|smtp|webhook] [--json]
noticer-cli digest --scope today|upcoming [--json]
noticer-cli list [--status todo,in_progress] [--q 关键词] [--limit 15] [--json]
noticer-cli inbox [--limit 10] [--json]
noticer-cli done <todo_id_or_prefix> [--json]
noticer-cli confirm <todo_id_or_prefix> [--due "2026-12-05 23:59"] [--json]
noticer-cli dismiss <todo_id_or_prefix> [--json]
noticer-cli add --title "明天下午三点开组会" [--due "2026-12-02 15:00"] [--priority high] [--json]
```

---

## 5. 轻量移动端自适应 Web 看板规范（`noticer-web`）

### 5.1 技术栈与构建托管
- **框架**：Vue 3.5+ (`<script setup lang="ts">`) + Vite 6 + TypeScript + Tailwind CSS 4 + Pinia + Vue Router 4 + Lucide Vue Icons。
- **零额外前端容器**：CI/Docker 构建阶段将 `noticer-web` 编译为纯静态文件（`dist/`）拷贝入 `noticer-core` 镜像，由 FastAPI 统一托管（非 `/api/*`、`/internal/*`、`/ics/*` 路由回退至 `index.html`），内存开销 **0 MB 额外增加**。

### 5.2 响应式布局与导航结构
- **移动端（`< 768px`）**：顶部精简标题栏（含微信在线状态绿/红圆点）+ 底部 4 Tab 导航栏（**待办** / **收件箱(带未读角标)** / **频道** / **设置**），单手拇指友好。
- **桌面端（`>= 768px`）**：左侧 220px 固定侧边栏 + 主工作区 + 右侧滑出式**原文溯源详情抽屉**（避免页面频繁跳转）。

### 5.3 四大核心视图设计要点

1. **待办看板（`/`）**
   - 顶部 4 枚状态快筛胶囊：`已逾期（红）`、`今日截止（橙）`、`未来 7 天（蓝）`、`全部活跃`。
   - 分组卡片展示：优先级色条、待办标题、直观倒计时标签（如 `还剩 6 小时` / `12月5日 23:59`）、来源群标签（跨群合并时显示 `来自 3 个群`）、`需查看附件/语音` 琥珀色警示徽标、外链快捷跳转图标。
   - **原文溯源抽屉（点击卡片滑出）**：
     - 上半区：可内联编辑标题、DDL、优先级、状态、分类与详情描述；
     - 中间区：**多源原文证据时间线**——按发送时间展示所有触发/补充该待办的原始消息（群名、发件人、原文文本、引用块、未过期时可点击放大查看通知原图；若已过 30 天 TTL 则平滑展示永久保存的 `excerpt_snapshot` 并标注“原图已按留存策略自动清理”）；
     - 下半区：**变更审计日志**（清晰高亮如 `AI 自动更新：DDL 由 12-04 延后至 12-06`）。
2. **待确认收件箱（`/inbox`）**
   - 卡片队列展示 `status="pending_confirm"` 条目，突出展示 **AI 置信度百分比**、**`ai_reasoning` 判定理由**、以及**触发原文片段**。
   - 底部大按钮行：`确认加入待办`（主色） / `修改后加入` / `忽略（误报）`。
3. **监听频道与子规则（`/channels`）**
   - 顶部平台 Tab：`微信（已接入）`、`钉钉（预留）`、`学习通（预留）`。
   - 顶部操作栏：群名搜索框 + `立即同步微信群列表` 按钮 + `仅看已启用` 开关。
   - 点击任意群聊展开**规则配置抽屉**：监听总开关、`全员监听 / 规则匹配` 单选、白名单发件人标签输入、关键词/正则列表、滑动窗口秒数、默认待办分类。
4. **系统状态与设置（`/settings`）**
   - **微信采集端卡片**：实时健康状态灯、最后心跳、最后收消息时间、最近掉线历史；若处于 `waiting_qr_login`，展示安全的 **SSH 端口转发扫码命令一键复制框**（`ssh -L 16080:127.0.0.1:16080 user@host` → 打开 `http://127.0.0.1:16080/vnc.html`），绝不在公网直接内嵌裸 noVNC。
   - **AI 模型与脱敏配置**：文本模型 & 视觉模型分开表单 + `测试连通性` 按钮 + 云端脱敏正则管理 + 置信度滑块。
   - **Muse 推送与日程设置**：早晚报时间选择器、DDL 倒计时节点、Muse Webhook & 备用 SMTP 配置与 `发送测试推送` 按钮。
   - **日历订阅与数据运维**：ICS 订阅链接复制与一键重置按钮、原始消息留存天数、近 7 天 Token 消耗统计与最近热备时间展示。
