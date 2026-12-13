#!/bin/sh
# Ruka Console を常駐で動かす入口（LaunchAgent から呼ばれる）。既定は Unix ソケット（TCP の口は開けない）。
#   RUKA_CONSOLE_LISTEN=uds（既定）  <RUKA_CONSOLE_STATE>/run/console.sock（run/ は 0700、ソケットは 0600）
#   RUKA_CONSOLE_LISTEN=tcp          127.0.0.1:7790（試験用。同じ Mac のほかのユーザーも届く）
# 動かす用の作業ツリー（~/ruka-console-run、git の worktree で main の決まったコミット）から起動する。
# 開発中の作業ツリーでは動かさない（動いているコードが、書きかけで変わらないように）。
set -eu

RUN_DIR="${RUKA_CONSOLE_RUN_DIR:-$HOME/ruka-console-run}"
STATE="${RUKA_CONSOLE_STATE:-$HOME/.local/state/ruka-console}"
LISTEN="${RUKA_CONSOLE_LISTEN:-uds}"

# 認証の設定が欠けたまま立ち上げない（OWNER が無いと全部 403、REQUIRE_DEVICE が無いと端末の合言葉なしで入れる）
[ -n "${RUKA_CONSOLE_OWNER:-}" ] || { echo "RUKA_CONSOLE_OWNER が無い" >&2; exit 1; }
[ "${RUKA_CONSOLE_REQUIRE_DEVICE:-}" = "1" ] || { echo "RUKA_CONSOLE_REQUIRE_DEVICE=1 が無い" >&2; exit 1; }
[ -x "$RUN_DIR/.venv-console/bin/uvicorn" ] && [ -x "$RUN_DIR/.venv-console/bin/python" ] || { echo "$RUN_DIR/.venv-console が無い" >&2; exit 1; }

# policy の重ねのファイルは、この入口からだけ渡す（RUKA_POLICY_LOCAL と RUKA_POLICY_SCOPE=console は、ここでだけ付ける。
# 評価・Council・開発の実行には付かない）。plist には RUKA_CONSOLE_POLICY_LOCAL と書く
unset RUKA_POLICY_LOCAL RUKA_POLICY_SCOPE
if [ -n "${RUKA_CONSOLE_POLICY_LOCAL:-}" ]; then
  export RUKA_POLICY_LOCAL="$RUKA_CONSOLE_POLICY_LOCAL"
  export RUKA_POLICY_SCOPE=console
fi

cd "$RUN_DIR"
# アクセスログは残す（道とステータスだけ。登録コードは POST の本文で、道には入らない）。Server ヘッダーは出さない
set -- console.app:app --no-server-header
case "$LISTEN" in
  uds)
    umask 077                                             # ソケットは 0600、このあと作るファイルも自分だけ
    export RUKA_CONSOLE_UDS=1                             # Host が localhost でも X-Forwarded-Host で見る（ソケットのときだけ）
    mkdir -p "$STATE/run"
    chmod 700 "$STATE/run"
    rm -f "$STATE/run/console.sock"                       # 前回の残り
    # uvicorn の --uds はソケットを 0666 にしてしまうので、0600 で先に作って --fd で渡す（bind_uds.py）
    exec "$RUN_DIR/.venv-console/bin/python" "$(dirname "$0")/bind_uds.py" "$STATE/run/console.sock" \
      "$RUN_DIR/.venv-console/bin/uvicorn" "$@"
    ;;
  tcp)
    exec "$RUN_DIR/.venv-console/bin/uvicorn" "$@" --host 127.0.0.1 --port 7790
    ;;
  *)
    echo "RUKA_CONSOLE_LISTEN は uds か tcp" >&2
    exit 1
    ;;
esac
