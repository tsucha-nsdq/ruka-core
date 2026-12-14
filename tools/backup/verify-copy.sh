#!/bin/bash
# Gen3 で、AriaServer の控え（ruka-backup/out）と Gen3 に写したものが同じかを照らす。中身は暗号化のまま（鍵は要らない）。
#   bash verify-copy.sh [写した先（既定 ~/Backups/ruka-core/out）] [転送元のホスト（既定 aria）]
# 一致と言うのは、次が全部そろったときだけ：
#   - 転送元・転送先の両方に、そのフォルダがある
#   - ファイルの数が 0 ではない
#   - SSH・ファイルの一覧・ハッシュの計算が全部 正常に終わった
#   - 一覧（パスと sha256）が完全に同じ
# 試験用：RUKA_VERIFY_REMOTE_CMD を渡すと、ssh の代わりにそのコマンドで転送元を読む（本物の控えは使わない）
set -uo pipefail
DEST="${1:-$HOME/Backups/ruka-core/out}"
HOST="${2:-aria}"
SRC_DIR="ruka-backup/out"
DIRS=(crypt-op state-crypt bundles)
TMP=$(mktemp -d "${TMPDIR:-/tmp}/ruka-verify.XXXXXX") || { echo "✕ 一時フォルダを作れない"; exit 2; }
trap 'rm -rf "$TMP"' EXIT
remote() {
  if [ -n "${RUKA_VERIFY_REMOTE_CMD:-}" ]; then bash -c "$RUKA_VERIFY_REMOTE_CMD \"\$1\"" _ "$1"
  else ssh -o BatchMode=yes "$HOST" "$1"; fi
}
LIST='set -o pipefail; cd "$HOME/'"$SRC_DIR"'" && test -d "$0" && find "$0" -type f -print0 | sort -z | xargs -0 shasum -a 256'
fail=0
for d in "${DIRS[@]}"; do
  if ! remote "bash -c '$LIST' $d" > "$TMP/src-$d" 2> "$TMP/src-$d.err"; then
    echo "✕ ${d}：転送元の一覧が取れない（SSH・フォルダが無い・ハッシュの失敗）"; fail=1; continue
  fi
  if [ ! -d "$DEST/$d" ]; then echo "✕ ${d}：転送先にフォルダが無い（$DEST/${d}）"; fail=1; continue; fi
  if ! (set -o pipefail; cd "$DEST" && find "$d" -type f -print0 | sort -z | xargs -0 shasum -a 256) > "$TMP/dst-$d" 2> "$TMP/dst-$d.err"; then
    echo "✕ ${d}：転送先の一覧・ハッシュが取れない"; fail=1; continue
  fi
  ns=$(grep -c . "$TMP/src-$d"); nd=$(grep -c . "$TMP/dst-$d")
  if [ "$ns" -eq 0 ] || [ "$nd" -eq 0 ]; then echo "✕ ${d}：ファイルが 0 個（転送元 ${ns}・転送先 ${nd}）"; fail=1; continue; fi
  if diff -q "$TMP/src-$d" "$TMP/dst-$d" > /dev/null; then
    echo "○ ${d}：一致（${ns} 個）"
  else
    echo "✕ ${d}：違う（転送元 ${ns} 個・転送先 ${nd} 個）"; diff "$TMP/src-$d" "$TMP/dst-$d" | head -5; fail=1
  fi
done
if [ "$fail" -eq 0 ]; then echo "全部一致"; exit 0; else echo "一致ではない（上の ✕ を見る）"; exit 1; fi
