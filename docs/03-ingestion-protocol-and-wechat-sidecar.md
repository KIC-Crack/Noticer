# 03. 统一多平台接入协议与微信 Sidecar 详设

## 1. 多平台统一接入架构（Push + Pull 双模）

Noticer 将“**平台协议适配**”与“**核心规则/AI/待办引擎**”彻底解耦。任何消息平台（首期个人微信，未来钉钉、超星学习通、邮箱等）都只需向 `noticer-core` 输出统一的 **`NormalizedMessage`** 数据契约。

### 1.1 双模采集模型对比

| 模式 | 适用平台 | 运行形态 | 游标管理 | 接入入口 |
| :--- | :--- | :--- | :--- | :--- |
| **Push 模式（事件驱动）** | 个人微信（First Branch）、钉钉 Stream/Webhook、飞书、自定义 Webhook | 独立 Sidecar 容器或外部服务，实时监听源平台事件并主动推送 | Sidecar 本地持久化游标 + Core 镜像记录 | `POST /internal/v1/ingest/messages` |
| **Pull 模式（定时轮询）** | 超星学习通（无官方推送）、IMAP 邮箱、教务系统/RSS | 实现 `BasePullAdapter` 插件，由 Core 内 APScheduler 或独立轮询器按 Cron 拉取后转为 `NormalizedMessage` | 持久化于 `platform_adapters.cursor_state_json` | 内部 `IngestionService.ingest_batch()` 或同一 HTTP API |

---

## 2. 标准化接入契约（Internal Ingestion API）

> **安全边界**：所有 `/internal/v1/*` 接口仅在 Docker 内部网络及 `127.0.0.1:8000` 可达，Caddy 反向代理层强制返回 `403 Forbidden`，严禁公网访问。请求必须携带 `Authorization: Bearer <ADAPTER_TOKEN>`，Core 校验其 SHA-256 匹配 `platform_adapters.token_hash`。

### 2.1 统一消息体：`NormalizedMessage`（Pydantic v2 Schema）

```python
from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, Field

PlatformType = Literal["wechat_linux", "dingtalk", "chaoxing", "email", "custom_webhook"]
MessageType = Literal[
    "text", "announcement", "image", "card", "file", "voice", "video", "system", "recalled", "unknown"
]

class QuoteInfo(BaseModel):
    external_msg_id: Optional[str] = None
    sender_name: Optional[str] = None
    excerpt: str = Field(..., max_length=1000)

class CardInfo(BaseModel):
    card_type: Literal["link", "miniprogram", "merged_forward", "other"] = "link"
    title: str = Field(..., max_length=255)
    description: Optional[str] = Field(None, max_length=1000)
    url: Optional[str] = None
    app_name: Optional[str] = None  # 如 "腾讯文档" / "问卷星" / "群接龙"

class MediaMeta(BaseModel):
    media_id: Optional[str] = None      # 通过 /internal/v1/ingest/media 先上传得到的 media_id
    filename: Optional[str] = None
    mime_type: Optional[str] = None
    size_bytes: Optional[int] = None
    duration_sec: Optional[int] = None  # 语音/视频时长

class NormalizedMessage(BaseModel):
    platform: PlatformType
    external_msg_id: str = Field(..., min_length=1, max_length=128)
    external_channel_id: str = Field(..., min_length=1, max_length=128)
    channel_type: Literal["group", "direct", "official_account", "course"]
    channel_name: str = Field(..., max_length=128)
    sender_external_id: str = Field(..., max_length=128)
    sender_name: str = Field(..., max_length=128)
    msg_type: MessageType
    content_text: Optional[str] = None
    quote: Optional[QuoteInfo] = None
    card: Optional[CardInfo] = None
    media: Optional[MediaMeta] = None
    is_at_all: bool = False
    is_at_me: bool = False
    is_announcement: bool = False
    recalled_external_msg_id: Optional[str] = None  # 当 msg_type == "recalled" 时必填
    sent_at: datetime                               # UTC ISO-8601
    raw_extra: dict = Field(default_factory=dict)   # 平台专有附加字段（仅调试/扩展）
```

### 2.2 内部接入接口清单

