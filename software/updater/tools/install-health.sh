#!/bin/bash
# 把 health_patch.py 推到板上，给健康探针打「按模式判定」补丁（幂等，可反复跑）。
#
#   ./install-health.sh
#   DUCK_SUDO_PASS=xxx ./install-health.sh
#
# 刷机后必须重跑一次：探针在 /usr/local/lib/microduck-updater/，不在版本树里，
# 换包不会带上它。

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST="${DUCK_HOST:-duck-9054.local}"
USER_NAME="${DUCK_USER:-radxa}"
PASS="${DUCK_SUDO_PASS:-}"
TARGET="/usr/local/lib/microduck-updater/health.py"

SSH=(ssh -o BatchMode=yes -o ConnectTimeout=8 "$USER_NAME@$HOST")
rsudo() {
  if [ -n "$PASS" ]; then printf '%s\n' "$PASS" | "${SSH[@]}" "sudo -S -p '' $1"
  else "${SSH[@]}" "sudo -n $1"; fi
}

"${SSH[@]}" true 2>/dev/null || { echo "✗ 连不上 $HOST" >&2; exit 3; }

scp -q "$HERE/health_patch.py" "$USER_NAME@$HOST:/tmp/health_patch.py" || exit 4

RESULT="$(rsudo "python3 /tmp/health_patch.py $TARGET" | tail -1)"
case "$RESULT" in
  already-patched) echo "✓ 已是打过补丁的版本，未改动" ;;
  patched*)        echo "✓ 补丁已应用：${RESULT#patched}，备份在 $TARGET.bak" ;;
  *) echo "✗ 打补丁失败：$RESULT" >&2; exit 5 ;;
esac

rsudo "python3 -m py_compile $TARGET" && echo "✓ 语法通过"
echo "自检（应显示 voice control / Studio 之外的原因，或直接返回 0）："
rsudo "python3 $TARGET" 2>&1 | tail -2
