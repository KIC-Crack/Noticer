
#!/usr/bin/env bash
set -euo pipefail
case "${1:-}" in
  start)
    mkdir -p "$HOME" "$XDG_RUNTIME_DIR"
    chmod 700 "$XDG_RUNTIME_DIR"
    umask 077
    test "${#NOVNC_PASSWORD}" -ge 8
    x11vnc -storepasswd "$NOVNC_PASSWORD" "$HOME/.vnc.pass" >/dev/null
    unset NOVNC_PASSWORD
    exec supervisord -c /opt/noticer-bridge/supervisord.conf
    ;;
  display) exec Xvfb "$DISPLAY" -screen 0 "$XVFB_SCREEN" -nolisten tcp ;;
  vnc) exec x11vnc -display "$DISPLAY" -listen 127.0.0.1 -rfbauth "$HOME/.vnc.pass" -forever ;;
  wechat) exec dbus-run-session -- wechat ;;
  *) exit 2 ;;
esac
