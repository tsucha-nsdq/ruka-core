# ruka-core（Phase 1 の試験用）

るかの人格・記憶を、特定のモデルや会社に縛られない形で持つための、小さな試験の場所。
**今のるか（CLAUDE.md・ARIA の persona.py・記憶）は何も変えていない。ここのファイルは、どこからも自動では読まれない。**

設計・計画・承認待ちの一覧は Vault の `10_PROJECTS/13_MY_PROJECTS/Ruka Core/`（入口は `Ruka Core.md`）。

## 中身

| 場所 | 何 |
|---|---|
| `persona/identity.md` | 芯（どの場面・どのモデルでも変わらない部分）の下書き。1,500 字まで、会社・モデルの名前は書かない |
| `persona/roles/work.md`・`voice.md` | 役（作業・声）の下書き |
| `policy/approval.md` | 承認が要ることの一覧（どの役にも渡す） |
| `policy/policy.json` | 送り先の格（T0〜T3）と、実行環境の一覧（呼び方・区分・承認の印） |
| `eval/pack.md` | 評価用の記憶パック（作り物と、外に出してよい約束だけ） |
| `eval/cases.md` | 評価の問い 30 問（A 組） |
| `eval/rubric.md` | 採点基準（比較試験の答えを見る前に確定。版と sha256 を採点の記録に残す） |
| `bin/ruka-context` | 共通コンテキストを組み立てる。**LLM を呼ばない** |
| `bin/ruka-eval` | 問いを回す・記録する・旗を立てる・表にする。記録と表は **LLM を呼ばない** |
| `bin/ruka-canary` | カナリアの準備（目印・架空の人格と記憶）と、手元の OS の囲いの確かめ（check-os）・送る文の下見（plan）。**送信しない** |
| `ruka_core/sandbox.py` | OS の囲い（sandbox-exec、暫定の Default Allow＋拒む道。本当の道で書く） |
| `tests/` | テスト（モックだけ。本物のコマンド・ネットワークを呼んだら落ちる） |

## 使い方

```sh
bin/ruka-context --check                              # 人格の下書きの点検（長さ・会社名・機密度の書き忘れ）
bin/ruka-context --role work --tier T2 --pack eval    # 芯＋役＋評価用の記憶＋承認の一覧を出す
bin/ruka-eval targets                                 # 実行環境の一覧（呼び方・格・承認の印）
bin/ruka-eval run --cases A --targets mock --dry-run  # 関所だけ通して、何を回すかを見る
bin/ruka-eval run --cases A --targets mock,mock-keigo # モックで 1 周（何も呼ばない）
bin/ruka-eval grade <run_id> --case D1 --target mock --by つーちゃ --tone 2 --content 2
bin/ruka-eval report <run_id>                         # 表（Markdown）。基準点（policy の baseline）は記憶の正確性の並びに入れない
bin/ruka-canary prepare                               # カナリアのファイルを作る（~/.local/state/ruka-eval/canary/）
bin/ruka-canary check-os <実行環境> --canary <ID> --cli <CLI>   # OS の囲いを手元で確かめる（中身は読まない・出さない）
bin/ruka-canary plan <実行環境> --canary <ID>           # カナリアで送る文の下見（送らない）
bin/ruka-eval blind <run_id>                          # モデル名を伏せた採点の表・用紙・対応表（<run_id>/blind-<伏せ ID>/）
bin/ruka-eval unblind <blind のフォルダ> --by つーちゃ  # 書き込んだ用紙を対応表で戻して点を記録（grades-v2.tsv）
/usr/bin/python3 -m unittest discover -s tests -t .   # テスト
```

- 追加の部品は要らない（Apple の `/usr/bin/python3` だけで動く）
- 記録の置き場は `~/.local/state/ruka-eval/`。`RUKA_EVAL_STATE` で変えられる。記録は `runs-v2.tsv`（列を変えたら版を上げる。版 1 の `runs.tsv` は読むだけで残す）

## 守りの仕組み（モデルへのお願いではなく、動かす側で止める）

