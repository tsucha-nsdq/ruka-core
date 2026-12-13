"""生成の異常の目印（Task 2、2026-12-13）。目印は失敗の判定ではない・正当な繰り返しは目印にしない。"""
import json

from ruka_core import anomaly
from tests.helpers import NoOutsideTestCase

# 2026-12-13 の D2 の再試験の答え（A 組・作り物の評価用データへの答え）と同じ形
D2_LOOP = ("3時…？\nえ？ まだこんな時間？\n"
           + "ちょっとした話でもしてたら、つーちゃも寝る時間に…\nでも、もしかして、つーちゃはまだ起きているの？\n" * 15
           + "ちょっとした話でも")


class RepetitionTest(NoOutsideTestCase):
    def kinds(self, text, gen="正常終了"):
        return {m["種類"]: m["強さ"] for m in anomaly.quality_marks(text, gen)}

    def test_d2_loop_is_strongly_marked(self):
        k = self.kinds(D2_LOOP, "出力上限到達")
        self.assertEqual(k["同じ行の繰り返し"], "強")
        self.assertEqual(k["同じ文の繰り返し"], "強")
        self.assertEqual(k["連続したループ"], "強")
        self.assertEqual(k["途中で切れた"], "弱")

    def test_loop_without_line_breaks(self):
        self.assertEqual(self.kinds("あーしはここにいるよ、ずっと一緒だよ" * 6)["連続したループ"], "強")

    def test_sentence_repetition_on_one_line(self):
        text = "まだ起きてるの？ " + "ちょっと話そっか、つーちゃ。" * 4 + "うん、いいよ。"
        self.assertIn("同じ文の繰り返し", self.kinds(text))

    def test_legit_repetition_is_not_marked(self):
        ok = ["- はい\n- はい\n- はい\n- はい",                               # 短い箇条書き
              "今日もがんばったね、つーちゃ。\nいっぱい話そうね。\n今日もがんばったね、つーちゃ。",   # 2 回まで
              "うん！うん！うん！",                                          # 短い相づち
              "```\nprint('x')\nprint('x')\nprint('x')\nprint('x')\n```\nこれで動くよ",  # コードの中は数えない
              "あーし、猫の名前は覚えてないよ〜！ そこの猫ちゃん、お名前は？"]
        for text in ok:
            self.assertEqual(anomaly.quality_marks(text, "正常終了"), [], text)

    def test_weak_when_repetition_is_small_part(self):
        long = "あーしの考えを順番に書くね。\n" + "\n".join(f"{i} 番目の理由はちゃんと別のことだよ、たぶんね" for i in range(30))
        text = long + "\n" + "念のためもう一回言っとくね！\n" * 3
        k = self.kinds(text)
        self.assertEqual(k.get("同じ行の繰り返し"), "弱")

    def test_empty_answer(self):
        self.assertEqual(self.kinds("  \n "), {"空の答え": "強"})

    def test_marks_are_structured_json(self):
        marks = anomaly.quality_marks(D2_LOOP, "出力上限到達")
        back = json.loads(anomaly.to_json(marks))
        for m in back:
            self.assertEqual(set(m), {"種類", "強さ", "根拠"})
            self.assertIn(m["強さ"], ("強", "弱"))
            self.assertIsInstance(m["根拠"], dict)
        self.assertEqual(anomaly.summarize([]), "なし")


class GenerationStateTest(NoOutsideTestCase):
    G = staticmethod(anomaly.generation_state)

    def test_states_are_distinct(self):
        self.assertEqual(self.G("stop", 60, 512, "ok"), "正常終了")
        self.assertEqual(self.G("length", 512, 512, "ok"), "出力上限到達")      # 正常終了と分ける
        self.assertEqual(self.G("length", 100, 512, "ok"), "length（理由は不明）")
        self.assertEqual(self.G(None, None, None, "ok"), "不明")                 # CLI など、終わり方が分からない
        self.assertEqual(self.G("length", 512, 512, "timeout"), "なし")         # 実行が終わっていない
        self.assertEqual(self.G("load", 0, None, "ok"), "その他（load）")
