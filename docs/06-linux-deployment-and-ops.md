# 06. Linux Docker 部署、安全加固与运维手册

## 1. 主机规格要求与硬件自检脚本

### 1.1 资源基线对照

| 主机档位 | CPU / 架构 | 内存与 Swap | 运行建议 |
| :--- | :--- | :--- | :--- |
| **推荐生产配置** | `2 vCPU+`, `x86_64`（Ubuntu 22.04/24.04 或 Debian 12） | `>= 4 GB RAM`（+ 2 GB Swap 兜底） | 默认 `docker-compose.yml` 流畅共存 Noticer Core + Linux 微信容器 + Caddy + Muse |
| **2GB 低配调优配置** | `2 vCPU`, `x86_64` | `2 GB RAM` + **强制 `>= 2 GB Swap`** | 叠加 `docker-compose.lowmem.yml`（收紧容器 cgroups 内存上限、缩减 Xvfb 分辨率与色深、Uvicorn 单 Worker） |
| **ARM64 主机** | `aarch64` | `>= 4 GB RAM` | `noticer-core` 与 `caddy` 原生支持 ARM64；`noticer-wechat-bridge` 需改用 ARM64 官方 Linux 微信 `.deb` 与对应 ARM64 ELF 密钥提取配置（部署前需自检确认） |

### 1.2 主机环境与架构自检脚本（`scripts/preflight-check.sh`）

```bash
#!/usr/bin/env bash
set -euo pipefail

echo "=== Noticer Linux Host Preflight Check ==="
ARCH=$(uname -m)
OS_NAME=$(grep '^PRETTY_NAME=' /etc/os-release 2>/dev/null | cut -d= -f2- | tr -d '"' || uname -s)
MEM_MB=$(free -m | awk '/^Mem:/ {print $2}')
AVAIL_MB=$(free -m | awk '/^Mem:/ {print $7}')
SWAP_MB=$(free -m | awk '/^Swap:/ {print $2}')
DISK_GB=$(df -BG /opt 2>/dev/null | awk 'NR==2 {gsub("G",""); print $4}')
PTRACE_SCOPE=$(cat /proc/sys/kernel/yama/ptrace_scope 2>/dev/null || echo "unknown")

echo "OS           : ${OS_NAME}"
echo "Arch         : ${ARCH}"
echo "RAM Total    : ${MEM_MB} MB (Available: ${AVAIL_MB} MB)"
echo "Swap Total   : ${SWAP_MB} MB"
echo "Disk (/opt)  : ${DISK_GB} GB free"
echo "ptrace_scope : ${PTRACE_SCOPE}"

command -v docker >/dev/null 2>&1 && echo "Docker       : $(docker --version)" || { echo "[ERROR] Docker 未安装"; exit 1; }
docker compose version >/dev/null 2>&1 && echo "Compose      : $(docker compose version)" || { echo "[ERROR] Docker Compose v2 未安装"; exit 1; }

if [[ "${ARCH}" != "x86_64" ]]; then
  echo "[WARN] 当前架构为 ${ARCH}，First Branch 微信容器默认面向 x86_64，请确认是否使用 ARM64 微信适配镜像！"
fi

if (( MEM_MB < 3500 )); then
  echo "[PROFILE] LOW_MEM_2GB_MODE -> 必须确保 Swap >= 2048 MB 并启用 docker-compose.lowmem.yml"
  if (( SWAP_MB < 2048 )); then
    echo "[ACTION_REQUIRED] 当前 Swap=${SWAP_MB}MB 不足 2048MB，建议先创建 2G/4G Swap 文件。"
  fi
else
  echo "[PROFILE] STANDARD_MODE -> 可直接使用标准 docker-compose.yml"
fi

if (( DISK_GB < 8 )); then
  echo "[WARN] 可用磁盘空间低于 8GB，建议缩短 RAW_MESSAGE_RETENTION_DAYS 至 14 天。"
fi
```

---

## 2. 目录规划与环境变量配置

宿主机统一部署于 `/opt/noticer/`：

