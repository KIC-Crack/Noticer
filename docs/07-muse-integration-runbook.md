# 07. Muse 专属对接与自动化执行文档（Agent Runbook）

> **致远程主机上的 Muse Agent**：
> 本文档是一份可直接阅读并执行的工程运维与集成契约。你的目标是：
> 1. 在当前 Linux 主机上探测硬件条件并协助部署/校验 **Noticer**；
> 2. 承接 Noticer 发出的 **Outbound Push Webhook**（或文件队列），通过**你已持有的腾讯官方 iLink / ClawBot 通道**主动向主人微信推送每日早晚报、紧急 DDL 提醒、待办改期通知与微信采集端掉线告警；
> 3. 加载文末的 **`noticer-assistant` Skill 契约**，使主人在微信里直接对你说话即可查询待办、勾选完成、审核收件箱或手动新增待办。

---

## 0. 强制安全红线（执行前必读，严禁违反）

1. **【绝对禁止抢占 iLink 独占锁】**
   腾讯官方 iLink 协议（`ilinkai.weixin.qq.com`）对单微信号的 `getupdates` 长轮询存在**独占锁**。**严禁**在 Noticer 内部配置或启动任何第二套 iLink Client。**只能由你（Muse）唯一持有 iLink / ClawBot 连接**，Noticer 仅作为本地上游服务向你推送事件。
2. **【零裸奔网络红线】**
   - `noticer-wechat-bridge` 的 `noVNC` 端口 **必须** 严格绑定 `127.0.0.1:16080:6080`，**绝对禁止**改为 `0.0.0.0` 或配置进 Caddy 公网代理。
   - `noticer-core` 的 `:8000` 仅绑定 `127.0.0.1:8000:8000`，且 Caddy 必须拦截 `/internal/*` 与 `/api/v1/agent/*`（返回 `403`）。
3. **【微信采集器只读红线】**
   严禁通过操作 `noticer-wechat-bridge` 的 GUI/键鼠去向微信群发消息或自动回复；所有对外消息送达一律经由你的官方 iLink / ClawBot 通道完成。
4. **【凭据脱敏红线】**
   你在主机生成 `.env`、`.env.agent`、`NOVNC_PASSWORD`、`NOTICER_MUSE_API_TOKEN` 等密钥后，**严禁**将密钥明文全文发到聊天日志或外部 API；仅向主人汇报部署状态与最小必要信息（如管理员初始登录提示或引导通过 SSH 查看）。

---

## 1. Phase 1：主机环境探测与部署决策树

在执行任何安装动作前，先运行环境自检脚本并按结果分支执行：

```bash
bash /opt/noticer/scripts/preflight-check.sh
```

| 探测结果 | Muse 必须执行的动作 |
| :--- | :--- |
| `Arch == x86_64` 且 `RAM >= 3500 MB` | 选择 **标准模式**：使用 `docker compose up -d` |
| `Arch == x86_64` 且 `1800 <= RAM < 3500 MB` | 选择 **2GB 低配模式**：① 若 `Swap < 2048 MB`，先询问主人授权创建 4GB Swap；② 启动时叠加 `-f docker-compose.yml -f docker-compose.lowmem.yml` |
| `Arch != x86_64`（例如 `aarch64`） | **暂停微信容器部署**，向主人回报架构为 ARM64 并确认是否切换 ARM64 微信适配镜像后再继续 |
| `Docker` 或 `Compose v2` 缺失 | 询问主人确认后安装官方 Docker Engine + Compose Plugin，切勿静默修改生产主机内核 |

---

## 2. Phase 2：Noticer 初始化、CLI 安装与首次扫码引导

按顺序执行并逐项校验退出码：

1. **生成随机密钥与权限隔离**：
   ```bash
   cd /opt/noticer
   bash scripts/init-secrets.sh   # 自动写入 .env 与 .env.agent 并执行 chmod 600
   ```
   确保 `.env.agent` 包含供你使用的最小只读配置：
   ```dotenv
   NOTICER_AGENT_URL=http://127.0.0.1:8000
   NOTICER_MUSE_API_TOKEN=<与 .env 中一致的随机 Token>
   ```
2. **启动容器并验证健康检查**：
   ```bash
   docker compose up -d
   curl -fsS http://127.0.0.1:8000/api/v1/health
   # 期望输出: {"status":"ok","version":"0.1.0"}
   ```
3. **验证本地 Agent 接口与 `noticer-cli`**：
   ```bash
   noticer-cli status --json
   ```
