# Ruka Console の常駐（E）

**まだ実行しない。** ここは雛形と手順だけ。LaunchAgent は入れていない。`tailscale serve` も打っていない。
実際に入れるのは、つーちゃが承認してから（AriaServer の常駐を足す・設定を変えるので、先に確認する）。

## 構成

- `run.sh`：`~/ruka-console-run`（動かす用の作業ツリー）から `127.0.0.1:7790` で uvicorn を `exec`。OWNER・`RUKA_CONSOLE_REQUIRE_DEVICE=1`・venv が欠けていれば起動しない
- `com.tsucha.ruka-console.plist.template`：`RunAtLoad`・`KeepAlive`。`@@HOME@@`・`@@OWNER@@`・`@@ORIGIN@@`・`@@POLICY_LOCAL@@`・`@@STATE@@` を置き換えて使う。**置き換えたファイルは git に入れない**
- 端末の合言葉：`bin/ruka-console-device`（`add`・`list`・`revoke`・`revoke-all`）。`RUKA_CONSOLE_REQUIRE_DEVICE=1` のとき、画面の静的ファイルと登録以外は有効な Cookie が要る
- 重ねる設定：`RUKA_POLICY_LOCAL`（0600 の JSON）。重ねてよいのは送り先ごとの `enabled`・`verified`・`isolation_verified`・`isolation_record`・`project_ok` だけ。リポジトリの `policy.json` は閉じたまま

```json
{"targets": {"<policy.json にある送り先>": {"enabled": true, "project_ok": true}}}
```

## 入れ方

1. 動かす用の作業ツリーを作る（main の決まったコミット。`.venv-console` はこの中）
   ```sh
   git -C ~/MyProjects/ruka-core worktree add --detach ~/ruka-console-run <main のコミット>
   cd ~/ruka-console-run
   python3.12 -m venv .venv-console    # ~/.local/share/mise/installs/python/3.12/bin/python3.12
   .venv-console/bin/pip install -r console/requirements.txt
   ```
2. 状態の置き場と、重ねる設定を作る（0700／0600）
   ```sh
   mkdir -m 700 -p ~/.local/state/ruka-console ~/Library/Logs/ruka-console
   # allow.json（見せる会話・議題。console/README.md）と、policy-local.json（上の形）を置く
   chmod 600 ~/.local/state/ruka-console/policy-local.json
   ```
3. 雛形を置き換えて LaunchAgent に置く（OWNER・ORIGIN は秘密ではないが git に入れない）
   ```sh
   sed -e "s|@@HOME@@|$HOME|g" -e "s|@@OWNER@@|<tailscale のログイン名>|" -e "s|@@ORIGIN@@|https://<ホスト>.<tailnet>.ts.net|" \
       -e "s|@@POLICY_LOCAL@@|$HOME/.local/state/ruka-console/policy-local.json|" -e "s|@@STATE@@|$HOME/.local/state/ruka-console|" \
       deploy/console/com.tsucha.ruka-console.plist.template > ~/Library/LaunchAgents/com.tsucha.ruka-console.plist
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.tsucha.ruka-console.plist
   ```
4. Tailscale で外に出す（`tailscale serve` で 127.0.0.1:7790 へ）。Origin はその https の URL
5. 端末を登録する：AriaServer で `ruka-console-device add iphone` → 出たコード（10 分・1 回だけ）を iPhone で `/register` に入れる
6. `AriaServer` の `~/dotfiles/hosts/tsucha-mac-server/README.md` に、LaunchAgent・作業ツリー・状態の置き場を載せる（作り直せるように）

## 止め方

```sh
launchctl bootout gui/$(id -u)/com.tsucha.ruka-console
```

端末を全部締め出すだけなら、止めずに `ruka-console-device revoke-all`。

## 戻し方

止めたあと、`~/Library/LaunchAgents/com.tsucha.ruka-console.plist` を消す。`tailscale serve` を外す。
`~/ruka-console-run` は `git worktree remove` で消す。状態（`devices.json`・`allow.json`）は残してよい（合言葉そのものは入っていない）。

## 更新の手順

動かす作業ツリーは、開発の作業ツリーとは別。main にマージしたあとで、決まったコミットに進める。

```sh
git -C ~/ruka-console-run checkout --detach <main の新しいコミット>
.venv-console/bin/pip install -r console/requirements.txt    # 依存が変わったときだけ
launchctl kickstart -k gui/$(id -u)/com.tsucha.ruka-console
```

画面の「状態」で、起動中のコードと HEAD が同じになったか確かめる。
