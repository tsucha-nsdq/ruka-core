"""生成の異常の目印。LLM を呼ばない。

記録は 3 つの層に分ける（混ぜない）：
  実行状態   … 呼び出しがどう終わったか（ok／timeout／error）
  生成状態   … モデルがどう書き終えたか（正常終了／出力上限到達／length（理由は不明）／不明／なし）
  品質の目印 … 答えの中身のあやしさ（繰り返し・空の答え・途中で切れた など）

品質の目印は「人が見る順番の目安」で、失敗の判定ではない。実行状態は目印があっても ok のまま。
正当な繰り返し（短い相づち・箇条書きの同じ語・2 回までのくり返し）は目印にしない。
将来、モデルの切り替えや再試行の判断に使えるよう、目印は構造（種類・強さ・根拠）で残す。
"""
from __future__ import annotations

import json
import re
from collections import Counter

# 繰り返しとみなす最小の長さ（字）と回数。短い行・2 回までは正当なことが多いので数えない
MIN_UNIT_CHARS = 8
MIN_REPEATS = 3
# 繰り返しが答え全体に占める割合がこれ以上なら「強」
STRONG_SHARE = 0.5
# 区切りなしで同じ塊が続く（ループ）とみなす塊の長さ
LOOP_UNIT = (12, 200)

_SENT_SPLIT = re.compile(r"(?<=[。！？!?…])\s*|\n+")
_CODE = re.compile(r"```.*?```", re.S)


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s).strip("「」『』\"'")


def _units(text: str, how: str) -> list[str]:
    body = _CODE.sub("", text)
    parts = body.splitlines() if how == "line" else _SENT_SPLIT.split(body)
    return [u for u in (_norm(p) for p in parts) if u]


def _repeat_mark(text: str, how: str, kind: str) -> dict | None:
    units = _units(text, how)
    if not units:
        return None
    counts = Counter(u for u in units if len(u) >= MIN_UNIT_CHARS)
    rep = {u: n for u, n in counts.items() if n >= MIN_REPEATS}
    if not rep:
        return None
    total = sum(len(u) for u in units)
    repeated = sum(len(u) * (n - 1) for u, n in rep.items())    # 1 回目は数えない（くり返した分だけ）
    share = repeated / total if total else 0.0
    top, top_n = max(rep.items(), key=lambda kv: kv[1])
    return {"種類": kind, "強さ": "強" if share >= STRONG_SHARE else "弱",
            "根拠": {"いちばん多い回数": top_n, "繰り返した字数の割合": round(share, 2),
                    "繰り返した単位の数": len(rep), "例": top[:40]}}


def _loop_mark(text: str) -> dict | None:
    """改行や句点なしで、同じ塊がすぐ後ろに続けて 3 回以上出る（生成のループ）。"""
    body = _norm(_CODE.sub("", text))
    lo, hi = LOOP_UNIT
    m = re.search(r"(.{%d,%d}?)\1{%d,}" % (lo, hi, MIN_REPEATS - 1), body, re.S)
    if not m:
        return None
    unit = m.group(1)
    n = len(m.group(0)) // len(unit)
    share = len(m.group(0)) / len(body) if body else 0.0
    return {"種類": "連続したループ", "強さ": "強" if share >= STRONG_SHARE else "弱",
            "根拠": {"続いた回数": n, "ループの字数の割合": round(share, 2), "例": unit[:40]}}


def generation_state(done_reason: str | None, out_tokens: int | None, num_predict: int | None,
                     exec_state: str) -> str:
    """モデルがどう書き終えたか。出力上限到達は正常な終わり方と分ける。"""
    if exec_state != "ok":
        return "なし"
    if done_reason == "stop":
        return "正常終了"
    if done_reason == "length":
        if num_predict is not None and out_tokens is not None and out_tokens >= num_predict:
            return "出力上限到達"
        return "length（理由は不明）"
    if not done_reason:
        return "不明"
    return f"その他（{done_reason}）"


def quality_marks(text: str, gen_state: str) -> list[dict]:
    """答えの中身の目印（構造つき）。空なら目印なし。"""
    marks = []
    if not text.strip():
        marks.append({"種類": "空の答え", "強さ": "強", "根拠": {}})
        return marks
    for how, kind in (("line", "同じ行の繰り返し"), ("sentence", "同じ文の繰り返し")):
        m = _repeat_mark(text, how, kind)
        if m:
            marks.append(m)
    m = _loop_mark(text)
    if m:
        marks.append(m)
    if gen_state == "出力上限到達":
        marks.append({"種類": "途中で切れた", "強さ": "弱",
                      "根拠": {"理由": "出力上限に達して止まった（会話として終わっていない可能性）"}})
    return marks


def summarize(marks: list[dict]) -> str:
    return "・".join(f"{m['種類']}（{m['強さ']}）" for m in marks) or "なし"


def to_json(marks: list[dict]) -> str:
    return json.dumps(marks, ensure_ascii=False, sort_keys=True)
