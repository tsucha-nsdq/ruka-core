#!/bin/bash
# Ruka Core のコード・履歴・状態と、作業のるかの記憶の控えを作る（AriaServer で動かす）。外へは送らない。
# 出力：~/ruka-backup/out/
#   ruka-core.bundle   … git の全部の枝と履歴（git bundle）。暗号化しない（秘密を入れない決まりのリポジトリ）
#   state-crypt/       … 暗号化したもの（rclone crypt。名前も中身も読めない）
#                         state-<日時>.tar  … Ruka Core の状態（会話・Council・評価の原文・Console の状態）
#                         memory-<日時>.tar … 作業のるかの記憶（Vault の claude-memory/home。同期とは別の控え）
#   SHA256SUMS         … 確かめ用（暗号化の前の tar の sha256）
# Gen3 は既存の SSH の道で ~/ruka-backup/out/ を写す（消さない方式。手順は Vault の 30_env/既存資産の保全状況）。
# 鍵：1Password の infra／ruka-backup-crypt（password・salt）を opc で読む（secrets/op/ruka-backup.env）。
#     RUKA_BACKUP_LOCAL_KEY=1 のときだけ ~/.config/ruka-backup/rclone.conf の中の鍵を使う（初回の移行用）
# 戻し方は tools/backup/ruka-restore.sh
set -euo pipefail
umask 077
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${RUKA_CORE_REPO:-$HOME/MyProjects/ruka-core}"
OUT="${RUKA_BACKUP_OUT:-$HOME/ruka-backup/out}"   # 試験・再現では必ず別の置き場を渡す（本物の控えの置き場を使わない）
MEM="${RUKA_MEMORY_DIR:-$HOME/obsidian/Omnicore/01_CONFIG/claude-memory/home}"
STAMP=$(date +%Y%m%d-%H%M%S)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$OUT"

# 1. コードと履歴
git -C "$REPO" bundle create "$WORK/ruka-core.bundle" --all 2>/dev/null
git -C "$REPO" bundle verify "$WORK/ruka-core.bundle" >/dev/null 2>&1

# 2. 状態。端末の登録（devices.json）と動作中のソケット（run/）は入れない＝戻したら登録し直す
S="$HOME/.local/state"
mkdir -p "$WORK/plain"
tar -C "$S" -cf "$WORK/plain/state-${STAMP}.tar" \
  --exclude 'ruka-console/devices.json' --exclude 'ruka-console/run' \
  ruka-chat ruka-council ruka-eval ruka-console ai-export/ruka-core
tar -C "$HOME" -rf "$WORK/plain/state-${STAMP}.tar" Library/LaunchAgents/com.tsucha.ruka-console.plist

# 3. 作業のるかの記憶（71 本ほど。同期とは別の控え。元は読むだけ）
tar -C "$MEM" -cf "$WORK/plain/memory-${STAMP}.tar" .

STATE_SHA=$(shasum -a 256 "$WORK/plain/state-${STAMP}.tar" | cut -d' ' -f1)
MEM_SHA=$(shasum -a 256 "$WORK/plain/memory-${STAMP}.tar" | cut -d' ' -f1)
MEM_N=$(find "$MEM" -maxdepth 1 -name '*.md' | wc -l | tr -d ' ')

# 4. 暗号化
"$HERE/rclone-crypt.sh" copy "$WORK/plain" gen3crypt: >/dev/null

# 5. 置き換え。既定は何も消さない（RUKA_BACKUP_PRUNE=1 のときだけ、state は新しい 3 つ・memory は新しい 10 を残す）。
#    2026-12-14：鍵の移行（新しい鍵での控え・戻し・Gen3 への転送と確かめ）が済むまで、古い控えは消さない（つーちゃの指示）
mkdir -p "$OUT/bundles"
cp "$WORK/ruka-core.bundle" "$OUT/bundles/ruka-core-${STAMP}.bundle"
mv "$WORK/ruka-core.bundle" "$OUT/ruka-core.bundle"
if [ "${RUKA_BACKUP_PRUNE:-}" = "1" ] && [ -e "$OUT/KEEP-OLD" ]; then
  echo "KEEP-OLD がある：古い控え・鍵は、つーちゃが決めるまで消さない（2026-12-14）" >&2
elif [ "${RUKA_BACKUP_PRUNE:-}" = "1" ]; then
  "$HERE/rclone-crypt.sh" lsf gen3crypt: | sort -r | awk '/^state-/{if(++s>3)print} /^memory-/{if(++m>10)print}' \
    | while read -r f; do "$HERE/rclone-crypt.sh" deletefile "gen3crypt:$f"; done
fi
{
  echo "# ${STAMP}"
  echo "bundle $(shasum -a 256 "$OUT/ruka-core.bundle" | cut -d' ' -f1)"
  echo "head $(git -C "$REPO" rev-parse main)"
  echo "state-${STAMP}.tar ${STATE_SHA}"
  echo "memory-${STAMP}.tar ${MEM_SHA}（記憶 ${MEM_N} 本）"
} > "$OUT/SHA256SUMS"
echo "作った：${OUT}（${STAMP}、記憶 ${MEM_N} 本）"