| 端点 | 方法 | 作用 |
| :--- | :--- | :--- |
| `/internal/v1/adapters/{platform}/heartbeat` | `POST` | Sidecar 每 30 秒上报健康状态、微信登录态、游标进度与资源指标 |
| `/internal/v1/adapters/{platform}/channels/sync` | `POST` | Sidecar 同步发现的会话/群聊/联系人元数据（仅更新名称与列表，**绝不覆盖**用户的 `is_enabled` 和 `filter_rules`） |
| `/internal/v1/adapters/{platform}/whitelist` | `GET` | Sidecar 拉取当前已启用的 `external_channel_id` 白名单及 `enable_image_vision` 标志（带 ETag/版本号） |
| `/internal/v1/ingest/media` | `POST` | `multipart/form-data` 上传白名单图片的二进制内容，返回 `media_id`（限单文件 ≤ 10MB，仅允许 `image/jpeg|png|webp|gif`） |
| `/internal/v1/ingest/messages` | `POST` | 批量提交 `NormalizedMessage[]`（单批上限 50 条），返回逐条结果 `accepted | duplicate | rejected` |

### 2.3 `POST /internal/v1/ingest/messages` 幂等与重试契约
- 请求示例：
  ```json
  {
    "platform": "wechat_linux",
    "cursor_snapshot": {"db": "message_0.db", "last_local_id": 48291},
    "messages": [
      {
        "platform": "wechat_linux",
        "external_msg_id": "741829301294810293",
        "external_channel_id": "19283746551@chatroom",
        "channel_type": "group",
        "channel_name": "2026秋-机器学习课程群",
        "sender_external_id": "wxid_ta_zhang",
        "sender_name": "助教张老师",
        "msg_type": "text",
        "content_text": "@所有人 各位同学，第三次实验报告截止时间定在12月5日23:59，请上传至课程平台。",
        "is_at_all": true,
        "sent_at": "2026-12-01T08:15:22Z"
      }
    ]
  }
  ```
- **响应保证**：Core 对 `(platform, external_msg_id)` 做 `INSERT OR IGNORE` 幂等落库。若重复提交，返回 `status: "duplicate"` 且 HTTP 状态码仍为 `200`，Sidecar 可安全推进本地游标。若 Core 返回 `5xx` 或网络超时，Sidecar 将消息保留在本地 SQLite Outbox 队列中按指数退避（2s → 5s → 15s → 60s）重投。

---

## 3. 首期分支详设：`noticer-wechat-bridge`（Linux 官方微信只读 Sidecar）

### 3.1 安全设计红线（Anti-Ban Principles）
1. **官方二进制，零协议逆向**：运行腾讯官方发布的 **Linux 原生微信 4.x（x86_64 `.deb`）**，通过标准手机扫码作为桌面副设备登录。
2. **绝不注入业务逻辑或 Hook 发送函数**：仅在密钥初始化阶段执行一次只读进程内存扫描/GDB 提取 SQLCipher 4 原始密钥（类似 `wcdb-key-tool` 原理），提取完成后立即 detach 进程，常态运行期间零附加。
3. **纯只读本地数据库访问**：不写入、不修改任何微信原生 `.db` / `-wal` 文件；不模拟键鼠发消息；一切通知下行全部走官方合规的 Muse iLink / ClawBot。
4. **Sidecar 侧白名单隐私闸门**：非白名单会话（如私人家庭聊天）的消息在 Sidecar 内部直接丢弃，**绝不读取其图片、绝不发送至 `noticer-core`、绝不落盘到 Core SQLite**。

### 3.2 容器内部架构图

