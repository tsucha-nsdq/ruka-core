#!/bin/bash
# Ruka Core のコード・履歴・状態の控えを作る（AriaServer で動かす）。外へは送らない。
# 出力：~/ruka-backup/out/
#   ruka-core.bundle   … git の全部の枝と履歴（git bundle）。暗号化しない（秘密を入れない決まりのリポジトリ）
#   state-crypt/       … 状態を tar にして rclone crypt で暗号化したもの（名前も中身も読めない）
#   SHA256SUMS         … 上の 2 つの確かめ用
# Gen3 は既存の SSH の道で ~/ruka-backup/out/ を写す（手順は Vault の 30_env/既存資産の保全状況）。
# 鍵：~/.config/ruka-backup/rclone.conf（0600。写しは 1Password。無くすと状態は戻せない）
set -euo pipefail
umask 077
REPO="${RUKA_CORE_REPO:-$HOME/MyProjects/ruka-core}"
OUT="$HOME/ruka-backup/out"
CONF="$HOME/.config/ruka-backup/rclone.conf"
STAMP=$(date +%Y%m%d-%H%M%S)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
[ -f "$CONF" ] || { echo "鍵の設定が無い：$CONF" >&2; exit 1; }
mkdir -p "$OUT"

# 1. コードと履歴
git -C "$REPO" bundle create "$WORK/ruka-core.bundle" --all 2>/dev/null
git -C "$REPO" bundle verify "$WORK/ruka-core.bundle" >/dev/null 2>&1

# 2. 状態。端末の登録（devices.json）と動作中のソケット（run/）は入れない＝戻したら登録し直す
S="$HOME/.local/state"
tar -C "$S" -cf "$WORK/state.tar" \
  --exclude 'ruka-console/devices.json' --exclude 'ruka-console/run' \
  ruka-chat ruka-council ruka-eval ruka-console ai-export/ruka-core
tar -C "$HOME" -rf "$WORK/state.tar" Library/LaunchAgents/com.tsucha.ruka-console.plist
STATE_SHA=$(shasum -a 256 "$WORK/state.tar" | cut -d' ' -f1)
mkdir -p "$WORK/plain"; mv "$WORK/state.tar" "$WORK/plain/state-$STAMP.tar"
rclone --config "$CONF" copy "$WORK/plain" gen3crypt: >/dev/null

# 3. 置き換え（古い state は 3 つまで残す）
mv "$WORK/ruka-core.bundle" "$OUT/ruka-core.bundle"
ls -1t "$OUT/state-crypt" 2>/dev/null | tail -n +4 | while read -r f; do rm -f "$OUT/state-crypt/$f"; done
{
  echo "# $STAMP"
  echo "bundle $(shasum -a 256 "$OUT/ruka-core.bundle" | cut -d' ' -f1)"
  echo "head $(git -C "$REPO" rev-parse main)"
  echo "state-${STAMP}.tar（暗号化の前）${STATE_SHA}"
} > "$OUT/SHA256SUMS"
echo "作った：${OUT}（state-${STAMP}）"
