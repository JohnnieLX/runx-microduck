#!/bin/bash
# 把 dist/<version>/ 发布到板端 catalog，并让引擎自己验签。
# 只做「发布 + 验签确认」，不升级；升级是另一个显式动作。
#
#   ./publish.sh 2026.1128.1
#   ./publish.sh 2026.1128.1 --apply     # 验签通过后直接 apply（危险，需人盯）
#   ./publish.sh --clear                 # 清空 catalog
#
# sudo 密码：DUCK_SUDO_PASS，或 --sudo-pass，缺省交互提示。

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
HOST="${DUCK_HOST:-duck-9054.local}"
USER_NAME="${DUCK_USER:-radxa}"
PASS="${DUCK_SUDO_PASS:-}"
VERSION=""
APPLY=0
CLEAR=0

while [ $# -gt 0 ]; do
  case "$1" in
    --host) HOST="$2"; shift 2 ;;
    --sudo-pass) PASS="$2"; shift 2 ;;
    --apply) APPLY=1; shift ;;
    --clear) CLEAR=1; shift ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    -*) echo "未知参数: $1" >&2; exit 2 ;;
    *) VERSION="$1"; shift ;;
  esac
done

SSH=(ssh -o BatchMode=yes -o ConnectTimeout=8 "$USER_NAME@$HOST")
rsh() { "${SSH[@]}" "$@"; }
rsudo() {
  if [ -n "$PASS" ]; then printf '%s\n' "$PASS" | "${SSH[@]}" "sudo -S -p '' $1"
  else "${SSH[@]}" "sudo -n $1"; fi
}

rsh true 2>/dev/null || { echo "✗ 连不上 $HOST" >&2; exit 3; }

if [ "$CLEAR" = 1 ]; then
  rsudo "sh -c 'rm -f /var/lib/microduck-updater/catalog/*'" >/dev/null
  echo "✓ catalog 已清空"
  exit 0
fi

[ -n "$VERSION" ] || { echo "用法：publish.sh <version> [--apply]" >&2; exit 2; }
SRC="$REPO/dist/$VERSION"
for f in "$VERSION.manifest.json" "$VERSION.manifest.json.minisig" "$VERSION.tar.zst" "$VERSION.tar.zst.minisig"; do
  [ -f "$SRC/$f" ] || { echo "✗ 缺 $SRC/$f（先跑 release.sh）" >&2; exit 4; }
done

echo "1/3 上传 $VERSION"
scp -q "$SRC/$VERSION.manifest.json" "$SRC/$VERSION.manifest.json.minisig" \
        "$SRC/$VERSION.tar.zst" "$SRC/$VERSION.tar.zst.minisig" "$USER_NAME@$HOST:/tmp/" || exit 4

echo "2/3 放入 catalog"
rsudo "sh -c 'cp /tmp/$VERSION.* /var/lib/microduck-updater/catalog/ && chown root:root /var/lib/microduck-updater/catalog/$VERSION.* && chmod 644 /var/lib/microduck-updater/catalog/$VERSION.*'" >/dev/null || exit 4
echo "    ✓ $(rsudo "ls /var/lib/microduck-updater/catalog | grep -c '^$VERSION'" | tr -d ' ') 个文件就位"

echo "3/3 让引擎验签"
scp -q "$(dirname "$(realpath "$0")")/engine_call.py" "$USER_NAME@$HOST:/tmp/engine_call.py" || exit 4
OUT="$(rsudo "python3 /tmp/engine_call.py update.check component=software" | tail -1)"
echo "    $OUT"

if echo "$OUT" | grep -Eq '"state"[[:space:]]*:[[:space:]]*"available"'; then
  echo "✓ 引擎接受 $VERSION 的签名"
elif echo "$OUT" | grep -qi "signature\|untrusted\|验签"; then
  echo "✗ 验签失败：这个包不是我们的密钥签的，或信任锚不对" >&2
  exit 5
else
  echo "⚠ 引擎没报 available，按原文判断" >&2
  exit 5
fi

if [ "$APPLY" = 1 ]; then
  echo
  echo "apply ${VERSION}（会停服务、替换版本树、跑健康门）"
  rsudo "python3 /tmp/engine_call.py update.apply component=software target=latest" | tail -1
fi
