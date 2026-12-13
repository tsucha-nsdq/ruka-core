#!/bin/sh
# Ruka Console を常駐で動かす入口（LaunchAgent から呼ばれる）。127.0.0.1:7790 だけで待つ。
# 動かす用の作業ツリー（~/ruka-console-run、git の worktree で main の決まったコミット）から起動する。
# 開発中の作業ツリーでは動かさない（動いているコードが、書きかけで変わらないように）。
set -eu

RUN_DIR="${RUKA_CONSOLE_RUN_DIR:-$HOME/ruka-console-run}"

# 認証の設定が欠けたまま立ち上げない（OWNER が無いと全部 403、REQUIRE_DEVICE が無いと端末の合言葉なしで入れる）
[ -n "${RUKA_CONSOLE_OWNER:-}" ] || { echo "RUKA_CONSOLE_OWNER が無い" >&2; exit 1; }
[ "${RUKA_CONSOLE_REQUIRE_DEVICE:-}" = "1" ] || { echo "RUKA_CONSOLE_REQUIRE_DEVICE=1 が無い" >&2; exit 1; }
[ -x "$RUN_DIR/.venv-console/bin/uvicorn" ] || { echo "$RUN_DIR/.venv-console が無い" >&2; exit 1; }

cd "$RUN_DIR"
exec "$RUN_DIR/.venv-console/bin/uvicorn" console.app:app --host 127.0.0.1 --port 7790
