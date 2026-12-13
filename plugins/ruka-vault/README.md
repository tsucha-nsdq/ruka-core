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

## 入れ方（Gen3、2026-12-14 に確かめた形）

**プラグインとして入れても、中の MCP は起動しなかった**（この版の ChatGPT Desktop では、プラグインの `mcp.json` の STDIO が読まれない）。
Desktop は Codex の設定 `~/.codex/config.toml` の `[mcp_servers.*]` を起動するので、そこに直接書く。

1. フォルダを Gen3 に写す：`mkdir -p ~/ruka-marketplace/plugins && scp -r aria:~/MyProjects/ruka-core/plugins/ruka-vault ~/ruka-marketplace/plugins/`
2. 設定の控えを取って、1 ブロック足す：
   ```bash
   cp ~/.codex/config.toml ~/.codex/config.toml.bak-$(date +%Y%m%d)
   cat >> ~/.codex/config.toml <<EOF

   [mcp_servers.ruka-vault]
   command = "/usr/bin/python3"
   args = ["$HOME/ruka-marketplace/plugins/ruka-vault/server/ruka_vault_mcp.py"]
   EOF
   ```
3. ChatGPT Desktop を ⌘Q で終了して開き直す
4. 新しいチャットで「ruka-vault の get_manifest を使って」。`接続テスト.md` が 1 件出れば成功

- 「カスタム MCP サーバーを追加」の画面は URL かトンネルだけで、STDIO は入れられない
- 「マーケットプレイスを追加」（ローカルのフォルダ）でプラグインは入るが、上のとおり MCP は起動しなかった（`plugin.json`・`mcp.json` は残してある。版が上がって読まれるようになったら、こちらに寄せる）
- iPhone・Web の ChatGPT からは使えない（Desktop の手元で動く MCP のため）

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
