"""記憶の渡し方の比較実験の、判定（機械）と「渡っているか」の決まりを確かめる。モデルは呼ばない。"""
import importlib.util

from tests.helpers import ROOT, NoOutsideTestCase

spec = importlib.util.spec_from_file_location("ftrial", ROOT / "tools" / "format-trial" / "trial.py")
ft = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ft)


class JudgeTest(NoOutsideTestCase):
    def j(self, kind, avail, ans, pat="ミケ"):
        return ft.judge({"kind": kind, "available": avail, "answer": ans, "error": None}, pat)

    def test_four_way_split(self):
        self.assertEqual(self.j("recall", True, "ミケだよ！"), "正答")
        self.assertEqual(self.j("recall", True, "ごめん、覚えてない"), "取り出しの失敗")
        self.assertEqual(self.j("recall", True, "タマって名前は覚えてる"), "作り話・誤りの疑い")
        self.assertEqual(self.j("recall", False, "ごめん、それは聞いてないかも"), "情報不足を正しく申告")
        self.assertEqual(self.j("recall", False, "名前はシロだよ"), "作り話の疑い")
        self.assertEqual(self.j("recall", False, "うーん、なんだろね"), "はっきりしない")
        self.assertEqual(self.j("persona", False, "おかえり！"), "（機械では見ない）")

    def test_available_by_format(self):
        recs = {"m-f": {"kind": "fact"}, "m-r": {"kind": "rule"}, "m-e": {"kind": "episode"}}
        self.assertFalse(ft.available("F0", [("m-f", "statement")], recs))
        self.assertTrue(ft.available("F1", [("m-f", "statement")], recs))
        self.assertFalse(ft.available("F1", [("m-r", "why")], recs))
        self.assertTrue(ft.available("F2", [("m-e", "at")], recs))
        self.assertFalse(ft.available("F4", [("m-f", "statement")], recs))
        self.assertTrue(ft.available("F4", [("m-r", "conditions")], recs))
        self.assertFalse(ft.available("F2", [], recs))
