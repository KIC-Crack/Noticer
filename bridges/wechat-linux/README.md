
# 微信只读 Sidecar

Sidecar 从授权数据源读取会话和增量消息。消息查询按白名单限定会话，图片读取还要求该会话启用了视觉识别。

## 微信 4.x 多库

设 `WECHAT_SOURCE_MODE=wechat4` 和 `WECHAT_DATA_ROOT=/path/to/xwechat_files`。采集端优先使用最近活跃账号下的 `db_storage`，可通过 `WECHAT_ACCOUNT_DIR` 明确选择账号。驱动分别读取联系人、会话和消息分片库，并监听数据库及 WAL 文件变化。昵称优先使用联系人备注、群昵称、好友昵称。

加密库需要授权密钥文件，路径通过 `WECHAT_SQLCIPHER_KEY_FILE` 提供。文件可包含一个 64 或 96 位十六进制密钥，或使用 JSON 为不同数据库指定密钥，例如 `{"keys": {"contact/contact.db": "<hex>", "message/message_0.db": "<hex>"}}`。授予服务用户只读访问，使用 `0600` 权限。已验证密钥及配置保存在 `BRIDGE_STATE_DIR/key_cache.json`。默认先探测 SHA-256，再尝试 SHA-512，可用 `WECHAT_SQLCIPHER_PROFILE=A|B` 固定。密钥由部署者提供，`--reextract` 会重新读取并验证授权文件，成功后刷新本地缓存。

```bash
python -m bridge.key_manager --verify
python -m bridge.key_manager --reextract
```

通知图片支持标准图片文件和单字节 XOR 包装的 JPEG、PNG、GIF、WebP。原图等待 15 秒后会尝试缩略图。采集过程不修改源数据库或图片文件。

## 单库导出兼容模式

`WECHAT_SOURCE_MODE=sqlite_export` 使用 `WECHAT_SOURCE_DB` 指定的数据库。Compose 默认路径为 `/source/noticer-source.db`。授权导出工具可生成如下格式，或提供含同名字段的表。`sent_at` 使用 Unix 秒，`local_id` 按频道单调递增，`external_msg_id` 尽量使用原始消息服务器 ID。图片可使用 `image_path` 引用 `/source/images` 下的 JPEG、PNG、GIF 或 WebP 文件。

```sql
CREATE TABLE channels (
  external_channel_id TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  channel_type TEXT NOT NULL
);

CREATE TABLE messages (
  external_channel_id TEXT NOT NULL,
  local_id INTEGER NOT NULL,
  sent_at INTEGER NOT NULL,
  local_type INTEGER NOT NULL,
  external_msg_id TEXT,
  content TEXT,
  sender_external_id TEXT,
  sender_name TEXT,
  msg_extra TEXT,
  image_path TEXT,
  PRIMARY KEY (external_channel_id, local_id)
);
```

频道类型使用 `group`、`direct`、`official_account` 或 `course`。也支持带 `channels` 索引的 `MSG` 和 `Msg_<会话散列>` 表，字段别名见 [只读读取器](bridge/wcdb_reader.py)。原始客户端各版本的私有数据库布局需要在目标主机逐版本验证。Sidecar 启动时回看最近 10 分钟，之后用本地 SQLite 记游标和重投进度。图片需由授权数据源提供为标准格式。

默认 Compose 启动单库采集服务。需要桌面登录环境时，将官方 `.deb` 放入本目录，填写 `WECHAT_DEB_SHA256`，叠加 `deploy/docker-compose.desktop.yml` 后默认切换到多库模式。noVNC 仅映射宿主机 `127.0.0.1:16080`，通过 SSH 隧道登录。官方客户端各版本的实际数据库布局与通知样例需在目标主机验收。
