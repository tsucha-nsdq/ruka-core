# ruka-vault

ChatGPT Desktop（macOS）のローカルのプラグインとして動く、**読むだけ**の MCP サーバー。
Vault の資料のうち、許可リストに載ったものだけを ChatGPT から読めるようにする。
書き込み・外への通信はしない。標準ライブラリだけ（`/usr/bin/python3`＝3.9 で動く）。このフォルダだけで動く（ruka-core のリポジトリは要らない）。

## 道具（3 つだけ、全部 readOnly）

- `get_manifest`：読める資料の一覧（ハブからの相対の道・題・sha256・字数）。検査に当たった資料は道だけ出る（値は出ない）
- `search(query)`：読める資料の中を、大文字小文字を問わない部分一致で探す（最大 20 件）
- `fetch(path)`：get_manifest に出た道の本文（`%%share:off%%`〜`%%share:on%%` は抜く。60,000 字まで）

検査は**読むたびに**やる。許可リストの誤り（ハブの外・シンボリックリンク・`..`・絶対の道・存在しない）は全部の道具で止める。
秘密の形・ホスト名・Tailscale・家の IP・家の道・Vault の道・会社名・メールアドレスに当たった資料は、search と fetch から外れる。
読んだ記録は `~/.local/state/ruka-vault-mcp/access.log`（0600。時刻・道具・道・件数だけ。本文は残さない）。

## 入れ方（Gen3）

最初はダミーの資料 1 本（`dummy-hub/接続テスト.md`）だけで、つながるかを確かめる。

1. AriaServer からフォルダを写す（Gen3 の `~/.codex/plugins` が無ければ先に作る）
   ```bash
   scp -r <AriaServer の ruka-core>/plugins/ruka-vault <Gen3>:~/.codex/plugins/ruka-vault
   ```
2. `~/.agents/plugins/marketplace.json` を作る（OpenAI の資料の例のとおり。違っていたら資料に合わせて直す）
   ```json
   {
     "name": "ruka-local",
     "interface": {"displayName": "Ruka"},
     "plugins": [
       {
         "name": "ruka-vault",
         "source": {"source": "local", "path": "~/.codex/plugins/ruka-vault"},
         "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
         "category": "Productivity"
       }
     ]
   }
   ```
   `path` が `~` を受け付けなければ絶対の道に直す。
3. ChatGPT Desktop を立ち上げ直す
4. Plugins の画面で ruka-vault を入れる
5. 「ruka-vault の get_manifest を使って」と頼む。`接続テスト.md` が 1 件出れば成功。「fetch で読んで」で合言葉が読める

## Vault につなぐ

1. 読ませたい資料だけを書いた許可リストを作る（1 行 1 ファイル、ハブからの相対の道、`#` から後はコメント。形は ruka-core の `share/ruka-core.allow` と同じ）
2. `config.json` を書き換える。道は絶対か、プラグインのフォルダからの相対
   ```json
   {"hub": "<Gen3 の Vault のハブの絶対の道>", "allow": "<許可リストの道>"}
   ```
   ハブの道は Gen3 の Vault の場所による（ここでは決めていない）
3. ChatGPT Desktop を立ち上げ直し、get_manifest で一覧を確かめる。「検査に当たったので出さない」に出た資料は、直すか許可リストから外す

資料の側で外に出したくない区間は `%%share:off%%` 〜 `%%share:on%%` で囲む（閉じていない資料は出ない）。

## 止め方

- 一時的に止める：`dummy.allow` のような空の許可リストに `config.json` の `allow` を向ける（許可リストが空なら何も読めない）
- 外す：ChatGPT Desktop の Plugins で外し、`~/.codex/plugins/ruka-vault` と marketplace.json の該当の項目を消して立ち上げ直す

## 更新（開発側）

`ruka_core/share.py`・`context.py` を直したら、`tools/build-ruka-vault-plugin` で `server/vendor/` を作り直す
（元と一致するかは `tests/test_ruka_vault_mcp.py` が確かめる）。vendor は手で直さない。
