# 10. 无 Docker 原生部署与无公网 IP/域名远程访问实施方案

> 本文档专门针对目标远程主机（Muse Linux 主机）同时存在以下两个核心约束而编写：
> 1. **无法运行 Docker**（例如无 root / 宿主本身是容器或沙箱 / 禁用 dockerd）；
> 2. **既没有公网 IP，也没有公网域名**，但仍希望在手机和电脑上安全、稳定地远程查看 Web 看板并订阅 ICS 日历。
>
> 本文档给出完整的**架构调整方案、代码改造清单、原生部署脚本设计、三种零公网穿透方案对比落地步骤，以及供 Muse 直接执行的无 Docker 运行指引**。

---

## 1. 架构重构总览：彻底去 Docker 化 + 双端口零 Caddy 安全隔离

### 1.1 为什么去掉 Docker 反而更轻量？
- `noticer-core`（Python 3.12 + FastAPI + SQLite WAL + 编译好的 Vue 3 静态文件）、`noticer-cli` 和 `muse-webhook-bridge` 原本就是纯 Python 服务，**完全不依赖 Docker**。
- 去掉 Docker 和 Caddy 后：
  - 省掉 Docker daemon、Caddy 与容器层约 **150–250 MB 内存**；
  - 彻底消除 Docker 网桥回调宿主机（`host.docker.internal` / UFW 网段放行）的所有网络坑——`noticer-core`、`noticer-cli`、`muse-webhook-bridge` 全部通过纯本机回环 **`127.0.0.1`** 极速通信！

### 1.2 关键安全改造：没有 Caddy 后，如何保证内部接口绝不暴露给外部隧道？

原 Docker 架构依靠 Caddy 拦截公网访问 `/internal/*` 和 `/api/v1/agent/*`。去掉 Caddy 后，如果把内网穿透工具（Tailscale Serve / Cloudflare Tunnel / FRP）直接指向 `127.0.0.1:8000`，隧道进程本身就在本机，会绕过单纯的 IP 检查导致内部接口暴露。

**终极解法：单进程双监听端口（0 额外内存 + 物理端口级硬隔离）**

在 `noticer-core` 中新增单进程双监听启动入口 `python -m app.server`（同一个 asyncio 事件循环内跑两个 Uvicorn Server 实例，共享同一套 SQLite 连接池、APScheduler 和内存状态）：

| 监听地址 | 路由集合 | 允许访问方 | 安全边界 |
| :--- | :--- | :--- | :--- |
| **`127.0.0.1:8000`**（本地全量口） | Web API + ICS + 静态页 + **`/api/v1/agent/*`** + **`/internal/v1/*`** | 仅本机 Muse、`noticer-cli`、本机 `wechat-bridge` | **严禁指向任何穿透隧道！** 并在中间件校验无代理转发头 |
| **`127.0.0.1:8080`**（隧道安全口） | **仅挂载**：静态前端 + `/api/v1/health` + `/api/v1/auth/*` + `/api/v1/todos/*` + `/api/v1/channels/*` + `/api/v1/settings/*` + `/ics/{token}/todos.ics` | **唯一允许接入 Tailscale / Cloudflare / FRP 隧道的端口** | **根本不注册** `/internal/*`、`/api/v1/agent/*`、`/docs*`，命中一律返回 `403 Forbidden` |

