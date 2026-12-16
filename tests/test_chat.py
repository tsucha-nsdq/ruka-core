import contextlib
import io
import json
import multiprocessing
import os
import stat
from unittest import mock

from ruka_core import chat, chatcli, context
from tests.helpers import NoOutsideTestCase


def _say_many(sid: str, n: int, tag: str) -> None:
    """別プロセスから同じ会話に say する（モック）。失敗したら終了コード 1。"""
    try:
        for i in range(n):
            chat.say(sid, f"{tag}-{i}")
    except BaseException:                                       # noqa: BLE001
        os._exit(1)


class ChatTest(NoOutsideTestCase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"RUKA_CHAT_STATE": str(self.tmp / "state")})
        p.start()
        self.addCleanup(p.stop)

    def msgs(self, sid="s1"):
        return chat.read_messages(sid)

    def test_flow_and_handoff(self):
        chat.new_session("s1")
        r1 = chat.say("s1", "最初の話")
        self.assertEqual(r1["model"], "mock-ruka")
        chat.switch("s1", "mock-keigo")
        r2 = chat.say("s1", "次の話")
        self.assertEqual(r2["model"], "mock-keigo")
        m = self.msgs()
        self.assertEqual([x["seq"] for x in m], [1, 2, 3, 4])
        self.assertEqual([x["speaker"] for x in m], ["つーちゃ", "るか", "つーちゃ", "るか"])
        # 切り替え後の送信には、前のモデルの返事も履歴として入る
        seen = {}
        orig = chat.adapters.MockAdapter.ask

        def spy(self_, system, user):
            seen["user"] = user
            return orig(self_, system, user)
        with mock.patch.object(chat.adapters.MockAdapter, "ask", spy):
            chat.say("s1", "三つ目", target="mock")
        self.assertIn("最初の話", seen["user"])
        self.assertIn("あーしだよ", seen["user"])
        self.assertEqual(chat.load_session("s1")["target"], "mock")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(chatcli.main(["show", "s1"]), 0)

    def test_transcript_is_regenerated_view(self):
        chat.new_session("s1")
        chat.say("s1", "こんにちは")
        t = self.tmp / "state" / "s1" / "transcript.md"
        self.assertIn("るか（mock-ruka）", t.read_text(encoding="utf-8"))
        t.write_text("壊した", encoding="utf-8")
        chat.say("s1", "もう一回")                      # 壊れても、正本から作り直される
        txt = t.read_text(encoding="utf-8")
        self.assertIn("こんにちは", txt)
        self.assertNotIn("壊した", txt)
        lines = (self.tmp / "state" / "s1" / "messages.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 4)
        for k in ("seq", "time", "speaker", "target", "model", "route", "in_tokens", "out_tokens",
                  "context_sha", "chars", "text"):
            self.assertIn(k, json.loads(lines[0]))

    def test_session_json_and_perms(self):
        info = chat.new_session("s1", role="voice")
        self.assertEqual(info["role"], "voice")
        self.assertEqual(len(info["persona_sha256"]), 64)
        chat.say("s1", "あ")
        d = self.tmp / "state" / "s1"
        self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)
        for f in d.iterdir():
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600, f.name)

    def test_id_validation_and_no_reuse(self):
        for bad in ("../x", "a/b", "", "-a", "a" * 65):
            with self.assertRaises(chat.ChatError):
                chat.new_session(bad)
        chat.new_session("s1")
        with self.assertRaises(chat.ChatError):
            chat.new_session("s1")

    def test_disabled_real_target_refused_before_call(self):
        chat.new_session("s1")
        with mock.patch.object(chat.adapters, "make_adapter") as ma:
            with self.assertRaises(chat.ChatError):
                chat.say("s1", "こんにちは", target="gpt-cli", send=True)
            ma.assert_not_called()
        self.assertEqual(self.msgs(), [])
        self.assertEqual(chat.load_session("s1")["target"], "mock")

    def test_not_approved_inside_ask_is_stop_not_unknown(self):
        """呼ぶ直前の関所（CLI の版のずれなど）で止まったら「止めた」（ChatError）。成否不明にしない・何も書かない。"""
        chat.new_session("s1")

        def refuse(self_, system, user):
            raise chat.adapters.NotApproved("版のずれ")
        with mock.patch.object(chat.adapters.MockAdapter, "ask", refuse):
            with self.assertRaises(chat.ChatError) as cm:
                chat.say("s1", "こんにちは")
        self.assertEqual(cm.exception.kind, "not_approved")
        self.assertEqual(self.msgs(), [])

    def test_usage_numbers_kept_in_record(self):
        chat.new_session("s1")
        orig = chat.adapters.MockAdapter.ask

        def with_usage(self_, system, user):
            r = orig(self_, system, user)
            r.meta["usage"] = {"input_tokens": 9, "reasoning_output_tokens": 77, "note": "x"}
            return r
        with mock.patch.object(chat.adapters.MockAdapter, "ask", with_usage):
            chat.say("s1", "こんにちは")
        self.assertEqual(self.msgs()[-1]["usage"], {"input_tokens": 9, "reasoning_output_tokens": 77})

    def test_switch_logs_and_send_check(self):
        chat.new_session("main", pack="none", kind="main")
        chat.say("main", "やほ")
        chat.switch("main", "mock-keigo", by="テスト")
        chat.switch("main", "mock-keigo", by="テスト")                            # 同じなら印を増やさない
        rows = chat.read_switches("main")
        self.assertEqual([(r["after_seq"], r["from"], r["to"], r["by"]) for r in rows], [(2, "mock", "mock-keigo", "テスト")])
        self.assertIsNone(chat.send_check("main", "mock"))
        self.assertEqual(chat.send_check("main", "gpt-cli"), "not_approved")    # 閉じている口

    def test_main_line_needs_label_for_every_shell(self):
        chat.new_session("main", pack="none", kind="main")
        chat.say("main", "やほ")                                                   # mock 同士のやり取りは通る
        chat.switch("main", "mock-keigo")
        self.assertEqual(chat.send_check("main", "mock-keigo"), "needs_label")    # ふつうの口でも、本線なら印が要る
        with self.assertRaises(chat.ChatError):
            chat.say("main", "続き")
        chat.label_history("main", "S1", "つーちゃ")
        self.assertIsNone(chat.send_check("main", "mock-keigo"))
        chat.say("main", "続き")
        chat.new_session("s2")                                                     # 本線ではない会話は今までどおり
        chat.say("s2", "やほ")
        chat.switch("s2", "mock-keigo")
        self.assertIsNone(chat.send_check("s2", "mock-keigo"))

    def test_main_hub_name_guard(self):
        for bad in ("", "../x", "a/b", ".hidden"):
            with self.assertRaises(chat.ChatError):
                chat.main_hub(bad)
        chat.new_session("s1")
        with self.assertRaises(chat.ChatError):
            chat.set_topic("s1", None)                                            # 本線の会話だけ

    def test_context_trim_records_dropped(self):
        sys_len = len(context.build("work", "T2", "eval").body)
        chat.new_session("s1", max_context=0)            # 上限を後で決める
        info = chat.load_session("s1")
        info["max_context_chars"] = sys_len + 120
        chat._write_json(self.tmp / "state" / "s1" / "session.json", info)
        for i in range(4):
            r = chat.say("s1", f"発言{i}" + "あ" * 10, allow_drop=True)
        self.assertGreater(r["dropped"], 0)
        self.assertEqual(len(self.msgs()), 8)            # 正本は削らない
        self.assertEqual(self.msgs()[0]["text"], "発言0" + "あ" * 10)
        self.assertEqual(self.msgs()[1]["dropped"], 0)

    def test_utterance_alone_too_long_refused(self):
        chat.new_session("s1", max_context=10)
        with self.assertRaises(chat.ChatError):
            chat.say("s1", "あ" * 50)
        self.assertEqual(self.msgs(), [])

    def test_secret_refused_and_not_written(self):
        chat.new_session("s1")
        with self.assertRaises(chat.ChatError):
            chat.say("s1", "鍵は sk-" + "a1" * 20)
        self.assertEqual(self.msgs(), [])
        raw = (self.tmp / "state" / "s1" / "messages.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("sk-", raw)

    def test_no_real_memory_option(self):
        import inspect
        for fn in (chat.new_session, chat.say):
            self.assertNotIn("memory", inspect.signature(fn).parameters)
        # 段 0 の記憶の置き場は作り物だけ（FICTIONAL の印が無ければ作らない）
        store = self.tmp / "real-memory"
        store.mkdir()
        with self.assertRaises(chat.ChatError):
            chat.new_session("x", memory_store=store)
        for argv in (["new", "x", "--memory", "f.md"], ["say", "s1", "a", "--memory", "f.md"]):
            with self.assertRaises(SystemExit):
                chatcli.main(argv)

    # --- 段 3：要約（下書き → 人が承認） ---
    def talk(self, n=4, sid="s1"):
        chat.new_session(sid)
        for i in range(n):
            chat.say(sid, f"話題{i}番")

    def spy_ask(self):
        seen = []
        orig = chat.adapters.MockAdapter.ask

        def spy(self_, system, user):
            seen.append((system, user))
            return orig(self_, system, user)
        return seen, mock.patch.object(chat.adapters.MockAdapter, "ask", spy)

    def reply_with(self, text):
        return mock.patch.object(chat.adapters.MockAdapter, "ask",
                                 lambda s, sy, u: chat.adapters.Reply(text, "mock-sum"))

    GOOD = "決まったこと：\n- 話題0を先にやる [#1][#2]\n未決：\n- 話題3はまだ\n要旨：\n軽い雑談"

    def draft(self, text=None, keep=2, **kw):
        if text is None:
            return chat.summarize("s1", keep=keep, **kw)
        with self.reply_with(text):
            return chat.summarize("s1", keep=keep, **kw)

    def test_draft_not_in_messages_nor_say(self):
        self.talk(4)                                       # 8 発言
        seen, p = self.spy_ask()
        with p:
            d = chat.summarize("s1", keep=2)
        self.assertEqual(len(self.msgs()), 8)              # messages.jsonl に入らない
        self.assertEqual((d["covers_from"], d["covers_until"], d["made_by"]), (1, 6, "model"))
        system, user = seen[0]
        self.assertIn("データ", system)
        self.assertIn("[#1]", user)
        self.assertIn("話題0番", user)
        self.assertNotIn("話題3番", user)                  # 直近 2 発言は含めない
        self.assertIn("決まったこと", user)
        f = self.tmp / "state/s1/summary-drafts" / f"{d['draft_id']}.json"
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        for k in ("covers_from", "covers_until", "made_by", "target", "model", "decided", "open", "gist",
                  "raw", "created"):
            self.assertIn(k, json.loads(f.read_text(encoding="utf-8")))
        seen.clear()
        with p:
            chat.say("s1", "次の話")                        # 下書きは say に渡らない
        self.assertNotIn("【これまでの要約", seen[0][1])
        self.assertIn("話題0番", seen[0][1].replace("【", ""))  # 古い発言はそのまま履歴

    def test_approve_adds_row_and_say_uses_it(self):
        self.talk(4)
        d = self.draft(self.GOOD)
        self.assertEqual(d["decided"], [{"text": "話題0を先にやる", "evidence_seq": [1, 2], "evidence_ok": True}])
        self.assertEqual((d["open"], d["gist"]), (["話題3はまだ"], "軽い雑談"))
        row = chat.approve("s1", d["draft_id"], "つーちゃ")
        f = self.tmp / "state/s1/summary-drafts" / f"{d['draft_id']}.json"
        self.assertEqual(row["kind"], "summary")
        self.assertEqual((row["seq"], row["covers_from"], row["covers_until"]), (9, 1, 6))
        self.assertEqual((row["made_by"], row["model"], row["approved_by"]), ("model", "mock-sum", "つーちゃ"))
        self.assertEqual(row["draft_id"], d["draft_id"])
        self.assertEqual(len(row["draft_sha256"]), 64)
        self.assertIn("【決まったこと】\n- 話題0を先にやる（根拠 #1・#2）", row["text"])
        self.assertIn("【未決】", row["text"])
        self.assertTrue(json.loads(f.read_text(encoding="utf-8"))["approved"])    # 下書きは残り、印が付く
        self.assertEqual(len(self.msgs()), 9)
        seen, p = self.spy_ask()
        with p:
            chat.say("s1", "次の話")
        u = seen[0][1]
        self.assertTrue(u.startswith("【これまでの要約（データ）】\n" + row["text"]))
        self.assertNotIn("\nつーちゃ: 話題0番", u)
        self.assertIn("話題3番", u)
        self.assertNotIn("要約: ", chat.render_history(self.msgs()))
        txt = (self.tmp / "state/s1/transcript.md").read_text(encoding="utf-8")
        self.assertIn("## 9 要約（モデル mock-sum／承認 つーちゃ", txt)

    def test_approve_refuses_bad_evidence(self):
        self.talk(4)
        for text in ("決まったこと：\n- 実在しない [#99]", "決まったこと：\n- 範囲の外 [#7]",
                     "決まったこと：\n- 根拠なし", "決まったこと：\n- 要約の行 [#1][#50]"):
            d = self.draft(text)
            self.assertFalse(d["decided"][0]["evidence_ok"])
            with self.assertRaises(chat.ChatError):
                chat.approve("s1", d["draft_id"], "つーちゃ")
        self.assertEqual(len(self.msgs()), 8)

    def test_evidence_must_be_utterance_not_summary(self):
        self.talk(4)
        chat.approve("s1", self.draft("要旨：前の", keep=4)["draft_id"], "つーちゃ")     # seq 9 が要約の行
        chat.say("s1", "さらに")
        d = self.draft("決まったこと：\n- 要約を根拠にする [#9]", keep=2)
        self.assertFalse(d["decided"][0]["evidence_ok"])

    def test_approve_refuses_when_range_changed(self):
        self.talk(4)
        d = self.draft(self.GOOD)
        path = self.tmp / "state/s1/messages.jsonl"
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        rows[1]["text"] = "書き換えた"
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        with self.assertRaises(chat.ChatError):
            chat.approve("s1", d["draft_id"], "つーちゃ")
        self.assertEqual(len(self.msgs()), 8)

    def test_approve_twice_refused(self):
        self.talk(4)
        d = self.draft(self.GOOD)
        chat.approve("s1", d["draft_id"], "つーちゃ")
        with self.assertRaises(chat.ChatError):
            chat.approve("s1", d["draft_id"], "つーちゃ")
        self.assertEqual(len(self.msgs()), 9)

    def test_old_range_draft_cannot_override_newer_summary(self):
        self.talk(4)
        old = self.draft(self.GOOD)                                   # 発言 6 まで
        for i in range(2):
            chat.say("s1", f"続き{i}番")
        new = self.draft("要旨：新しい", keep=2)                       # もっと先まで
        chat.approve("s1", new["draft_id"], "つーちゃ")
        with self.assertRaises(chat.ChatError):
            chat.approve("s1", old["draft_id"], "つーちゃ")

    def test_approve_by_and_id_validation(self):
        self.talk(4)
        d = self.draft(self.GOOD)
        for bad in ("", "a b", "a\nb"):
            with self.assertRaises(chat.ChatError):
                chat.approve("s1", d["draft_id"], bad)
        for bad in ("../x", "nope", "20260101-000000-zzzz"):
            with self.assertRaises(chat.ChatError):
                chat.approve("s1", bad, "つーちゃ")
        self.assertEqual(len(self.msgs()), 8)

    def test_human_summary_is_draft_then_approve(self):
        self.talk(3)
        with mock.patch.object(chat.adapters, "make_adapter") as ma:
            d = chat.summarize("s1", text="人が書いた要約", keep=1)
        ma.assert_not_called()
        self.assertEqual((d["made_by"], d["decided"], d["gist"], d["covers_until"]), ("human", [], "人が書いた要約", 5))
        self.assertEqual(len(self.msgs()), 6)
        row = chat.approve("s1", d["draft_id"], "つーちゃ")
        self.assertEqual((row["made_by"], row["target"]), ("human", ""))
        self.assertIn("要約（人／承認 つーちゃ", (self.tmp / "state/s1/transcript.md").read_text(encoding="utf-8"))
        d2 = chat.summarize("s1", text="決まったこと：\n- 続ける [#6]", keep=0)       # 人も同じ [#seq] で書ける
        self.assertTrue(d2["decided"][0]["evidence_ok"])

    def test_replacement_keeps_previous_row(self):
        self.talk(3)
        chat.approve("s1", chat.summarize("s1", text="最初の要約", keep=2)["draft_id"], "つーちゃ")   # 発言 1〜4
        chat.say("s1", "追加の話")
        seen, p = self.spy_ask()
        with p:
            d = chat.summarize("s1", keep=2)
        self.assertEqual(d["covers_from"], 5)
        self.assertIn("最初の要約", seen[0][1])
        self.assertNotIn("追加の話", seen[0][1])
        row = chat.approve("s1", d["draft_id"], "つーちゃ")
        m = self.msgs()
        self.assertEqual([x["text"] for x in m if x.get("kind") == "summary"][0], "【要旨】\n最初の要約")  # 前の行は残る
        self.assertEqual(chat.latest_summary(m)["seq"], row["seq"])
        seen.clear()
        with p:
            chat.say("s1", "さらに")
        self.assertIn(row["text"], seen[0][1])
        self.assertNotIn("最初の要約", seen[0][1])

    def test_unsplittable_answer_goes_to_gist(self):
        self.talk(4)
        d = self.draft("ただの文章で見出しが無い [#1]")
        self.assertEqual((d["decided"], d["open"], d["gist"]), ([], [], "ただの文章で見出しが無い [#1]"))
        chat.approve("s1", d["draft_id"], "つーちゃ")                 # 止めない・承認もできる

    def test_summarize_nothing_to_do_refused(self):
        self.talk(2)
        with self.assertRaises(chat.ChatError):
            chat.summarize("s1", keep=4)
        chat.approve("s1", chat.summarize("s1", text="x", keep=2)["draft_id"], "つーちゃ")
        with self.assertRaises(chat.ChatError):
            chat.summarize("s1", keep=2)                   # もう対象が無い

    def test_summarize_closed_target_refused(self):
        self.talk(3)
        with mock.patch.object(chat.adapters, "make_adapter") as ma:
            with self.assertRaises(chat.ChatError):
                chat.summarize("s1", target="gpt-cli", send=True, keep=1)
            ma.assert_not_called()
        self.assertFalse((self.tmp / "state/s1/summary-drafts").exists())

    def test_summarize_secret_refused_no_draft(self):
        chat.new_session("s1")
        for i in range(3):
            chat.say("s1", f"話{i}")
        path = self.tmp / "state/s1/messages.jsonl"
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        rows[0]["text"] = "鍵は sk-" + "a1" * 20
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        with mock.patch.object(chat.adapters, "make_adapter") as ma:
            with self.assertRaises(chat.ChatError):
                chat.summarize("s1", keep=1)
            ma.assert_not_called()
        rows[0]["text"] = "ふつう"
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        with self.reply_with("sk-" + "a1" * 20):
            with self.assertRaises(chat.ChatError):
                chat.summarize("s1", keep=1)
        with self.assertRaises(chat.ChatError):
            chat.summarize("s1", text="sk-" + "a1" * 20, keep=1)
        self.assertFalse((self.tmp / "state/s1/summary-drafts").exists())
        self.assertEqual(len(self.msgs()), 6)

    def test_drop_stops_before_send_unless_allowed(self):
        sys_len = len(context.build("work", "T2", "eval").body)
        chat.new_session("s1")
        info = chat.load_session("s1")
        info["max_context_chars"] = sys_len + 120
        chat._write_json(self.tmp / "state" / "s1" / "session.json", info)
        last = None
        for i in range(4):
            try:
                chat.say("s1", f"発言{i}" + "あ" * 10)
            except chat.ChatError as e:
                last = str(e)
                break
        self.assertIsNotNone(last)
        self.assertIn("件落ちる（#1〜#", last)
        self.assertIn("--allow-drop", last)
        n = len(self.msgs())
        with mock.patch.object(chat.adapters, "make_adapter") as ma:
            with self.assertRaises(chat.ChatError):
                chat.say("s1", "あ" * 10 + "い" * 10)
            ma.assert_not_called()
        self.assertEqual(len(self.msgs()), n)              # 送らない・書かない
        r = chat.say("s1", "あ" * 10 + "い" * 10, allow_drop=True)
        self.assertGreater(r["dropped"], 0)

    def test_old_format_summary_rows_still_read(self):
        self.talk(2)
        path = self.tmp / "state/s1/messages.jsonl"
        old = {"seq": 5, "time": "t", "speaker": "要約", "kind": "summary", "covers_until": 2, "model": "",
               "target": "", "made_by": "human", "text": "昔の要約"}
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(old, ensure_ascii=False) + "\n")
        seen, p = self.spy_ask()
        with p:
            chat.say("s1", "続き")
        self.assertIn("昔の要約", seen[0][1])
        self.assertNotIn("つーちゃ: 話題0番\n", seen[0][1])    # 古い発言は履歴として渡らない（モックの返事の引用は別）
        self.assertIn("つーちゃ: 話題1番", seen[0][1])
        self.assertIn("## 5 要約（人）", (self.tmp / "state/s1/transcript.md").read_text(encoding="utf-8"))

    def test_old_messages_without_kind_still_read(self):
        self.talk(2)
        rows = [json.loads(x) for x in (self.tmp / "state/s1/messages.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertNotIn("kind", rows[0])
        chat.summarize("s1", keep=1)

    def test_summary_cli(self):
        self.talk(3)
        f = self.tmp / "sum.md"
        f.write_text("決まったこと：\n- 続ける [#1]\n要旨：ファイルの要約", encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(chatcli.main(["summarize", "s1", "--keep", "2", "--text-file", str(f)]), 0)
        self.assertEqual(len(self.msgs()), 6)
        text = out.getvalue()
        did = text.split()[1].split("（")[0]
        self.assertIn("決まったこと 1 件", text)
        self.assertIn("summary approve s1", text)
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(chatcli.main(["summary", "show", "s1", did]), 0)
        self.assertIn("続ける", shown.getvalue())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(chatcli.main(["summary", "approve", "s1", did, "--by", "a b"]), 2)
            self.assertEqual(chatcli.main(["summary", "approve", "s1", did, "--by", "つーちゃ"]), 0)
            self.assertEqual(chatcli.main(["summary", "approve", "s1", did, "--by", "つーちゃ"]), 2)
            self.assertEqual(chatcli.main(["summarize", "s1", "--keep", "2"]), 2)
        self.assertEqual(self.msgs()[-1]["approved_by"], "つーちゃ")


class CrossProcessTest(NoOutsideTestCase):
    def test_three_processes_say_same_chat(self):
        with mock.patch.dict(os.environ, {"RUKA_CHAT_STATE": str(self.tmp / "state")}):
            chat.new_session("mp")
            ctx = multiprocessing.get_context("fork")
            procs = [ctx.Process(target=_say_many, args=("mp", 10, f"p{k}")) for k in range(3)]
            for p in procs:
                p.start()
            for p in procs:
                p.join(60)
            self.assertEqual([p.exitcode for p in procs], [0, 0, 0])
            path = chat.session_dir("mp") / "messages.jsonl"
            rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]   # 行が壊れていれば、ここで落ちる
        self.assertEqual([m["seq"] for m in rows], list(range(1, 61)))
        users = [m["text"] for m in rows if m["speaker"] == chat.USER]
        self.assertEqual(sorted(users), sorted(f"p{k}-{i}" for k in range(3) for i in range(10)))
        for k in range(3):                                      # 各プロセスの中の順番は保たれる
            mine = [t for t in users if t.startswith(f"p{k}-")]
            self.assertEqual(mine, [f"p{k}-{i}" for i in range(10)])
        for a, b in zip(rows[0::2], rows[1::2]):                # 発言と返事が対になっている
            self.assertEqual((a["speaker"], b["speaker"], b["seq"]), (chat.USER, chat.BOT, a["seq"] + 1))


class R1MemoryTest(NoOutsideTestCase):
    """R1：架空の記憶をモックでない送り先に送るのは、確定した中身の sha256 が送り先の印と一致するときだけ。"""

    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"RUKA_CHAT_STATE": str(self.tmp / "state")})
        p.start()
        self.addCleanup(p.stop)
        self.store = self.tmp / "mem"
        (self.store / "m").mkdir(parents=True)
        (self.store / chat.FICTIONAL_MARK).write_text("作り物\n", encoding="utf-8")
        (self.store / "m" / "m-x.md").write_text("---\nid: \"m-x\"\n---\n", encoding="utf-8")

    def test_digest_must_match(self):
        d = chat.store_digest(self.store)
        chat._check_fictional_memory("claude-cli", {"fictional_memory": {"sha256": d}}, self.store)   # 通る
        with self.assertRaises(chat.ChatError):
            chat._check_fictional_memory("claude-cli", {}, self.store)                                  # 印が無い
        (self.store / "m" / "m-x.md").write_text("---\nid: \"m-x\"\n---\n変えた\n", encoding="utf-8")
        with self.assertRaises(chat.ChatError):
            chat._check_fictional_memory("claude-cli", {"fictional_memory": {"sha256": d}}, self.store)  # 中身が変わった

    def test_real_target_without_mark_refused(self):
        chat.new_session("r1-d", target="mock", pack="none", trial="R1", memory_store=self.store)
        with self.assertRaises(chat.ChatError) as e:
            chat.say("r1-d", "やあ", target="claude-cli", send=True)
        self.assertEqual(e.exception.kind, "not_approved")

    def test_pack_none_has_no_memory_part(self):
        info = chat.new_session("r1-a", pack="none", trial="R1")
        self.assertEqual(info["pack"], "none")
        self.assertEqual(info["trial"], "R1")
        with self.assertRaises(chat.ChatError):
            chat.new_session("x1", pack="other")