```text
/opt/noticer/
├── docker-compose.yml
├── docker-compose.lowmem.yml        # 2GB 内存主机叠加配置
├── Caddyfile                        # HTTPS 反代与内网路径隔离规则
├── .env                             # 主环境配置（权限 chmod 600）
├── .env.agent                       # 专供同主机 Muse / noticer-cli 读取（chmod 600）
├── scripts/
│   ├── preflight-check.sh
│   ├── init-secrets.sh
│   └── restore-db.sh
└── data/
    ├── core/
    │   ├── noticer.db               # SQLite WAL 主库
    │   ├── media_cache/             # 30 天 TTL 通知图片缓存
    │   ├── backups/                 # 每日自动热备（保留 7 份）
    │   └── muse_outbox/             # 可选文件桥接兜底目录
    ├── wechat/
    │   ├── xwechat_files/           # 微信登录态与本地数据持久化卷
    │   └── bridge_state/            # bridge_cursor.db 与 key_cache.json
    └── caddy/
        ├── data/                    # TLS 证书缓存
        └── config/
```

### 2.1 `.env` 核心配置模板（`chmod 600`）

```dotenv
# === 基础运行 ===
NOTICER_TIMEZONE=Asia/Shanghai
NOTICER_DOMAIN=noticer.example.com             # 若仅内网/Tailscale访问可填 :8080 禁用 Caddy
NOTICER_LOG_LEVEL=INFO

# === 安全密钥（部署脚本自动生成，严禁提交到 Git） ===
NOTICER_MASTER_KEY=<32字节Fernet Base64密钥>
NOTICER_JWT_SECRET=<64位随机hex>
NOTICER_ADAPTER_TOKEN=<64位随机hex>
NOTICER_BRIDGE_SECRET=<64位随机hex>
NOTICER_MUSE_API_TOKEN=<64位随机hex>
NOTICER_MUSE_WEBHOOK_SECRET=<64位随机hex>

# === 初始管理员账号（首次启动初始化后建议在 Web 改密） ===
NOTICER_ADMIN_USERNAME=admin
NOTICER_ADMIN_INIT_PASSWORD=<随机强密码>

# === 微信容器安全 ===
NOVNC_PASSWORD=<随机16位强密码>
WECHAT_BRIDGE_PORT=8090

# === Muse 推送桥接（默认走宿主机本地 Webhook，亦可改为 outbox_file） ===
MUSE_PUSH_MODE=webhook                         # webhook | outbox_file | both
MUSE_WEBHOOK_URL=http://host.docker.internal:18790/noticer/webhook
MUSE_WEBHOOK_TIMEOUT_SEC=15

# === 留存与运维 ===
RAW_MESSAGE_RETENTION_DAYS=30
BACKUP_KEEP_DAYS=7
```

---

## 3. 生产 `docker-compose.yml` 与 2GB 低配调优

### 3.1 标准编排（`docker-compose.yml`）

