#!/usr/bin/env bash
set -euo pipefail
container=$(docker compose ps -q noticer-core)
[[ -n "$container" ]] || { echo 'noticer-core 容器未运行' >&2; exit 1; }
network=$(docker inspect "$container" --format '{{range $name, $settings := .NetworkSettings.Networks}}{{println $name}}{{end}}' | awk '/noticer-net$/ {print; exit}')
[[ -n "$network" ]] || { echo '未找到 noticer-net' >&2; exit 1; }
docker network inspect "$network" --format '{{range .IPAM.Config}}{{printf "Docker gateway=%s subnet=%s\n" .Gateway .Subnet}}{{end}}'
docker compose exec -T noticer-core python - <<'PY'
import socket

address = socket.gethostbyname("host.docker.internal")
print(f"Actual Muse receiver address: {address}:18790")
with socket.create_connection((address, 18790), timeout=3):
    print("Muse receiver TCP connectivity passed")
PY
subnet=$(docker network inspect "$network" --format '{{(index .IPAM.Config 0).Subnet}}')
printf 'UFW 可按需限制网段：sudo ufw allow from %s to any port 18790 proto tcp\n' "$subnet"
