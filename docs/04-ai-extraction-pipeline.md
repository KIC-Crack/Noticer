# 04. 混合 AI 提取流水线与 Prompt 规范

## 1. 流水线全景架构

为了在“**不漏掉重要 DDL**”与“**极低 Token 成本、极少误报重复**”之间取得平衡，Noticer 采用 **6 阶段混合流水线**，将确定性规则计算放在前端，把大模型算力精准聚焦在聚合后的有效通知语义上。

```mermaid
flowchart LR
    M["NormalizedMessage\n(入库 raw_messages)"] --> S1["Stage 1\n确定性规则初筛"]
    S1 -->|"未命中"| DROP["process_status = filtered_out"]
    S1 -->|"撤回事件"| RECALL["撤回处理器\n移出未处理批次/标记溯源"]
    S1 -->|"命中"| S2["Stage 2\n滑动时间窗聚合器\n(默认75s静默 / 180s上限)"]
    S2 -->|"窗口到期"| S3["Stage 3\n多模态预处理\n表情包过滤 + VLM/OCR + 附件占位"]
    S3 --> S4["Stage 4\n正则隐私脱敏层"]
    S4 --> S5["Stage 5\n上下文感知 LLM 提取\n(注入近14天活跃待办)"]
    S5 --> S6["Stage 6\n二次去重兜底 + 置信度分流\n+ 审计与紧急推送触发"]
```

---

## 2. Stage 1：确定性规则初筛引擎

每一条进入 Core 的消息按**严格优先级顺序**求值（从上到下，命中即短路）：

| 优先级 | 判定条件 | 执行动作 | 记录 `filter_reason` |
| :---: | :--- | :--- | :--- |
| **1** | 所属 `monitored_channels.is_enabled == false` | 丢弃 | `channel_disabled` |
| **2** | `msg_type == "recalled"` | 转交撤回处理器（不入 LLM 批次） | `recalled_event` |
| **3** | `sender_external_id` 或 `sender_name` 命中 `block_senders` | 丢弃 | `blocked_sender` |
| **4** | `(is_announcement && always_pass_announcement)` 或 `(is_at_all && always_pass_at_all)` 或 `(is_at_me && always_pass_at_me)` | **直接放行** | `override:announcement/at_all/at_me` |
| **5** | 噪声短路：`msg_type == "text"` 且无 `quote`/`card`，同时（去空白后完全匹配 `exclude_keywords` 如“收到/好的/谢谢老师/1/辛苦了” **或** 长度 `< min_text_length`） | 丢弃 | `noise_short_circuit` |
| **6** | `filter_mode == "all"` | **放行** | `mode:all` |
| **7** | `filter_mode == "rule_match"`：命中以下任一条件即放行：<br/>① 发送者在 `allow_senders`；<br/>② 文本/引用/卡片标题包含任一 `include_keywords`；<br/>③ 匹配任一 `include_regexes`；<br/>④ `msg_type in ("image", "card", "file")` 且发送者在 `allow_senders`（或 `allow_senders` 为空） | 命中放行，否则丢弃 | `rule:sender/keyword/regex/media` 或 `rule_miss` |

---

## 3. Stage 2：滑动时间窗聚合器（Sliding Window Aggregator）

### 3.1 为什么按会话（`channel_id`）聚合？
真实群聊中常见两种拆分场景：
1. **单人拆条**：班长连续发 3 条文字 + 1 张截图 + 1 个腾讯文档小程序卡片。
2. **即时追问澄清**：老师发“周五交报告” → 30 秒后同学问“老师是周五晚 12 点前吗？” → 老师回“对，周五 23:59 前”。

因此默认聚合键 `group_key = channel_id`（可在会话配置中选择降级为 `channel_id:sender_id` 用于超大活跃群）。

### 3.2 窗口状态机与算法参数

- **默认静默窗口 `W`**：`75 秒`（取自 `monitored_channels.window_seconds`）。
- **硬截止上限 `H`**：`180 秒`（自批次首条消息起算，防止群内持续刷屏导致无限延迟）。
- **单批最大消息条数 `MAX_MSGS`**：`20 条`（达到上限立刻封窗触发推理）。

```python
async def enqueue_to_sliding_window(db: AsyncSession, msg: RawMessage, channel: MonitoredChannel):
    now = utc_now()
    batch = await find_accumulating_batch(db, group_key=channel.id)
    if batch is None:
        batch = MessageBatch(
            id=new_ulid(),
            channel_id=channel.id,
            group_key=channel.id,
            status="accumulating",
            message_count=1,
            window_started_at=now,
            window_expires_at=now + timedelta(seconds=channel.window_seconds),
            window_hard_cap_at=now + timedelta(seconds=180),
        )
        db.add(batch)
    else:
        batch.message_count += 1
        next_expire = now + timedelta(seconds=channel.window_seconds)
        batch.window_expires_at = min(next_expire, batch.window_hard_cap_at)
        if batch.message_count >= 20:
            batch.window_expires_at = now  # 满 20 条立即触发

    msg.batch_id = batch.id
    msg.process_status = "queued_batch"
```

