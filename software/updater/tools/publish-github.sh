#!/bin/bash
# 把 release.sh 产出的正式包发布到我们自己的 GitHub Release。
#
# 默认只做 dry-run，不写远端；确认输出无误后再加 --execute。
#
#   ./publish-github.sh 2026.1212.5
#   ./publish-github.sh 2026.1212.5 --execute
#
# 只上传 <version>.software-update.tar 这一个资产：Studio 的在线升级会
# 用固定仓库、固定 tag 和固定文件名核验，不需要也不接受额外资产。
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
VERSION="${1:-}"
EXECUTE=0
if [ "${2:-}" = "--execute" ]; then EXECUTE=1; elif [ $# -gt 1 ]; then
  echo "用法: $0 <version> [--execute]" >&2; exit 2
fi
[ -n "$VERSION" ] || { echo "用法: $0 <version> [--execute]" >&2; exit 2; }

IFS='|' read -r REPOSITORY TAG NAME < <(
  cd "$REPO_DIR/software/updater" && python3 -c \
    'import repository,sys;v=sys.argv[1];print("|".join((repository.REPOSITORY,repository.release_tag(v),repository.asset_name(v))))' \
    "$VERSION"
)
OUT="$REPO_DIR/dist/$VERSION"
ASSET="$OUT/$NAME"

[ -f "$ASSET" ] || { echo "✗ 找不到发布资产: $ASSET（先运行 tools/release.sh）" >&2; exit 2; }
MANIFEST="$OUT/$VERSION.manifest.json"
[ -f "$MANIFEST" ] || { echo "✗ 找不到清单: $MANIFEST" >&2; exit 2; }
python3 - "$MANIFEST" "$VERSION" <<'PY' || { echo "✗ 清单与待发布版本不一致" >&2; exit 2; }
import json,sys
manifest=json.load(open(sys.argv[1],encoding='utf-8'))
if manifest.get('version')!=sys.argv[2] or manifest.get('channel')!='software':
    raise SystemExit(1)
PY
size="$(wc -c < "$ASSET" | tr -d ' ')"
[ "$size" -gt 0 ] || { echo "✗ 发布资产为空" >&2; exit 2; }

if ! command -v gh >/dev/null 2>&1; then echo "✗ 未安装 gh，无法发布 GitHub Release" >&2; exit 2; fi
if ! gh auth status >/dev/null 2>&1; then
  echo "✗ gh 未登录；请先由操作者执行 gh auth login（本脚本不会登录）" >&2; exit 2
fi

NOTES="$(python3 - "$OUT/$VERSION.manifest.json" <<'PY'
import json,sys
print(json.load(open(sys.argv[1],encoding='utf-8')).get('changelog',''))
PY
)"
echo "仓库: $REPOSITORY"
echo "标签: $TAG"
echo "资产: $ASSET ($size bytes)"
echo "说明: ${NOTES:0:120}"

if [ "$EXECUTE" = 0 ]; then
  echo
  echo "DRY-RUN：未写远端。确认后执行："
  printf '  gh release create %q %q --repo %q --title %q --notes %q\n' \
    "$TAG" "$ASSET" "$REPOSITORY" "$TAG" "$NOTES"
  exit 0
fi

if gh release view "$TAG" --repo "$REPOSITORY" >/dev/null 2>&1; then
  echo "✗ Release $TAG 已存在；拒绝覆盖，请换版本号" >&2; exit 3
fi

echo "创建 Release（非 draft、非 prerelease）..."
gh release create "$TAG" "$ASSET" --repo "$REPOSITORY" \
  --title "$TAG" --notes "$NOTES" --latest
echo "完成：https://github.com/$REPOSITORY/releases/tag/$TAG"
echo "下一步在 Studio 里点「检查更新」，确认能看到 $VERSION。"
