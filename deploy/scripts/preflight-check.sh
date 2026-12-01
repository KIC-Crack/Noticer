#!/usr/bin/env bash
set -euo pipefail
arch=$(uname -m)
mem_mb=$(free -m | awk '/^Mem:/ {print $2}')
swap_mb=$(free -m | awk '/^Swap:/ {print $2}')
disk_gb=$(df -BG "$(dirname "$0")" | awk 'NR==2 { gsub("G", "", $4); print $4 }')
printf '架构 %s | 内存 %d MB | Swap %d MB | 可用磁盘 %d GB\n' "$arch" "$mem_mb" "$swap_mb" "$disk_gb"
command -v docker >/dev/null
docker compose version
docker info --format 'Docker 引擎 {{.OSType}}/{{.Architecture}}'
printf 'ptrace_scope %s\n' "$(cat /proc/sys/kernel/yama/ptrace_scope 2>/dev/null || echo unavailable)"
if command -v tailscale >/dev/null; then
  tailscale version
fi
docker network inspect bridge --format '{{range .IPAM.Config}}{{println .Gateway}}{{end}}'
if [[ "$arch" != x86_64 ]]; then
  echo 'Core 支持 ARM64，微信桌面镜像默认使用 x86_64。'
fi
if (( mem_mb < 3500 )); then
  echo '建议使用 docker-compose.lowmem.yml。'
  if (( swap_mb < 2048 )); then
    echo '低配部署需预留至少 2 GB Swap。'
  fi
fi
if (( disk_gb < 8 )); then
  echo '可用磁盘低于 8 GB。'
fi
