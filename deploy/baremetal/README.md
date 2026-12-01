# 原生 Linux 部署

安装需要 Python 3.12+ 或 uv。查看本机条件后安装，`--static` 可传已有的 Vue `dist` 目录或根目录含 `index.html` 的压缩包。

```bash
bash deploy/baremetal/preflight-native.sh
bash deploy/baremetal/install-native.sh --home "$HOME/noticer"
export NOTICER_HOME="$HOME/noticer"
"$NOTICER_HOME/.venv-core/bin/supervisord" -c "$NOTICER_HOME/supervisord.conf"
curl -fsS http://127.0.0.1:8080/api/v1/health
"$NOTICER_HOME/bin/noticer-cli" status --json
```

使用自定义安装路径时，给 CLI 设置 `NOTICER_AGENT_ENV=$NOTICER_HOME/.env.agent`。有用户级 systemd 时，可使用安装目录 `services/` 下的单元。例如 `systemctl --user link "$NOTICER_HOME/services/noticer-core.service"` 后执行 `systemctl --user enable --now noticer-core`。每个服务只由一种进程管理方式启动。

| 用途 | 地址 |
| --- | --- |
| 本机采集和 Muse CLI | `127.0.0.1:8000` |
| Web、用户 API 与 ICS 隧道 | `127.0.0.1:8080` |
| 可选异机采集 | `NOTICER_INGEST_HOST:NOTICER_INGEST_PORT`，默认端口 8001 |
| 本机 Muse 接收器 | `127.0.0.1:18790` |

### 无公网地址

在两端加入同一个 tailnet。执行 `bash deploy/baremetal/setup-tailscale-userspace.sh` 安装用户态 Tailscale 并配置 Serve。脚本会核验目标确为隔离的 Web 口。完成登录后，把 Serve 显示的 HTTPS 基址写入 `NOTICER_PUBLIC_BASE_URL`，设置 `NOTICER_SECURE_COOKIE=true` 并重启 Core。Cloudflare Tunnel 或其他代理也使用相同安全口。临时 SSH 看板转发可用 `ssh -N -L 8080:127.0.0.1:8080 user@host`。[Tailscale Serve](https://tailscale.com/docs/reference/tailscale-cli/serve)

分离节点可给 Core 配置明确的 tailnet IP 作为 `NOTICER_INGEST_HOST`，并让采集节点以 `NOTICER_CORE_URL=http://<tailnet-ip>:8001` 使用独立的 `NOTICER_ADAPTER_TOKEN`。纯用户态、主机无法绑定 tailnet IP 时，可将采集口绑定回环 IP，为该口单独设置仅 tailnet 可访问的 TCP 转发。Web 隧道仍指向 8080。

### 微信与 Muse

通过 `bash deploy/baremetal/install-wechat-native.sh --deb /path/to/wechat.deb --sha256 <checksum>` 安装官方桌面。设置授权密钥文件后，使用 `supervisorctl ... start noticer-wechat-bridge` 或启用对应用户单元。扫码时执行 `bash deploy/baremetal/novnc-toggle.sh start`，通过 SSH 转发回环端口 16080，结束后执行 `stop`。[微信数据源与密钥格式](../../bridges/wechat-linux/README.md)

设置 `MUSE_NOTICER_SENDER` 后可执行 `"$NOTICER_HOME/.venv-core/bin/python" muse/webhook_bridge_example.py --env "$NOTICER_HOME/.env" --check-sender` 检查命令是否可执行。文件模式配置 `MUSE_PUSH_MODE=outbox_file`，混合模式配置 `both`。滞留超时由 `MUSE_OUTBOX_STALE_MINUTES` 控制，默认 10 分钟。完成配置后，在目标主机使用现有 Muse 会话做实际送达验收。

备份恢复使用 `bash deploy/baremetal/restore-db-native.sh /path/to/backup.db.gz`。该脚本校验备份后暂停受管 Core，保留恢复前的数据库及 WAL 文件。低配主机可设置 `SQLITE_CACHE_SIZE_KB=8000` 和 `XVFB_SCREEN=1024x768x16`。