- **调度消费**：后台轻量异步协程每 **5 秒** 扫描 `message_batches WHERE status = 'accumulating' AND window_expires_at <= NOW()`，原子更新 `status = 'processing'` 后送入 Stage 3–6。
- **撤回联动处理**：
  - 若撤回消息对应原消息仍在 `accumulating` 批次中，直接将其从批次剥离并标记 `filtered_out`（若批次变空则标为 `skipped`）。
  - 若原消息已生成 Todo，则在对应 Todo 写入一条 `todo_revisions`（`action="updated"`, `summary="原群通知消息已被发送者撤回，请核实该事项是否仍有效"`），并将 `requires_manual_check = true`。

---

## 4. Stage 3：多模态预处理（图片 VLM/OCR 与附件/语音占位）

### 4.1 通知图片过滤与视觉提取（防表情包烧 Token）
对批次中所有 `msg_type == "image"` 且存在 `media_local_path` 的消息：
1. **低成本本地预筛**（Pillow）：
   - 跳过动图（`GIF` / `WEBP` 多帧）与疑似表情包小图（`min(width, height) < 180` 或 文件体积 `< 12KB`），直接标注 `[忽略小图/表情包]`，**不调用视觉模型**。
2. **图片压缩规范**：将有效图片等比缩放至长边 `<= 1600px`，转存内存 JPEG（`quality=85`）并编码为 Base64 Data URI。
3. **视觉模型调用（Vision Prompt）**：
   - 使用独立配置的 `vision_model`（如 `qwen-vl-max` / `qwen2.5-vl-72b-instruct` / `gpt-4o-mini` / 本地 `ollama/qwen2.5vl:7b`）。
   - Prompt 要求返回严格 JSON：
     ```json
     {
       "image_type": "notice_screenshot | schedule_table | poster | meme_or_photo",
       "contains_actionable_text": true,
       "transcribed_text": "完整逐字提取通知文字、日期、时间、地点、二维码旁说明与表格行列内容"
     }
     ```
   - 若 `image_type == "meme_or_photo"` 且 `contains_actionable_text == false`，跳过内容拼接；否则将 `transcribed_text` 回写 `raw_messages.vision_text` 并拼入批次正文。

### 4.2 非图片富媒体的结构化占位规范
在组装批次文本时，将各类非纯文本消息统一格式化为清晰标记供文本 LLM 感知：
- **引用回复**：`[引用 <原发送者>: "<quote_excerpt>"] <当前回复正文>`
- **小程序/链接卡片**：`[卡片(<app_name>): 标题="<card_title>" | 描述="<card_description>" | 链接="<card_url>"]`
- **群公告**：`[群公告] <content_text>`
- **PDF/Word 等文件附件（首期不解析正文）**：`[文件附件-需手动查看: 文件名="<filename>" (<size_mb>MB)]`
- **语音消息（首期不转写）**：`[语音消息-需手动查看: 时长=<duration_sec>秒]`

---

## 5. Stage 4：可配置正则隐私脱敏层

当 `llm.enable_pii_redaction == true` 且目标模型端点非本地（非 `127.0.0.1` / `localhost` / `host.docker.internal` / 私有内网段）时，在发往云端 API 前执行正则脱敏：

| 默认内置脱敏项 | 匹配正则示例 | 替换占位符 |
| :--- | :--- | :--- |
| 中国大陆手机号 | `(?<!\d)1[3-9]\d{9}(?!\d)` | `[PHONE]` |
| 身份证号（18 位） | `(?<!\d)[1-9]\d{5}(19\|20)\d{2}(0[1-9]\|1[0-2])(0[1-9]\|[12]\d\|3[01])\d{3}[\dXx](?!\d)` | `[ID_CARD]` |
| 银行卡号（16-19 位） | `(?<!\d)\d{16,19}(?!\d)` | `[BANK_CARD]` |
| 用户自定义正则 | 从 `system_configs["pii_custom_regexes"]` 读取（如学号、工号、家庭住址关键词） | `[REDACTED]` |

> 注意：脱敏仅作用于发送给云端 LLM 的 Prompt 文本副本；本地 `raw_messages` 仍保留原样，方便用户在内网 Web 看板原文抽屉中查看完整信息（如收款账号或联系手机）。

---

## 6. Stage 5：统一 OpenAI 兼容抽象与核心提取 Prompt 规范

### 6.1 统一 OpenAI 兼容客户端抽象（`LLMClient`）

