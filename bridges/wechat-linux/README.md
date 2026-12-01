
# 微信只读 Sidecar

Sidecar 从显式挂载的授权 SQLite 数据源读取会话和增量消息，先按白名单过滤，再解析或读取图片。只读数据源可使用 SQLite 或 SQLCipher 4。使用 SQLCipher 时，设置 `WECHAT_SQLCIPHER_KEY_FILE=/source/database.key` 并为服务账户授予只读权限。密钥文件只接受 64 或 96 位十六进制值。

## 数据源契约

`WECHAT_SOURCE_DB` 默认指向 `/source/noticer-source.db`。授权导出工具可生成如下格式，或提供含同名字段的表。 `sent_at` 使用 Unix 秒，`local_id` 按频道单调递增，`external_msg_id` 尽量使用原始消息服务器 ID。图片可使用 `image_path` 引用 `/source/images` 下的 JPEG、PNG、GIF 或 WebP 文件。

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

默认 Compose 启动采集服务。另需桌面登录环境时，将官方 `.deb` 放入本目录，填写 `WECHAT_DEB_SHA256`，然后叠加 `deploy/docker-compose.desktop.yml`。noVNC 仅映射宿主机 `127.0.0.1:16080`，通过 SSH 隧道登录。
