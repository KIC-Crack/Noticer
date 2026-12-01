#!/usr/bin/env bash
set -euo pipefail
install_dir=$(cd -- "$(dirname -- "$0")/.." && pwd)
cd -- "$install_dir"
export NOTICER_HOME="$install_dir"
python="$install_dir/.venv-core/bin/python"
bridge="$install_dir/repo/bridges/wechat-linux"
case "${1:-}" in
  core) exec "$python" -m app.server ;;
  muse)
    exec "$python" "$install_dir/repo/muse/webhook_bridge_example.py" --env "$install_dir/.env"
    ;;
  wechat|novnc)
    export BRIDGE_DIR="$bridge" BRIDGE_VENV="$install_dir/.venv-bridge" BRIDGE_BIND_HOST=127.0.0.1
    export WECHAT_SUPERVISOR_CONFIG="$install_dir/wechat-supervisord.conf"
    if [[ "$1" == novnc ]]; then
      exec "$python" -m dotenv -f "$install_dir/.env" run -- \
        bash "$bridge/desktop.sh" ctl "${2:?use start or stop}"
    fi
    exec "$python" -m dotenv -f "$install_dir/.env" run -- bash "$bridge/desktop.sh" start
    ;;
  tailscaled)
    mkdir -p -m 700 -- "$install_dir/data/tailscale"
    exec "$install_dir/bin/tailscaled" --tun=userspace-networking --statedir="$install_dir/data/tailscale" \
      --socket="$install_dir/run/tailscaled.sock"
    ;;
  *) echo '用法：run-native.sh core|muse|wechat|novnc|tailscaled' >&2; exit 2 ;;
esac
