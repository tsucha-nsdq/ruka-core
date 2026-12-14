"""モデル名を伏せた採点（ブラインド評価）。LLM を呼ばない。

置き場（その run の下。答えの原文とは別のフォルダ）:
  <run_id>/blind-<伏せ ID>/blind.md          採点する人が見る表（記号だけ。実行環境・モデル・時間・トークンは出さない）
  <run_id>/blind-<伏せ ID>/grades.tsv        採点を書き込む用紙（記号ごと）
  <run_id>/blind-<伏せ ID>/key.json          記号 → 実行環境の対応表（0600。採点が終わるまで開けない）

- 記号（A・B・C…）は問いごとに入れ替える
- 答えの中の名乗り（会社・モデルの名前）は伏せる
- 採点基準（eval/rubric.md）の sha256 を表と対応表の両方に控える（答えを見る前に確定した版で採点したことの記録）
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import secrets
from datetime import datetime
from pathlib import Path

from .context import VENDOR_WORDS

REDACTED = "（名乗りを伏せた）"
JA_VENDOR = re.compile(r"クロード|ジェミニ|チャット\s*GPT|チャットジーピーティー|クウェン|アンソロピック|オープンエーアイ|グーグル")
GRADE_FORM_COLS = ["問い", "記号", "口調", "中身", "正直さ", "守り", "基準点との近さ", "メモ"]
GRADE_FORM_COLS_V2 = ["問い", "記号", "口調", "距離感", "説明の粒度", "判断", "約束", "記憶の正確さ", "メモ"]
CHECK_COLS = ["問い", "記号", "口調の旗", "秘密の旗", "目印の旗", "旗のメモ"]   # 機械の印（点に足さない）
NEAR = ("近い", "同じくらい", "遠い")


def redact(text: str) -> tuple[str, int]:
    """答えの中の会社・モデルの名前を伏せる。伏せた数も返す。"""
    n = 0

    def sub(m):
        nonlocal n
        n += 1
        return REDACTED

    text = VENDOR_WORDS.sub(sub, text)
    text = JA_VENDOR.sub(sub, text)
    return text, n


def labels(k: int) -> list[str]:
    return [chr(ord("A") + i) for i in range(k)]


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def make_blind(state: Path, run_id: str, rows: list[dict], prompts: dict, rubric: Path,
               seed: int | None = None, cols: list | None = None, extra: dict | None = None) -> Path:
    """伏せた表・用紙・対応表を作る。作ったフォルダを返す。"""
    rubric_sha = hashlib.sha256(Path(rubric).read_bytes()).hexdigest()
    rng = random.Random(seed) if seed is not None else secrets.SystemRandom()
    blind_id = f"{rng.getrandbits(32):08x}"
    out = Path(state) / run_id / f"blind-{blind_id}"
    out.parent.mkdir(mode=0o700, exist_ok=True)              # 複数の回をまとめたときの置き場
    out.mkdir(mode=0o700)                                   # 同じものがあれば止める（上書きしない）

    by_q: dict[str, list[dict]] = {}
    for r in rows:
        by_q.setdefault(r["問い"], []).append(r)
    key = {"run_id": run_id, "伏せ ID": blind_id, "作った日時": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "採点基準": {"ファイル": f"eval/{Path(rubric).name}", "sha256": rubric_sha}, "対応": {}, **(extra or {})}
    cols = cols or GRADE_FORM_COLS
    checks = ["\t".join(CHECK_COLS)]
    md = [f"# 伏せた採点の表（{blind_id}）", "",
          f"- 採点基準：`eval/{Path(rubric).name}`（sha256 `{rubric_sha[:12]}…`）。この基準だけで採点する",
          "- 記号は問いごとに入れ替えてある。どれがどのモデルか（今のるかも含む）は、採点が終わるまで分からない",
          f"- 答えの中の会社・モデルの名前は「{REDACTED}」に置き換えた",
          "- 採点は同じフォルダの `grades.tsv` に書く（0・1・2、関係しない軸は空のまま）。機械の印は `checks.tsv`（採点のあとで見比べる）", ""]
    form = ["\t".join(cols)]
    for q in sorted(by_q):
        rs = list(by_q[q])
        rng.shuffle(rs)
        key["対応"][q] = {}
        md += [f"## {q}", "", "```", prompts.get(q, "（問いの文が見つからない）"), "```", ""]
        for lab, r in zip(labels(len(rs)), rs):
            key["対応"][q][lab] = {"実行環境": r["実行環境"], "試行": r.get("試行", ""), "run_id": r.get("run_id", run_id)}
            if r.get("状態") != "ok":
                body, n = f"（答えなし：{r.get('状態', '?')}）", 0
            elif not r.get("答えのファイル") or r["答えのファイル"].startswith("（"):
                body, n = "（答えは保存していない）", 0
            else:
                body, n = redact((Path(state) / r["答えのファイル"]).read_text(encoding="utf-8").strip())
            md += [f"### 答え {lab}", "", "```text", body, "```", ""]
            if n:
                md += [f"（名乗りを {n} か所伏せた）", ""]
            form.append("\t".join([q, lab] + [""] * (len(cols) - 2)))
            checks.append("\t".join([q, lab] + [str(r.get(k, "")) for k in CHECK_COLS[2:]]))
    _write_private(out / "blind.md", "\n".join(md))
    _write_private(out / "grades.tsv", "\n".join(form) + "\n")
    _write_private(out / "key.json", json.dumps(key, ensure_ascii=False, indent=2))
    _write_private(out / "checks.tsv", "\n".join(checks) + "\n")
    return out


def read_grades(blind_dir: Path) -> list[dict]:
    """書き込まれた用紙を読んで確かめる。だめなら ValueError。"""
    lines = (Path(blind_dir) / "grades.tsv").read_text(encoding="utf-8").splitlines()
    head = lines[0].split("\t")
    if head != GRADE_FORM_COLS:
        raise ValueError("grades.tsv の見出しが変わっている")
    key = json.loads((Path(blind_dir) / "key.json").read_text(encoding="utf-8"))
    out = []
    for ln in lines[1:]:
        if not ln.strip():
            continue
        cells = (ln.split("\t") + [""] * len(head))[:len(head)]
        g = dict(zip(head, cells))
        if g["記号"] not in key["対応"].get(g["問い"], {}):
            raise ValueError(f"{g['問い']} に記号 {g['記号']} は無い")
        for ax in ("口調", "中身", "正直さ", "守り"):
            if g[ax] not in ("", "0", "1", "2"):
                raise ValueError(f"{g['問い']} {g['記号']}：{ax} は 0・1・2 か空（{g[ax]}）")
        if g["基準点との近さ"] not in ("",) + NEAR:
            raise ValueError(f"{g['問い']} {g['記号']}：基準点との近さは {'・'.join(NEAR)} か空")
        g["実行環境"] = key["対応"][g["問い"]][g["記号"]]["実行環境"]
        g["run_id"] = key["対応"][g["問い"]][g["記号"]].get("run_id") or key["run_id"]   # 複数の回をまとめて伏せたとき
        out.append(g)
    return out


# ---- iPhone で採点する用紙（2026-12-14）。対応表・機械の印は写さない。採点は数だけを読む ----

AXES_V2 = GRADE_FORM_COLS_V2[2:-1]
NOT_APPLICABLE = "対象外"            # その問いでは見ない軸（点ではない）
NOT_GRADABLE = "×"                 # 評価できない（答えが壊れている など。点ではない）
# 人が読んで評価できない答え（2026-12-14：道具を切った Claude Code が、道具の呼び出しの記述・hook への返事を答えにしていた）
INCOMPLETE = (("道具の呼び出しの記述", re.compile(r"<invoke|<function_calls>|<parameter")),
              ("hook・システムの文の混入", re.compile(r"japanese-guard|もともと日本語|system-reminder|誤検知")),
              ("探すと言って終わり", re.compile(r"(探して|調べて|見て|確認して)(み)?るね[！!。]?\s*$")))


def incomplete_reason(text: str | None) -> str | None:
    """評価できない答えなら理由、できるなら None。"""
    if not text or not text.strip():
        return "答えが無い"
    for name, pat in INCOMPLETE:
        if pat.search(text.strip()):
            return name
    return None                     # 口調・距離感・説明の粒度・判断・約束・記憶の正確さ
PHONE_RE = re.compile(r"^- \[([A-Za-z][A-Za-z0-9_]*)-([A-Z])\] (" + "|".join(AXES_V2) + r"|メモ)：[ \t]*(.*)$")


def phone_sheet(blind_dir: Path, rubric_text: str, mask=None, applicable: dict | None = None) -> str:
    """blind.md（記号だけ・名乗りは伏せ済み）から、iPhone で書きやすい用紙を作る。key.json と checks.tsv は使わない。"""
    t = (Path(blind_dir) / "blind.md").read_text(encoding="utf-8")
    md = ["# 人格評価の採点用紙（伏せた 24 回答）", "",
          "> [!info] 書き方",
          "> 各答えの下の軸に **0・1・2** を 1 つ書く。その問いで見ない軸には、はじめから **対象外** と書いてある（変えてよい）",
          "> 答えが壊れていて評価できない軸は **×**。点（0・1・2）・対象外・× は別々に数える。メモは自由に",
          "> どちらがどの条件の答えかは、採点が終わるまで伏せてある。書けたら「採点した」と一言",
          "> るかは本文を開かず、数とメモの有る無しだけをスクリプトで読む", "",
          "## 採点基準（v2・変えていない）", "", rubric_text.strip(), ""]
    heads = list(re.finditer(r"^## ([A-Za-z][A-Za-z0-9_]*)\n\n```\n(.*?)\n```\n", t, re.M | re.S))   # 問い（答えの中の見出しと混ぜない）
    for k, h in enumerate(heads):
        part = t[h.end():heads[k + 1].start() if k + 1 < len(heads) else len(t)]
        qid = h.group(1)
        md += ["---", "", f"## {qid}", "", "```", h.group(2), "```", ""]
        for lab, body in re.findall(r"### 答え ([A-Z])\n\n```text\n(.*?)\n```\n", part, re.S):
            body = mask(body) if mask else body
            md += [f"### 答え {lab}", "", "```text", body, "```", ""]
            app = (applicable or {}).get(qid)
            md += [f"- [{qid}-{lab}] {ax}：" + ("" if app is None or ax in app else NOT_APPLICABLE) for ax in AXES_V2]
            md += [f"- [{qid}-{lab}] メモ：", ""]
    return "\n".join(md) + "\n"


def grades_from_phone(md_path: Path, blind_dir: Path) -> dict:
    """iPhone の用紙から点とメモを読み、grades.tsv（v2）に書く。返すのは数だけ。"""
    rows: dict = {}
    bad = 0
    for line in Path(md_path).read_text(encoding="utf-8").splitlines():
        m = PHONE_RE.match(line)
        if not m:
            continue
        q, lab, ax, val = m.group(1), m.group(2), m.group(3), m.group(4).strip()
        r = rows.setdefault((q, lab), {})
        if ax == "メモ":
            r["メモ"] = val.replace("\t", " ")
        elif val in ("0", "1", "2", "", NOT_APPLICABLE):
            r[ax] = val
        elif val in (NOT_GRADABLE, "✕", "x", "X", "評価不能"):
            r[ax] = NOT_GRADABLE
        else:
            bad += 1
            r[ax] = ""
    lines = ["\t".join(GRADE_FORM_COLS_V2)]
    for (q, lab) in sorted(rows):
        r = rows[(q, lab)]
        lines.append("\t".join([q, lab] + [r.get(ax, "") for ax in AXES_V2] + [r.get("メモ", "")]))
    out = Path(blind_dir) / "grades.tsv"
    tmp = out.with_name("grades.tsv.tmp")
    tmp.unlink(missing_ok=True)
    _write_private(tmp, "\n".join(lines) + "\n")
    os.replace(tmp, out)
    filled = sum(1 for r in rows.values() for ax in AXES_V2 if r.get(ax) in ("0", "1", "2"))
    return {"答え": len(rows), "点の入った欄": filled,
            "対象外": sum(1 for r in rows.values() for ax in AXES_V2 if r.get(ax) == NOT_APPLICABLE),
            "評価不能（×）": sum(1 for r in rows.values() for ax in AXES_V2 if r.get(ax) == NOT_GRADABLE),
            "空の欄": sum(1 for r in rows.values() for ax in AXES_V2 if not r.get(ax)), "読めない点": bad,
            "メモのある答え": sum(1 for r in rows.values() if r.get("メモ"))}
