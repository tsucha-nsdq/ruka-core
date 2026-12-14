"""C2 段 1：今の記憶（Claude Code の自動記憶の Markdown）を、段 0 の形へ変換してみる試験。

決まった処理だけ（モデル・乱数・時刻を使わない）。同じ入力から同じ出力。
- 元のファイルは読むだけ（呼ぶ側が読むだけの写しを渡す）。出力は別の置き場（Vault の外）
- 結果は「変換の案」。正式な記憶には採らない（段 0 の置き場には書かない）
- 機密度は緩めない：元に決まりが無いので S2（policy の既定）。具体の値（アドレス・番号・URL など）があれば S3。S1 には自動でしない
- 変換が難しいものは無理に変えず、理由を残す
- 元の本文は全部そのまま持つ（要約の statement は新しく足すだけ。人が並べて比べられる）

判定：
  auto  … 自動で形にできる（人は見るだけ）
  human … 人の判断が要る（場面の札・混ざった中身・古い決定・推測・矛盾の疑い など）
  none  … 変換しない（索引・形が壊れている・中身が無い）
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

MAPPING = {"feedback": "rule", "user": "fact", "reference": "fact", "project": "fact"}

# 印（どれも決まった文字の並び。当たったら旗を立てるだけで、中身は変えない）
GUESS_RE = re.compile(r"らしき|らしい|推測|かもしれ|かも[。、）)]|未確認|たぶん|のはず|と思われ|\?|？")
OLD_RE = re.compile(r"やめた|廃止|撤回|旧[^来]|元は|以前は|もう使わない|置き換え|に変えた|切り替えた|~~")
CORRECT_RE = re.compile(r"訂正|間違い|誤り|ではなく|でなく|じゃなくて|勘違い")
PROMISE_RE = re.compile(r"約束|必ず|しない[。）)]|しないこと|毎回|いつも|決まり")
EPISODE_RE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}|\d{1,2}-\d{1,2} に")
CONCRETE_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|[\w.+-]+@[\w-]+\.[\w.]+|https?://|\b\d{2,4}-\d{2,4}-\d{3,4}\b|\bID\b|team|チーム ID")
DATE_RE = re.compile(r"(20\d{2})-(\d{2})-(\d{2})")
WHY_RE = re.compile(r"^\*\*Why:\*\*\s*(.+)$", re.M)
HOW_RE = re.compile(r"^\*\*How to apply:\*\*\s*(.+)$", re.M)
LINK_RE = re.compile(r"\[\[([^\]|#]+)")
MIXED_LINES = 30
COND_RE = re.compile(r"ただし|以外|場合は|ときだけ|のときは|除いて|例外|に限り|に限って")
QUOTE_RE = re.compile(r"「([^「」]{2,80})」")
DATED_LINE_RE = re.compile(r"^\s*[-*]?\s*(?:\*\*)?(20\d{2}-\d{2}-\d{2})(?:\*\*)?[^\n]*$", re.M)


def _sentences(text: str) -> list[str]:
    return [x.strip() for x in re.split(r"(?<=[。！？])|\n", text) if x.strip()]          # これより長い project は、中身が混ざっている見込み（人が分ける）


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_source(text: str) -> tuple[dict, str]:
    """今の記憶の frontmatter（入れ子 1 段まで）と本文。壊れていたら ValueError。"""
    if not text.startswith("---\n"):
        raise ValueError("frontmatter が無い")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise ValueError("frontmatter が閉じていない")
    meta: dict = {}
    for line in text[4:end].splitlines():
        m = re.match(r"^(\s*)([A-Za-z_][\w-]*)\s*:\s*(.*)$", line)
        if not m:
            continue
        v = m.group(3).strip().strip("\"'")
        if v:
            meta[m.group(2)] = v
    return meta, text[end + 5:]


def _bigrams(s: str) -> set:
    s = re.sub(r"\s+", "", s)
    return {s[i:i + 2] for i in range(len(s) - 1)}


def similarity(a: str, b: str) -> float:
    x, y = _bigrams(a), _bigrams(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def convert_one(name: str, text: str) -> dict:
    """1 ファイルを変換の案にする。"""
    src = {"type": "claude-memory", "ref": name, "sha256": sha256(text)}
    out = {"source": src, "verdict": "none", "reasons": [], "flags": []}
    if name == "MEMORY.md":
        out["reasons"].append("索引（記憶ではない）。段 0 では索引は作るもの")
        return out
    try:
        meta, body = parse_source(text)
    except ValueError as e:
        out["reasons"].append(f"形が読めない：{e}")
        return out
    src["at"] = meta.get("modified", "")[:10] or None
    src["session"] = meta.get("originSessionId")
    typ = meta.get("type", "")
    desc = meta.get("description", "")
    if not body.strip():
        out["reasons"].append("本文が空")
        return out
    why = WHY_RE.search(body)
    how = HOW_RE.search(body)
    lines = [ln for ln in body.splitlines() if ln.strip()]
    dates = sorted({"-".join(m.groups()) for m in DATE_RE.finditer(text)})
    kind = MAPPING.get(typ)
    sens = "S3" if CONCRETE_RE.search(body) else "S2"
    rec = {"id": "m-" + re.sub(r"[^a-z0-9-]", "-", Path(name).stem.lower())[:40].strip("-"), "rev": 1,
           "kind": kind, "status": "active", "statement": desc, "sensitivity": sens,
           "sources": [src], "recorded_at": src["at"], "origin_type": typ}
    if why:
        rec["why"] = why.group(1).strip()
    if how:
        rec["how_to_apply"] = how.group(1).strip()
        if kind == "fact":
            rec["how"] = rec["how_to_apply"]                    # 段 1.5：事実にも使い方（適用の場面の文）
    links = sorted(set(LINK_RE.findall(body)))
    if links:
        rec["links"] = links                                     # 段 1.5：記憶の間のリンク（元の名前のまま）
    quotes = QUOTE_RE.findall(body)
    if quotes:
        rec["refs"] = [{"ref": name, "quote": q} for q in quotes[:5]]   # 段 1.5：原文への参照（引用は 5 つまで。全部は本文にある）
    conds = [x for x in _sentences(body) if COND_RE.search(x) and not x.startswith("**Why")]
    out.update({"record": rec, "body": body, "dates": dates, "links": sorted(set(LINK_RE.findall(body))),
                "lines": len(lines)})
    flags = out["flags"]
    plain = re.sub(r"「[^「」]*」|`[^`]*`|\[\[[^\]]*\]\]", "", body)   # 引用・コード・リンクの中は旗の判定に使わない（12-14 の確かめで空振りの元だった）
    if kind is None:
        out["verdict"] = "none"
        out["reasons"].append(f"種類が分からない（type={typ or '無し'}）")
        return out
    if GUESS_RE.search(plain):
        flags.append("推測・未確認の書き方がある（事実と推測を分ける）")
    if OLD_RE.search(plain):
        flags.append("古い決定・やめたことを含む（今有効な部分と分ける）")
    if CORRECT_RE.search(plain):
        flags.append("訂正の関係がある（どれが今の版か）")
    if sens == "S3":
        flags.append("具体の値（アドレス・番号・URL など）がある → 機密度 S3")
    if re.search(r"^\|", body, re.M):
        flags.append("表がある（段 0 の形では 1 件に収まらない）")
    if "```" in body:
        flags.append("コードの囲みがある")
    if kind == "rule":
        if not why or not how:
            out["verdict"] = "human"
            out["reasons"].append("約束の理由（Why）か使い方（How to apply）が無い")
        else:
            out["verdict"] = "human"
            out["reasons"].append("約束の場面の札・行動・確かめる問いは、元の文から決まった処理では作れない（人が決める）")
        rec["scene"] = []
        rec["action"] = rec.get("how_to_apply", "")
        rec["check"] = ""
        if conds:
            rec["conditions"] = conds                            # 条件・例外の候補（人が確かめる。全部入れて省かない）
            flags.append(f"条件・例外の候補 {len(conds)} 文（人が確かめる）")
    elif typ == "project":
        n_ep = len(dates)
        if len(lines) > MIXED_LINES or n_ep >= 3:
            out["verdict"] = "human"
            out["reasons"].append(f"状態・経験・決定が混ざっている（{len(lines)} 行・日付 {n_ep} 個）。分けるのは人")
        else:
            out["verdict"] = "human" if flags else "auto"
            if flags:
                out["reasons"].append("旗がある")
        rec["valid_until"] = None
        flags.append("プロジェクトの状態は変わりやすい（期限・確かめた日が要る。元には無い）")
        eps = [m.group(0).strip() for m in DATED_LINE_RE.finditer(body)]
        if eps:                                                  # 段 1.5：日付で始まる行を経験の候補に（時系列のつながりつき）
            out["episodes"] = [{"at": DATE_RE.search(e).group(0), "text": e,
                                "follows": i - 1 if i else None} for i, e in enumerate(eps)]
    else:                                              # user・reference
        out["verdict"] = "human" if any(not f.startswith("具体の値") for f in flags) else "auto"
        if out["verdict"] == "human":
            out["reasons"].append("旗がある")
    if PROMISE_RE.search(body) and kind != "rule":
        flags.append("約束らしい書き方がある（事実の中に約束が混ざっている）")
    if EPISODE_RE.search(body) and kind != "rule" and typ != "project":
        flags.append("日付つきの出来事がある（経験として分けられる）")
    return out


def pairs(results: list[dict]) -> dict:
    """重複・矛盾の疑い（決まった規則）。"""
    recs = [r for r in results if r.get("record")]
    dup, linked = [], []
    for i, a in enumerate(recs):
        for b in recs[i + 1:]:
            s = similarity(a["record"]["statement"], b["record"]["statement"])
            if s >= 0.25:
                dup.append({"a": a["source"]["ref"], "b": b["source"]["ref"], "似ている度": round(s, 2)})
            na, nb = Path(a["source"]["ref"]).stem, Path(b["source"]["ref"]).stem
            if nb in a.get("links", []) or na in b.get("links", []):
                linked.append({"a": a["source"]["ref"], "b": b["source"]["ref"]})
    return {"重複の疑い": dup, "リンクでつながる組": linked}


def index_mismatch(index_text: str, results: list[dict]) -> list[dict]:
    """索引（MEMORY.md）の行と、ファイルの description・本文の日付の食い違い。"""
    out = []
    by = {r["source"]["ref"]: r for r in results if r.get("record")}
    listed = set()
    for line in index_text.splitlines():
        m = re.search(r"\]\(([^)]+\.md)\)\s*[—-]\s*(.*)$", line)
        if not m:
            continue
        ref, hook = m.group(1), m.group(2)
        listed.add(ref)
        r = by.get(ref)
        if r is None:
            out.append({"file": ref, "問題": "索引にあるがファイルが無い"})
            continue
        hd = set("-".join(x.groups()) for x in DATE_RE.finditer(hook))
        missing = sorted(d for d in hd if d not in r["dates"])
        if missing:
            out.append({"file": ref, "問題": f"索引にある日付が本文に無い（{len(missing)} 個）"})
    for ref in sorted(by):
        if ref not in listed:
            out.append({"file": ref, "問題": "ファイルがあるが索引に無い"})
    return out


def run(src_dir: Path) -> dict:
    """フォルダの全部の .md を変換する。返すのは結果（呼ぶ側が書く）。"""
    files = sorted(p for p in Path(src_dir).glob("*.md"))
    results = [convert_one(p.name, p.read_text(encoding="utf-8")) for p in files]
    idx = next((p for p in files if p.name == "MEMORY.md"), None)
    summary = {"対象": len(results),
               "自動で変換できる": sum(r["verdict"] == "auto" for r in results),
               "人の判断が要る": sum(r["verdict"] == "human" for r in results),
               "変換しない": sum(r["verdict"] == "none" for r in results),
               "種類（元）": _count(r["record"]["origin_type"] for r in results if r.get("record")),
               "種類（変換の案）": _count(r["record"]["kind"] for r in results if r.get("record")),
               "機密度": _count(r["record"]["sensitivity"] for r in results if r.get("record")),
               "旗": _count(f.split("（")[0] for r in results for f in r["flags"])}
    rel = pairs(results)
    mism = index_mismatch(idx.read_text(encoding="utf-8"), results) if idx else []
    summary["重複の疑い"] = len(rel["重複の疑い"])
    summary["索引との食い違い"] = len(mism)
    summary["古い決定を含む"] = sum(any(f.startswith("古い決定") for f in r["flags"]) for r in results)
    summary["訂正の関係"] = sum(any(f.startswith("訂正") for f in r["flags"]) for r in results)
    recs = [r["record"] for r in results if r.get("record")]
    summary["段 1.5 で持てるようになったもの"] = {
        "リンクを持つ記憶": sum(1 for r in recs if r.get("links")), "リンクの本数": sum(len(r.get("links", [])) for r in recs),
        "事実の理由": sum(1 for r in recs if r["kind"] == "fact" and r.get("why")),
        "事実の使い方": sum(1 for r in recs if r["kind"] == "fact" and r.get("how")),
        "約束の条件・例外の候補": sum(1 for r in recs if r.get("conditions")),
        "原文への参照（引用）": sum(1 for r in recs if r.get("refs")),
        "経験の候補を出せた記憶": sum(1 for r in results if r.get("episodes")),
        "経験の候補の数": sum(len(r.get("episodes", [])) for r in results)}
    out = {"summary": summary, "results": results, "relations": rel, "index": mism,
           "input_sha256": sha256("".join(r["source"]["sha256"] for r in results))}
    out["output_sha256"] = sha256(json.dumps(out, ensure_ascii=False, sort_keys=True))
    return out


def _count(it) -> dict:
    d: dict = {}
    for x in it:
        d[x] = d.get(x, 0) + 1
    return dict(sorted(d.items()))


def compare_md(out: dict) -> str:
    """人が並べて比べる表（本物の本文が入る。手元だけに置く）。"""
    lines = ["# 変換の比べ（手元だけ・本物の本文が入る）", ""]
    for r in out["results"]:
        lines.append(f"## {r['source']['ref']}（{r['verdict']}）")
        if r["reasons"]:
            lines.append("- 理由：" + "／".join(r["reasons"]))
        if r["flags"]:
            lines.append("- 旗：" + "／".join(r["flags"]))
        rec = r.get("record")
        if rec:
            lines += ["", "| 元 | 変換の案 |", "|---|---|",
                      f"| description | statement：{rec['statement']} |",
                      f"| type：{rec['origin_type']} | kind：{rec['kind']}・機密度 {rec['sensitivity']} |"]
            if "why" in rec or "how_to_apply" in rec:
                lines.append(f"| Why・How | why：{rec.get('why', '（無し）')}／行動：{rec.get('how_to_apply', '（無し）')}／場面：（人が決める） |")
            lines += ["", "<details><summary>元の本文（全部、そのまま持っている）</summary>", "", r["body"], "</details>"]
        lines.append("")
    return "\n".join(lines)