```mermaid
flowchart TB
    subgraph UserDevices["用户外网设备（手机 / PC，任意网络）"]
        PHONE["手机/电脑浏览器 & 系统日历App"]
        WX_USER["用户个人微信（ClawBot 对话窗）"]
    end

    subgraph Tunnel["零公网IP/零域名穿透层（三选一）"]
        TS["方案1(首选): Tailscale Serve\n免费自带合法 HTTPS (*.ts.net)\n支持无 root userspace 模式"]
        CF["方案2: Cloudflare Tunnel\n单二进制零root / 免装手机VPN"]
        FRP["方案3: 国内穿透 (cpolar / SakuraFRP)\n国内移动网络直连低延迟"]
    end

    subgraph MuseHost["Muse 远程 Linux 主机（无 Docker，用户态 supervisord / systemd --user 托管）"]
        subgraph CoreProc["noticer-core (单 Python 进程，双端口)"]
            P8080["127.0.0.1:8080 (隧道安全口)\n仅 Web UI + 用户 JWT API + ICS\n硬拦截 /internal/* 与 /agent/*"]
            P8000["127.0.0.1:8000 (本机全量口)\n含 /internal/v1/* 与 /api/v1/agent/*"]
        end
        DB[("SQLite WAL\n$NOTICER_HOME/data/core/noticer.db")]
        MUSE_BR["muse-webhook-bridge\n127.0.0.1:18790"]
        MUSE["Muse Agent + iLink/ClawBot"]
        CLI["noticer-cli"]
        WX_LOCAL["微信采集器 (模式A: 本机原生)\nXvfb + Linux微信4.x + WCDB只读\nnoVNC 按需启停 127.0.0.1:16080"]
    end

    WX_REMOTE["微信采集器 (模式B: 分离节点)\n若Muse主机无法跑GUI/ptrace\n部署在个人电脑/闲置Linux经Tailscale推送"]

    PHONE -->|"HTTPS"| TS -->|"仅转 8080"| P8080
    PHONE -.-> CF -.-> P8080
    PHONE -.-> FRP -.-> P8080

    P8080 --- DB
    P8000 --- DB
    P8000 -->|"HMAC Webhook\n127.0.0.1:18790"| MUSE_BR --> MUSE -->|"iLink/ClawBot"| WX_USER
    WX_USER -->|"微信查/改待办"| MUSE --> CLI -->|"127.0.0.1:8000"| P8000

    WX_LOCAL -->|"127.0.0.1:8000"| P8000
    WX_REMOTE -.->|"Tailscale 加密内网"| P8000
```

---

## 2. 无公网 IP + 无公网域名：远程访问 Web 看板的 3 套成熟方案

| 方案 | 需公网 IP/域名？ | 需主机 root？ | 手机需装 App？ | 合法 HTTPS & 手机日历 ICS | 国内网络体验 | 推荐场景 |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **方案 1：Tailscale + `tailscale serve`（首选）** | 否（官方免费送 `https://<host>.<tailnet>.ts.net`） | **否**（支持 `userspace-networking` 用户态运行） | 需装 Tailscale App（免费，后台常驻极省电） | **完美支持**（Let's Encrypt 正式证书） | 极佳（P2P 直连/香港东京 DERP 中继） | **强烈首选**：零公网暴露、自带 HTTPS、连远程微信扫码 `noVNC` 也能走同一加密内网 |
| **方案 2：Cloudflare Tunnel (`cloudflared`)** | 否（Quick Tunnel 免域名；固定地址需绑定域名或免费二级域名） | **否**（单个静态二进制直接运行） | **否**（任意浏览器直开） | 完美支持（注意 Quick Tunnel 重启后 URL 会变，不适合长期 ICS） | 中等（国内部分移动网偶发丢包） | 不想在手机装 Tailscale，或之后愿意花几十元买个便宜域名长期绑固定隧道 |
| **方案 3：国内内网穿透（cpolar / SakuraFRP）** | 否（平台提供免费/低价二级 HTTPS 域名） | **否**（单二进制用户态运行） | **否**（任意浏览器直开） | 完美支持 | 极佳（国内 BGP 节点） | 不想装 Tailscale 且对国内网络延迟敏感 |

> **极简提示**：日常 90% 的高频操作（收早晚报、收紧急 DDL、查待办、勾完成、审收件箱）你已经直接通过 **微信里的 Muse (iLink/ClawBot)** 完成；Web 看板主要用于「配置白名单群规则、改模型 Key、看通知长截图与完整时间线」。配合 **方案 1（Tailscale）** 既零公网攻击面又能在需要时一秒点开！

### 2.1 方案 1 落地步骤：Tailscale（兼容无 root / 无 `/dev/net/tun` 容器主机）