```python
class ModelProfile(BaseModel):
    provider_name: str               # 如 "deepseek" | "qwen" | "siliconflow" | "ollama" | "openai"
    base_url: str                    # 如 "https://api.deepseek.com/v1" 或 "http://host.docker.internal:11434/v1"
    api_key: str                     # Ollama 本地可填 "ollama"
    model: str                       # 如 "deepseek-chat" / "qwen-plus" / "qwen2.5:14b"
    temperature: float = 0.1
    max_tokens: int = 2048
    timeout_seconds: int = 45
    supports_json_object: bool = True
```

- 底层统一使用 `httpx.AsyncClient` 直调标准 `/chat/completions` 接口（无重度第三方 SDK 锁定），支持：
  - **独立双配置**：`text_profile`（主提取与去重推理）与 `vision_profile`（图片 OCR/语义解析）。
  - **容错与自修复**：若首次返回非合法 JSON 或 Pydantic 校验失败，剥离 Markdown ` ```json ` 包裹后重解析；仍失败则附带校验错误做 **1 次自动纠错重试**；HTTP 429/5xx 按指数退避重试 3 次；全程记录 Token 与延迟写入 `llm_call_logs`。

### 6.2 活跃待办上下文注入（解决跨群去重与 DDL 改期）
在构建 Prompt 前，Core 从 `todos` 表检索候选上下文（最多 30 条，控制约 800–1200 Tokens）：
- 条件：`status IN ('pending_confirm', 'todo', 'in_progress')` 且（`updated_at >= NOW() - 14天` 或 `due_at >= NOW() - 2天`）。
- 格式化为紧凑参考清单：
  ```text
  [T1 | id=01JCX9... | status=todo | ddl=2026-12-05 23:59 | 群=机器学习课程群] 提交第三次实验报告（上传至课程平台）
  [T2 | id=01JCY2... | status=todo | ddl=2026-12-03 18:00 | 群=研究生通知群] 填写奖学金申请在线表单
  ```

### 6.3 核心提取 System Prompt（生产级规范）

```text
你是 Noticer，一个极度严谨的个人待办事项提取与变更追踪引擎。
你的职责是从用户监听的群聊/私聊消息批次中，精准判断是否包含需要用户亲自行动的待办事项（作业、报名、提交材料、参会、签到、缴费、填表、答辩、领取物品等），并结合“已有活跃待办清单”判断是否属于跨群重复通知、既有待办的改期/修改或取消。

### 严格判定准则
1. **宁缺毋滥**：纯寒暄、闲聊、表情、感慨、无行动要求的普通分享、已结束的回顾汇报，一律输出空 actions 或 action="ignore"。
2. **相对时间换算**：
   - 你必须严格以“当前本地基准时间（含星期几）”换算原文中的相对时间（如“明天”、“本周五晚8点”、“下周一前”、“今晚12点”）。
   - “今晚12点/今天内/当天截止”换算为当日 23:59；若仅提及日期未提具体时刻（如“12月8日前”），due_at 设为该日 23:59 且 due_precision="exact_date"；模糊时间（如“尽快/下周中”）due_at=null 且 due_precision="fuzzy"；无时间要求 due_precision="none"。
   - due_at 统一输出带时区偏移的 ISO-8601 字符串（如 "2026-12-05T23:59:00+08:00"）。
3. **跨群去重与变更识别（极其重要）**：
   - 若本批消息与“已有活跃待办”中的某一项是**同一件事**（哪怕来自不同微信群、措辞略有不同），禁止重复 create！
     - 若无实质信息新增/修改：输出 action="merge_source"，并填写 target_todo_id。
     - 若修改了截止时间、地点、提交方式或补充了重要要求：输出 action="update"，填写 target_todo_id 与变更后的字段及 change_summary。
     - 若明确通知该事项取消/无需再做：输出 action="cancel"，填写 target_todo_id 与 change_summary。
4. **附件与语音提示**：
   - 若批次中包含 `[文件附件-需手动查看:...]` 或 `[语音消息-需手动查看:...]` 且与待办相关，必须设置 `requires_manual_check=true` 并在 `manual_check_reason` 中写明需回原群查看的文件名或语音说明。
5. **置信度评分标准（0.00 ~ 1.00）**：
   - 0.85 ~ 1.00：明确指令/通知/公告，行动目标清晰（直接进入正式待办）。
   - 0.50 ~ 0.84：疑似待办、面向群体不确定是否包含用户、或时间/要求含糊（进入待确认收件箱）。
   - 0.00 ~ 0.49：大概率非待办或纯讨论（不创建待办）。
6. **严禁虚构**：不得编造原文未提及的链接、地点或截止时间。输出必须是严格符合 Schema 的单个合法 JSON 对象，禁止输出任何额外解释文本。
```

### 6.4 User Prompt 组装模板

```text
### 上下文基准
- 当前本地时间：{{ current_local_iso }}（{{ weekday_zh }}，时区 {{ timezone }}）
- 来源平台：{{ platform }}
- 来源会话：{{ channel_name }}（类型：{{ channel_type }}，默认分类：{{ default_category }}）