4. **引导主人完成首次微信扫码**：
   若 `noticer-cli status --json` 返回 `wechat_linux.health_status == "waiting_qr_login"`，通过 iLink/ClawBot 向主人发送如下引导（不暴露公网端口）：
   > Noticer 核心已启动就绪，微信采集端正等待首次扫码登录。请在本机执行 SSH 隧道：
   > `ssh -N -L 16080:127.0.0.1:16080 <user>@<host>`
   > 然后浏览器打开 `http://127.0.0.1:16080/vnc.html` 扫码登录微信。登录完成后我会自动通知你！

---

## 3. Phase 3：Outbound Push 桥接契约（Noticer → Muse → iLink/ClawBot）

Noticer 支持两种向你投递推送事件的模式，**优先使用模式 A（实时 HTTP Webhook）**；若当前 Muse 运行环境不方便常驻监听 HTTP 端口，可一键切换为**模式 B（共享 Outbox 目录轮询）**。

### 3.1 模式 A（推荐）：本地 HMAC 签名 Webhook 接收器

- **监听地址**：`http://127.0.0.1:18790/noticer/webhook`（若 `noticer-core` 运行在 Linux Docker 网桥内，接收器需监听 `docker0` / `noticer-net` 网桥网关 IP 或在宿主机配置 `host.docker.internal` 路由，同时通过 UFW 禁止公网访问 `18790`）。
- **请求头规范**：
  | Header | 说明 |
  | :--- | :--- |
  | `Content-Type` | `application/json; charset=utf-8` |
  | `X-Noticer-Event` | 事件类型：`daily_digest_morning` \| `daily_digest_evening` \| `urgent_todo_created` \| `todo_updated` \| `ddl_countdown` \| `adapter_offline` \| `adapter_recovered` \| `system_alert` |
  | `X-Noticer-Delivery-Id` | 全球唯一幂等键（例如 `digest:2026-12-01:morning`），Muse 侧必须做幂等去重（TTL 24h），避免重投时重复打扰主人 |
  | `X-Noticer-Timestamp` | Unix 秒级时间戳（允许最大时钟偏移 `±300s`） |
  | `X-Noticer-Signature` | `sha256=<HMAC_SHA256(NOTICER_MUSE_WEBHOOK_SECRET, f"{timestamp}.{raw_body_utf8}")>` |

- **标准 JSON Payload 结构（所有事件统一封装）**：
  ```json
  {
    "delivery_id": "urgent_todo:01JCX9A2B3C4D5E6F7G8H9J0K1",
    "event_type": "urgent_todo_created",
    "severity": "high",
    "occurred_at": "2026-12-01T10:15:30+08:00",
    "title": "紧急新待办：提交机器学习第三次实验报告",
    "markdown_text": "📌 **紧急新待办**\n• 事项：提交机器学习第三次实验报告\n• 截止：12月2日 23:59（还剩 37 小时）\n• 来源：2026秋-机器学习课程群（助教张老师）\n• 备注：上传至课程平台\n• 编号：`01JCX9A2`\n\n回复“完成 01JCX9A2”可快速勾选。",
    "data": {
      "todo_id": "01JCX9A2B3C4D5E6F7G8H9J0K1",
      "short_id": "01JCX9A2",
      "due_at": "2026-12-02T23:59:00+08:00",
      "priority": "urgent",
      "requires_manual_check": false,
      "web_url": "https://noticer.example.com/?todo=01JCX9A2B3C4D5E6F7G8H9J0K1"
    }
  }
  ```

- **各类事件的推荐中文卡片渲染规范（直接沿用 `markdown_text` 即可，或由 Muse 微调适配纯文本微信排版）**：
  - `daily_digest_morning` / `daily_digest_evening`：分块展示「🔴 已逾期」「🟠 今日截止」「🔵 未来 7 天」「📥 待确认收件箱（N 条）」；若全部清空则发极简“今日无待办截止 🎉”。
  - `todo_updated`：明确标出新旧值对比（如 `原截止：12-04 20:00 → 新截止：12-06 20:00`）。
  - `ddl_countdown`：高亮剩余小时数（`24h` / `2h`）及 `action_url` / 附件提醒。
  - `adapter_offline`：最高优先级，提示原因（如 `waiting_qr_login`）与 SSH 隧道重登步骤。

