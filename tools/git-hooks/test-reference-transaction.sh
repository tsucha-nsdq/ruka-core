#!/bin/bash
# reference-transaction（main を守る仕組み）の確かめ。使い捨てのリポジトリで動かす（本物のリポジトリは触らない）。
#   tools/git-hooks/test-reference-transaction.sh <空のフォルダ>
set -u
HOOK="$(cd "$(dirname "$0")" && pwd)/reference-transaction"
T="${1:?空のフォルダ}"; cd "$T" || exit 1
ok=0; ng=0
check() { a="$1"; [ "$2" = "止まる" ] && [ "$a" != 0 ] && a="止まる"; if [ "$a" = "$2" ]; then echo "○ $3"; ok=$((ok+1)); else echo "✕ $3（期待 $2・実際 $1）"; ng=$((ng+1)); fi; }
git init -q -b main r && cd r && mkdir -p .git/h && cp "$HOOK" .git/h/ && chmod +x .git/h/reference-transaction
git config core.hooksPath .git/h; git config user.email t@example.invalid; git config user.name t
echo a > f && git add f && printf 'x\tx\tx\t%s\t0\t1\n' "$(git write-tree)" > .git/merge-gate.tsv && git commit -qm one
m1=$(git rev-parse main)
git pack-refs --all 2>/dev/null; check $? 0 "pack-refs は通る"
check "$(git rev-parse main)" "$m1" "pack-refs のあとも main は同じ"
git update-ref -d refs/heads/main 2>/dev/null; check $? 止まる "packed の main を update-ref -d で消せない"
git switch -q -c other 2>/dev/null
git branch -D main >/dev/null 2>&1; check $? 止まる "branch -D main で消せない"
git switch -q main 2>/dev/null
echo b > f && git add f && git commit -qm two 2>/dev/null; check $? 止まる "関所を通っていない木では main を進められない"
printf 'x\tx\tx\t%s\t0\t1\n' "$(git write-tree)" >> .git/merge-gate.tsv && git commit -qm two; check $? 0 "通った木なら進められる（ばらの main）"
git update-ref -d refs/heads/main 2>/dev/null; check $? 止まる "ばらの main も update-ref -d で消せない"
git pack-refs --all 2>/dev/null; check $? 0 "2 回目の pack-refs も通る"
git gc -q 2>/dev/null; check $? 0 "gc（中で pack-refs）も通る"
check "$(git rev-parse --verify -q main >/dev/null; echo $?)" 0 "最後まで main がある"
echo "合計 ○ ${ok}・✕ ${ng}"
[ "$ng" = 0 ]