### 已有活跃待办清单（供去重与改期比对，若无关请忽略）
{{ active_todos_compact_list_or_none }}

### 本次聚合消息批次（按时间正序）
{% for m in messages %}
[msg_id={{ m.id }} | {{ m.sent_local_time }} | {{ m.sender_name }}{% if m.is_at_all %} | @所有人{% endif %}{% if m.is_announcement %} | 群公告{% endif %}]
{{ m.formatted_body }}
{% endfor %}

### 请严格返回以下 JSON Schema：
{
  "has_actionable_item": boolean,
  "batch_summary": "一句话概括本批消息主题",
  "actions": [
    {
      "action": "create | update | merge_source | cancel",
      "target_todo_id": "仅 update/merge_source/cancel 时必填已有待办 ID，否则 null",
      "title": "10~40字明确行动标题（动词开头，如：提交机器学习第三次实验报告）",
      "description": "具体要求、提交方式、地点、注意事项",
      "category": "分类（优先沿用默认分类，如：课程作业/教务通知/科研项目/日常事务）",
      "tags": ["标签1", "标签2"],
      "due_at": "ISO-8601 带时区字符串或 null",
      "due_precision": "exact_minute | exact_date | fuzzy | none",
      "due_raw_text": "原文时间表述或 null",
      "priority": "urgent | high | medium | low",
      "confidence": 0.0,
      "reasoning": "一句话说明判定依据（为什么是待办 / 为什么归并或改期）",
      "action_url": "提取出的腾讯文档/问卷星/报名链接或 null",
      "requires_manual_check": false,
      "manual_check_reason": "需回原群查看附件/语音的原因或 null",
      "source_msg_ids": ["关联的 msg_id 列表"],
      "change_summary": "仅 update/cancel 时填写变更摘要，如：截止时间由周五延后至周日晚8点"
    }
  ]
}
```

---

## 7. Stage 6：二次去重兜底、置信度分流与事件触发

LLM 返回结构化 `actions` 并通过 Pydantic v2 校验后，执行以下确定性落库编排（单事务保证原子性）：

### 7.1 二次确定性去重兜底（防 LLM 漏判跨群重复）
当 `action == "create"` 时，先与当前所有未完成 Todo 做轻量本地匹配：
- 计算 `title` 归一化文本（去标点、去“通知/请/各位同学”等停用词）与现有活跃待办的 `rapidfuzz.fuzz.token_set_ratio`。
- 若相似度 `>= 85%` 且两者 `due_at` 相差 `<= 24 小时`（或都为 `None`），且来自**不同群聊**：
  - 自动将本次 `create` 降级转换为 `merge_source` 归并到已有 Todo，追加 `todo_sources(source_role="duplicate_source")` 并使 `source_count += 1`，同时记录 `todo_revisions`。

### 7.2 置信度分流阈值（支持在 Web 配置页微调）

| 条件 | 落地行为 | 是否触发即时推送 |
| :--- | :--- | :--- |
| `action == "create"` 且 `confidence >= 0.80` | 写入 `todos(status="todo")` + `todo_sources(role="origin")` | 若 `priority == "urgent"` 或 `due_at` 距今 `<= urgent_ddl_hours`（默认 24h），立即触发 `urgent_todo_created` 推送 |
| `action == "create"` 且 `0.45 <= confidence < 0.80` | 写入 `todos(status="pending_confirm")` 进入收件箱 | 否（汇总到早晚日报中提示“有 N 条待确认消息”，防低置信误报打扰） |
| `action == "create"` 且 `confidence < 0.45` | 丢弃不建待办，仅记录在 `message_batches.ai_decision_json` | 否 |
| `action == "update"` | 更新 `target_todo_id` 的变更字段、`version += 1`、写入 `todo_revisions` 与 `todo_sources(role="update_source")` | **是**（触发 `todo_updated` 即时推送，确保用户第一时间知道改期/改地点） |
| `action == "merge_source"` | 仅追加 `todo_sources(role="duplicate_source")`、`source_count += 1` | 否 |
| `action == "cancel"` | 更新 `target_todo_id` 状态为 `cancelled`、写入 `todo_revisions` | **是**（触发 `todo_updated` 通知“该事项已取消”） |

### 7.3 优先级自动校准规则
除模型输出的 `priority` 外，系统做一层确定性安全校准：
- 若 `due_at` 距当前不足 **12 小时**，强制提升为 `urgent`。
- 若 `due_at` 距当前在 **12 ~ 48 小时** 内且原优先级为 `low/medium`，自动提升为 `high`。
- 明确包含“逾期作废/强制/必交/考试/答辩”等特征词时最低保持 `high`。
