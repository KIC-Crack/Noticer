import argparse
import base64
import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def write_new(path, values):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
        for name, value in values.items():
            file.write(f"{name}={value}\n")


def main():
    parser = argparse.ArgumentParser(description="初始化 Noticer 并生成本地凭据")
    parser.add_argument(
        "--dev", action="store_true", help="在 backend/.env 生成本地 HTTP 开发配置"
    )
    parser.add_argument("--domain", default="noticer.example.com")
    args = parser.parse_args()
    if any(char in args.domain for char in "\r\n\t #"):
        parser.error("域名含无效字符")
    os.umask(0o077)
    target = ROOT.parent / "backend" / ".env" if args.dev else ROOT / ".env"
    agent_file = ROOT / ".env.agent"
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
    values["NOTICER_DOMAIN"] = "" if args.dev else args.domain
    values["NOTICER_SECURE_COOKIE"] = "false" if args.dev else "true"
    values["NOTICER_UID"] = (os.getuid() or 1000) if hasattr(os, "getuid") else 1000
    values["NOTICER_GID"] = (os.getgid() or 1000) if hasattr(os, "getgid") else 1000
    if args.dev:
        values["MUSE_WEBHOOK_URL"] = ""
    else:
        for directory in (
            "core",
            "wechat/bridge_state",
            "wechat/source/images",
            "wechat/desktop",
            "caddy/data",
            "caddy/config",
        ):
            path = ROOT / "data" / directory
            path.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "getuid") and os.getuid() == 0:
                for parent in (path, *path.parents):
                    if parent == ROOT:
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