```yaml
services:
  noticer-core:
    image: ghcr.io/your-org/noticer-core:0.1.0
    build:
      context: ./backend
      dockerfile: Dockerfile
    container_name: noticer-core
    restart: unless-stopped
    env_file: ./.env
    environment:
      DATABASE_URL: sqlite+aiosqlite:////data/noticer.db
      MEDIA_CACHE_DIR: /data/media_cache
      BACKUP_DIR: /data/backups
      MUSE_OUTBOX_DIR: /data/muse_outbox
      WECHAT_BRIDGE_URL: http://noticer-wechat-bridge:8090
    ports:
      # 仅绑定宿主机回环，供同主机 Muse、CLI 与本地排查访问，绝不直出公网
      - "127.0.0.1:8000:8000"
    extra_hosts:
      - "host.docker.internal:host-gateway"
    volumes:
      - ./data/core:/data
    networks:
      - noticer-net
    healthcheck:
      test: ["CMD", "curl", "-fsS", "http://127.0.0.1:8000/api/v1/health"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 15s
    deploy:
      resources:
        limits:
          memory: 512M
    logging:
      driver: "json-file"
      options:
        max-size: "10m"
        max-file: "3"

  noticer-wechat-bridge:
    image: ghcr.io/your-org/noticer-wechat-bridge:0.1.0
    build:
      context: ./bridges/wechat-linux
      dockerfile: Dockerfile
    container_name: noticer-wechat-bridge
    restart: unless-stopped
    env_file: ./.env
    environment:
      CORE_API_URL: http://noticer-core:8000
      DISPLAY: ":99"
      XVFB_RESOLUTION: "1280x800x24"
    # 仅在隔离的微信 Sidecar 内部授予 SYS_PTRACE 用于首次提取 WCDB 内存密钥
    cap_add:
      - SYS_PTRACE
    security_opt:
      - seccomp:unconfined
    shm_size: "256m"
    ports:
      # 安全红线：noVNC 严格仅监听 127.0.0.1，严禁改为 0.0.0.0！
      - "127.0.0.1:16080:6080"
    volumes:
      - ./data/wechat/xwechat_files:/home/wechat/xwechat_files
      - ./data/wechat/bridge_state:/data/bridge
    depends_on:
      noticer-core:
        condition: service_healthy
    networks:
      - noticer-net
    deploy:
      resources:
        limits:
          memory: 1536M
    logging:
      driver: "json-file"
      options:
        max-size: "10m"
        max-file: "3"

  caddy:
    image: caddy:2-alpine
    container_name: noticer-caddy
    restart: unless-stopped
    env_file: ./.env
    ports:
      - "80:80"
      - "443:443"
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - ./data/caddy/data:/data
      - ./data/caddy/config:/config
    depends_on:
      noticer-core:
        condition: service_healthy
    networks:
      - noticer-net
    deploy:
      resources:
        limits:
          memory: 128M

networks:
  noticer-net:
    driver: bridge
```

### 3.2 2GB 低配主机调优叠加配置（`docker-compose.lowmem.yml`）

当自检脚本提示 `LOW_MEM_2GB_MODE` 时：
1. **宿主机创建 4GB Swap**（推荐 `swappiness=20` 减少频繁抖动）：
   ```bash
   sudo fallocate -l 4G /swapfile
   sudo chmod 600 /swapfile
   sudo mkswap /swapfile
   sudo swapon /swapfile
   echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
   sudo sysctl vm.swappiness=20
   ```
2. **使用叠加文件启动**：`docker compose -f docker-compose.yml -f docker-compose.lowmem.yml up -d`：
   ```yaml
   services:
     noticer-core:
       environment:
         UVICORN_WORKERS: "1"
         SQLITE_CACHE_SIZE_KB: "8000"
       deploy:
         resources:
           limits:
             memory: 320M

     noticer-wechat-bridge:
       environment:
         XVFB_RESOLUTION: "1024x768x16"   # 降色深与分辨率节省 ~150MB RAM
         WECHAT_GC_INTERVAL_SEC: "600"
       shm_size: "128m"
       deploy:
         resources:
           limits:
             memory: 1024M
             memory_reservation: 512M

     caddy:
       deploy:
         resources:
           limits:
             memory: 96M
   ```

---

## 4. 安全加固规范（Caddyfile 与 noVNC 零裸奔）

### 4.1 `Caddyfile` 生产模板（自动 HTTPS + 严格拦截内部路由）

```caddyfile
{$NOTICER_DOMAIN} {
    encode gzip zstd

    # 安全头加固
    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        X-Frame-Options "DENY"
        Referrer-Policy "strict-origin-when-cross-origin"
        -Server
    }

    # 硬性安全红线：禁止任何公网请求触达 Sidecar 接入 API 与 Muse Agent API
    @blocked_internal {
        path /internal/* /api/v1/agent/* /docs* /redoc* /openapi.json
    }
    respond @blocked_internal "Forbidden" 403

    # 反向代理 Web UI、用户 API 与 ICS 日历订阅
    reverse_proxy noticer-core:8000 {
        header_up X-Real-IP {remote_host}
    }
}
```

### 4.2 安全扫码登录微信（SSH 端口转发 SOP）
当首次部署或微信掉线收到 Muse 告警需要重新扫码时，**严禁将 `16080` 暴露给公网**，始终使用临时 SSH 隧道：