1. **情况 A：主机有 `sudo` 且存在 `/dev/net/tun`（标准 Linux VPS）**：
   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   sudo tailscale up
   # 开启 HTTPS 反代到 Noticer 隧道安全口 8080（绝不指向 8000！）
   sudo tailscale serve --bg http://127.0.0.1:8080
   tailscale serve status
   # 输出类似: https://muse-host.tail12345.ts.net -> http://127.0.0.1:8080
   ```
2. **情况 B：主机无 `root` 或无 `/dev/net/tun`（常见受限云主机/容器环境）**：
   - 下载官方静态二进制 `tailscaled` 与 `tailscale` 到 `$NOTICER_HOME/bin/`。
   - 以纯用户态网络模式启动（由 `supervisord` 托管）：
     ```bash
     $NOTICER_HOME/bin/tailscaled \
       --tun=userspace-networking \
       --statedir=$NOTICER_HOME/data/tailscale \
       --socket=$NOTICER_HOME/run/tailscaled.sock \
       --outbound-http-proxy-listen=127.0.0.1:1055
     ```
   - 登录授权并暴露 `127.0.0.1:8080`：
     ```bash
     $NOTICER_HOME/bin/tailscale --socket=$NOTICER_HOME/run/tailscaled.sock up
     $NOTICER_HOME/bin/tailscale --socket=$NOTICER_HOME/run/tailscaled.sock serve --bg http://127.0.0.1:8080
     ```
3. **在 Noticer `.env` 中写入对外地址**：
   ```dotenv
   NOTICER_PUBLIC_BASE_URL=https://muse-host.tail12345.ts.net
   NOTICER_SECURE_COOKIE=true
   NOTICER_TRUST_PROXY=true
   ```
   此后，你在手机/电脑装上 Tailscale 并登录同一账号，直接访问 `https://muse-host.tail12345.ts.net` 即可打开 Web 看板，ICS 日历订阅链接也会自动生成合法的 `https://muse-host.tail12345.ts.net/ics/<token>/todos.ics`！
4. **微信扫码时无需公网暴露 noVNC**：
   - 仅在需要扫码的 2 分钟内，执行 `tailscale serve --https=8443 http://127.0.0.1:16080`（扫完立即 `tailscale serve --https=8443 off`），或通过 Tailscale SSH 做端口转发！

### 2.2 方案 2 落地步骤：Cloudflare Tunnel（单二进制、零 root、免手机装 App）

```bash
# 下载静态二进制（x86_64）到 $NOTICER_HOME/bin/cloudflared
curl -fsSL https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 \
  -o "$NOTICER_HOME/bin/cloudflared" && chmod +x "$NOTICER_HOME/bin/cloudflared"

# 方式 2a：零域名快速体验（每次重启 URL 会变）
"$NOTICER_HOME/bin/cloudflared" tunnel --url http://127.0.0.1:8080

# 方式 2b：绑定固定隧道（在 Cloudflare Zero Trust 控制台创建 Tunnel 获取 TOKEN，配合免费/自有域名）
"$NOTICER_HOME/bin/cloudflared" tunnel run --token "$CLOUDFLARED_TOKEN"
```
> 再次强调：隧道目标**必须**填写 `http://127.0.0.1:8080`（隧道安全口），绝不可填写 `8000`！

### 2.3 方案 3 落地步骤：国内内网穿透（以 cpolar / SakuraFRP 为例）
- 同样以用户态二进制运行并托管进 `supervisord`，将 HTTPS 隧道本地目标指向 **`127.0.0.1:8080`**，把平台分配的固定 `https://xxx.cpolar.top`（或自定义免费子域名）填入 `NOTICER_PUBLIC_BASE_URL` 即可。

---

## 3. 无 Docker 下微信采集器的两种运行策略（自动降级兜底）

因为 Muse 的 Linux 主机不能运行 Docker，必须先探测主机是否具备**原生运行 Linux 官方微信 4.x** 的条件，再自动落入 **模式 A（单机原生）** 或 **模式 B（分离节点）**：

### 3.1 主机能力探测维度（`deploy/baremetal/preflight-native.sh`）
脚本自动检测以下 6 项并给出明确模式结论：
1. `uname -m` 是否 `x86_64`；
2. Python `>= 3.12` 是否可用（若无，提示使用 `uv` 自动下载用户态独立 Python 3.12，无需 root！）；
3. 是否有 `sudo` / `apt` 权限以安装 `xvfb`, `openbox`, `x11vnc`, `novnc`, `websockify`, `libsqlcipher-dev` 和官方 `wechat.deb`；
4. 是否支持 `ptrace`（检查 `/proc/sys/kernel/yama/ptrace_scope` 与测试子进程 ptrace）；
5. 是否有 `systemd --user`（或回退到纯用户态 `supervisord`）；
6. 内存/Swap/磁盘余量（`RAM < 3.5GB` 自动启用低内存参数：`XVFB_SCREEN=1024x768x16`、`SQLITE_CACHE_SIZE_KB=8000`）。

