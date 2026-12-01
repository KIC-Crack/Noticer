
# Noticer

Noticer 是一个面向个人自部署的通知与待办工作台。它按会话白名单接收消息，将群通知、图片及附件提示汇总为带来源证据的待办，并提供待确认收件箱、ICS 日历订阅和 Muse 推送。详细规格见 [开发文档](docs/README.md)。

## 本地运行

需要 Python 3.12+ 和 Node.js 20.19+。在仓库根目录创建并激活虚拟环境，然后执行以下命令。Windows PowerShell 可用 `npm.cmd` 替代 `npm`。

```sh
python -m pip install -e "./backend[dev]" -e ./cli
python deploy/scripts/init-secrets.py --dev
npm --prefix frontend ci
npm --prefix frontend run build
cd backend
python -m app.server
```

打开 `http://127.0.0.1:8080`。管理员用户名默认为 `admin`，初始密码保存在本机 `backend/.env` 的 `NOTICER_ADMIN_INIT_PASSWORD`。采集与 Muse API 使用本机全量口 `127.0.0.1:8000`。使用 Vite 调试时，在另一个终端执行 `npm --prefix frontend run dev`。

### 模拟微信消息

保持 Core 运行，在 `backend` 目录分别运行以下命令。第二条会在本地开发实例启用模拟频道，并把文本与视觉模型指向独立模拟服务。

```sh
python scripts/mock_wechat.py --serve-model
python scripts/mock_wechat.py --configure-demo --event-id first-demo
```

几秒后，看板会显示从多条消息和模拟图片提取的课程实验待办。重新使用同一事件编号可验证消息幂等。配置实际模型后，在设置页测试文本和视觉连通性。云端 VLM 会接收压缩后的图像，文本脱敏作用于发往文本模型的内容。

## Linux 部署

无 Docker 主机使用 [原生部署手册](deploy/baremetal/README.md)。Core 以单进程运行本地全量口、隧道安全口和可选内网采集口。远程看板隧道统一指向安全口 `127.0.0.1:8080`。

### Docker

从仓库根目录运行：

```sh
cd deploy
bash scripts/preflight-check.sh
bash scripts/init-secrets.sh --domain noticer.example.com
docker compose --profile https up -d --build --wait
curl -fsS http://127.0.0.1:8000/api/v1/health
```

将示例域名替换为指向主机的域名。无域名时使用 `bash scripts/init-secrets.sh --mode local` 和 `docker compose up -d --build --wait` 启动 Core 与采集器。低配主机可叠加 `-f docker-compose.yml -f docker-compose.lowmem.yml`。Core 对宿主机只开放回环端口，启用 HTTPS profile 后 Caddy 代理安全口。回滚 SQLite 时可用 `bash scripts/restore-db.sh <备份.db.gz>`。

微信 Sidecar 接收显式提供的只读 SQLite 或 SQLCipher 4 数据源。来源表结构、授权密钥文件、图片目录及可选官方微信桌面镜像配置见 [Sidecar 使用说明](bridges/wechat-linux/README.md)。可选桌面镜像使用指定的官方安装包及校验值，noVNC 通过 SSH 隧道访问。

## Muse

安装 `cli` 后，用 `noticer-cli status --json` 验证访问。CLI 依次查找 `NOTICER_AGENT_ENV`、`~/noticer/.env.agent`、`/opt/noticer/.env.agent` 和仓库 `deploy/.env.agent`。同主机的 Muse 可加载 [Noticer Skill](muse/skills/noticer-assistant/SKILL.md)，并运行 [Webhook 或文件队列接收器](muse/webhook_bridge_example.py)。设置 `MUSE_NOTICER_SENDER` 为复用现有 Muse 会话的本机命令，该命令从标准输入读取 UTF-8 推送正文。Docker 部署可运行 `bash scripts/check-muse-network.sh` 确认所需的宿主机绑定。签名及联调见 [Muse Runbook](docs/07-muse-integration-runbook.md)。

```sh
noticer-cli digest --scope upcoming --json
noticer-cli inbox --limit 10 --json
noticer-cli test-notify --channel muse_ilink --json
```

## 测试与验收

```sh
cd backend
python -m pytest
python tests/golden_dataset/evaluate.py
```

自动测试使用合成消息、本地 SQLite / SQLCipher 数据库及模拟模型和 Muse 服务。真实模型指标的测量方法见 [评测指南](backend/tests/golden_dataset/README.md)。真实微信采集、Muse 经 iLink 送达及 72 小时稳定性走查属于目标主机验收项。