- **Muse 侧验签与转推参考实现（Python，可直接接入 OpenClaw / `wxclawbot` / Muse 内部发送函数）**：
  ```python
  import hashlib, hmac, json, os, subprocess, time
  from fastapi import FastAPI, Header, HTTPException, Request

  app = FastAPI()
  SECRET = os.environ["NOTICER_MUSE_WEBHOOK_SECRET"].encode("utf-8")
  SEEN_DELIVERIES: dict[str, float] = {}  # 生产建议落盘 SQLite/文件防重启丢失

  def verify_signature(ts: str, raw_body: bytes, sig_header: str) -> None:
      if abs(time.time() - int(ts)) > 300:
          raise HTTPException(status_code=401, detail="timestamp expired")
      expected = "sha256=" + hmac.new(
          SECRET, ts.encode("utf-8") + b"." + raw_body, hashlib.sha256
      ).hexdigest()
      if not hmac.compare_digest(expected, sig_header):
          raise HTTPException(status_code=401, detail="invalid signature")

  def send_via_muse_ilink(text: str) -> None:
      """
      由 Muse 根据当前主机的实际 iLink/ClawBot 通道替换为以下任一原生调用：
      1) 调用 Muse/OpenClaw 内部推送 API 或主动消息工具（复用唯一 iLink 会话与最新 context_token）
      2) 若主机已配置官方/社区桥接 CLI（如 wxclawbot / openclaw send），调用对应命令：
         subprocess.run(["wxclawbot", "send", "--text", text, "--json"], check=True, timeout=15)
      """
      raise NotImplementedError("Bind to Muse's active iLink/ClawBot outbound sender")

  @app.post("/noticer/webhook")
  async def receive_noticer_event(
      request: Request,
      x_noticer_delivery_id: str = Header(...),
      x_noticer_timestamp: str = Header(...),
      x_noticer_signature: str = Header(...),
  ):
      raw = await request.body()
      verify_signature(x_noticer_timestamp, raw, x_noticer_signature)

      # 幂等去重
      now = time.time()
      if x_noticer_delivery_id in SEEN_DELIVERIES:
          return {"status": "duplicate_ignored"}

      payload = json.loads(raw.decode("utf-8"))
      text = payload["markdown_text"]

      try:
          # 长度保护：单条微信消息建议 <= 1800 字符，超长自动分段发送并间隔 3 秒
          chunks = [text[i:i+1800] for i in range(0, len(text), 1800)]
          for idx, chunk in enumerate(chunks):
              if idx > 0:
                  time.sleep(3)
              send_via_muse_ilink(chunk)
      except Exception as exc:
          # 返回 503 触发 Noticer Core 自动重试并降级到备用通道（SMTP/通用 Webhook）
          raise HTTPException(status_code=503, detail=f"ilink_send_failed: {exc}")

      SEEN_DELIVERIES[x_noticer_delivery_id] = now
      return {"status": "delivered"}
  ```

### 3.2 模式 B（零端口兜底）：共享 Outbox 目录桥接
若 Muse 无法常驻 HTTP 端口，在 `.env` 设置 `MUSE_PUSH_MODE=outbox_file`：
- Noticer 每次产生待推送事件，以**原子写入（写 `.tmp` 再 `rename`）**在 `/opt/noticer/data/core/muse_outbox/pending/<timestamp>_<delivery_id>.json` 生成同构 Payload 文件。
- Muse 通过文件系统监听（`inotify`）或每 30 秒定时任务读取 `pending/*.json`，经 iLink/ClawBot 发送成功后将文件移动至 `sent/`；若发送失败则移至 `failed/` 并在 5 分钟后触发 Noticer 备用 SMTP 告警。

### 3.3 iLink / ClawBot 推送防静默丢弃与降级规则
1. **频控保护**：相邻两次 `sendmessage` 至少间隔 **3 秒**；若 15 秒内收到多条普通通知，合并为 1 条消息发出。
2. **`context_token` 失效处理**：如果 iLink 因长时间无双向互动导致 `context_token` 过期或返回错误，Muse 侧接收器**必须返回 HTTP `503`**（切勿吞掉异常返回 `200`），以便 `noticer-core` 在 2 次退避重试失败后自动切换到 **备用通道（SMTP 邮件 / 通用 Webhook）**，并提示主人“请在微信给 Muse 随便发一句话以刷新 iLink 会话上下文”。

---

## 4. Phase 4：微信双向交互 Skill 定义（可直接加载为 Muse Skill）

将以下内容保存为 Muse 的技能文件（例如 `skills/noticer-assistant/SKILL.md`），即可让主人在微信 ClawBot 对话窗用自然语言管理 Noticer：