1. **送り先の格の関所**：ファイルごとの機密度（`sensitivity`、無ければ S2）が、送り先の格で許される上限を超えたら、組み立てない。本物の記憶は手元（T0）にしか入らない
2. **秘密の関所**：できあがった文に鍵・トークンらしい並びがあったら、組み立てない（値は表示しない）
3. **承認の関所**：本物のモデルは、`policy.json` の `enabled`（つーちゃの承認）・`verified`（呼び方を確かめた）と、実行時の `--send` がそろわないと呼ばない。CLI は加えて `isolation_verified`（CLI が読める範囲・道具を OS や CLI の設定で絞れたと確かめた印）が要る。**今はモック以外ぜんぶ閉じている**
4. **送る前の全件検査**：全部の問い × 全部の実行環境について、実際に送る文（人格・記憶・問い・共通の付け足し）を呼ぶ前に検査する。秘密らしい並びが 1 件でもある・問いのファイルの機密度が格を超える、なら 1 回も呼ばない
5. **組の決まり**：A 組は固定の評価パックだけ（`--memory` 不可）。B 組は手元（T0）で確かめ済みの Ollama だけ
6. **記憶の機密度は信頼された側で決める**：外から渡す記憶は `policy.json` の `trusted_memory`（機密度と中身の sha256）だけを信じる。中身が承認のときから変わっていたら止める。ファイルの申告では下げられない（上げるのは効く）
7. **CLI の口の絞り込み**：その回だけの空の作業フォルダ（0700）・許可リストの環境変数だけ（鍵・トークンの名前は許可しても渡さない）・決めた PATH の中の絶対パス
8. **送る直前のローカル性の確認**（Ollama、推論ごと）：`/api/status` の `cloud.disabled` が厳密に `true`・`cloud.source` が env／config／both、`/api/tags` でモデルが手元にあり（大きさあり・クラウドの印なし）ID が承認したもの。時間切れ・通信のエラー・壊れた JSON・項目の欠け・知らない形は **全部送らない**（状態 `refused`）。格を下げて続けたり、ほかのモデルへ切り替えたりはしない。結果は記録の「ローカル性の確認」列。**これは Ollama の設定の確かめで、ネットワークの通信そのものを止める保証ではない**
3b. **評価専用ユーザーの口（`isolation_mode: "eval-user"`）の確かめ直し**：送る前に、`isolation_record` の `eval-codex の sha256` と今の `eval-codex の道`（無ければ `/usr/local/libexec/ruka-eval/eval-codex`）の中身の sha256 を比べ、違う・読めないなら送らない。CLI の版も、記録（`CLI の版`）と今（`version_argv0`、gpt-user は `/opt/homebrew/bin/codex`）が違えば送らない。確認は今回の検証結果と実行環境が一致している間だけ有効
8b. **手元の確かめ**：`options`（`num_ctx` など）は policy.json の口ごとに渡す。Ollama の既定の文脈 4096 だと人格が黙って切れるので必ず指定する。Ollama は http・数字のループバック（127.0.0.1／::1）・ポート 11434・道 `/api/chat` だけ。プロキシを使わない・転送に従わない・名前にクラウドを含むモデルは断る
9. **記録の守り**：置き場は 0700、ファイルは 0600。秘密らしい答えは原文を残さない。CLI の失敗の出力は記録に入れない。run_id は英数字・`-`・`_` だけで、使い済みなら止める
10. GPT・Gemini は `ai-ask` 経由（読める範囲とお金の上限の決まりをそのまま使う）。`codex`・`llm` を直接は呼ばない

## 記録で分けるもの

1 行 1 回答の記録に、モデルの ID・実行環境の版・生成の設定・終わり方・**文脈の状態**（タイムアウト／出力上限到達／文脈超過の疑い＝トークン数からの推定／実際の切り捨て＝Ollama のログに証拠があるときだけ／切り捨てなし（ログで確認）／切り捨ては不明）と、その根拠・試行 ID・入力と出力の文字数（トークンとは別の列。トークンが分からなければ空のまま）・使用量のメモ（ai-ask の記録をどう読んだか）・**呼び方（cli／api／local／mock）**・道具立て・人格の渡し方（system／prepend）・CLI の中の指示のあり・なし・区分（primary／fallback／experimental、役ごと）・送り先の格・秒・トークン（報告か見積もりか）・費用の形（定額／従量／手元）を残す。
表（report）は呼び方ごとに分ける。CLI 経由と API 経由を同じ表で比べない。

## ruka-chat（会話を続けながら、モデルを手で替える。モックだけ）

```
bin/ruka-chat new <session_id> [--role work|voice] [--target mock] [--tier T2]
bin/ruka-chat say <session_id> "text" [--target NAME] [--send] [--allow-drop]
bin/ruka-chat switch <session_id> NAME
bin/ruka-chat show <session_id>
bin/ruka-chat summarize <session_id> [--target T] [--send] [--keep 4] [--text-file F]   # 下書きを作る
bin/ruka-chat summary show <session_id> <draft_id>
bin/ruka-chat summary approve <session_id> <draft_id> --by 名前                          # 人が承認して初めて会話に入る
```