```bash
# 在个人电脑终端执行（将远程 127.0.0.1:16080 映射到本机 16080）
ssh -N -L 16080:127.0.0.1:16080 <user>@<remote-host>
```
随后在本机浏览器打开 `http://127.0.0.1:16080/vnc.html`，输入 `.env` 中的 `NOVNC_PASSWORD`，用手机微信扫码登录并勾选“自动登录”。完成后直接 `Ctrl+C` 关闭 SSH 隧道即可。

> **进阶防护**：日常微信登录稳定后，还可在 `noticer-wechat-bridge` 内默认关闭 `x11vnc/noVNC` 进程，仅在扫码前通过 `docker exec noticer-wechat-bridge supervisorctl start novnc` 临时拉起，扫完立即 `stop novnc`！

### 4.3 宿主机防火墙（UFW）建议
```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp      # SSH
sudo ufw allow 80/tcp      # Caddy ACME HTTP-01
sudo ufw allow 443/tcp     # Caddy HTTPS
# 注意：8000、16080、18790 均严禁对公网放行！
sudo ufw enable
```

---

## 5. 备份恢复与故障排查 SOP

### 5.1 SQLite 热备恢复流程（`scripts/restore-db.sh`）
```bash
# 1. 停止 core（保留 wechat-bridge 继续缓存本地 Outbox，不丢期间消息！）
docker compose stop noticer-core
# 2. 保护性备份当前受损库并解压目标热备
cp /opt/noticer/data/core/noticer.db /opt/noticer/data/core/noticer.db.broken.$(date +%s)
rm -f /opt/noticer/data/core/noticer.db-wal /opt/noticer/data/core/noticer.db-shm
gunzip -c /opt/noticer/data/core/backups/noticer_20261201.db.gz > /opt/noticer/data/core/noticer.db
# 3. 校验完整性并重启
sqlite3 /opt/noticer/data/core/noticer.db "PRAGMA integrity_check;"
docker compose start noticer-core
```

### 5.2 常见故障速查矩阵

| 故障现象 | 可能根因 | 排查与恢复步骤 |
| :--- | :--- | :--- |
| 收到“微信掉线告警” (`waiting_qr_login`) | 手机端误点退出桌面微信 / 长时间网络中断 / 腾讯风控提示重登 | 走 4.2 节 SSH 隧道打开 noVNC 扫码重登；约 30 秒内 Core 自动收到恢复心跳并发出 `adapter_recovered` 通知 |
| 微信已登录但收不到新消息 (`degraded`) | SQLCipher 密钥缓存失效或 WCDB 路径变动 | 查看 `docker logs --tail 100 noticer-wechat-bridge`；执行 `docker exec noticer-wechat-bridge python3 -m bridge.key_manager --reextract` 重新提取并验证密钥 |
| 宿主机 `ptrace_scope=1` 导致容器内提取密钥报 `Operation not permitted` | 宿主机内核 YAMA 限制跨进程 ptrace | 确认 Compose 已配 `cap_add: [SYS_PTRACE]` 与 `seccomp:unconfined`；若宿主机内核仍限制，短暂在容器内以同用户启动微信或检查宿主机 `sysctl kernel.yama.ptrace_scope` |
| Muse 推送失败并降级到 SMTP | Muse Webhook 进程未启动 / HMAC Secret 不一致 / iLink `context_token` 过期 | 查看 `GET /api/v1/logs/notifications` 错误详情；按 [07-muse-integration-runbook.md](./07-muse-integration-runbook.md) 核对 Muse 侧监听端口、Secret 与 iLink 凭据状态 |
| 大量群消息进入但未生成待办 | 会话未开白名单 / 被 `exclude_keywords` 过滤 / LLM API 额度用尽 | 查 `GET /api/v1/logs/llm` 与 `raw_messages.filter_reason`；在 Web 设置页点“测试 LLM 连通性” |
| 磁盘空间持续增长 | 群内高清长图极多超过预期 | 调整 `RAW_MESSAGE_RETENTION_DAYS` 为 `14` 或 `7`，手动触发清理：`docker exec noticer-core python3 -m app.tasks.retention --run-now` |
