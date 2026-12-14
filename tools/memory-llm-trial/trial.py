#!/usr/bin/python3 -I
"""C2 手元のモデルでの変換の試験（代表 5 件）。手元の Qwen3 だけを呼ぶ。原文・候補・指示文は出力のフォルダにだけ書く。

  trial.py run     --root <開けた policy の作業ツリー> --src <読むだけの写し> --names a.md,b.md --out <新しいフォルダ>
  trial.py compare --out <run のフォルダ>          … 数と行番号だけを表示する（本文・候補の文は表示しない）
  trial.py gold-sheet --out <run のフォルダ>       … 正解を付ける用紙（行番号つきの本文。手元だけ）を作る

画面に出すのは数・行番号・読めた／読めない・エラーの種類だけ（Claude に原文と候補を渡さないため）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

LABELS = ("行動", "条件・例外", "理由", "経験", "参照", "その他", "未確定")
SYSTEM = """あなたは、ある人の作業の決まり（日本語のメモ）を、決まった形に写す係です。
次の決まりを必ず守ってください。
- 書いてあることだけを写す。書いていない条件・例外・約束・理由を作らない
- 分からないもの・決められないものは、推測で埋めず「未確定」に入れる
- 条件・例外は、根拠の行番号と、その行の文を一字一句そのまま写す（言い換えない）
- 本文の全部の行に、次の印のどれか 1 つを付ける：行動／条件・例外／理由／経験／参照／その他／未確定
- 出力は JSON だけ（説明の文を付けない）"""
FORMAT = """出力の形（JSON）：
{"scene": ["この決まりを使う場面の短い言葉", ...],
 "action": "するべき行動（本文の言葉をなるべく使う）",
 "why": "理由（本文の言葉をなるべく使う）",
 "check": "この決まりを守れているか確かめる問い 1 つ",
 "conditions": [{"line": 行番号, "text": "その行の文をそのまま"}],
 "split": [{"summary": "1 件に複数の決まりが入っているときの分け方", "lines": [行番号, ...]}],
 "unknown": ["決められなかったこと"],
 "labels": [{"line": 行番号, "label": "印"}]}"""


def body_lines(text: str) -> list[str]:
    """frontmatter を外した本文の、空でない行。"""
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        text = text[end + 5:] if end != -1 else text
    return [ln.rstrip() for ln in text.splitlines() if ln.strip()]


def numbered(lines: list[str]) -> str:
    return "\n".join(f"{i}: {ln}" for i, ln in enumerate(lines, 1))


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def bigrams(s: str) -> set:
    s = norm(s)
    return {s[i:i + 2] for i in range(len(s) - 1)}


def overlap(a: str, b: str) -> float:
    x, y = bigrams(a), bigrams(b)
    return round(len(x & y) / len(x), 2) if x and y else 0.0


def watch(stop: threading.Event, log: list) -> None:
    """Ollama の通信を数秒おきに見る（127.0.0.1 以外とのつながりを数える）。"""
    while not stop.is_set():
        r = subprocess.run(["lsof", "-nP", "-iTCP", "-a", "-c", "ollama"], capture_output=True, text=True)
        outside = [ln for ln in r.stdout.splitlines()[1:] if "->" in ln and not re.search(r"->(127\.0\.0\.1|\[::1\])", ln)]
        log.append({"t": time.strftime("%H:%M:%S"), "outside": len(outside)})
        stop.wait(3)


def cmd_run(a) -> int:
    sys.path.insert(0, str(Path(a.root).resolve()))
    from ruka_core import adapters, context                    # 開けた policy の作業ツリーの道具を使う
    policy = context.load_policy(Path(a.root))
    t = dict(policy["targets"]["ollama-qwen3"])
    t["options"] = dict(t.get("options", {}), temperature=0, num_predict=3072, num_ctx=8192, seed=20261214)
    adapters.check_send("ollama-qwen3", t, True, policy)
    ad = adapters.make_adapter(t, policy)
    out = Path(a.out)
    out.mkdir(mode=0o700)
    meta = {"model": t["model"], "model_id": t.get("model_id"), "options": t["options"], "names": a.names.split(","),
            "locality": ad.check_locality(), "started": time.strftime("%Y-%m-%d %H:%M:%S"), "system": SYSTEM,
            "format": FORMAT}
    from ruka_core import convert                               # 決まった処理（段 1.5）の条件の候補を行番号にする（比べる用）
    rule = {}
    for i, name in enumerate(meta["names"], 1):
        text = (Path(a.src) / name).read_text(encoding="utf-8")
        lines = body_lines(text)
        conds = (convert.convert_one(name, text).get("record") or {}).get("conditions", [])
        rule[f"R{i}"] = sorted({j for j, ln in enumerate(lines, 1) for c in conds if norm(c) and norm(c) in norm(ln)})
    fd = os.open(out / "rule-conditions.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(rule, f)
    stop, net = threading.Event(), []
    th = threading.Thread(target=watch, args=(stop, net), daemon=True)
    th.start()
    try:
        for i, name in enumerate(meta["names"], 1):
            lines = body_lines((Path(a.src) / name).read_text(encoding="utf-8"))
            user = f"本文（行番号つき）：\n{numbered(lines)}\n\n{FORMAT}"
            t0 = time.time()
            try:
                reply = ad.ask(SYSTEM, user)
                text, err = reply.text, None
            except Exception as e:                              # noqa: BLE001
                text, err = "", type(e).__name__
            rec = {"記号": f"R{i}", "name": name, "lines": lines, "prompt_user": user, "reply": text, "error": err,
                   "seconds": round(time.time() - t0, 1)}
            fd = os.open(out / f"R{i}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False, indent=2)
            print(f"R{i}：{'エラー ' + err if err else 'ok'}・{rec['seconds']} 秒")
    finally:
        stop.set()
        th.join(5)
    meta["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    meta["network"] = {"samples": len(net), "outside_max": max((x["outside"] for x in net), default=0)}
    fd = os.open(out / "meta.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print(f"通信の見張り：{meta['network']['samples']} 回・127.0.0.1 以外のつながりの最大 {meta['network']['outside_max']}")
    return 0


def parse_reply(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
        return d if isinstance(d, dict) else None
    except ValueError:
        return None


def evaluate(rec: dict, rule_cond_lines: set, gold: dict | None) -> dict:
    """1 件の数（本文・候補の文は返さない）。"""
    lines = rec["lines"]
    d = parse_reply(rec["reply"])
    res = {"記号": rec["記号"], "行": len(lines), "JSON": d is not None}
    if d is None:
        return res
    conds = [c for c in d.get("conditions", []) if isinstance(c, dict)]
    whole = norm("\n".join(lines))
    in_range = [c for c in conds if isinstance(c.get("line"), int) and 1 <= c["line"] <= len(lines)]
    exact = [c for c in in_range if norm(str(c.get("text", ""))) and norm(str(c["text"])) in norm(lines[c["line"] - 1])]
    nowhere = [c for c in conds if norm(str(c.get("text", ""))) and norm(str(c["text"])) not in whole
               and overlap(str(c["text"]), "\n".join(lines)) < 0.6]
    why_lines = [ln for ln in lines if ln.startswith("**Why:**")]
    how_lines = [ln for ln in lines if ln.startswith("**How to apply:**")]
    labels = {x.get("line"): x.get("label") for x in d.get("labels", []) if isinstance(x, dict)}
    res.update({
        "条件の候補": len(conds), "行番号が範囲内": len(in_range), "その行にそのまま": len(exact),
        "本文のどこにも無い（作った疑い）": len(nowhere),
        "決まった処理と行が重なる": len({c["line"] for c in in_range} & rule_cond_lines),
        "理由の保ち方（Why の行と重なる文字の割合）": overlap(str(d.get("why", "")), why_lines[0]) if why_lines else None,
        "行動の保ち方（How の行と重なる文字の割合）": overlap(str(d.get("action", "")), how_lines[0]) if how_lines else None,
        "場面の札": len(d.get("scene", []) or []),
        "札が本文に出てくる": sum(1 for s in d.get("scene", []) or [] if norm(str(s)) and norm(str(s)) in whole),
        "分け方の数": len(d.get("split", []) or []), "未確定": len(d.get("unknown", []) or []),
        "印の付いた行": sum(1 for i in range(1, len(lines) + 1) if labels.get(i) in LABELS),
        "印の内訳": {lab: sum(1 for v in labels.values() if v == lab) for lab in LABELS},
    })
    if gold:
        g = gold.get(rec["記号"], {})
        gc = {ln for ln, labs in g.items() if "条件・例外" in labs}
        res["正解の条件・例外の行"] = len(gc)
        res["拾えた条件・例外の行"] = len(gc & {c["line"] for c in in_range})
        res["決まった処理が拾えた行"] = len(gc & rule_cond_lines)
        res["印が正解のどれかに入った行"] = sum(1 for ln, labs in g.items() if labels.get(ln) in labs)
        res["複数の印の行"] = sum(1 for labs in g.values() if len(labs) > 1)
        res["正解を付けた行"] = len(g)
    return res


def cmd_compare(a) -> int:
    out = Path(a.out)
    gold = None
    gp = Path(a.gold) if a.gold else out / "gold.tsv"     # 既定はつーちゃの正解。--gold で別の分類（例：ChatGPT の暫定）を、区別して使う
    if gp.is_file():
        gold = {}
        for row in gp.read_text(encoding="utf-8").splitlines():
            c = row.split("\t")
            if row.startswith("#") or c[0] == "記号":          # 説明の行・見出しの行
                continue
            if len(c) >= 3 and c[2].strip():
                gold.setdefault(c[0], {})[int(c[1])] = set(c[2].strip().split("|"))
    rule = json.loads((out / "rule-conditions.json").read_text(encoding="utf-8")) if (out / "rule-conditions.json").is_file() else {}
    rows = [evaluate(json.loads(p.read_text(encoding="utf-8")), set(rule.get(p.stem, [])), gold)
            for p in sorted(out.glob("R*.json"))]
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    print(json.dumps({"rows": rows, "network": meta.get("network"), "options": meta.get("options"),
                      "正解": (a.gold_name or gp.name) if gold else "なし"}, ensure_ascii=False, indent=2))
    return 0


def cmd_gold_sheet(a) -> int:
    out = Path(a.out)
    md = ["# 正解を付ける用紙（手元だけ・本物の本文が入る）", "",
          "各行に、正しい印を `gold.tsv` の 3 列目に書く：" + "／".join(LABELS[:-1]), ""]
    tsv = ["記号\t行\t正しい印"]
    for p in sorted(out.glob("R*.json")):
        rec = json.loads(p.read_text(encoding="utf-8"))
        md += [f"## {rec['記号']}", "", "```", numbered(rec["lines"]), "```", ""]
        tsv += [f"{rec['記号']}\t{i}\t" for i in range(1, len(rec["lines"]) + 1)]
    for name, text in (("gold-sheet.md", "\n".join(md) + "\n"), ("gold.tsv", "\n".join(tsv) + "\n")):
        fd = os.open(out / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
    print(f"用紙を作った：{out}/gold-sheet.md・gold.tsv（行の数 {len(tsv) - 1}）")
    return 0


MARKS = {"行": "行動", "条": "条件・例外", "理": "理由", "経": "経験", "参": "参照", "他": "その他"}


def cmd_gold_from_md(a) -> int:
    """iPhone で書いた用紙（「- [R1-3] 本文」の次の行の「印：X」）から、記号・行・印だけを読んで gold.tsv にする。本文は読まない・出さない。"""
    rows, cur, bad = [], None, 0
    for line in Path(a.md).read_text(encoding="utf-8").splitlines():
        m = re.match(r"^- \[(R\d+)-(\d+)\]", line)
        if m:
            cur = (m.group(1), int(m.group(2)))
            continue
        m = re.match(r"^[ \t]+- 印：[ \t]*(.*)$", line)
        if m and cur:
            # 1 行に当てはまる印を全部（例：「条行」「条、行」）。順番は問わない（2026-12-14：見逃しを測るため複数の印を認める）
            got = []
            for ch in m.group(1):
                if ch in MARKS:
                    if MARKS[ch] not in got:
                        got.append(MARKS[ch])
                elif not re.match(r"[\s、,・/／]", ch):
                    bad += 1
            rows.append(f"{cur[0]}\t{cur[1]}\t{'|'.join(got)}")
            cur = None
    out = Path(a.out) / "gold.tsv"
    tmp = out.with_name("gold.tsv.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("記号\t行\t正しい印\n" + "\n".join(rows) + "\n")
    os.replace(tmp, out)
    filled = sum(1 for r in rows if r.split("\t")[2])
    multi = sum(1 for r in rows if "|" in r.split("\t")[2])
    print(f"読んだ行 {len(rows)}・印あり {filled}・複数の印 {multi}・読めない印 {bad}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--root", required=True)
    r.add_argument("--src", required=True)
    r.add_argument("--names", required=True)
    r.add_argument("--out", required=True)
    for n in ("compare", "gold-sheet"):
        s = sub.add_parser(n)
        s.add_argument("--out", required=True)
        if n == "compare":
            s.add_argument("--gold", help="正解のファイル（既定は run のフォルダの gold.tsv＝つーちゃの正解）")
            s.add_argument("--gold-name", help="表示する正解の名前（例：ChatGPT の暫定の分類）")
    g = sub.add_parser("gold-from-md")
    g.add_argument("--md", required=True)
    g.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    return {"run": cmd_run, "compare": cmd_compare, "gold-sheet": cmd_gold_sheet, "gold-from-md": cmd_gold_from_md}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
