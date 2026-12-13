# Ruka Console（第 1 段・見るだけ）

ruka-chat の会話と ruka-council の議事録を、ブラウザで見る薄い画面。**書き込みの口は `POST /api/chats/{sid}/say` の 1 つだけ**（ほかは GET・HEAD）。say は利用者の名前のヘッダー・Origin（`RUKA_CONSOLE_ORIGIN`、無ければ Host と同じ源）・`X-Ruka-Console: 1` が要り、許可リストにあって `project` のある会話だけ。端末が作る一意の `key` で二重送信を防ぐ（同じキー・同じ本文は前の結果を返す／違う本文は 409／処理中は 202／10 分を超えた受付は「不明」で自動再試行しない）。
Host は全部の要求（GET も）で確かめる（127.0.0.1／localhost＋ポート、または `RUKA_CONSOLE_ORIGIN` のホスト。healthz だけ対象外）。同じ会話への別のキーの送信が処理中なら 409（`say.inflight.lock`、モデルを呼ばない）。台帳が壊れた・読めないときは「不明」（503）。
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

### コードを変えたら起動し直す

uvicorn は起動した時のコードのまま動く。**コードを変えたら Console（uvicorn）を起動し直す。**
起動中のコードの版は、`/api/status` の `head`（今の HEAD）と `running_commit`（起動した時の HEAD）で比べる。違えば古いコードで動いている。
画面の「状態」にも「起動中のコード」と「今の HEAD」を並べ、違うときは「起動し直す」と出る。

## 許可リスト

見せる会話・議題は `~/.local/state/ruka-console/allow.json`（`RUKA_CONSOLE_STATE` で置き場を変えられる）に書いたものだけ。無い・壊れている → 何も見せない。

```json
{"chats": ["fic-20261213-handoff"], "council": ["council-20261214-ruka-console"]}
```

id は `[A-Za-z0-9_-]{1,64}` だけ。

## API（say 以外は GET のみ）

`/api/chats`・`/api/chats/{id}`（返事ごとに、その回の資料 `sources` と、今の資料の sha256 `current_sha256` を道ごとに足す。画面は返事の `［出典 Sn］` を、その返事の行の `sources` で引く）・`/api/chats/{id}/say/{key}`（送信の状態の照会。台帳を読むだけで、モデルは呼ばない・書かない）・`/api/project`（`RUKA_CONSOLE_HUB` のハブの「現在地と計画」。ruka-share の検査に当たれば表示しない）・`/api/council`・`/api/council/{id}`・`/api/status`・`/healthz`

## 端末の合言葉・常駐の準備（E）

`RUKA_CONSOLE_REQUIRE_DEVICE=1` のとき、`/healthz`・画面の静的ファイル・`/register`・登録の POST 以外の全部の要求（GET も）に、利用者の名前のヘッダーに加えて有効な端末の合言葉（Cookie `ruka_device`）が要る。無い・違う・失効は 401。合言葉は `bin/ruka-console-device add <名前>` の登録コード（10 分・1 回だけ）で `/register` から受け取り、サーバーには sha256 だけを残す（`devices.json`・`pending.json`、0600）。
`RUKA_POLICY_LOCAL`（0600 の JSON）で、policy.json の送り先ごとの `enabled`・`verified`・`isolation_verified`・`isolation_record`・`project_ok` だけを重ねられる。常駐の雛形と手順は `deploy/console/README.md`（まだ入れていない）。

## テスト

```sh
.venv-console/bin/python -m unittest discover -s console/tests -t .
```

`tools/git-hooks/merge-gate` は `.venv-console/bin/python` があれば、これも流して、どちらかが 0 でなければ main へのマージを止める。