```mermaid
flowchart TB
    subgraph BridgeContainer["Docker 容器: noticer-wechat-bridge (Ubuntu 22.04/24.04 x86_64)"]
        SUP["supervisord 进程守护"]
        XVFB["Xvfb :99 (1280x800x24)\n+ openbox 轻量窗口管理"]
        VNC["x11vnc (127.0.0.1:5900)\n+ websockify / noVNC (:6080)"]
        WXAPP["官方 Linux 微信 4.x\n(只读运行态)"]
        FS[("挂载卷 /data/wechat\nxwechat_files/{wxid}/db_storage/*.db & *-wal")]

        subgraph Daemon["bridge-daemon (Python 3.12)"]
            KEYMGR["WCDB KeyManager\nELF分析/内存密钥提取 + 本地校验缓存"]
            WATCHER["WAL Watcher\ninotify(300ms防抖) + 5s兜底轮询"]
            DECRYPT["SQLCipher 4 只读读取器\nquery_only=ON + 增量水位"]
            PARSER["消息/XML/图片.dat 解析器\n文本/公告/引用/卡片/图片解密"]
            GATE["白名单隐私闸门\n非白名单原地丢弃"]
            OUTBOX["本地 Outbox (bridge_cursor.db)\n断网缓存 + 指数退避重投"]
            HEALTH["健康与登录态探测 API (:8090)\n每30s向 Core 上报心跳"]
        end
    end

    SUP --> XVFB
    SUP --> VNC
    SUP --> WXAPP
    SUP --> Daemon
    XVFB --- WXAPP
    VNC -.->|"仅宿主机 127.0.0.1:16080\nSSH隧道扫码时使用"| XVFB
    WXAPP -->|"写入加密 WCDB"| FS
    KEYMGR -.->|"启动/登录变更时一次性只读提取"| WXAPP
    WATCHER -->|"监听 *-wal 变更"| FS
    DECRYPT -->|"只读 SQLCipher 查询"| FS
    WATCHER --> DECRYPT --> PARSER --> GATE --> OUTBOX
    OUTBOX -->|"Docker内网 HTTP POST"| CORE["noticer-core :8000"]
    HEALTH -->|"心跳 / 同步会话 / 拉白名单"| CORE
```

### 3.3 WCDB / SQLCipher 4 密钥提取与只读读取机制

#### 3.3.1 微信 4.x 本地目录与数据库布局
Linux 官方微信 4.x 登录后会在用户目录下生成账户数据目录（常见路径为 `/home/wechat/xwechat_files/<wxid_hash>/db_storage/`，由启动探针动态扫描定位）：
- `contact/contact.db`：好友、群聊名称、群成员昵称映射（`contact` / `chat_room` 表）。
- `session/session.db`：最近会话列表（用于快速同步群聊列表到 Core）。
- `message/message_0.db`（及可能的分片 `message_1.db`, `biz_message_0.db`）：加密聊天记录库，采用 **WCDB（SQLCipher 4 封装）** 加密。
- **典型 SQLCipher 4 参数**（具体参数由 `KeyManager` 读取 `.db` 首页 Header 与验证 HMAC 自动确认）：
  - 加密算法：`AES-256-CBC`
  - `cipher_page_size = 4096`
  - `kdf_iter = 256000`
  - `cipher_hmac_algorithm = HMAC_SHA256`（或 `HMAC_SHA512`，按微信小版本自探测）
  - `cipher_kdf_algorithm = PBKDF2_HMAC_SHA256`（或 `SHA512`）

#### 3.3.2 密钥提取与防失效流程（`KeyManager`）
1. **缓存优先**：容器启动后优先读取 `/data/bridge/key_cache.json` 中缓存的 `raw_key`（64 hex），直接尝试以只读模式打开 `contact.db` 并执行 `SELECT count(*) FROM sqlite_master;` 校验密钥是否依然有效。
2. **自动提取**：若无缓存或校验失败，等待微信完成扫码登录并创建 `db_storage/` 目录后：
   - 调用内置封装的密钥提取模块（集成/复用 `wcdb-key-tool` 思路：通过 ELF 静态分析定位微信二进制符号/模式，并在容器内短暂使用 `ptrace` 读取内存中 SQLCipher Raw Key + Salt，完成 HMAC 校验）。
   - 提取成功后立即 `detach` 进程，并将 `{wxid_dir, raw_key, sqlcipher_params, wechat_version}` 写入 `key_cache.json`（权限 `0600`）。
3. **版本升级保护**：Dockerfile 固定锁定经过测试验证的官方 Linux 微信 `.deb` 版本号与 SHA-256 校验和，禁用微信自动静默升级，确保数据库结构与密钥提取逻辑长期稳定。