### 3.2 模式 A：Muse 主机原生运行微信采集器（推荐，有 `sudo` + `x86_64` + 内存 ≥ 2GB+Swap）
完全复刻原 Docker 容器里的进程树，但直接以普通用户进程运行，由 `supervisord`（用户态）或 `systemd --user` 统一守护：
1. 通过 `apt` 安装系统依赖：`xvfb openbox x11vnc novnc websockify dbus-x11 wmctrl procps libsqlcipher-dev` + 官方锁定 SHA-256 校验的 `wechat.deb`（锁定 `apt-mark hold wechat` 防止静默升级破坏 WCDB 结构）。
2. 在 `$NOTICER_HOME/.venv-bridge` 安装 `bridges/wechat-linux/requirements.txt` 与 `sqlcipher3`。
3. 独立数据隔离目录 `$NOTICER_HOME/data/wechat/desktop`（以 `HOME=$NOTICER_HOME/data/wechat/desktop` 启动 `dbus-run-session -- wechat`，绝不污染宿主机原有用户目录）。
4. `noVNC` 与 `x11vnc` 默认配置 `autostart=false`（按需扫码时再通过命令拉起，平时节省 ~80MB RAM 且零攻击面！）。

### 3.3 模式 B：分离节点模式（当 Muse 主机是无 root / 无 GUI / 无 ptrace / ARM64 受限环境时）
**这是我们当初采用“解耦 Sidecar + 标准 HTTP Ingestion 协议”的最大红利！**
- **Muse Linux 主机上只跑纯轻量无 GUI 进程（总内存仅需 ~180MB，无需 root、无需 Docker、无需 Xvfb）**：
  - `noticer-core`（Python 3.12 + SQLite WAL + Vue 3 静态看板）
  - `noticer-cli` + `muse-webhook-bridge` + `Tailscale/Tunnel`
- **另一台可控设备（例如你自己的 Windows/Linux 电脑、家里闲置旧笔记本/迷你主机、或另一台支持 Docker/GUI 的低配 Linux 机）跑 `noticer-wechat-bridge`**：
  - 两台机器加入同一个 **Tailscale** 私密内网（零公网暴露）；
  - 在 Muse 主机的 `noticer-core` 开启 **`NOTICER_INGEST_BIND_HOST=<本机Tailscale-IP>`**（或独立 `8001` 仅开放 `/internal/v1/*` 供 Tailscale 内网的微信采集器推送，依然严格隔离 `/api/v1/agent/*` 仅限 `127.0.0.1:8000`！）；
  - 采集器配置 `NOTICER_CORE_URL=http://<Muse主机Tailscale-IP>:8001` + `Bearer <NOTICER_ADAPTER_TOKEN>`，推送体验与单机完全一致！

---

## 4. 需要落地的代码与部署文件更改清单

在 [09-v0.1-gap-remediation-plan.md](./09-v0.1-gap-remediation-plan.md) 基础上，针对**无 Docker + 无公网 IP/域名**场景，需要实施以下精确代码与脚本改动：

### 4.1 后端代码改动（`backend/`）

