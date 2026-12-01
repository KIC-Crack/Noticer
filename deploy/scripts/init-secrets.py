import argparse
import base64
import json
import os
import secrets
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


def write_new(path, values):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
        for name, value in values.items():
            value = str(value)
            if any(character.isspace() for character in value) or any(
                c in value for c in '#"\\'
            ):
                value = json.dumps(value, ensure_ascii=False)
            file.write(f"{name}={value}\n")


def main():
    parser = argparse.ArgumentParser(description="初始化 Noticer 并生成本地凭据")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--dev", action="store_true", help="在 backend/.env 生成本地 HTTP 开发配置"
    )
    modes.add_argument("--baremetal", action="store_true")
    parser.add_argument("--home", type=Path)
    parser.add_argument("--mode", choices=("https", "tailscale", "local"))
    parser.add_argument("--public-url", default="")
    parser.add_argument("--domain", default="")
    args = parser.parse_args()
    if any(char.isspace() or char in "#\"'$`\\" for char in args.domain):
        parser.error("域名含无效字符")
    url = urlsplit(args.public_url)
    if args.public_url and (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.query
        or url.fragment
        or any(c.isspace() or c in "\"'$`\\" for c in args.public_url)
    ):
        parser.error("--public-url 须为完整 HTTPS URL")
    domain = args.domain or (url.netloc if args.mode == "https" else "")
    mode = args.mode or ("https" if domain and not args.baremetal else "local")
    if mode == "https" and not domain:
        parser.error("HTTPS 模式需要 --domain 或 --public-url")
    if args.home and not args.baremetal:
        parser.error("--home 与 --baremetal 配合使用")
    os.umask(0o077)
    root = (
        (args.home or Path.home() / "noticer").expanduser().resolve()
        if args.baremetal
        else ROOT
    )
    if args.baremetal:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if any(c in str(root) for c in "\r\n$`"):
            parser.error("安装目录含不支持的字符")
    target = ROOT.parent / "backend" / ".env" if args.dev else root / ".env"
    agent_file = root / ".env.agent"
    paths = [target, agent_file] if not args.dev else [target]
    conflicts = [path for path in paths if path.exists()]
    if conflicts:
        parser.error("已存在配置文件：" + "、".join(str(path) for path in conflicts))
    values = dict(
        line.split("=", 1)
        for line in (ROOT / ".env.example").read_text().splitlines()
        if line
    )
    for name in (
        "JWT_SECRET",
        "ADAPTER_TOKEN",
        "BRIDGE_SECRET",
        "MUSE_API_TOKEN",
        "MUSE_WEBHOOK_SECRET",
    ):
        values[f"NOTICER_{name}"] = secrets.token_hex(32)
    values["NOTICER_MASTER_KEY"] = base64.urlsafe_b64encode(
        secrets.token_bytes(32)
    ).decode()
    values["NOTICER_ADMIN_INIT_PASSWORD"] = secrets.token_urlsafe(24)
    values["NOVNC_PASSWORD"] = secrets.token_urlsafe(6)
    values["NOTICER_DOMAIN"] = "" if args.dev else domain
    values["NOTICER_PUBLIC_BASE_URL"] = args.public_url.rstrip("/")
    values["NOTICER_SECURE_COOKIE"] = str(
        not args.dev and (mode != "local" or bool(args.public_url))
    ).lower()
    values["NOTICER_UID"] = (os.getuid() or 1000) if hasattr(os, "getuid") else 1000
    values["NOTICER_GID"] = (os.getgid() or 1000) if hasattr(os, "getgid") else 1000
    if args.dev:
        values["MUSE_WEBHOOK_URL"] = ""
    elif args.baremetal:
        for relative in (
            "data",
            "data/core",
            "data/wechat",
            "logs",
            "run",
            "static",
            "bin",
        ):
            directory = root / relative
            directory.mkdir(exist_ok=True, mode=0o700)
            directory.chmod(0o700)
        values.update(
            NOTICER_HOME=root,
            NOTICER_TRUST_PROXY="true",
            DATABASE_URL=f"sqlite+aiosqlite:///{(root / 'data/core/noticer.db').as_posix()}",
            MEDIA_CACHE_DIR=root / "data/core/media_cache",
            BACKUP_DIR=root / "data/core/backups",
            MUSE_OUTBOX_DIR=root / "data/core/muse_outbox",
            MUSE_NOTICER_STATE=root / "data/core/muse_delivery.db",
            MUSE_WEBHOOK_URL="http://127.0.0.1:18790/noticer/webhook",
            FRONTEND_DIST=root / "static",
            WECHAT_BRIDGE_URL="http://127.0.0.1:8090",
            WECHAT_HOME=root / "data/wechat/desktop",
            WECHAT_DATA_ROOT=root / "data/wechat/desktop/xwechat_files",
            BRIDGE_STATE_DIR=root / "data/wechat/bridge_state",
            WECHAT_SOURCE_MODE="wechat4",
            WECHAT_DESKTOP_ENABLED="true",
        )
    else:
        for directory in (
            "core",
            "wechat/bridge_state",
            "wechat/source/images",
            "wechat/desktop",
            "caddy/data",
            "caddy/config",
        ):
            path = root / "data" / directory
            path.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "getuid") and os.getuid() == 0:
                for parent in (path, *path.parents):
                    if parent == root:
                        break
                    os.chown(parent, values["NOTICER_UID"], values["NOTICER_GID"])
    write_new(target, values)
    if not args.dev:
        write_new(
            agent_file,
            {
                "NOTICER_AGENT_URL": "http://127.0.0.1:8000",
                "NOTICER_MUSE_API_TOKEN": values["NOTICER_MUSE_API_TOKEN"],
                "NOTICER_TIMEZONE": values["NOTICER_TIMEZONE"],
            },
        )
    print(f"已初始化 {target}，初始登录密码保存在本机文件中。")


if __name__ == "__main__":
    main()