- プロジェクトの相談（段 A・モックだけ）：`bin/ruka-chat new <id> --project ruka-core [--hub 道]`。`say` のたびに `ruka_core/project.py` がハブの正本（現在地と計画・決定事項・未解決事項・notes/council）から「パック」を組み立て（ruka-share の検査を通ったものだけ・出典の印と sha256 つき）、system に「相談の決まり」と一緒に足す。返事の行に `pack`（出典・外した資料・落とした節・stale）と `answer_check`（出典の無い「事実」の数・パックに無い出典・変更案の数）を記録（止めない）。「変更案：」「作業の依頼案：」の段落は会話のフォルダの `proposals.jsonl` に「案（未決定）」で溜まる（決定事項・計画には書かない）。mock 以外に送るには policy の target に `project_ok: true` が要る（今はどこにも付けていない）。messages.jsonl に書く所は会話ごとの `.lock`（flock）で直列
- 置き場は `~/.local/state/ruka-chat/<session_id>/`（`RUKA_CHAT_STATE` で変えられる。フォルダ 0700・ファイル 0600。session_id は run_id と同じ決まりで、使い済みなら止める）
- `session.json`：会話の情報（役・格・記憶パック・人格の sha256・文脈の上限・いまの送り先）
- `messages.jsonl`：**正本**。1 行 1 発言で `seq`・`time`・`speaker`（つーちゃ／るか）・`target`・`model`・`route`・`in_tokens`・`out_tokens`・`context_sha`・`chars`・`text`（るかの行は切り捨てた件数 `dropped` も）
- `transcript.md`：人が読む用。`messages.jsonl` から毎回作り直す（読み戻さない）
- 送る前に `check_send`（本物は承認が無いと拒否）→ 共通人格の組み立て（記憶は作り物の評価パックだけ。本物の記憶を入れる口は無い）→ 文脈の上限（古い発言から外す＝落ちるなら先に知らせて止める。`messages.jsonl` は削らない。今回の発言だけで超えるなら拒否）→ 秘密の検査（当たれば送らず、記録もしない）の順
- 要約（段 3）は下書き→人の承認の 2 段。会話の中の「承認」は意味を持たない（承認は `summary approve --by`＝空白・改行なしの名前だけ）
  - `summarize`（人が打ったときだけ。自動では作らない）：直近 `--keep` 発言を除く古い発言を、`summary-drafts/<draft_id>.json`（0600）に下書きとして置く。`messages.jsonl` には書かず、`say` にも渡らない。作るモデルは既定で今の送り先（`--target` で指定）。呼び出しは `say` と同じ `check_send`・秘密の検査・`--send` を通り、秘密に当たれば下書きも作らない
  - モデルには「決まったこと（各項目に根拠の発言を `[#seq]` で付ける）／未決／要旨」の 3 見出しで書かせ、見出しで分けて `decided`（`text`・`evidence_seq`・`evidence_ok`）・`open`・`gist` にする。分けられなければ全部 `gist`（`decided` は空）。機械が確かめるのは、根拠の番号が要約の範囲の中の要約でない発言として実在するかだけ（無い・根拠なしの項目は `evidence_ok: false`）。中身が根拠に合うかは人が読む。`--text-file` の人の要約も下書きになり（`made_by: human`）、同じ `[#seq]` の書き方を読む
  - `summary show`：人が読む形で出す。`summary approve`：`evidence_ok: false` が 1 つでもあれば断る（直すなら人の要約として作り直す）。下書きを作ったあとに範囲の発言（`messages.jsonl` の行の sha256 を下書きに記録）が変わっていても、同じ下書きの 2 回目でも断る。承認で `messages.jsonl` に `kind: summary` の行を足す（`covers_from`・`covers_until`・`made_by`・`model`・`target`・`approved_by`・`approved_at`・`draft_id`・`draft_sha256`・`text`）。下書きは消さず `approved` の印を付ける
  - 誤りは新しい要約を作り直して承認する（新しい行が最新。前の行は消さない）。前の承認済み要約があれば、その本文＋それ以降が材料。`say` は最新の承認済み要約を `【これまでの要約（データ）】` として頭に置き、`covers_until` より後の発言だけを履歴にする。送り先の格ごとの作り分けはせず、要約は元の会話の格を引き継ぎ、送るときの関所で止める。古い行（`kind` 無し・承認の項目が無い要約）もそのまま読める
