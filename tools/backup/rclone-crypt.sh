#!/bin/bash
# 控えの暗号化の rclone を、鍵を画面・ファイルに出さずに呼ぶ。引数はそのまま rclone へ。
# 鍵：既定は 1Password の infra／ruka-backup-crypt（opc。secrets/op/ruka-backup.env）。
#     RUKA_BACKUP_LOCAL_KEY=1 のときだけ ~/.config/ruka-backup/rclone.conf の中の鍵（初回の移行用）
# rclone.conf（鍵なし）：[gen3crypt] type=crypt・remote=~/ruka-backup/out/state-crypt（ruka-restore.sh の --from で変えられる）
set -euo pipefail
CONF="$HOME/.config/ruka-backup/rclone.conf"
[ -f "$CONF" ] || { echo "rclone の設定が無い：$CONF" >&2; exit 1; }
for a in "$@"; do                                             # 旧の鍵・旧の控えは、つーちゃが決めるまで消さない（2026-12-14）
  case "$a" in delete|deletefile|purge|rmdir|rmdirs|move|moveto|sync)
    [ -e "$HOME/ruka-backup/out/KEEP-OLD" ] && { echo "KEEP-OLD がある：消す・動かす操作はしない（${a}）" >&2; exit 1; } ;;
  esac
done
if [ "${RUKA_BACKUP_LOCAL_KEY:-}" = "1" ]; then
  exec rclone --config "$CONF" "$@"
fi
# 1Password の鍵の控えは、旧の鍵（state-crypt/）と混ぜないで別のフォルダへ
export RCLONE_CONFIG_GEN3CRYPT_REMOTE="${RCLONE_CONFIG_GEN3CRYPT_REMOTE:-$HOME/ruka-backup/out/crypt-op}"
exec "$HOME/.local/bin/opc" run ruka-backup -- /bin/bash -c '
  set -euo pipefail
  [ -n "${RUKA_BACKUP_PASSWORD:-}" ] && [ -n "${RUKA_BACKUP_SALT:-}" ] || { echo "1Password から鍵が取れない" >&2; exit 1; }
  export RCLONE_CONFIG_GEN3CRYPT_PASSWORD="$(rclone obscure "$RUKA_BACKUP_PASSWORD")"
  export RCLONE_CONFIG_GEN3CRYPT_PASSWORD2="$(rclone obscure "$RUKA_BACKUP_SALT")"
  unset RUKA_BACKUP_PASSWORD RUKA_BACKUP_SALT
  exec rclone --config "'"$CONF"'" "$@"' rclone-crypt "$@"
