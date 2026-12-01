#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ $# == 1 ]] || { echo '用法：restore-db-native.sh /path/backup.db.gz' >&2; exit 2; }
install_dir=${NOTICER_HOME:-$HOME/noticer}
install_dir=$(cd -- "$install_dir" && pwd)
backup=$(realpath -- "$1")
export NOTICER_HOME="$install_dir"
python="$install_dir/.venv-core/bin/python"
root="$install_dir/data/core"
stage=$(mktemp "$root/.restore.XXXXXX")
trap 'rm -f -- "$stage"' EXIT
"$python" - "$backup" "$stage" <<'PY'
import gzip
import shutil
import sqlite3
import sys
from contextlib import closing

with gzip.open(sys.argv[1], "rb") as source, open(sys.argv[2], "wb") as destination:
    shutil.copyfileobj(source, destination)
with closing(sqlite3.connect(sys.argv[2])) as db:
    if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
        sys.exit("SQLite backup failed integrity check")
    if not db.execute("SELECT name FROM sqlite_schema WHERE name='alembic_version'").fetchone():
        sys.exit("This is not a Noticer backup")
PY
if [[ -S "$install_dir/run/supervisor.sock" ]]; then
  service=("$install_dir/.venv-core/bin/supervisorctl" -c "$install_dir/supervisord.conf")
  unit=noticer-core
elif systemctl --user is-active --quiet noticer-core.service; then
  service=(systemctl --user)
  unit=noticer-core.service
else
  echo '找不到正在运行的受管 Core，未修改数据库' >&2; exit 1
fi
"${service[@]}" stop "$unit"
safe=$(mktemp -d "$root/pre-restore.XXXXXX")
rollback() {
  for name in noticer.db noticer.db-wal noticer.db-shm; do
    if [[ -e "$safe/$name" ]]; then mv -- "$safe/$name" "$root/$name"; fi
  done
  "${service[@]}" start "$unit"
}
for name in noticer.db noticer.db-wal noticer.db-shm; do
  if [[ -e "$root/$name" ]] && ! mv -- "$root/$name" "$safe/$name"; then rollback; exit 1; fi
done
if ! mv -- "$stage" "$root/noticer.db"; then rollback; exit 1; fi
"${service[@]}" start "$unit"
printf '已恢复 SQLite，恢复前的文件位于 %s\n' "$safe"
