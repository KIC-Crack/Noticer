#!/usr/bin/env bash
set -euo pipefail
umask 077
install_dir=${NOTICER_HOME:-$HOME/noticer}
version=${TAILSCALE_VERSION:-1.104.7}
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo '无效的 Tailscale 版本' >&2; exit 2; }
case $(uname -m) in
  x86_64) arch=amd64 ;;
  aarch64) arch=arm64 ;;
  *) echo '仅支持 amd64 / arm64' >&2; exit 1 ;;
esac
install_dir=$(cd -- "$install_dir" && pwd)
bin="$install_dir/bin"
[[ -x "$bin/run-native.sh" ]] || { echo '请先安装 Noticer Core' >&2; exit 1; }
if [[ ! -x "$bin/tailscale" || ! -x "$bin/tailscaled" ]]; then
  temp=$(mktemp -d)
  trap 'rm -rf -- "$temp"' EXIT
  asset="tailscale_${version}_${arch}"
  curl --proto '=https' --tlsv1.2 -fsSL "https://pkgs.tailscale.com/stable/$asset.tgz" -o "$temp/tailscale.tgz"
  if [[ -n "${TAILSCALE_SHA256:-}" ]]; then
    printf '%s  %s\n' "$TAILSCALE_SHA256" "$temp/tailscale.tgz" | sha256sum --check --status
  fi
  tar -xzf "$temp/tailscale.tgz" -C "$temp" -- "$asset/tailscale" "$asset/tailscaled"
  install -m 700 "$temp/$asset/tailscale" "$temp/$asset/tailscaled" "$bin/"
fi
export NOTICER_HOME="$install_dir"
socket="$install_dir/run/tailscaled.sock"
if [[ ! -S "$socket" ]]; then
  if [[ -S "$install_dir/run/supervisor.sock" ]]; then
    "$install_dir/.venv-core/bin/supervisorctl" -c "$install_dir/supervisord.conf" start noticer-tailscale
  else
    nohup "$bin/run-native.sh" tailscaled >> "$install_dir/logs/tailscaled.log" 2>&1 </dev/null &
  fi
fi
for (( attempt=0; attempt<20; ++attempt )); do
  [[ ! -S "$socket" ]] || break
  sleep 1
done
[[ -S "$socket" ]] || { echo 'Tailscale 服务未启动，请查看日志' >&2; exit 1; }
port=$("$install_dir/.venv-core/bin/python" - "$install_dir/.env" <<'PY'
import sys
from dotenv import dotenv_values

config = dotenv_values(sys.argv[1])
port = int(config.get("NOTICER_PUBLIC_PORT") or 8080)
if not 1 <= port <= 65535 or port == int(config.get("NOTICER_LOCAL_PORT") or 8000):
    sys.exit("Invalid or disabled Noticer public port")
print(port)
PY
)
"$install_dir/.venv-core/bin/python" - "$port" <<'PY'
import json
import sys
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

client = build_opener(ProxyHandler({}))
base = f"http://127.0.0.1:{sys.argv[1]}"
with client.open(base + "/api/v1/health", timeout=3) as response:
    if json.load(response).get("status") != "ok":
        sys.exit("Noticer public listener is not ready")
for path in ("/internal/v1/ingest/messages", "/api/v1/agent/status", "/docs", "/redoc", "/openapi.json"):
    try:
        client.open(base + path, timeout=3).close()
    except HTTPError as exc:
        if exc.code == 403 and json.load(exc)["error"]["code"] == "FORBIDDEN_INTERNAL_ROUTE":
            continue
    sys.exit(f"Local target failed Noticer public listener isolation: {path}")
PY
"$bin/tailscale" --socket="$socket" up
"$bin/tailscale" --socket="$socket" serve --bg "http://127.0.0.1:$port"
"$bin/tailscale" --socket="$socket" serve status
echo '将上面显示的 HTTPS 基址填入 NOTICER_PUBLIC_BASE_URL，并设置 NOTICER_SECURE_COOKIE=true 后重启 Core。'