| 文件 | 具体改动 |
| :--- | :--- |
| `backend/app/config.py` | ① 新增 `noticer_public_base_url: str = ""`（完整外部基址，如 `https://muse.tail123.ts.net`，优先级高于 `noticer_domain`）；<br/>② 新增 `noticer_local_host: str = "127.0.0.1"`、`noticer_local_port: int = 8000`；<br/>③ 新增 `noticer_public_port: int = 8080`（隧道安全口，`0` 表示关闭双端口）；<br/>④ 新增可选 `noticer_ingest_host: str = ""`、`noticer_ingest_port: int = 8001`（仅分离节点模式启用，只暴露 `/internal/v1/*`）；<br/>⑤ 新增 `muse_outbox_stale_minutes: int = 10`（修复 R5 滞留超时降级）。 |
| `backend/app/main.py` | ① 抽取公共构建逻辑，新增 `create_public_app(shared_state)`：**仅注册** `/api/v1/health`、`auth`、`todos`、`channels`、`settings`、`ics` 和静态前端路由，对 `/internal/*` 与 `/api/v1/agent/*` 显式返回 `403 FORBIDDEN_INTERNAL_ROUTE`；<br/>② 新增 `create_ingest_app(shared_state)`（仅在分离节点模式开启）：只挂载 `internal_ingest.router`；<br/>③ 在 `noticer-core` 本地全量口（`8000`）增加纵深防护中间件：若请求携带 `X-Forwarded-For` / `CF-Connecting-IP` / `Tailscale-User-Login` 且访问 `/internal/*` 或 `/api/v1/agent/*`，拒绝返回 `403`（防运维人员误把隧道指错端口！）。 |
| `backend/app/server.py`（**新增**） | 单进程多端口 Uvicorn 启动器：在同一个 `asyncio` 事件循环中通过 `lifespan` 初始化一次数据库、Alembic 迁移、LLMClient、Notifier 与 APScheduler，然后并发 `serve()` 监听 `127.0.0.1:8000`（全量）与 `127.0.0.1:8080`（隧道安全口，及可选 `8001` 分离采集口），优雅处理 `SIGTERM`/`SIGINT` 停机。 |
| `backend/app/api/auth.py` & `backend/app/services/notifier.py` | 生成 ICS 订阅 URL（`rotate_ics`）和推送卡片中的 `web_url` 时，优先使用 `settings.noticer_public_base_url.rstrip("/")`，其次兼容 `noticer_domain`，最后回退请求 Host，确保 Tailscale / Cloudflare / cpolar 域名下链接 100% 准确。 |
| `backend/app/services/notifier.py` | 补齐 R5：当 `MUSE_PUSH_MODE` 为 `outbox_file` 或 `both` 且文件滞留在 `pending/` 超过 `muse_outbox_stale_minutes` 时，移入 `failed/` 并触发 SMTP/Webhook 备用降级。 |

### 4.2 原生部署脚本与进程守护模板（新增 `deploy/baremetal/`）

保留原有 `deploy/docker-compose*.yml` 给有 Docker 的机器使用，同时新增一等公民级别的原生部署目录 **`deploy/baremetal/`**：

```text
deploy/baremetal/
├── preflight-native.sh              # 探测架构/Python/uv/sudo/TUN/ptrace/RAM，输出部署模式建议
├── install-native.sh                # 一键安装 .venv-core、构建或解压前端 dist、安装 noticer-cli、初始化 .env
├── install-wechat-native.sh         # 模式 A：安装官方 Linux 微信 4.x 与 Xvfb/noVNC 依赖（校验 SHA-256 + hold）
├── supervisord.conf.template        # 纯用户态 supervisord 配置（无需 root / 无需 systemd，含 10MB×3 日志轮转）
├── systemd-user/
│   ├── noticer-core.service         # systemd --user 模板（支持 loginctl enable-linger 开机自启）
│   ├── noticer-muse-bridge.service
│   └── noticer-wechat-bridge.service
├── setup-tailscale-userspace.sh     # 无 root / 无 /dev/net/tun 一键装 Tailscale 用户态并 serve 8080
├── novnc-toggle.sh                  # 按需启停 noVNC 扫码（start / stop），扫完立即关闭
└── restore-db-native.sh             # 非 Docker 版 SQLite 热备校验与停启恢复脚本
```

