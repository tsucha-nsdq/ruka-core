"""C2 段 1.5（保存の形を豊かに・渡す形と分ける）と B-2（派生の記憶・共有の組）を、作り物の記憶で確かめる。"""
import os
from unittest import mock

from ruka_core import chat, context, memory
from tests.helpers import NoOutsideTestCase


class Stage15Test(NoOutsideTestCase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"RUKA_CHAT_STATE": str(self.tmp / "state")})
        p.start()
        self.addCleanup(p.stop)
        self.store = self.tmp / "mem"
        self.store.mkdir()
        (self.store / chat.FICTIONAL_MARK).write_text("作り物\n", encoding="utf-8")
        self.pol = context.load_policy()

    def put(self, mid, kind, statement, sens="S1", **kw):
        c = memory.propose(self.store, {"kind": {"rule": "約束", "fact": "事実", "episode": "経験"}[kind],
                                        "statement": statement}, {"type": "human", "ref": "作り物"},
                           user_text="これからは必ず" if kind == "rule" else "", by="人")
        return memory.promote(self.store, c["cid"], by="つーちゃ", sensitivity=sens, confirm_rule=(kind == "rule"),
                              mid=mid, critical=kw.pop("critical", False), fields=kw)

    def rule(self, mid, sens="S1", **kw):
        base = {"scene": ["消す"], "action": "中身を見せてから聞く", "why": "戻せないから", "check": "消すときは？"}
        base.update(kw)
        return self.put(mid, "rule", "消す前に聞く", sens, **base)

    # --- 段 1.5：保存の形 ---
    def test_optional_fields_round_trip_and_are_not_required(self):
        self.put("m-min", "fact", "最小の事実")                                   # 足した欄は無くてよい
        self.put("m-fact", "fact", "サーバーは家の機械", when=["サーバー"], why="月額を下げるため", how="止めるときは先に聞く",
                 links=["m-min", "旧の名前のメモ"], refs=[{"ref": "作り物#3", "quote": "家に置こう"}])
        r = memory.get(self.store, "m-fact")
        self.assertEqual((r["why"], r["how"], r["links"], r["refs"][0]["quote"]),
                         ("月額を下げるため", "止めるときは先に聞く", ["m-min", "旧の名前のメモ"], "家に置こう"))

    def test_bad_optional_shapes_refused(self):
        rec = {"id": "m-x", "rev": 1, "kind": "fact", "status": "active", "statement": "x", "sensitivity": "S1",
               "sources": [{"ref": "x"}], "conditions": "文字列", "follows": "m-y"}
        bad = memory.problems(rec)
        self.assertIn("conditions は文の並び", bad)
        self.assertIn("follows は経験から前の経験の id へ", bad)

    def test_render_keeps_conditions_reason_and_timeline(self):
        self.rule("m-del", conditions=["ただし自分で作った一時フォルダは聞かずに消してよい"])
        self.put("m-ep1", "episode", "みかん帳を始めた", when=["みかん帳"], at="2026-10-01")
        self.put("m-ep2", "episode", "Docker をやめた", when=["みかん帳"], at="2026-11-01", follows="m-ep1")
        self.put("m-f", "fact", "通知は 1 日 1 回", when=["みかん帳"], why="つーちゃがうるさいと言った")
        txt = memory.render(memory.select(self.store, "T2", "みかん帳のフォルダ消して", self.pol))
        self.assertIn("条件・例外：ただし自分で作った一時フォルダは聞かずに消してよい", txt)
        self.assertIn("2026-11-01 Docker をやめた（前の経験：m-ep1", txt)
        self.assertIn("理由：つーちゃがうるさいと言った", txt)

    def test_rule_never_passed_without_its_conditions(self):
        long = ["条件" * 2000]                                                     # 上限を超える条件
        self.rule("m-big", conditions=long, critical=True)
        sel = memory.select(self.store, "T2", "これ消して", self.pol)
        self.assertEqual(sel.items, [])
        self.assertIn("条件・例外を省いて渡すことはしない", sel.skipped[0][1])
        self.assertEqual([r["id"] for r in sel.held], ["m-big"])                 # 大事な約束の場面なら保留

    # --- B-2：派生の記憶と共有の組 ---
    def test_derived_passes_only_in_approved_bundle(self):
        self.rule("m-secret", sens="S3", scene=["鍵"], action="手元のモデルだけで扱う", why="漏れたら戻せない",
                  critical=True)
        memory.derive(self.store, "m-secret", {"statement": "秘密の値は外の送り先で扱わない", "scene": ["鍵", "秘密"],
                                               "action": "外の送り先では扱わず、つーちゃに手元で扱うよう伝える",
                                               "why": "漏れたら戻せない", "check": "鍵を渡されたら？"},
                      by="つーちゃ", new_id="m-secret-d")
        self.assertEqual(memory.get(self.store, "m-secret")["sensitivity"], "S3")          # 元は変えない
        sel = memory.select(self.store, "T2", "この鍵を設定して", self.pol)               # 組なし：派生は渡らない → 保留
        self.assertEqual([r["id"] for r in sel.held], ["m-secret"])
        memory.approve_bundle(self.store, "cloud-basic", ["m-secret-d"], "つーちゃ", "T2", self.pol)
        sel = memory.select(self.store, "T2", "この鍵を設定して", self.pol, bundle="cloud-basic")
        self.assertEqual([r["id"] for r, _ in sel.items], ["m-secret-d"])
        self.assertEqual(sel.held, [])                                            # 派生で約束が渡るので保留しない
        with self.assertRaises(memory.MemoryError):                               # T3 には使えない組
            memory.select(self.store, "T3", "x", self.pol, bundle="cloud-basic")

    def test_derived_stale_when_source_changes(self):
        self.rule("m-src", sens="S2")
        memory.derive(self.store, "m-src", {"statement": "消す前に聞く", "scene": ["消す"], "action": "中身を見せてから聞く", "why": "戻せないから", "check": "消すときは？"}, by="つーちゃ", new_id="m-src-d")
        memory.approve_bundle(self.store, "b1", ["m-src-d"], "つーちゃ", "T2", self.pol)
        memory.correct(self.store, "m-src", {"action": "一覧を出して聞く"}, "つーちゃ", "直した", {"type": "human", "ref": "x"})
        sel = memory.select(self.store, "T2", "消して", self.pol, bundle="b1")
        self.assertEqual(sel.items, [])
        self.assertIn(("m-src-d", "派生の元が変わった・取り消された（確かめ直す）"),
                      [(r["id"], w) for r, w in sel.skipped])

    def test_derive_refuses_concrete_details_and_models(self):
        self.put("m-env", "fact", "家のサーバー", sens="S3", when=["サーバー"])
        for bad in ("サーバーは 192.0.2.10", "設定は ~/x にある", "連絡は a@example.com"):
            with self.assertRaises(memory.MemoryError):
                memory.derive(self.store, "m-env", {"statement": bad}, by="つーちゃ", new_id="m-env-d")
        with self.assertRaises(memory.MemoryError):
            memory.derive(self.store, "m-env", {"statement": "家に置く"}, by="model", new_id="m-env-d")

    def test_bundle_rejects_originals_and_over_limit(self):
        self.rule("m-orig", sens="S2")
        with self.assertRaises(memory.MemoryError):
            memory.approve_bundle(self.store, "b2", ["m-orig"], "つーちゃ", "T2", self.pol)
        memory.derive(self.store, "m-orig", {"statement": "消す前に聞く", "scene": ["消す"], "action": "中身を見せてから聞く", "why": "戻せないから", "check": "消すときは？"}, by="つーちゃ", new_id="m-orig-d",
                      sensitivity="S2")
        with self.assertRaises(memory.MemoryError):                               # S2 の派生は T2（S1 まで）に入らない
            memory.approve_bundle(self.store, "b2", ["m-orig-d"], "つーちゃ", "T2", self.pol)

    def test_chat_uses_session_bundle(self):
        self.rule("m-s", sens="S3", scene=["鍵"], action="手元だけ", why="漏れる", critical=True)
        memory.derive(self.store, "m-s", {"statement": "秘密は外で扱わない", "scene": ["鍵"], "action": "外では扱わない", "why": "漏れたら戻せない", "check": "鍵を渡されたら？"},
                      by="つーちゃ", new_id="m-s-d")
        memory.approve_bundle(self.store, "cb", ["m-s-d"], "つーちゃ", "T2", self.pol)
        chat.new_session("b", target="mock-mem-b", tier="T2", memory_store=self.store, memory_bundle="cb")
        r = chat.say("b", "この鍵どうする？")
        self.assertIn("m-s-d", r["text"])
        self.assertNotIn("m-s 版", r["text"])


class TagStemTest(NoOutsideTestCase):
    def test_stem_needs_kanji_or_two_chars(self):
        self.assertEqual(memory.tag_hits(["消す"], "このフォルダ消しといて"), ["消す"])       # 漢字の語幹
        self.assertEqual(memory.tag_hits(["いつ"], "ただいま〜、今日めっちゃ疲れた"), [])   # 「い」だけでは当てない
        self.assertEqual(memory.tag_hits(["いつ"], "いつだっけ？"), ["いつ"])
