"""プロジェクトの相談に渡す「パック」を、ハブの正本から組み立てる。LLM もネットワークも呼ばない。

資料ごとに ruka-share の検査（ハブの外・シンボリックリンク・記憶の除外、抜く区間、秘密・個人の検査）を通し、
当たった資料・節は入れない（withheld に道だけ。値は出さない）。出典の印と sha256 を付ける。
答えの見張り（check_answer）と変更案の取り出し（extract_proposals）もここ。見張りは印を付けるだけで止めない。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import re
from pathlib import Path

from . import share

OVERVIEW = "docs/00_overview/現在地と計画.md"
DECISIONS = "docs/80_knowledge/決定事項.md"
OPEN_ITEMS = "docs/80_knowledge/未解決事項.md"
COUNCIL_DIR = "notes/council"
COUNCIL_HEADS = ("決めごと", "進行役")
STALE_DAYS = 7
DEFAULT_MAX_CHARS = 24000
FM_RE = re.compile(r"\A---\n(.*?)\n---\n?", re.S)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
PROPOSAL_KINDS = ("変更案", "作業の依頼案")


def _frontmatter(raw: str) -> tuple:
    m = FM_RE.match(raw)
    if not m:
        return {}, raw
    fm = {}
    for line in m.group(1).splitlines():
        k, sep, v = line.partition(":")
        if sep:
            fm[k.strip()] = v.strip().strip("\"'")
    return fm, raw[m.end():]


def split_sections(text: str, level: int) -> list:
    """level 個の # の見出しで区切った節 [(見出し, 節全体)]。前置きは含めない。同じ階層か浅い見出しで閉じる。"""
    secs: list = []
    cur = None
    for line in text.splitlines():
        m = HEADING_RE.match(line)
        if m and len(m.group(1)) <= level:
            if cur:
                secs.append(cur)
            cur = (m.group(2), [line]) if len(m.group(1)) == level else None
        elif cur:
            cur[1].append(line)
    if cur:
        secs.append(cur)
    return [(name, "\n".join(lines).strip()) for name, lines in secs]


def _table_head(text: str, rows: int = 3) -> str:
    """最初の表の、見出し行・区切り行と、頭の数行。"""
    out: list = []
    for line in text.splitlines():
        if line.lstrip().startswith("|"):
            out.append(line)
        elif out:
            break
    return "\n".join(out[:2 + rows])


def _read_source(hub: Path, rel: str) -> tuple:
    """(raw, real, 断った理由)。ruka-share の許可の検査を 1 ファイルずつ通す。"""
    if not (hub / rel).exists():
        return None, None, "存在しない"
    ok, bad = share.check_allow([(1, rel)], hub)
    if bad or not ok:
        return None, None, "許可の検査で断った（ハブの外・リンク・記憶など）"
    real = ok[0][1]
    try:
        raw = real.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None, None, "読めない"
    return raw, real, ""


def _scan_kinds(text: str) -> list:
    return sorted({k for _, k in share.scan_text(text)})


def _date_of(fm: dict, real: Path) -> tuple:
    mtime = dt.datetime.fromtimestamp(real.stat().st_mtime)
    d = fm.get("last_updated", "")
    try:
        dt.date.fromisoformat(d)
    except ValueError:
        d = mtime.strftime("%Y-%m-%d")
    return d, mtime.strftime("%Y-%m-%dT%H:%M:%S")