#### 用户态 `supervisord.conf.template` 核心片段设计
```ini
[supervisord]
nodaemon=false
logfile=%(ENV_NOTICER_HOME)s/logs/supervisord.log
logfile_maxbytes=10MB
logfile_backups=3
pidfile=%(ENV_NOTICER_HOME)s/run/supervisord.pid

[unix_http_server]
file=%(ENV_NOTICER_HOME)s/run/supervisor.sock
chmod=0700

[supervisorctl]
serverurl=unix://%(ENV_NOTICER_HOME)s/run/supervisor.sock

[rpcinterface:supervisor]
supervisor.rpcinterface_factory = supervisor.rpcinterface:make_main_rpcinterface

[program:noticer-core]
command=%(ENV_NOTICER_HOME)s/.venv-core/bin/python -m app.server
directory=%(ENV_NOTICER_HOME)s/repo/backend
autostart=true
autorestart=true
stopwaitsecs=15
stdout_logfile=%(ENV_NOTICER_HOME)s/logs/core.log
stdout_logfile_maxbytes=10MB
stdout_logfile_backups=3
redirect_stderr=true

[program:muse-webhook-bridge]
command=%(ENV_NOTICER_HOME)s/.venv-core/bin/uvicorn webhook_bridge_example:app --host 127.0.0.1 --port 18790 --no-access-log
directory=%(ENV_NOTICER_HOME)s/repo/muse
autostart=true
autorestart=true
stdout_logfile=%(ENV_NOTICER_HOME)s/logs/muse-bridge.log
stdout_logfile_maxbytes=10MB
stdout_logfile_backups=3
redirect_stderr=true

[program:wechat-novnc]
command=websockify --web /usr/share/novnc 127.0.0.1:16080 127.0.0.1:5900
autostart=false
autorestart=false
stdout_logfile=%(ENV_NOTICER_HOME)s/logs/novnc.log
redirect_stderr=true
```
> 注意：原生部署下 `noticer-core` 与 `muse-webhook-bridge` 都跑在宿主机，直接用 `127.0.0.1:18790`，完全不需要开放给 Docker 网桥！前端静态产物若远程主机没有 Node.js，可在本地开发机 `npm run build` 后将 `frontend/dist/` 打包上传至 `$NOTICER_HOME/static` 并设置 `FRONTEND_DIST=$NOTICER_HOME/static`。

### 4.3 `bridges/wechat-linux` 原生适配改动
- 将 `bridges/wechat-linux/desktop.sh` 与 `supervisord.conf` 中硬编码的 `/opt/noticer-bridge`、`/opt/venv`、`/data/desktop` 全部参数化为环境变量（`BRIDGE_DIR`, `BRIDGE_VENV`, `WECHAT_HOME`），使同一套代码既兼容原生部署也兼容其他机器的容器部署。
- 与 [09-v0.1-gap-remediation-plan.md](./09-v0.1-gap-remediation-plan.md) 的 **R2 / R3** 合并实施：补齐微信 4.x WCDB 多库分片读取、SQLCipher 4 参数自探测、密钥提取、`contact.db` 昵称映射、`.dat` 图片 XOR 解密与动态目录 Watcher。

### 4.4 `deploy/scripts/init-secrets.py` 与 `cli/noticer_cli/main.py` 适配改动
- `init-secrets.py` 新增 `--baremetal` 与 `--home <dir>`（默认 `$HOME/noticer` 或 `/opt/noticer`）及 `--public-url <https://...>` 参数：
  - 自动写入 `MUSE_WEBHOOK_URL=http://127.0.0.1:18790/noticer/webhook`（不再写 `host.docker.internal`！）；
  - 自动写入 `NOTICER_PUBLIC_PORT=8080` 与 `NOTICER_PUBLIC_BASE_URL`；
  - 创建 `$NOTICER_HOME/{data/core,data/wechat,logs,run}` 并设置 `0700` 权限。
- `cli/noticer_cli/main.py` 的配置文件查找顺序升级为：`NOTICER_AGENT_ENV` → `$HOME/noticer/.env.agent` → `/opt/noticer/.env.agent` → 仓库 `deploy/.env.agent`，无需 root 权限写入 `/opt` 或 `/usr/local/bin`（安装到 `$HOME/.local/bin/noticer-cli`）。

---

## 5. 给远程主机 Muse Agent 的无 Docker 自动化执行清单

部署时直接让 Muse 按以下 6 步顺序执行（**全程零 Docker、零公网 IP、零公网域名**）：

1. **步骤 1 — 探测主机能力**：
   ```bash
   bash deploy/baremetal/preflight-native.sh
   ```
   - 根据输出自动确定：`NOTICER_HOME`（有 root 用 `/opt/noticer`，无 root 用 `$HOME/noticer`）、进程守护方式（`systemd --user` 或用户态 `supervisord`）、以及微信采集模式（本机原生模式 A 还是分离节点模式 B）。
