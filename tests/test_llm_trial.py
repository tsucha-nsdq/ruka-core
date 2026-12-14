"""手元のモデルの変換の試験の、比べる処理（数だけを出す）を作り物で確かめる。モデルは呼ばない。"""
import importlib.util
import json

from tests.helpers import ROOT, NoOutsideTestCase

spec = importlib.util.spec_from_file_location("trial", ROOT / "tools" / "memory-llm-trial" / "trial.py")
trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trial)


class EvaluateTest(NoOutsideTestCase):
    lines = ["消す前に中身を見せてから聞く。", "ただし自分で作った一時フォルダは聞かずに消してよい。",
             "**Why:** 大事なメモを消しかけた。", "**How to apply:** 削除の前に一覧を出す。"]

    def rec(self, reply):
        return {"記号": "R1", "lines": self.lines, "reply": json.dumps(reply, ensure_ascii=False)}

    def test_counts_exact_and_invented_conditions(self):
        r = trial.evaluate(self.rec({
            "scene": ["消す", "宇宙"], "action": "削除の前に一覧を出す", "why": "大事なメモを消しかけた",
            "conditions": [{"line": 2, "text": "ただし自分で作った一時フォルダは聞かずに消してよい。"},
                           {"line": 9, "text": "金曜は消さない"}],
            "labels": [{"line": 1, "label": "行動"}, {"line": 2, "label": "条件・例外"}], "unknown": ["x"]}), {2}, None)
        self.assertEqual((r["条件の候補"], r["行番号が範囲内"], r["その行にそのまま"]), (2, 1, 1))
        self.assertEqual(r["本文のどこにも無い（作った疑い）"], 1)
        self.assertEqual(r["決まった処理と行が重なる"], 1)
        self.assertEqual((r["場面の札"], r["札が本文に出てくる"]), (2, 1))
        self.assertGreater(r["理由の保ち方（Why の行と重なる文字の割合）"], 0.8)
        self.assertEqual(r["印の付いた行"], 2)

    def test_gold_recall_and_bad_json(self):
        gold = {"R1": {1: {"行動"}, 2: {"条件・例外", "行動"}, 3: {"理由", "経験"}, 4: {"行動"}}}
        r = trial.evaluate(self.rec({"conditions": [], "labels": [{"line": 1, "label": "行動"}]}), set(), gold)
        self.assertEqual((r["正解の条件・例外の行"], r["拾えた条件・例外の行"], r["印が正解のどれかに入った行"]), (1, 0, 1))
        self.assertEqual(r["複数の印の行"], 2)
        self.assertFalse(trial.evaluate({"記号": "R2", "lines": ["a"], "reply": "考え中…"}, set(), None)["JSON"])

    def test_no_text_in_results(self):
        r = trial.evaluate(self.rec({"why": "秘密の理由", "conditions": [{"line": 2, "text": "ただし"}]}), set(), None)
        self.assertNotIn("秘密の理由", json.dumps(r, ensure_ascii=False))
        self.assertNotIn("一時フォルダ", json.dumps(r, ensure_ascii=False))


class GoldFromMdTest(NoOutsideTestCase):
    def test_reads_marks_only(self):
        md = self.tmp / "g.md"
        md.write_text("# x\n\n## R1\n\n- [R1-1] 作り物の本文\n    - 印：行\n- [R1-2] 作り物\n    - 印：条行\n- [R1-3] 作り物\n    - 印：\n- [R2-1] x\n    - 印：Z\n",
                      encoding="utf-8")
        import argparse, contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            trial.cmd_gold_from_md(argparse.Namespace(md=str(md), out=str(self.tmp)))
        rows = (self.tmp / "gold.tsv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(rows[1:], ["R1\t1\t行動", "R1\t2\t条件・例外|行動", "R1\t3\t", "R2\t1\t"])
        self.assertIn("複数の印 1", buf.getvalue())
        self.assertIn("読めない印 1", buf.getvalue())
        self.assertNotIn("作り物", buf.getvalue())
