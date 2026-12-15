"""緊急時の切り替え（C5、方針 E）を作り物のデータで確かめる。何も送らない。"""
import json
import os
from unittest import mock

from ruka_core import breakglass, chat, context
from tests.helpers import ROOT, NoOutsideTestCase


def _record(policy, name, version="v1"):
    from ruka_core import isolation
    t = policy["targets"][name]
    return {"CLI の版": version, "囲いの設定の sha256": isolation.profile_sha256(policy, t),
            "口の設定の sha256": isolation.adapter_sha256(t)}


class StatusTest(NoOutsideTestCase):
    def setUp(self):
        super().setUp()
        self.policy = json.loads((ROOT / "policy" / "policy.json").read_text(encoding="utf-8"))
        self.records = {n: _record(self.policy, n) for n in ("gemini-api", "gpt-user")}

    def st(self, overlay=None, version="v1"):
        local = self.tmp / "local.json"
        local.write_text(json.dumps(overlay or {}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"RUKA_CHAT_STATE": str(self.tmp / "state")}):
            return {r["送り先"]: r for r in breakglass.status(ROOT, local, self.tmp / "no-allow.json",
                                                               version_of=lambda a: version,
                                                               records=self.records)["送り先"]}

    def test_closed_by_default_but_openable_when_records_match(self):
        r = self.st()
        self.assertFalse(r["gemini-api"]["今送れる"])
        self.assertTrue(r["gemini-api"]["開ければ送れる"])
        self.assertTrue(r["gpt-user"]["履歴の印が要る"])
        self.assertEqual(r["ollama-qwen3"]["道"], "手元（127.0.0.1）")

    def test_version_mismatch_blocks_without_claude(self):
        r = self.st(version="v2")
        self.assertFalse(r["gemini-api"]["開ければ送れる"])
        self.assertTrue(any("CLI の版" in p for p in r["gemini-api"]["隔離・版の問題"]))

    def test_overlay_opened_and_matching(self):
        ov = {"scope": "console", "targets": {"gemini-api": {"enabled": True, "verified": True, "isolation_verified": True,
                                                             "project_ok": True, "isolation_record": self.records["gemini-api"]}}}
        r = self.st(ov)
        self.assertTrue(r["gemini-api"]["今送れる"])
        self.assertFalse(r["gpt-user"]["今送れる"])

    def test_overlay_without_console_scope_is_ignored(self):
        ov = {"targets": {"gemini-api": {"enabled": True, "verified": True, "isolation_verified": True,
                                         "isolation_record": self.records["gemini-api"]}}}
        self.assertFalse(self.st(ov)["gemini-api"]["今送れる"])

    def test_render_is_text(self):
        with mock.patch.dict(os.environ, {"RUKA_CHAT_STATE": str(self.tmp / "state")}):
            txt = breakglass.render(breakglass.status(ROOT, self.tmp / "x.json", self.tmp / "y.json",
                                                      version_of=lambda a: "v1", records=self.records))
        self.assertIn("gemini-api", txt)
        self.assertIn("読むだけ", txt)


class HistoryLabelTest(NoOutsideTestCase):
    """実際の会話の履歴・要約は、S1 以下と人が確かめたものだけ（印の範囲）を緊急時の送り先へ。"""

    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"RUKA_CHAT_STATE": str(self.tmp / "state")})
        p.start()
        self.addCleanup(p.stop)
        self.pol = context.load_policy()

    def test_unlabeled_history_refused_labeled_passes(self):
        chat.new_session("s1")
        chat.say("s1", "作り物の相談 1")
        info = chat.load_session("s1")
        msgs = chat.read_messages("s1")
        with self.assertRaises(chat.ChatError) as e:
            chat._check_history_label(info, msgs, "gemini-api", "S1")
        self.assertEqual(e.exception.kind, "needs_label")         # 止める。理由の種類を分けた（12-16）
        lab = chat.label_history("s1", "S1", "つーちゃ")
        self.assertEqual(lab["covers_until"], 2)
        chat._check_history_label(chat.load_session("s1"), chat.read_messages("s1"), "gemini-api", "S1")

    def test_label_above_limit_refused(self):
        chat.new_session("s2")
        chat.say("s2", "作り物")
        chat.label_history("s2", "S2", "つーちゃ")
        with self.assertRaises(chat.ChatError):
            chat._check_history_label(chat.load_session("s2"), chat.read_messages("s2"), "gemini-api", "S1")

    def test_new_lines_after_label_need_relabel_unless_with_same_target(self):
        chat.new_session("s3")
        chat.say("s3", "作り物 1")
        chat.label_history("s3", "S1", "つーちゃ")
        chat.say("s3", "作り物 2")                                             # モックとの行（印の外）
        with self.assertRaises(chat.ChatError):
            chat._check_history_label(chat.load_session("s3"), chat.read_messages("s3"), "gemini-api", "S1")
        msgs = chat.read_messages("s3")
        for m in msgs[2:]:
            m["target"] = "gemini-api"                                         # その送り先とのやり取りなら、もう知っている
        chat._check_history_label(chat.load_session("s3"), msgs, "gemini-api", "S1")

    def test_label_needs_a_person(self):
        chat.new_session("s4")
        with self.assertRaises(chat.ChatError):
            chat.label_history("s4", "S1", "model")

    def test_policy_marks_breakglass_targets(self):
        self.assertTrue(self.pol["targets"]["gemini-api"]["history_label_required"])
        self.assertTrue(self.pol["targets"]["gpt-user"]["history_label_required"])
        self.assertNotIn("history_label_required", self.pol["targets"]["claude-cli"])   # 今の Claude の相談は変えない