#### 3.3.3 零锁冲突只读 WAL 查询策略
由于微信客户端进程正在持续读写加密数据库，直接长事务查询容易引起阻塞或读到半写入帧：
- **读取方式**：每次 WAL 变更触发时，以只读模式打开目标分片（`pysqlcipher3` / `sqlcipher` 绑定），立即设置：
  ```sql
  PRAGMA key = "x'<64位hex_raw_key>'";
  PRAGMA cipher_compatibility = 4;
  PRAGMA cipher_page_size = 4096;
  PRAGMA kdf_iter = 256000;
  PRAGMA query_only = ON;
  PRAGMA busy_timeout = 2000;
  ```
- **Schema 自适应探测**：由于微信 4.x 不同小版本消息表名可能按会话分表（如 `Msg_<md5(chatroom_id)>`）或统一表（`MSG`），`DBSchemaAdapter` 在首次连接时自动检测 `sqlite_master` 表结构并选择对应查询策略，避免硬编码单表名。
- **增量水位游标**：在 `bridge_cursor.db` 记录每个表的 `(table_name, last_local_id, last_sort_seq)`。首次启动时将游标初始化为**当前最新记录（只抓启动后的新消息，默认回溯最近 10 分钟，避免把过去几年几万条历史记录一次性灌给 LLM 烧光 Token！）**。

### 3.4 微信消息类型映射与 XML/图片解析规则

| 微信 `local_type` / 子类型 | 识别与解析策略 | 映射为 `NormalizedMessage` |
| :--- | :--- | :--- |
| `1`（纯文本） | 群消息剥离首行 `wxid_xxx:\n` 解析真实发送者；解析 `msg_extra` XML 中的 `<atuserlist>` 判断 `notify@all`（`is_at_all=true`）或自身 `wxid`（`is_at_me=true`） | `msg_type="text"` |
| `3`（图片） | **仅当该会话在白名单且 `enable_image_vision=true` 时**：定位微信本地图片缓存（`.dat` 文件按 XOR 魔数头 `FF D8` / `89 50` / `47 49` / `52 49` 解密还原为 JPEG/PNG，等待最多 15 秒待客户端下载原图/缩略图），上传 `/internal/v1/ingest/media` 获取 `media_id` | `msg_type="image"`, `media.media_id` |
| `34`（语音） | 提取 XML `<voicemsg voicelength="...">` 换算秒数，不解密音频 | `msg_type="voice"`, `media.duration_sec` |
| `43`（视频） | 记录占位元信息，不下载大视频 | `msg_type="video"` |
| `49` + `type=5`（链接卡片） | 解析 `<appmsg><title>`, `<des>`, `<url>` | `msg_type="card"`, `card.card_type="link"` |
| `49` + `type=6`（文件附件） | 解析 `<title>`（文件名）与 `<appattach><totallen>`（大小），**首期不读取文件内容** | `msg_type="file"`, `media.filename`, `media.size_bytes` |
| `49` + `type=33/36`（小程序卡片） | 解析 `<title>`, `<des>`, `<sourcedisplayname>`（如腾讯文档/问卷星/群接龙）及 `<url>` | `msg_type="card"`, `card.card_type="miniprogram"` |
| `49` + `type=57`（引用回复） | `<title>` 为新回复正文；`<refermsg>` 中提取 `<svrid>`、`<displayname>`、`<content>` 填充 `quote` | `msg_type="text"`, `quote={...}` |
| `49` + `type=19`（合并转发记录） | 解析 `<title>` 与 `<des>` 聊天记录摘要作为 `card` 文本 | `msg_type="card"`, `card.card_type="merged_forward"` |
| `49` + `type=87` 或含 `<announcement>`（群公告） | 提取公告完整文本，设置 `is_announcement=true`, `is_at_all=true` | `msg_type="announcement"` |
| `10000` / `10002`（系统/撤回） | 若匹配 `<revokemsg><newmsgid>`，标记为撤回事件供 Core 取消待处理批次或标记原消息已撤回 | `msg_type="recalled"`, `recalled_external_msg_id` |

### 3.5 登录态、健康巡检与掉线告警机制