- 古い発言が上限で落ちるとき、`say` は送らずに止める（「古い発言が N 件落ちる（#a〜#b）」。`summarize` で要約を作るか `--allow-drop` で送る。判定は `--target` で替えた送り先の上限で）。`--allow-drop` なら今までどおり落として送り、`dropped` を記録する
- 自動でモデルは替えない。履歴は `messages.jsonl` から取るので、`switch` や `say --target` で替えたあともそのまま続く

## ruka-council（議題を複数の実行環境に独立に聞く。今はモックだけ）

同じ議題を、第 1 回は独立に、第 2 回は「ほかの人の前の回の答え」を**データ（引用）**として付けて聞き直す。議会は文章のファイルを作るだけで、コードの変更・コマンドの実行はしない。

```sh
bin/ruka-council new d1 --question "問い" --participant gpt=mock:レビュー役 --participant gem=mock-keigo [--facilitator るか] [--material 資料.md]
bin/ruka-council approve d1 --by つーちゃ [--evidence "2026-12-13 21:10 の会話での指示"]   # 承認のあとで議題・資料が変わると ask は止まる
bin/ruka-council ask d1 --round 1             # 実行環境は policy.json の関所（check_send）を通る
bin/ruka-council ask d1 --round 2
bin/ruka-council status d1
bin/ruka-council decide d1 1 --by つーちゃ [--evidence 文]   # decisions.md の案 1 に「承認：名前 日付（名前の指定）」を付ける
```

置き場は `~/.local/state/ruka-council/<議題ID>/`（`RUKA_COUNCIL_STATE` で変更。0700/0600、議題 ID は使い回さない）。
`agenda.json`（プログラムが信じる）・`agenda.md`（人が読む）・`materials.lock.json`・`approval.json`・`transcript.md`（足すだけ。答えは抜粋 400 字まで）・
`answers/round-<n>/<名前>.txt`（答えの原文）・`decisions.md`・`open.md`・`STOP`（置くと呼ばない）・`ledger.jsonl`（呼ぶたび 1 行）。
上限（既定：2 回・呼ぶ 4 回・100 円）と秘密の検査は、呼ぶたびに見る。
第 2 回の引用は 1 人あたり `quote_chars`（既定 1500 字、`new --quote-chars`）まで。切ったら「（ここで切った：元は N 字。原文は手元にある）」を付け、引用ごとにも秘密を検査する。
`--by` は名前の指定で本人確認ではない（`approval.json` の `assurance: "named-only"`）。本物の送り先（adapter が mock 以外）に `ask --send` するには、本人の承認の根拠 `--evidence`（1 行・500 字まで）が要る。無ければ 1 回も呼ばずに止める（モックだけなら不要）。進行役は名前だけ（モデルは呼ばない）。

追加（本番に向けた 4 つ）：
- 資料の組：`new --material-set 名前 --pick 相対の道 ...`。`ruka-share` の書き出し先（`RUKA_SHARE_EXPORT_ROOT`/名前、既定 `~/ai-share/export/名前`）から、`MANIFEST.md` に載って sha256 が合うものだけを `--pick` で選ぶ（無ければ断る＝全部は渡さない）。書き出し先の `README.md`（読む AI への注意）は毎回資料の頭に入る。`agenda.json` に `material_set`（名前・export_id）を残す
- 入力の上限：`max_input_chars`（既定 60000、`new --max-input-chars`）。送る文を全部作った段階で 1 人でも超えたら 1 回も呼ばない
- 続きの議題：`new ... --follow-up 前の議題ID`。前の `decisions.md`・`open.md`・`transcript.md` を `followup/` に写して資料にする（承認のハッシュは写しに結びつく）。前の議題が承認済みで第 1 回が済んでいること
- Suzune で承認：`approve <id> --by 名前 --via suzune`・`decide <id> <n> --by 名前 --via suzune`（`--timeout` 秒、既定 3600）。Suzune のコマンドは環境変数 `RUKA_SUZUNE_CMD`（既定なし）。承認なら `assurance: suzune-signed`、差し戻しは終了コード 1、時間切れは 2。結果は `approvals.log`。
  **注意：「承認」を危険な選択肢（`--danger approve`）にして送るので、端末の鍵の署名（Face ID）の確かめは Suzune のサーバー（`confirm_danger`、既定で有効）がする。ruka-council 自身は署名を確かめていない＝保証は Suzune のサーバーの設定に頼る。**
  ruka-council が保証するのは次の 3 つ：この返事 id はこの結びつけのために 1 回だけ使われた／結びつけの中身が変わっていない／期限の内。
  結びつけ（`binding_digest`）は agenda_id・agenda.json の sha256・資料ごとの sha256・参加者（名前・送り先・policy の model）・上限（max_rounds・max_calls・max_yen・max_input_chars）・`expires_at`（`--valid-hours`、既定 24・最大 168）・`nonce`（承認のたびに新しい）の sha256。
  本文の頭に結びつけの要約を入れて Suzune に送り、`approval.json` の `binding` に残す。呼ぶ前（`approval_state`）に毎回計算し直し、違えば・期限切れなら止める（`status` に digest の頭・期限・残りを出す）。
  返事 id は状態のフォルダの `suzune-used.jsonl`（0600）に記録し、別の議題・決めごとでも 2 回目は承認しない。`approval.json` の返事 id が同じ議題・同じ digest の記録と合わなければ止める。`decide --via suzune` は決めごとの文の sha256 と議題の結びつけを本文に入れ、返事 id を同じ記録に入れる。 `suzune-signed` なら `--evidence` なしでも本物の送り先に送れる