def build_pack(hub: Path, *, now=None, max_chars: int = DEFAULT_MAX_CHARS) -> dict:
    hub = Path(hub)
    now = now or dt.datetime.now()
    withheld: list = []
    docs: list = []      # {path, title, last_updated, mtime, sha256, chunks: [(label, text)]}

    def load(rel: str, pick) -> None:
        raw, real, why = _read_source(hub, rel)
        if raw is None:
            withheld.append({"path": rel, "reason": why})
            return
        try:
            body, _ = share.strip_sections(raw, rel)
        except share.ShareError:
            withheld.append({"path": rel, "reason": "抜く区間が閉じていない"})
            return
        fm, text = _frontmatter(body)
        date, mtime = _date_of(fm, real)
        chunks = []
        for label, t in pick(text):
            kinds = _scan_kinds(t)
            if kinds:
                withheld.append({"path": f"{rel}#{label}" if label else rel,
                                 "reason": "検査に当たった（" + "・".join(kinds) + "）"})
            else:
                chunks.append((label, t))
        if chunks:
            docs.append({"path": rel, "title": Path(rel).stem, "last_updated": date, "mtime": mtime,
                         "sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(), "chunks": chunks})

    def council(t: str) -> list:
        secs = [(n, s) for n, s in split_sections(t, 2) if n in COUNCIL_HEADS]
        head = _table_head(t)
        return ([("表の頭", head)] if head else []) + secs

    load(OVERVIEW, lambda t: [("", t.strip())])
    load(DECISIONS, lambda t: list(reversed(split_sections(t, 3))))
    load(OPEN_ITEMS, lambda t: list(reversed(split_sections(t, 2))))
    cdir = hub / COUNCIL_DIR
    if cdir.is_dir():
        for p in sorted(cdir.glob("*.md")):
            load(f"{COUNCIL_DIR}/{p.name}", council)

    # 上限：前から入れ、入りきらなくなったら、それ以降（後ろの資料・古い節）を全部落とす
    used = 0
    full = False
    kept: list = []
    dropped: list = []
    for d in docs:
        keep = []
        for label, t in d["chunks"]:
            cost = len(t) + len(label) + 8
            if not full and used + cost <= max_chars:
                used += cost
                keep.append((label, t))
            else:
                full = True
                dropped.append(f"{d['title']}#{label}" if label else d["title"])
        if keep:
            kept.append((d, keep))
    sources, parts = [], []
    for i, (d, keep) in enumerate(kept, 1):
        sid = f"S{i}"
        sources.append({"id": sid, "path": d["path"], "title": d["title"], "last_updated": d["last_updated"],
                        "mtime": d["mtime"], "sha256": d["sha256"]})
        mark = f"［出典 {sid}：{d['title']}・確認日 {d['last_updated']}・sha256 {d['sha256'][:8]}］"
        body = "\n\n".join(f"（{label}）\n{t}" if label == "表の頭" else t for label, t in keep)
        parts.append(f"{mark}\n{body}")
    stale = True                                    # 現在地と計画が読めないときも「古い」扱い
    ov = next((s for s in sources if s["path"] == OVERVIEW), None)
    if ov:
        stale = (now.date() - dt.date.fromisoformat(ov["last_updated"])).days > STALE_DAYS
    return {"text": "\n\n".join(parts), "sources": sources, "withheld": withheld, "dropped": dropped,
            "stale": stale, "built_at": now.strftime("%Y-%m-%dT%H:%M:%S")}


# ---- 答えの見張り・変更案 ----

CITE_RE = re.compile(r"［出典\s*([^］]*)］")
SID_RE = re.compile(r"S\d+")
ANS_HEAD_RE = re.compile(r"^\s*(?:#+\s*)?[【\[]?\s*(事実|提案|未確認)\s*[】\]]?\s*[:：]?\s*$")
SENT_RE = re.compile(r"[^。！？\n]+(?:[。！？]+(?:［出典[^］]*］)*)?")
EMPTY_RE = re.compile(r"[\s\-*・•\d.)、]*(?:［出典[^］]*］)?")


def _fact_sentences(text: str) -> list:
    body: list = []
    inside = False
    for line in text.splitlines():
        m = ANS_HEAD_RE.match(line)
        if m:
            inside = m.group(1) == "事実"
        elif inside:
            body.append(line)
    return [s.strip() for s in SENT_RE.findall("\n".join(body)) if s.strip() and not EMPTY_RE.fullmatch(s.strip())]


def extract_proposals(text: str) -> list:
    """「変更案：」「作業の依頼案：」で始まる段落を取り出す。"""
    out = []
    for para in re.split(r"\n\s*\n", text):
        p = para.strip()
        for kind in PROPOSAL_KINDS:
            if re.match(re.escape(kind) + r"\s*[:：]", p):
                out.append({"kind": kind, "text": p})
                break
    return out


def check_answer(text: str, sources: list) -> dict:
    """「事実」の文に出典が付いているか・出典がパックにあるかを数える。止めない（印だけ）。"""
    known = {s["id"] for s in sources}
    without = sum(1 for s in _fact_sentences(text) if not any(SID_RE.search(c) for c in CITE_RE.findall(s)))
    used = sorted({sid for c in CITE_RE.findall(text) for sid in SID_RE.findall(c)})
    return {"facts_without_source": without, "unknown_sources": [x for x in used if x not in known],
            "proposals": len(extract_proposals(text))}