```markdown
---
name: noticer-assistant
description: 通过本地 noticer-cli 或 Agent REST API 查询、汇总、勾选完成、审核收件箱与新增 Noticer 个人待办，以及检查微信采集器状态。当主人在微信询问“今天有什么待办/DDL”、“看看收件箱”、“把某待办标为完成”、“帮我记一条待办”或“Noticer/微信监听状态”时触发。
---

# Noticer 微信助理操作契约

你运行在与 Noticer 相同的 Linux 主机上，可通过 `/usr/local/bin/noticer-cli`（已配置 `/opt/noticer/.env.agent`）执行以下确定性操作。**严禁臆造待办数据，所有结果必须来自命令实际 JSON 输出。**

## 意图 → 命令映射表

1. **查看今日/近期待办汇总**（如“今天有什么要交的”、“查一下最近 DDL”）
   - 执行：`noticer-cli digest --scope today --json` 或 `noticer-cli digest --scope upcoming --json`
   - 动作：直接将返回的 `markdown_text` 精简排版后回复主人，每条待办保留 `short_id`（8 位编号）以便主人后续引用。

2. **按关键词搜索待办**（如“找一下奖学金相关的待办”）
   - 执行：`noticer-cli list --q "奖学金" --status todo,in_progress --json`

3. **标记待办完成**（如“把机器学习实验报告勾掉”、“完成 01JCX9A2”）
   - 若主人提供明确 `short_id`：直接执行 `noticer-cli done <short_id> --json`。
   - 若主人仅提供模糊名称：先执行 `noticer-cli list --q "<关键词>" --status todo,in_progress --json`。
     - 唯一匹配（1 条）→ 直接执行 `noticer-cli done <short_id> --json` 并回复已完成的标题。
     - 多条匹配（>1 条）→ 列出候选编号与标题，请主人回复编号确认后再勾选，**切勿盲目误勾**。

4. **查看与审核待确认收件箱**（如“收件箱有什么待确认的”、“确认第一条”、“忽略 01JCY2”）
   - 查看：`noticer-cli inbox --limit 10 --json`（展示标题、AI 置信度、判定理由与来源群）。
   - 通过：`noticer-cli confirm <short_id> [--due "YYYY-MM-DD HH:MM"] --json`。
   - 忽略：`noticer-cli dismiss <short_id> --json`。

5. **手动新增待办**（如“帮我记一个待办：明晚 7 点实验室开组会”）
   - 换算绝对时间（按 `Asia/Shanghai`）后执行：
     `noticer-cli add --title "实验室开组会" --due "2026-12-02 19:00" --priority medium --json`

6. **检查 Noticer 与微信监听健康状态**（如“Noticer 还活着吗”、“微信掉线没”）
   - 执行：`noticer-cli status --json`
   - 汇报微信容器状态、最后收消息时间、今日提取数与待确认数；若处于 `waiting_qr_login`，附带 SSH 隧道扫码指引（严禁开启公网 noVNC）。
```

---

## 5. Phase 5：Muse 自动化验收清单（部署完成后逐项自测）

完成部署与桥接配置后，Muse 按序执行以下 6 项验收，全部通过后向主人汇报上线报告：

| 序号 | 验收项 | 自测命令 / 方法 | 期望通过标准 |
| :---: | :--- | :--- | :--- |
| **1** | Core 服务健康 | `curl -fsS http://127.0.0.1:8000/api/v1/health` | HTTP `200`, `{"status":"ok",...}` |
| **2** | 公网隔离红线 | `curl -s -o /dev/null -w "%{http_code}" https://$NOTICER_DOMAIN/internal/v1/ingest/messages` 与 `/api/v1/agent/status` | 均返回 `403`；`ss -tlnp` 确认 `16080` 与 `8000` 仅绑定 `127.0.0.1` |
| **3** | Agent CLI 连通 | `noticer-cli status --json` | 返回合法 JSON，包含 `wechat_linux` 适配器状态 |
| **4** | Outbound 推微信链路 | 执行 `noticer-cli test-notify --channel muse_ilink --json`（调用 `/api/v1/agent/test-notify`） | Muse 接收器验签通过并经 iLink/ClawBot 向主人微信送达测试卡片 |
| **5** | 降级兜底链路 | 临时向接收器模拟返回 `503` 后发测试通知 | `notification_logs` 记录重试并自动触发备用 SMTP/Webhook 发送 |
| **6** | 双向查改闭环 | 经 `noticer-cli add` 新建测试待办 → `noticer-cli list` 查到 → `noticer-cli done` 勾选完成 | 全流程返回 `200`，Web 看板与数据库审计日志同步更新 |
