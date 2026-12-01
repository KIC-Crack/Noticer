#!/usr/bin/env bash
set -euo pipefail
umask 077
install_dir=${NOTICER_HOME:-$HOME/noticer}
deb=
checksum=
while (( $# )); do
  case "$1" in
    --home) install_dir=$2 ;;
    --deb) deb=$2 ;;
    --sha256) checksum=$2 ;;
    *) echo "未知参数 $1" >&2; exit 2 ;;
  esac
  shift 2
done
[[ $(uname -m) == x86_64 ]] || { echo '此安装套件需要 x86_64' >&2; exit 1; }
[[ -n "$deb" && "$checksum" =~ ^[0-9a-fA-F]{64}$ ]] || { echo '需要 --deb 和 --sha256' >&2; exit 2; }
deb=$(realpath -- "$deb")
printf '%s  %s\n' "$checksum" "$deb" | sha256sum --check --status
[[ $(dpkg-deb -f "$deb" Package) == wechat && $(dpkg-deb -f "$deb" Version) == 4.* ]] || {
  echo '需要官方微信 4.x deb 包' >&2; exit 1;
}
install_dir=$(cd -- "$install_dir" && pwd)
core="$install_dir/.venv-core/bin/python"
[[ -x "$core" && -f "$install_dir/.env" ]] || { echo '请先安装 Noticer Core' >&2; exit 1; }
elevate=()
if (( EUID != 0 )); then elevate=(sudo); fi
"${elevate[@]}" apt-get update
"${elevate[@]}" apt-get install -y --no-install-recommends \
  xvfb xauth openbox x11vnc novnc websockify dbus-x11 wmctrl procps libsqlcipher-dev "$deb"
"${elevate[@]}" apt-mark hold wechat
bridge="$install_dir/repo/bridges/wechat-linux"
if command -v uv >/dev/null; then
  if [[ ! -x "$install_dir/.venv-bridge/bin/python" ]]; then uv venv --python "$core" "$install_dir/.venv-bridge"; fi
  uv pip install --python "$install_dir/.venv-bridge/bin/python" -r "$bridge/requirements.txt" 'sqlcipher3>=0.6,<1' supervisor
else
  if [[ ! -x "$install_dir/.venv-bridge/bin/python" ]]; then "$core" -m venv "$install_dir/.venv-bridge"; fi
  "$install_dir/.venv-bridge/bin/python" -m pip install -r "$bridge/requirements.txt" 'sqlcipher3>=0.6,<1' supervisor
fi
mkdir -p -m 700 -- "$install_dir/data/wechat/"{desktop,bridge_state}
install -m 600 "$bridge/supervisord.conf" "$install_dir/wechat-supervisord.conf"
printf '已安装微信桌面。配置授权密钥文件后，可通过 run-native.sh wechat 启动。\n'
