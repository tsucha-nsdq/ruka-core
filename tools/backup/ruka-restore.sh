#!/bin/bash
# 控えを、動いている場所とは別のフォルダに戻して読めるか確かめる。動いている状態には上書きしない。
#   ruka-restore.sh <戻す先のフォルダ（空か無い）> [--from <控えのフォルダ>]
# 戻す先：
#   code/    … bundle から clone（全部の枝）
#   state/   … 最新の state-*.tar を展開
#   memory/  … 最新の memory-*.tar を展開
# 戻した状態は、外への送信の許可を閉じた形にする（policy-local.json の送り先の印を全部 false。元の印は残さない）。
# 端末の登録は控えに無いので、使うなら登録し直す。鍵は rclone-crypt.sh と同じ（1Password）。
set -euo pipefail
umask 077
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${1:?戻す先のフォルダ}"
FROM="$HOME/ruka-backup/out"
[ "${2:-}" = "--from" ] && FROM="${3:?控えのフォルダ}"
if [ -e "$DEST" ] && [ -n "$(ls -A "$DEST")" ]; then echo "戻す先が空でない：$DEST" >&2; exit 1; fi
mkdir -p "$DEST"; chmod 700 "$DEST"

git clone -q "$FROM/ruka-core.bundle" "$DEST/code"
git -C "$DEST/code" fsck --no-progress >/dev/null

mkdir -p "$DEST/enc"
if [ "${RUKA_BACKUP_LOCAL_KEY:-}" = "1" ]; then
  export RCLONE_CONFIG_GEN3CRYPT_REMOTE="$FROM/state-crypt"      # 旧の鍵の控え
else
  export RCLONE_CONFIG_GEN3CRYPT_REMOTE="$FROM/crypt-op"         # 1Password の鍵の控え
fi
latest() { "$HERE/rclone-crypt.sh" lsf gen3crypt: | grep "^$1-" | sort | tail -1; }
ST=$(latest state); MT=$(latest memory)
for f in "$ST" ${MT:+"$MT"}; do "$HERE/rclone-crypt.sh" copyto "gen3crypt:$f" "$DEST/enc/$f"; done
mkdir -p "$DEST/state" "$DEST/memory"
tar -C "$DEST/state" -xf "$DEST/enc/$ST"
[ -n "$MT" ] && tar -C "$DEST/memory" -xf "$DEST/enc/$MT"

# 外への送信の許可を閉じる（戻したものから始めるときは、確かめ直してから開ける）
PL="$DEST/state/ruka-console/policy-local.json"
if [ -f "$PL" ]; then
  /usr/bin/python3 - "$PL" <<'EOF'
import json, sys
p = sys.argv[1]
d = json.load(open(p, encoding="utf-8"))
for t in d.get("targets", {}).values():
    for k in ("enabled", "verified", "isolation_verified", "project_ok"):
        if k in t:
            t[k] = False
    t.pop("isolation_record", None)
open(p, "w", encoding="utf-8").write(json.dumps(d, ensure_ascii=False, indent=2) + "\n")
EOF
fi
echo "戻した：${DEST}（${ST}${MT:+・${MT}}）。送信の許可は閉じた"
