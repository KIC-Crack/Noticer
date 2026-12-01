#!/usr/bin/env bash
set -euo pipefail
umask 077
here=$(cd -- "$(dirname -- "$0")" && pwd)
repo=$(cd -- "$here/../.." && pwd)
install_dir=${NOTICER_HOME:-$HOME/noticer}
public_url=
mode=
static=
while (( $# )); do
  case "$1" in
    --home) install_dir=$2 ;;
    --mode) mode=$2 ;;
    --public-url) public_url=$2 ;;
    --static) static=$2 ;;
    *) echo "未知参数 $1" >&2; exit 2 ;;
  esac
  shift 2
done
mkdir -p -- "$install_dir"
install_dir=$(cd -- "$install_dir" && pwd)
if [[ "$install_dir" == *$'\n'* || "$install_dir" == *\"* ]]; then
  echo '安装路径含不支持的字符' >&2; exit 2
fi
if [[ ! -x "$install_dir/.venv-core/bin/python" ]]; then
  if command -v uv >/dev/null; then
    uv venv --python 3.12 "$install_dir/.venv-core"
  elif python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
    python3 -m venv "$install_dir/.venv-core"
  else
    echo '需要 Python 3.12+ 或 uv' >&2; exit 1
  fi
fi
python="$install_dir/.venv-core/bin/python"
if command -v uv >/dev/null; then
  uv pip install --python "$python" -e "$repo/backend" -e "$repo/cli" supervisor
else
  "$python" -m pip install -e "$repo/backend" -e "$repo/cli" supervisor
fi
if [[ ! -e "$install_dir/.env" ]]; then
  args=(--baremetal --home "$install_dir")
  if [[ -n "$public_url" ]]; then args+=(--public-url "$public_url"); fi
  if [[ -n "$mode" ]]; then args+=(--mode "$mode"); fi
  "$python" "$repo/deploy/scripts/init-secrets.py" "${args[@]}"
fi
mkdir -p -- "$install_dir"/{static,bin,logs,run,services}
if [[ ! -e "$install_dir/repo" ]]; then
  ln -s -- "$repo" "$install_dir/repo"
elif [[ ! "$install_dir/repo" -ef "$repo" ]]; then
  echo '现有安装目录指向另一个仓库' >&2; exit 1
fi
if [[ -z "$static" ]]; then
  if command -v npm >/dev/null; then
    npm --prefix "$repo/frontend" ci --no-audit --no-fund
    npm --prefix "$repo/frontend" run build
  fi
  static="$repo/frontend/dist"
fi
if [[ -f "$static" ]]; then
  "$python" - "$static" "$install_dir/static" <<'PY'
import sys
import tarfile

with tarfile.open(sys.argv[1], "r:*") as archive:
    archive.extractall(sys.argv[2], filter="data")
PY
elif [[ -d "$static" && ! "$static" -ef "$install_dir/static" ]]; then
  cp -a -- "$static/." "$install_dir/static/"
fi
if [[ ! -f "$install_dir/static/index.html" ]]; then
  echo '缺少静态 index.html，使用 --static 传入已构建的 dist 目录或归档' >&2; exit 1
fi
install -m 700 "$here/run-native.sh" "$install_dir/bin/run-native.sh"
ln -sfn -- "$install_dir/.venv-core/bin/noticer-cli" "$install_dir/bin/noticer-cli"
install -m 600 "$here/supervisord.conf.template" "$install_dir/supervisord.conf"
"$python" - "$here/systemd-user" "$install_dir" <<'PY'
import sys
from pathlib import Path

source, home = map(Path, sys.argv[1:])
for unit in source.glob("*.service"):
    text = unit.read_text(encoding="utf-8").replace("@NOTICER_HOME@", str(home).replace("%", "%%"))
    (home / "services" / unit.name).write_text(text, encoding="utf-8")
PY
printf '安装完成。\n启动：NOTICER_HOME=%q %q -c %q\n' \
  "$install_dir" "$install_dir/.venv-core/bin/supervisord" "$install_dir/supervisord.conf"
printf '用户级 systemd 单元位于 %s/services/，CLI 位于 %s/bin/noticer-cli\n' "$install_dir" "$install_dir"
