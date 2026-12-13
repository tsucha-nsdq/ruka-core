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