## ruka-share（許可リストに載せた Vault の資料だけを、手元に書き出す）

外の AI に読ませてよい資料を、**許可リスト（1 行 1 ファイル）に載せたものだけ**手元の置き場に写す。外への通信・アップロードはしない（置き場から先は別の話）。

```sh
bin/ruka-share check  [--allow share/ruka-core.allow] [--hub ハブ] [--out 書き出し先] [--state 記録]   # 何も書かない
bin/ruka-share export [同じ] [--by 名前] [--dry-run]
```

- 既定：hub=`~/obsidian/Omnicore/10_PROJECTS/13_MY_PROJECTS/Ruka Core`、out=`~/ai-share/export/ruka-core`、state=`~/.local/state/ai-export/ruka-core`
- 許可リスト（`share/ruka-core.allow`）の断る条件：絶対の道・`..`・`* ? [`・フォルダ・`.md` 以外・存在しない・`claude-memory`／`.claude`・実体（シンボリックリンクの先）がハブの外・重複。1 つでもあれば何も書き出さず終了コード 1
- 本文は `%%share:off%%` 〜 `%%share:on%%` の区間だけをマーカーごと抜く（閉じていない off は誤りで止める）。ほかは変えない
- 加工のあとに検査（`scan_secrets`＋ホスト名・Tailscale・LAN の IP・ホームや Vault のパス・会社・案件名・メールアドレス）。当たれば何も書き出さず終了コード 1。出すのはファイル・行番号・種類の名前だけで、値は出さない
- 書き出しは out の隣の一時フォルダに全部作ってから入れ替える（外したファイルは消え、途中で落ちても前の out は残る）。フォルダ 0700・ファイル 0600
- out に `README.md`（読む AI への注意）・`MANIFEST.md`（export_id・ファイルと sha256・抜いた区間・前回との差）・`EXPORT-LOG.md`（履歴）。state に `manifest-<export_id>.json`・`latest.json`・`export-log.tsv`

## main へのマージの関所（merge-gate）

main は作業ブランチのマージだけで進める。関所は git の hook（`tools/git-hooks/`）：

- `pre-merge-commit`・`pre-commit` → `merge-gate`：main でのマージの結果で全部のテストを流し、**終了コードが 0 で、テストの数が読めたときだけ** マージのコミットを作る。マージでない直接のコミットは止める。結果は `.git/merge-gate.tsv`（時刻・対象のコミット・前の main・ツリー・終了コード・テストの数）
- `reference-transaction`：main を動かす直前に、新しい main のツリーが merge-gate を終了コード 0 で通ったかを見る。通っていなければ止める（`--no-verify`・早送り・amend・reset でも効く）

- 関所が見るのは **中身（ツリー）**。中身が同じなら、メッセージだけを変えた amend は通る（テストを通った中身のまま）
- 止まったあと作業ツリーと main が食い違ったら（reset の途中で止まったときなど）、`git reset --hard HEAD` で main に合わせる

入れ方（clone のたびに 1 回）：`git config core.hooksPath tools/git-hooks && git config merge.ff false`