`bridge-daemon` 每 30 秒执行一次三层探活并向 `POST /internal/v1/adapters/wechat_linux/heartbeat` 上报：
1. **L1 进程探活**：检查 `wechat` 进程 PID 与 Xvfb `:99` 存活状态；异常则 `supervisord` 自动拉起并上报 `offline`。
2. **L2 登录态检测**：通过 X11 窗口属性/截图特征（检测是否停留在二维码登录窗口或弹出“已在其他设备退出登录”弹窗）结合 `db_storage` 活跃目录存在性判断；若未登录则上报 `waiting_qr_login`。
3. **L3 数据库可读探活**：执行只读 `SELECT 1` 探针验证 SQLCipher 密钥与 WAL 文件健康；若失败则触发一次重新提取，仍失败则上报 `degraded`。

**Core 侧防抖与告警策略**：
- Core 后台任务每 60 秒扫描 `platform_adapters`。若 `wechat_linux` 连续 **2 次心跳超时（> 90 秒无心跳）** 或状态变为 `waiting_qr_login` / `offline` 持续 **60 秒**：
  1. 写入 `adapter_health_events`。
  2. 立即触发 `event_type="adapter_offline"` 推送（**无视夜间免打扰时段**），经 Muse（iLink/ClawBot）通知用户：“⚠️ Noticer 微信监听端已掉线（原因：等待重新扫码），请通过 SSH 隧道打开 noVNC 扫码恢复”。
  3. 同一离线状态告警冷却期为 **2 小时**，避免刷屏；恢复为 `online` 时自动补发一条 `adapter_recovered` 通知。

### 3.6 会话列表同步与刷新机制
- `bridge-daemon` 启动完成及每隔 30 分钟读取一次 `contact.db` + `session.db`，将所有群聊及最近活跃联系人摘要 POST 至 `/internal/v1/adapters/wechat_linux/channels/sync`。
- 用户在 Web 看板点击“立即同步微信群列表”时，`noticer-core` 经 Docker 内网调用 `POST http://noticer-wechat-bridge:8090/actions/sync-channels` 立即触发一次同步。

---

## 4. 其他平台预留设计（Future Branches 扩展规范）

所有未来平台均复用上述 `NormalizedMessage` 与 `/internal/v1/*` 协议，无需修改 `noticer-core` 的规则引擎、聚合器、AI 流水线与待办看板：

### 4.1 预留分支 A：钉钉（`platform="dingtalk"`, `ingest_mode="push"`）
- **推荐接入方式**：钉钉开放平台企业内部应用 **Stream 模式（WebSocket 长连接，无需公网回调域名）** 或自定义群机器人 Outgoing Webhook。
- **独立适配器**：部署轻量容器 `noticer-dingtalk-adapter`（仅需 ~40MB RAM），使用官方 `dingtalk-stream` SDK 监听群聊/单聊/工作通知事件，将 Markdown/卡片/文本消息转为 `NormalizedMessage` 后调用 `POST /internal/v1/ingest/messages`。

### 4.2 预留分支 B：超星学习通（`platform="chaoxing"`, `ingest_mode="pull"`）
- **核心差异**：学习通无官方消息推送接口，采用 **Pull 定时轮询**。
- **标准插件接口**（已在 `noticer-core/app/adapters/base.py` 预留抽象基类）：
  ```python
  from abc import ABC, abstractmethod
  from typing import Tuple
  from app.schemas.ingest import NormalizedMessage

  class BasePullAdapter(ABC):
      platform: str

      @abstractmethod
      async def sync_channels(self, config: dict) -> list[dict]:
          """拉取课程列表作为 monitored_channels(channel_type='course')"""

      @abstractmethod
      async def poll(self, config: dict, cursor: dict) -> Tuple[list[NormalizedMessage], dict]:
          """按游标增量拉取新作业、章节测验、课程通知与考试 DDL，返回 (消息列表, 新游标)"""

      @abstractmethod
      async def health_check(self, config: dict) -> tuple[str, str]:
          """校验 Cookie/Session 有效性，过期时返回 ('offline', '学习通登录态已失效')"""
  ```
- **幂等映射技巧**：学习通每条作业/通知具有唯一 `workId` / `noticeId`，直接映射为 `external_msg_id = f"work:{work_id}:v{hash(ddl)}"`；若老师修改了作业截止时间，版本哈希变化会生成新消息并由 AI 流水线自动识别为对原 Todo 的 `update`（DDL 更新）！
