#!/bin/bash
# 上游漂移报告：列出「上游改过 ∩ 我们改过」的文件，判断这次同步要不要人工合并。
#
#   ./drift.sh                 # 基线取 merge-base，比较 origin/master 与 our-fork
#   ./drift.sh --base 4b914f7  # 指定基线
#
# 退出码：0 = 无交集（可直接同步）；1 = 有交集（需逐个看）。

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASE=""
OURS="our-fork"
THEIRS="origin/master"

while [ $# -gt 0 ]; do
  case "$1" in
    --base) BASE="$2"; shift 2 ;;
    --ours) OURS="$2"; shift 2 ;;
    --theirs) THEIRS="$2"; shift 2 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

cd "$REPO"
[ -n "$BASE" ] || BASE="$(git merge-base "$THEIRS" "$OURS")"

echo "基线 $BASE ($(git log -1 --format=%ad --date=short "$BASE"))"
echo "上游 $THEIRS ($(git rev-parse --short "$THEIRS"))"
echo "我们 $OURS ($(git rev-parse --short "$OURS"))"
echo

TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
git diff --name-only "$BASE" "$THEIRS" | sort > "$TMP/theirs"

# 我们的「补丁面」优先取 patchset.txt：只列我们真正改过的文件，
# 不把合并带进来的整棵树算成我们的改动。
PATCHSET="$HERE/patchset.txt"
if [ -f "$PATCHSET" ]; then
  grep -vE '^\s*(#|$)' "$PATCHSET" | sed 's/[[:space:]]*$//' | sort -u > "$TMP/ours"
  SCOPE="patchset.txt ($(wc -l < "$TMP/ours" | tr -d ' ') 个文件)"
else
  git diff --name-only "$BASE" "$OURS" | sort > "$TMP/ours"
  SCOPE="git diff（含合并）"
fi
comm -12 "$TMP/theirs" "$TMP/ours" > "$TMP/both"

echo "上游改动 $(wc -l < "$TMP/theirs" | tr -d ' ') 个文件 / 补丁面 $SCOPE / 交集 $(wc -l < "$TMP/both" | tr -d ' ') 个"

if [ ! -s "$TMP/both" ]; then
  echo "✓ 无交集：这次可以直接 --studio-ref $THEIRS 出包，不需要人工合并"
  exit 0
fi

echo
printf "%-52s %8s %8s\n" "文件" "上游行" "我们行"
echo "--------------------------------------------------------------------------"
while IFS= read -r f; do
  a="$(git diff --numstat "$BASE" "$THEIRS" -- "$f" | awk '{print $1"+/"$2"-"}')"
  b="$(git diff --numstat "$BASE" "$OURS"   -- "$f" | awk '{print $1"+/"$2"-"}')"
  printf "%-52s %8s %8s\n" "$(echo "$f" | cut -c1-52)" "${a:--}" "${b:--}"
done < "$TMP/both"

echo
echo "⚠ 交集非空：这些文件两边都改过，出包前必须确认哪一边赢。"
exit 1
