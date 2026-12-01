#!/usr/bin/env bash
set -euo pipefail
umask 077
export BRIDGE_DIR=${BRIDGE_DIR:-$(cd -- "$(dirname -- "$0")" && pwd)}
export BRIDGE_VENV=${BRIDGE_VENV:-$BRIDGE_DIR/.venv}
export WECHAT_HOME=${WECHAT_HOME:-${NOTICER_HOME:-$HOME/noticer}/data/wechat/desktop}
export WECHAT_RUN_DIR=${WECHAT_RUN_DIR:-$WECHAT_HOME/runtime}
export WECHAT_LOG_DIR=${WECHAT_LOG_DIR:-$WECHAT_HOME/logs}
export WECHAT_NOVNC_AUTOSTART=${WECHAT_NOVNC_AUTOSTART:-false}
export WECHAT_NOVNC_HOST=${WECHAT_NOVNC_HOST:-127.0.0.1}
export WECHAT_NOVNC_PORT=${WECHAT_NOVNC_PORT:-16080}
export BRIDGE_BIND_HOST=${BRIDGE_BIND_HOST:-127.0.0.1}
export DISPLAY=${DISPLAY:-:99}
export XVFB_SCREEN=${XVFB_SCREEN:-1280x800x24}
export HOME="$WECHAT_HOME" XDG_RUNTIME_DIR="$WECHAT_RUN_DIR" XAUTHORITY="$WECHAT_RUN_DIR/Xauthority"
config=${WECHAT_SUPERVISOR_CONFIG:-$BRIDGE_DIR/supervisord.conf}
case "${1:-}" in
  start)
    mkdir -p -- "$WECHAT_HOME" "$WECHAT_RUN_DIR" "$WECHAT_LOG_DIR"
    chmod 700 "$WECHAT_HOME" "$WECHAT_RUN_DIR" "$WECHAT_LOG_DIR"
    test "${#NOVNC_PASSWORD}" -ge 8
    x11vnc -storepasswd "$NOVNC_PASSWORD" "$WECHAT_RUN_DIR/vnc.pass" >/dev/null
    unset NOVNC_PASSWORD
    touch "$XAUTHORITY"
    cookie=$("$BRIDGE_VENV/bin/python" -c 'import secrets; print(secrets.token_hex(16))')
    xauth -f "$XAUTHORITY" add "$DISPLAY" . "$cookie"
    if [[ -x "$BRIDGE_VENV/bin/supervisord" ]]; then
      exec "$BRIDGE_VENV/bin/supervisord" -c "$config"
    fi
    exec supervisord -c "$config"
    ;;
  ctl)
    [[ "${2:-}" == start || "${2:-}" == stop ]] || exit 2
    exec "$BRIDGE_VENV/bin/supervisorctl" -c "$config" "$2" 'wechat-novnc:*'
    ;;
  display) exec Xvfb "$DISPLAY" -screen 0 "$XVFB_SCREEN" -auth "$XAUTHORITY" -nolisten tcp ;;
  vnc) exec x11vnc -display "$DISPLAY" -listen 127.0.0.1 -rfbauth "$WECHAT_RUN_DIR/vnc.pass" -forever ;;
  novnc) exec websockify --web /usr/share/novnc "$WECHAT_NOVNC_HOST:$WECHAT_NOVNC_PORT" 127.0.0.1:5900 ;;
  wechat) exec dbus-run-session -- wechat ;;
  *) exit 2 ;;
esac
