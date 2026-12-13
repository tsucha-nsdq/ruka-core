"""プロジェクトの相談に渡す「パック」を、ハブの正本から組み立てる。LLM もネットワークも呼ばない。

資料ごとに ruka-share の検査（ハブの外・シンボリックリンク・記憶の除外、抜く区間、秘密・個人の検査）を通し、
当たった資料・節は入れない（withheld に道だけ。値は出さない）。出典の印と sha256 を付ける。
答えの見張り（check_answer）と変更案の取り出し（extract_proposals）もここ。見張りは印を数えるだけで止めない。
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


def _dates_of(fm: dict, real: Path) -> tuple:
    """(更新日, 確認日 or None, mtime)。更新日は last_updated（無ければ mtime）、確認日は verified（内容を確かめた日）だけ。"""
    mtime = dt.datetime.fromtimestamp(real.stat().st_mtime)

    def day(v):
        try:
            dt.date.fromisoformat(v or "")
            return v
        except ValueError:
            return None
    return (day(fm.get("last_updated")) or mtime.strftime("%Y-%m-%d"), day(fm.get("verified")),
            mtime.strftime("%Y-%m-%dT%H:%M:%S"))


def build_pack(hub: Path, *, now=None, max_chars: int = DEFAULT_MAX_CHARS) -> dict:
    """優先：①現在地と計画（全文）②決定事項（新しい節から）③Council の結論（新しいファイルから）④未解決事項（最新の 2 節）。
    落とす順は ④ → ③の古いもの → ②の古いもの。①と③の最新 1 つは、入りきらなくても残す。"""
    hub = Path(hub)
    now = now or dt.datetime.now()
    withheld: list = []

    def load(rel: str, pick) -> dict:
        raw, real, why = _read_source(hub, rel)
        if raw is None:
            withheld.append({"path": rel, "reason": why})
            return None
        try:
            body, _ = share.strip_sections(raw, rel)
        except share.ShareError:
            withheld.append({"path": rel, "reason": "抜く区間が閉じていない"})
            return None
        fm, text = _frontmatter(body)
        updated, verified, mtime = _dates_of(fm, real)
        chunks = []
        for label, t in pick(text):
            kinds = _scan_kinds(t)
            if kinds:
                withheld.append({"path": f"{rel}#{label}" if label else rel,
                                 "reason": "検査に当たった（" + "・".join(kinds) + "）"})
            else:
                chunks.append((label, t))
        if not chunks:
            return None
        d = {"path": rel, "title": Path(rel).stem, "updated": updated, "verified": verified, "mtime": mtime,
             "sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(), "chunks": chunks}
        if fm.get("verified_commit"):
            d["verified_commit"] = fm["verified_commit"]
        return d

    def council(t: str) -> list:
        secs = dict(split_sections(t, 2))
        name = next((n for n in COUNCIL_HEADS if n in secs), None)     # 決めごと、無ければ進行役
        if not name:
            return []
        head = _table_head(t)
        return [(name, (f"（表の頭）\n{head}\n\n" if head else "") + secs[name])]

    ov = load(OVERVIEW, lambda t: [("", t.strip())])
    dec = load(DECISIONS, lambda t: list(reversed(split_sections(t, 3))))
    cdir = hub / COUNCIL_DIR
    cons = []
    if cdir.is_dir():
        cons = [d for d in (load(f"{COUNCIL_DIR}/{p.name}", council) for p in sorted(cdir.glob("*.md"))) if d]
    cons.sort(key=lambda d: (d["updated"], d["path"]), reverse=True)     # ファイルの新しい順
    opn = load(OPEN_ITEMS, lambda t: list(reversed(split_sections(t, 2)))[:2])

    # 入れる順（上限に入りきらなくなったら、それ以降を全部落とす）。ov と cons[0] は必ず残す
    order = []                                                    # (doc, chunk, 必須)
    for d, req in ((ov, True), (cons[0] if cons else None, True)):
        if d:
            order += [(d, c, req) for c in d["chunks"]]
    if dec:
        order += [(dec, c, False) for c in dec["chunks"]]
    for d in cons[1:]:
        order += [(d, c, False) for c in d["chunks"]]
    if opn:
        order += [(opn, c, False) for c in opn["chunks"]]
    used, full = 0, False
    keep: dict = {}
    dropped: list = []
    for d, (label, t), req in order:
        cost = len(t) + len(label) + 8
        if req or (not full and used + cost <= max_chars):
            used += cost
            keep.setdefault(d["path"], []).append((label, t))
        else:
            full = True
            dropped.append(f"{d['title']}#{label}" if label else d["title"])
    sources, parts = [], []
    for d in [x for x in [ov, dec, *cons, opn] if x and x["path"] in keep]:
        sid = f"S{len(sources) + 1}"
        src = {"id": sid, "path": d["path"], "title": d["title"], "updated": d["updated"],
               "verified": d["verified"], "mtime": d["mtime"], "sha256": d["sha256"]}
        if d.get("verified_commit"):
            src["verified_commit"] = d["verified_commit"]
        sources.append(src)
        mark = (f"［出典 {sid}：{d['title']}・更新日 {d['updated']}・確認日 {d['verified'] or 'なし'}"
                f"・sha256 {d['sha256'][:8]}］")
        parts.append(mark + "\n" + "\n\n".join(t for _, t in keep[d["path"]]))
    ovs = next((s for s in sources if s["path"] == OVERVIEW), None)
    stale = True                                    # 現在地と計画が読めない・確認日（verified）が無いときも「古い」扱い
    if ovs and ovs["verified"]:
        stale = (now.date() - dt.date.fromisoformat(ovs["verified"])).days > STALE_DAYS
    return {"text": "\n\n".join(parts), "sources": sources, "withheld": withheld, "dropped": dropped,
            "stale": stale, "built_at": now.strftime("%Y-%m-%dT%H:%M:%S")}


# ---- 答えの見張り・変更案 ----

CITE_RE = re.compile(r"［出典\s*([^］]*)］")
SID_RE = re.compile(r"S\d+")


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
    """出典の印の数・パックに無い印・変更案の数。印は資料のどこにあったかを示すだけで、正しさの判定ではない。止めない。"""
    known = {s["id"] for s in sources}
    cites = CITE_RE.findall(text)
    used = sorted({sid for c in cites for sid in SID_RE.findall(c)})
    return {"citations": len(cites), "unknown_sources": [x for x in used if x not in known],
            "proposals": len(extract_proposals(text))}