2. **步骤 2 — 安装 Core、CLI 与生成本地密钥**：
   ```bash
   bash deploy/baremetal/install-native.sh --home "$HOME/noticer"
   ```
   - 自动建虚拟环境、安装 `backend` + `cli`、写入权限 `0600` 的 `.env` 与 `.env.agent`（`MUSE_WEBHOOK_URL=http://127.0.0.1:18790/noticer/webhook`）。
3. **步骤 3 — 启动 Core（双端口 `8000` + `8080`）并验证安全隔离**：
   ```bash
   # 验证本地全量口正常
   curl -fsS http://127.0.0.1:8000/api/v1/health
   noticer-cli status --json
   # 验证隧道安全口 8080 正常提供 Web，同时强制拒绝内部接口！
   curl -fsS http://127.0.0.1:8080/api/v1/health
   curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8080/internal/v1/ingest/messages  # 必须输出 403
   curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8080/api/v1/agent/status         # 必须输出 403
   ```
4. **步骤 4 — 启动本机 Muse 推送桥接（`127.0.0.1:18790`）并加载 Skill**：
   - 将 `MUSE_NOTICER_SENDER` 绑定到当前 Muse 唯一的 iLink / ClawBot 下行发送能力（**绝不新开 `getupdates` 轮询**）。
   - 加载 `muse/skills/noticer-assistant/SKILL.md`，执行 `noticer-cli test-notify --channel muse_ilink --json` 确认主人微信收到测试卡片。
5. **步骤 5 — 配置无公网 IP 远程看板访问（仅转发 `127.0.0.1:8080`！）**：
   - **推荐**：执行 `bash deploy/baremetal/setup-tailscale-userspace.sh`（或有 root 时 `sudo tailscale serve --bg http://127.0.0.1:8080`），获取 `https://<node>.<tailnet>.ts.net` 后回填 `.env` 的 `NOTICER_PUBLIC_BASE_URL` 并重启 `noticer-core`，然后通过微信把看板地址发给主人。
   - **或**：启动 `cloudflared` / `cpolar` 指向 `http://127.0.0.1:8080`。
6. **步骤 6 — 启动微信采集器（按步骤 1 探测结果二选一）**：
   - **模式 A（主机支持原生微信）**：执行 `install-wechat-native.sh`，启动 `wechat-bridge`，在需扫码时按需开启 `novnc-toggle.sh start` 并指引主人经 Tailscale 安全扫码，扫完立刻 `novnc-toggle.sh stop`。
   - **模式 B（主机受限无 GUI/ptrace）**：开启 `NOTICER_INGEST_HOST=<Tailscale-IP>` 与 `NOTICER_INGEST_PORT=8001`，回报主人在另一台设备启动 `noticer-wechat-bridge` 指向该 Tailscale 地址。

---

## 6. 与既有整改计划的整合执行顺序

将本文档与 [09-v0.1-gap-remediation-plan.md](./09-v0.1-gap-remediation-plan.md) 合并后的落地顺序如下：

1. **第一批（立即可跑通远程无 Docker 核心 + 无公网看板 + Muse 双向闭环）**：
   - 修复脚本/`SKILL.md` 首行空行与 LF（R1）
   - 落地 `noticer-core` 单进程双端口（`8000` 全量 + `8080` 隧道安全口 + 可选 `8001` 异机采集口）与 `NOTICER_PUBLIC_BASE_URL` 支持
   - 落地 `deploy/baremetal/` 全套无 Docker 安装脚本、用户态 `supervisord` / `systemd --user` 模板与 Tailscale 用户态配置脚本
   - 修复 Outbox 文件模式滞留超时降级与 Muse 接收器重试（R5）
2. **第二批（真实微信 4.x 采集打通）**：
   - 落地 `bridges/wechat-linux` 原生参数化运行 + 微信 4.x WCDB 多库分片读取、SQLCipher 4 参数自探测、密钥提取、`contact.db` 昵称解析、`.dat` 图片 XOR 解密与动态 Watcher（R2 + R3）
3. **第三批（体验优化与实机验收）**：
   - 原始消息过滤排错视图、收件箱消除 N+1、看板补齐筛选、短 ID 推送卡片、真实模型黄金集跑分（R6 + R7）
