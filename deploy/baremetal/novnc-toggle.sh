#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" != start && "${1:-}" != stop ]]; then echo '用法：novnc-toggle.sh start|stop' >&2; exit 2; fi
install_dir=${NOTICER_HOME:-$HOME/noticer}
exec "$install_dir/bin/run-native.sh" novnc "$1"
