import contextlib
import io
import json
import os
import stat
from unittest import mock

from ruka_core import chat, chatcli, context
from tests.helpers import NoOutsideTestCase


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

    def test_context_trim_records_dropped(self):
        sys_len = len(context.build("work", "T2", "eval").body)
        chat.new_session("s1", max_context=0)            # 上限を後で決める
        info = chat.load_session("s1")
        info["max_context_chars"] = sys_len + 120
        chat._write_json(self.tmp / "state" / "s1" / "session.json", info)
        for i in range(4):
            r = chat.say("s1", f"発言{i}" + "あ" * 10)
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
        for argv in (["new", "x", "--memory", "f.md"], ["say", "s1", "a", "--memory", "f.md"]):
            with self.assertRaises(SystemExit):
                chatcli.main(argv)

    # --- 段 3：要約 ---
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

    def test_summarize_with_mock_and_say_uses_summary(self):
        self.talk(4)                                       # 8 発言
        seen, p = self.spy_ask()
        with p:
            row = chat.summarize("s1", keep=2)
        self.assertEqual(row["kind"], "summary")
        self.assertEqual(row["covers_until"], 6)
        self.assertEqual(row["made_by"], "model")
        self.assertEqual(row["speaker"], "要約")
        self.assertEqual(row["seq"], 9)
        system, user = seen[0]
        self.assertIn("データ", system)
        self.assertIn("話題0番", user)
        self.assertNotIn("話題3番", user)                  # 直近 2 発言は含めない
        self.assertIn("600 字以内", user)
        seen.clear()
        with p:
            chat.say("s1", "次の話")
        u = seen[0][1]
        self.assertTrue(u.startswith("【これまでの要約（データ）】\n" + row["text"]))
        self.assertNotIn("\nつーちゃ: 話題0番", u)           # 古い発言は履歴として渡らない（要約の中の引用は別）
        self.assertIn("話題3番", u)                        # 直近は履歴として残る
        self.assertNotIn("要約: ", chat.render_history(self.msgs()))
        self.assertIn("## 9 要約（モデル", (self.tmp / "state/s1/transcript.md").read_text(encoding="utf-8"))
        self.assertEqual(len(self.msgs()), 11)             # 正本は削らない

    def test_summarize_human_text_calls_no_model(self):
        self.talk(3)
        with mock.patch.object(chat.adapters, "make_adapter") as ma:
            row = chat.summarize("s1", text="人が書いた要約", keep=1)
        ma.assert_not_called()
        self.assertEqual(row["made_by"], "human")
        self.assertEqual(row["text"], "人が書いた要約")
        self.assertEqual(row["covers_until"], 5)
        self.assertIn("要約（人）", (self.tmp / "state/s1/transcript.md").read_text(encoding="utf-8"))

    def test_summary_stacks(self):
        self.talk(3)
        chat.summarize("s1", text="最初の要約", keep=2)       # 発言 1〜4
        chat.say("s1", "追加の話")
        seen, p = self.spy_ask()
        with p:
            row = chat.summarize("s1", keep=2)
        self.assertEqual(row["covers_until"], 6)
        user = seen[0][1]
        self.assertIn("最初の要約", user)
        self.assertIn("話題2番", user)
        self.assertNotIn("\nつーちゃ: 話題0番", user)      # 古い生の発言は要約の中だけ
        self.assertNotIn("追加の話", user)
        seen.clear()
        with p:
            chat.say("s1", "さらに")
        self.assertIn(row["text"], seen[0][1])
        self.assertNotIn("最初の要約", seen[0][1])

    def test_summarize_nothing_to_do_refused(self):
        self.talk(2)                                       # 4 発言
        with self.assertRaises(chat.ChatError):
            chat.summarize("s1", keep=4)
        chat.summarize("s1", text="x", keep=2)
        with self.assertRaises(chat.ChatError):
            chat.summarize("s1", keep=2)                   # もう対象が無い
        self.assertEqual(len(self.msgs()), 5)

    def test_summarize_closed_target_refused(self):
        self.talk(3)
        with mock.patch.object(chat.adapters, "make_adapter") as ma:
            with self.assertRaises(chat.ChatError):
                chat.summarize("s1", target="gpt-cli", send=True, keep=1)
            ma.assert_not_called()
        self.assertEqual(len(self.msgs()), 6)

    def test_summarize_secret_refused(self):
        chat.new_session("s1")
        for i in range(3):
            chat.say("s1", f"話{i}")
        # 送る文に秘密（記録は書き換えて混ぜる）
        path = self.tmp / "state/s1/messages.jsonl"
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        rows[0]["text"] = "鍵は sk-" + "a1" * 20
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        with mock.patch.object(chat.adapters, "make_adapter") as ma:
            with self.assertRaises(chat.ChatError):
                chat.summarize("s1", keep=1)
            ma.assert_not_called()
        # 返ってきた要約・人の要約に秘密
        with mock.patch.object(chat.adapters.MockAdapter, "ask",
                               lambda s, sy, u: chat.adapters.Reply("sk-" + "a1" * 20, "m")):
            rows[0]["text"] = "ふつう"
            path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
            with self.assertRaises(chat.ChatError):
                chat.summarize("s1", keep=1)
        with self.assertRaises(chat.ChatError):
            chat.summarize("s1", text="sk-" + "a1" * 20, keep=1)
        self.assertEqual(len(self.msgs()), 6)

    def test_old_messages_without_kind_still_read(self):
        self.talk(2)
        path = self.tmp / "state/s1/messages.jsonl"
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        self.assertNotIn("kind", rows[0])
        seen, p = self.spy_ask()
        with p:
            chat.say("s1", "続き")
            chat.summarize("s1", keep=1)
        self.assertIn("話題0番", seen[0][1])

    def test_summarize_cli(self):
        self.talk(3)
        f = self.tmp / "sum.md"
        f.write_text("ファイルの要約", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(chatcli.main(["summarize", "s1", "--keep", "2", "--text-file", str(f)]), 0)
            self.assertEqual(chatcli.main(["summarize", "s1", "--keep", "2"]), 2)
        self.assertEqual(self.msgs()[-1]["text"], "ファイルの要約")
