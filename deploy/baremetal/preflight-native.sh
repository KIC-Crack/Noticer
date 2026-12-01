#!/usr/bin/env bash
set -euo pipefail
arch=$(uname -m)
ram=$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo)
swap=$(awk '/^SwapTotal:/ {print int($2/1024)}' /proc/meminfo)
disk=$(df -Pk "${NOTICER_HOME:-$HOME}" 2>/dev/null | awk 'END {print int($4/1024)}') || disk=unknown
python=missing
if command -v python3 >/dev/null; then
  python=$(python3 --version)
fi
uv=missing
if command -v uv >/dev/null; then
  uv=$(uv --version)
fi
privileges=unavailable
if (( EUID == 0 )) || { command -v sudo >/dev/null && sudo -n true 2>/dev/null; }; then
  privileges=available
fi
tun=unavailable
if [[ -c /dev/net/tun && -r /dev/net/tun && -w /dev/net/tun ]]; then tun=available; fi
supervision=supervisord
if command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; then supervision=systemd-user; fi
scope=$(cat /proc/sys/kernel/yama/ptrace_scope 2>/dev/null || printf unavailable)
printf 'Arch=%s\nPython=%s\nuv=%s\nsudo=%s\nTUN=%s\nptrace_scope=%s\nRAM_MB=%s\nSwap_MB=%s\nDisk_MB=%s\nSupervisor=%s\n' \
  "$arch" "$python" "$uv" "$privileges" "$tun" "$scope" "$ram" "$swap" "$disk" "$supervision"
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
  echo '原生安装需要 Python 3.12+，也可用 uv 提供用户态 Python。'
fi
if [[ "$arch" == x86_64 ]] && command -v apt-get >/dev/null && [[ "$privileges" == available ]] \
   && (( ram >= 1800 && (ram >= 3500 || swap >= 2048) )); then
  echo '建议 MODE=A（单机原生微信，提供授权数据库密钥）'
else
  echo '建议 MODE=B（Core 和微信采集分别部署）'
fi
if (( ram < 3500 )); then
  echo '低内存参数 XVFB_SCREEN=1024x768x16 SQLITE_CACHE_SIZE_KB=8000'
fi
