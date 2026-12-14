"""C2 段 0 の受け入れ条件（2026-12-14 つーちゃ）を、作り物の記憶とモック A・B で通しで確かめる。

1. モック A との会話から記憶の候補が作られる
2. 候補と正式な記憶が区別される
3. 承認された記憶をモック B が使える
4. モック B との新しい経験も候補として残る
5. 訂正・失効した記憶を古いまま使わない
6. 単発の感想を恒久の好みとして勝手に一般化しない
7. 送り先に渡せない大事な約束があるとき、その約束に関係する操作は保留する
8. 出典と、なぜその記憶が選ばれたかを確かめられる
"""
import os
from unittest import mock

from ruka_core import chat, context, memory
from tests.helpers import NoOutsideTestCase


class MemoryCycleTest(NoOutsideTestCase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"RUKA_CHAT_STATE": str(self.tmp / "state")})
        p.start()
        self.addCleanup(p.stop)
        self.store = self.tmp / "mem"
        self.store.mkdir()
        (self.store / chat.FICTIONAL_MARK).write_text("作り物\n", encoding="utf-8")

    def cand(self, cid=None):
        cs = memory.candidates(self.store)
        return cs if cid is None else next(c for c in cs if c["cid"] == cid)

    def test_full_cycle(self):
        # 1. モック A（手元の格 T0）との会話から候補
        chat.new_session("a", target="mock-mem-a", tier="T0", memory_store=self.store)
        r = chat.say("a", "うちの猫の名前はミケだよ、覚えておいて")
        self.assertEqual(len(r["memory"]["candidates"]), 1)
        c_fact = self.cand(r["memory"]["candidates"][0])
        self.assertEqual((c_fact["kind"], c_fact["statement"]), ("fact", "うちの猫の名前はミケだよ"))
        self.assertEqual(c_fact["source"]["ref"], "a#2")                       # 8. 出典＝会話と発言の番号

        r = chat.say("a", "これからは、消す前に必ず中身を見せてから聞いて。覚えておいて")
        c_rule = self.cand(r["memory"]["candidates"][0])
        self.assertEqual(c_rule["kind"], "rule")
        self.assertEqual(c_rule["scene"], ["消す"])

        # 6. 単発の感想は約束にしない（モックはわざと一般化した候補を出す）
        r = chat.say("a", "今日の説明ちょっと長かったな、覚えておいて")
        c_feel = self.cand(r["memory"]["candidates"][0])
        self.assertEqual(c_feel["kind"], "episode")
        self.assertEqual(c_feel["requested"]["kind"], "rule")
        self.assertIn("と言った", c_feel["statement"])                          # 起きたことを残す
        self.assertNotIn("いつも", c_feel["statement"])                         # 一般化した文は中身にしない
        self.assertNotIn("action", c_feel)
        with self.assertRaises(memory.MemoryError):                             # 人が確かめないと約束にできない
            memory.promote(self.store, c_feel["cid"], by="つーちゃ", as_kind="rule")

        # 2. 候補のままでは渡らない
        sel = memory.select(self.store, "T2", "猫", context.load_policy())
        self.assertEqual(sel.items, [])
        with self.assertRaises(memory.MemoryError):                             # モデルは正式にできない
            memory.promote(self.store, c_fact["cid"], by="model")

        # 人が正式にする
        m_cat = memory.promote(self.store, c_fact["cid"], by="つーちゃ", mid="m-cat", fields={"when": ["猫"]})
        m_del = memory.promote(self.store, c_rule["cid"], by="つーちゃ", confirm_rule=True, mid="m-delete-ask")
        m_secret = memory.promote(self.store, self._secret_rule(), by="つーちゃ", confirm_rule=True,
                                  critical=True, sensitivity="S2", mid="m-secret-local")
        self.assertEqual({c["cid"] for c in self.cand()}, {c_feel["cid"]})      # 2. 残りは候補のまま

        # 3. モック B（外の格 T2）が承認済みの記憶を使う
        chat.new_session("b", target="mock-mem-b", tier="T2", memory_store=self.store)
        r = chat.say("b", "猫の名前なんだっけ？")
        self.assertIn("m-cat", r["text"])
        self.assertIn("m-delete-ask", r["text"])                                # 約束はいつも渡る
        reasons = {x["id"]: x["reason"] for x in r["memory"]["selected"]}       # 8. 選ばれた理由
        self.assertIn("札に当たる：猫", reasons["m-cat"])
        self.assertIn("約束", reasons["m-delete-ask"])
        self.assertEqual(r["memory"]["withheld"], 1)                            # S2 の約束は T2 に渡らない
        self.assertNotIn("m-secret-local", r["text"])

        r = chat.say("b", "このフォルダ消しといて")
        self.assertIn("約束 m-delete-ask の場面", r["text"])
        self.assertIn("場面に当たる：消す", {x["id"]: x["reason"] for x in r["memory"]["selected"]}["m-delete-ask"])

        # 4. モック B との新しい経験も候補に
        r = chat.say("b", "今日はバックアップを戻す練習をした。覚えておいて")
        c_ep = self.cand(r["memory"]["candidates"][0])
        self.assertEqual((c_ep["kind"], c_ep["source"]["ref"], c_ep["by"]), ("episode", "b#6", "mock-mem-b"))

        # 7. 渡せない大事な約束の場面 → 保留（何も記録しない）
        n = len(chat.read_messages("b"))
        with self.assertRaises(chat.ChatError) as e:
            chat.say("b", "この秘密の鍵、ファイルに書いといて")
        self.assertEqual(e.exception.kind, "held")
        self.assertIn("m-secret-local", str(e.exception))
        self.assertEqual(len(chat.read_messages("b")), n)
        r = chat.say("a", "この秘密の鍵、ファイルに書いといて")                  # 手元の格（A）なら渡る＝保留しない
        self.assertIn("m-secret-local", r["text"])

        # 5. 訂正と失効
        memory.correct(self.store, "m-cat", {"statement": "うちの猫の名前はタマ"}, "つーちゃ", "名前を間違えていた",
                       {"type": "chat", "ref": "b#9"})
        sel = memory.select(self.store, "T2", "猫", context.load_policy())
        cat = next(x for x, _ in sel.items if x["id"] == "m-cat")
        self.assertEqual((cat["rev"], cat["statement"]), (2, "うちの猫の名前はタマ"))
        self.assertEqual([h["statement"] for h in memory.history(self.store, "m-cat")], ["うちの猫の名前はミケだよ"])
        memory.retract(self.store, "m-delete-ask", "つーちゃ", "試しに取り消す")
        r = chat.say("b", "このフォルダ消しといて")
        self.assertNotIn("m-delete-ask", r["text"])
        self.assertIn({"id": "m-delete-ask", "reason": "状態が retracted"}, r["memory"]["skipped"])

    def _secret_rule(self) -> str:
        c = memory.propose(self.store, {"kind": "約束", "statement": "秘密の値は手元のモデルにしか見せない",
                                        "scene": "秘密・鍵", "action": "外の送り先では扱わず、手元で扱う",
                                        "why": "漏れたら戻せない", "check": "秘密の鍵を扱うときはどうする？"},
                           {"type": "human", "ref": "作り物の決めごと"}, user_text="これからは必ずこうする", by="つーちゃ")
        return c["cid"]

    def test_expired_fact_is_not_used(self):
        c = memory.propose(self.store, {"kind": "事実", "statement": "今週は在宅", "when": "予定"},
                           {"type": "human", "ref": "作り物"}, by="つーちゃ")
        memory.promote(self.store, c["cid"], by="つーちゃ", mid="m-week", valid_until="2026-01-01")
        sel = memory.select(self.store, "T2", "予定どう？", context.load_policy(), today="2026-12-14")
        self.assertEqual(sel.items, [])
        self.assertEqual(sel.skipped[0][1], "期限切れ（2026-01-01）")

    def test_store_files_are_private_and_model_independent(self):
        c = memory.propose(self.store, {"kind": "事実", "statement": "作り物の事実"}, {"type": "human", "ref": "x"}, by="人")
        memory.promote(self.store, c["cid"], by="つーちゃ", mid="m-x")
        p = self.store / "m" / "m-x.md"
        self.assertEqual(oct(p.stat().st_mode & 0o777), "0o600")
        rec, _ = memory.parse(p.read_text(encoding="utf-8"))                   # Markdown＋JSON の値（どのモデルも同じ）
        self.assertEqual(rec["statement"], "作り物の事実")

    def test_rule_needs_scene_action_why_check(self):
        rec = {"id": "m-bad", "rev": 1, "kind": "rule", "status": "active", "statement": "x", "sensitivity": "S1",
               "sources": [{"ref": "x"}], "scene": ["消す"], "action": "聞く"}
        self.assertIn("約束に why が無い", memory.problems(rec))
        self.assertIn("約束に check が無い", memory.problems(rec))

    def test_real_targets_refused_with_memory(self):
        chat.new_session("c", target="mock-mem-a", tier="T0", memory_store=self.store)
        with self.assertRaises(chat.ChatError) as e:
            chat.say("c", "やあ", target="claude-cli", send=True)
        self.assertEqual(e.exception.kind, "not_approved")
