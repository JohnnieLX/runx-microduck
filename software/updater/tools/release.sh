#!/bin/bash
# 一条命令出包：同步上游 → 双源冻结 → 自签 → 自检 → 归位 dist/<version>/
#
#   ./release.sh                      # 版本号自动取 YYYY.MMDD.<当日序号>
#   ./release.sh --version 2026.1128.2
#   ./release.sh --skip-fetch         # 不联网，用本地已有 ref
#   ./release.sh --studio-ref studio-1212 \
#       --native-robotd /path/robotd --native-padd /path/padd \
#       --native-mediad /path/mediad --native-detectors /path/models \
#       --native-services /path/services
#
# studio 默认取 studio-runx，duck-echo 取 our-fork；
# 想反过来（比如我们自己改了 Studio）用 --studio-ref our-fork。
#
# 私钥默认 ~/RunxProject/keys/microduck/runx-signing.key，
# 可用 RUNX_SIGNING_KEY / RUNX_PUBLIC_KEY 覆盖。私钥绝不进仓库、不上板。

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
REF="our-fork"
STUDIO_REF="studio-runx"
STUDIO_EXPLICIT=0
VERSION=""
FETCH=1
KEY="${RUNX_SIGNING_KEY:-$HOME/RunxProject/keys/microduck/runx-signing.key}"
PUB="${RUNX_PUBLIC_KEY:-$HOME/RunxProject/keys/microduck/runx-signing.pub}"
NATIVE_ROBOTD="${RUNX_NATIVE_ROBOTD:-}"
NATIVE_PADD="${RUNX_NATIVE_PADD:-}"
NATIVE_MEDIAD="${RUNX_NATIVE_MEDIAD:-}"
NATIVE_DETECTORS="${RUNX_NATIVE_DETECTORS:-}"
NATIVE_SERVICES="${RUNX_NATIVE_SERVICES:-}"

while [ $# -gt 0 ]; do
  case "$1" in
    --version) VERSION="$2"; shift 2 ;;
    --ref) REF="$2"; shift 2 ;;
    --studio-ref) STUDIO_REF="$2"; STUDIO_EXPLICIT=1; shift 2 ;;
    --native-robotd) NATIVE_ROBOTD="$2"; shift 2 ;;
    --native-padd) NATIVE_PADD="$2"; shift 2 ;;
    --native-mediad) NATIVE_MEDIAD="$2"; shift 2 ;;
    --native-detectors) NATIVE_DETECTORS="$2"; shift 2 ;;
    --native-services) NATIVE_SERVICES="$2"; shift 2 ;;
    --skip-fetch) FETCH=0; shift ;;
    -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

[ -f "$KEY" ] || { echo "✗ 找不到私钥: $KEY" >&2; exit 2; }
[ -f "$PUB" ] || { echo "✗ 找不到公钥: $PUB" >&2; exit 2; }
chmod 600 "$KEY" 2>/dev/null || true

cd "$REPO"

# Studio 走我们自己的定制分支；没有这个分支（比如在新克隆上）就回落到上游。
if ! git rev-parse --verify --quiet "$STUDIO_REF" >/dev/null; then
  if [ "$STUDIO_EXPLICIT" = 1 ]; then
    echo "✗ 找不到 Studio ref: $STUDIO_REF" >&2; exit 2
  fi
  echo "! 没有 studio-runx，Studio 回落到 origin/master"
  STUDIO_REF="origin/master"
fi

if [ "$FETCH" = 1 ]; then
  echo "1/5 拉取上游"
  git fetch --quiet origin master
else
  echo "1/5 跳过 fetch（用本地 ref）"
fi

if [ -z "$VERSION" ]; then
  DAY="$(date +%Y).$(date +%m%d)"
  N=1
  while [ -d "dist/$DAY.$N" ]; do N=$((N + 1)); done
  VERSION="$DAY.$N"
fi

VOICE_SHA="$(git rev-parse --short "$REF")"
STUDIO_SHA="$(git rev-parse --short "$STUDIO_REF")"
OUT="dist/$VERSION"
rm -rf "$OUT"
mkdir -p "$OUT"

echo "2/5 双源冻结"
echo "    studio = $STUDIO_REF ($STUDIO_SHA)"
echo "    voice  = $REF ($VOICE_SHA)"

echo "3/5 打包 + 签名"
CHANGELOG="studio=$STUDIO_SHA voice=$VOICE_SHA built=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
BUILD_ARGS=(--repo "$REPO" --ref "$REF"
  --studio-repo "$REPO" --studio-ref "$STUDIO_REF"
  --version "$VERSION" --output "$REPO/$OUT"
  --signing-key "$KEY" --public-key "$PUB"
  --changelog "$CHANGELOG")
[ -n "$NATIVE_ROBOTD" ] && BUILD_ARGS+=(--native-robotd "$NATIVE_ROBOTD")
[ -n "$NATIVE_PADD" ] && BUILD_ARGS+=(--native-padd "$NATIVE_PADD")
[ -n "$NATIVE_MEDIAD" ] && BUILD_ARGS+=(--native-mediad "$NATIVE_MEDIAD")
[ -n "$NATIVE_DETECTORS" ] && BUILD_ARGS+=(--native-detectors "$NATIVE_DETECTORS")
[ -n "$NATIVE_SERVICES" ] && BUILD_ARGS+=(--native-services "$NATIVE_SERVICES")
( cd software/updater && python3 build_package.py "${BUILD_ARGS[@]}" ) \
  || { echo "✗ 打包失败" >&2; rm -rf "$OUT"; exit 3; }

echo "4/5 验签自检"
for f in "$OUT/$VERSION.manifest.json" "$OUT/$VERSION.tar.zst"; do
  minisign -V -p "$PUB" -m "$f" -x "$f.minisig" >/dev/null 2>&1 \
    || { echo "✗ 验签失败: $f" >&2; rm -rf "$OUT"; exit 4; }
done
echo "    ✓ 清单与制品签名均通过"

python3 - "$OUT/$VERSION.tar.zst" <<'PY'
import sys, subprocess, tarfile, io, json, hashlib
raw = subprocess.run(['zstd','-dc',sys.argv[1]],capture_output=True,check=True).stdout
t = tarfile.open(fileobj=io.BytesIO(raw))
meta = json.loads(t.extractfile('suite-version.json').read())
bad = [n for n, d in meta['files'].items()
       if hashlib.sha256(t.extractfile(n).read()).hexdigest() != d]
if bad:
    print('✗ 包内哈希不一致:', bad[:3]); raise SystemExit(5)
print(f"    ✓ 包内 {len(meta['files'])} 个文件哈希一致")
print(f"    ✓ studio_revision={meta.get('studio_revision','(同源)')[:12]} voice={meta['source_revision'][:12]}")
PY

echo "5/5 归位"
for f in "$OUT"/*; do printf "    %-42s %s\n" "$(basename "$f")" "$(du -h "$f" | cut -f1)"; done
echo
echo "完成：$OUT"
echo "发布到板子： ./software/updater/tools/publish.sh $VERSION"
