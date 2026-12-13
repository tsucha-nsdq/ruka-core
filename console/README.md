# Ruka Console（第 1 段・見るだけ）

ruka-chat の会話と ruka-council の議事録を、ブラウザで見る薄い画面。**書き込みの口は `POST /api/chats/{sid}/say` の 1 つだけ**（ほかは GET・HEAD）。say は利用者の名前のヘッダー・Origin（`RUKA_CONSOLE_ORIGIN`、無ければ Host と同じ源）・`X-Ruka-Console: 1` が要り、許可リストにあって `project` のある会話だけ。端末が作る一意の `key` で二重送信を防ぐ（同じキー・同じ本文は前の結果を返す／違う本文は 409／処理中は 202／10 分を超えた受付は「不明」で自動再試行しない）。
本人承認は Suzune だけ。ここに承認の口は作らない。ruka-core 本体は標準ライブラリだけのまま、FastAPI は `console/` の中だけ。

- 127.0.0.1 だけで待つ。外への公開（`tailscale serve`）・常駐（LaunchAgent）はこの段では入れていない
- 閲覧できるのは `tailscale serve` が付ける `Tailscale-User-Login` が `RUKA_CONSOLE_OWNER` と一致するときだけ。無い・違う・OWNER 未設定は 403（`/healthz` だけ認証なし）
- 正本は既存のフォルダ・jsonl。Console は台帳も写しも持たない
- 画面は素の HTML と少しの JS（15 秒ごとに取り直す）。表示は `textContent` だけで、`innerHTML` は使わない

## 入れ方・起動

```sh
python3.12 -m venv .venv-console     # ~/.local/share/mise/installs/python/3.12/bin/python3.12
.venv-console/bin/pip install -r console/requirements.txt
RUKA_CONSOLE_OWNER=<tailscale のログイン名> .venv-console/bin/uvicorn console.app:app --host 127.0.0.1 --port <空き>
```

## 許可リスト

見せる会話・議題は `~/.local/state/ruka-console/allow.json`（`RUKA_CONSOLE_STATE` で置き場を変えられる）に書いたものだけ。無い・壊れている → 何も見せない。

```json
{"chats": ["fic-20261213-handoff"], "council": ["council-20261214-ruka-console"]}
```

id は `[A-Za-z0-9_-]{1,64}` だけ。

## API（say 以外は GET のみ）

`/api/chats`・`/api/chats/{id}`・`/api/project`（`RUKA_CONSOLE_HUB` のハブの「現在地と計画」。ruka-share の検査に当たれば表示しない）・`/api/council`・`/api/council/{id}`・`/api/status`・`/healthz`

## テスト

```sh
.venv-console/bin/python -m unittest discover -s console/tests -t .
```

`tools/git-hooks/merge-gate` は `.venv-console/bin/python` があれば、これも流して、どちらかが 0 でなければ main へのマージを止める。
