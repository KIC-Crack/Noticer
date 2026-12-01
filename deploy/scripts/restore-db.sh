
#!/usr/bin/env bash
set -euo pipefail
if (( $# != 1 )); then
  echo "用法：$0 /path/to/noticer_YYYYMMDD.db.gz" >&2
  exit 2
fi
backup=$(realpath "$1")
cd "$(dirname "$0")/.."
db_dir="$PWD/data/core"
mkdir -p "$db_dir"
tmp=$(mktemp "$db_dir/.restore.XXXXXX")
trap 'rm -f -- "$tmp"' EXIT
gzip -cd -- "$backup" > "$tmp"
[[ "$(sqlite3 "$tmp" 'PRAGMA integrity_check;')" == 'ok' ]]
docker compose stop noticer-core
safety="$db_dir/pre-restore-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -m 700 "$safety"
for file in noticer.db noticer.db-wal noticer.db-shm; do
  if [[ -f "$db_dir/$file" ]]; then
    mv -- "$db_dir/$file" "$safety/$file"
  fi
done
if [[ -f "$safety/noticer.db" ]]; then
  chown --reference="$safety/noticer.db" "$tmp"
fi
mv -- "$tmp" "$db_dir/noticer.db"
docker compose start noticer-core
printf '已恢复 SQLite，原库保留在 %s\n' "$safety"
