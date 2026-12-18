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
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
FILE_DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-|$)")


class ProjectPackError(Exception):
    """パックを作れない（必須の資料だけで上限を超える）。送らない。"""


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


def _day(v, today: dt.date | None = None):
    """YYYY-MM-DD の形で実在する日だけ。today より未来なら無効（None）。"""
    if not isinstance(v, str) or not DAY_RE.fullmatch(v):
        return None
    try:
        d = dt.date.fromisoformat(v)
    except ValueError:
        return None
    return None if today and d > today else v


def _dates_of(fm: dict, real: Path, today: dt.date | None = None) -> tuple:
    """(更新日, 確認日 or None, mtime)。更新日は last_updated（無ければ mtime）、確認日は verified（内容を確かめた日）だけ。
    確認日は未来なら無効（None）。"""
    mtime = dt.datetime.fromtimestamp(real.stat().st_mtime)
    return (_day(fm.get("last_updated")) or mtime.strftime("%Y-%m-%d"), _day(fm.get("verified"), today),
            mtime.strftime("%Y-%m-%dT%H:%M:%S"))


def topic_extras(hub: Path) -> list:
    """本線の会話の話題で、ハブの作りに合わせて足す資料（あるものだけ。Ruka Core 以外は現在地と計画などが無いことが多い）。"""
    hub = Path(hub)
    out = []
    for rel in ("_index.md", "TASKS.md", "docs/00_overview/START-HERE.md", "docs/README.md"):
        if (hub / rel).is_file():
            out.append(rel)
    for d in ("docs/00_overview", "docs/80_knowledge"):
        p = hub / d
        if p.is_dir():
            for f in sorted(p.glob("*.md")):
                rel = f"{d}/{f.name}"
                if rel not in out and rel not in (OVERVIEW, DECISIONS, OPEN_ITEMS):
                    out.append(rel)
    return out


def build_pack(hub: Path, *, now=None, max_chars: int = DEFAULT_MAX_CHARS, source_ids: dict | None = None,
               extras: list | None = None, stale_if_missing: bool = True) -> dict:
    """入れる順：①現在地と計画（全文）③の最新 1 つ（必須）→ ②決定事項（新しい節から）→ ③Council の結論（新しいファイル順）
    → ④未解決事項（最新の 2 節）。上限に入りきらなくなったら、以降を全部落とす（落とす順は ④ → ③の古いもの → ②）。
    必須（①と③の最新 1 つ）だけで max_chars を超えるときは、切り詰めずに ProjectPackError（送らない）。
    出典の番号は source_ids（資料の道 → "Sn"。会話の中で固定）を使い、初めて出た資料に次の番号を振る。
    返す pack["source_ids"] は、足したあとの全体（呼んだ側が会話に保存する）。"""
    hub = Path(hub)
    ids = dict(source_ids or {})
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
        updated, verified, mtime = _dates_of(fm, real, now.date())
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
        secs = split_sections(t, 2)
        # 見出しは「決めごと（日時・承認…）」「進行役（るか）のまとめ」のように後ろに続きが付くので、頭で合わせる
        pick = None
        for want in COUNCIL_HEADS:                                     # 決めごと、無ければ進行役
            pick = next(((n, body) for n, body in secs if n.startswith(want)), None)
            if pick:
                break
        if not pick:
            return []
        head = _table_head(t)
        return [(pick[0], (f"（表の頭）\n{head}\n\n" if head else "") + pick[1])]

    ov = load(OVERVIEW, lambda t: [("", t.strip())])
    dec = load(DECISIONS, lambda t: list(reversed(split_sections(t, 3))))
    cdir = hub / COUNCIL_DIR
    cons = []
    if cdir.is_dir():
        cons = [d for d in (load(f"{COUNCIL_DIR}/{p.name}", council) for p in sorted(cdir.glob("*.md"))) if d]
    today = now.date()

    def newness(d):                                                  # ファイル名の頭の日付 → last_updated → mtime（未来の日付は使わない）
        m = FILE_DAY_RE.match(Path(d["path"]).stem)
        if m and _day(m.group(1), today):
            return (m.group(1), d["path"])
        return (d["updated"] if _day(d["updated"], today) else d["mtime"][:10], d["path"])
    cons.sort(key=newness, reverse=True)                             # ファイルの新しい順
    opn = load(OPEN_ITEMS, lambda t: list(reversed(split_sections(t, 2)))[:2])
    if extras is not None:                                       # 足す資料があるときは、標準の資料が無いことを「外した」にしない
        withheld[:] = [w for w in withheld if w.get("reason") != "存在しない"]
    ext = [d for d in (load(rel, lambda t: [("", t.strip())]) for rel in (extras or [])) if d]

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
    for d in ext:                                                 # 話題の足す資料（上限まで。入らなければ落とす）
        order += [(d, c, False) for c in d["chunks"]]
    docs = [x for x in [ov, dec, *cons, opn, *ext] if x]

    def assemble(keep: dict, ids_: dict) -> tuple:                # 実際に送る文字列を組む（見出し・番号・区切りを含む）
        sources, parts = [], []
        for d in [x for x in docs if x["path"] in keep]:
            if d["path"] not in ids_:
                ids_[d["path"]] = f"S{len(ids_) + 1}"
            sid = ids_[d["path"]]
            src = {"id": sid, "path": d["path"], "title": d["title"], "updated": d["updated"],
                   "verified": d["verified"], "mtime": d["mtime"], "sha256": d["sha256"]}
            if d.get("verified_commit"):
                src["verified_commit"] = d["verified_commit"]
            sources.append(src)
            mark = (f"［出典 {sid}：{d['title']}・更新日 {d['updated']}・確認日 {d['verified'] or 'なし'}"
                    f"・sha256 {d['sha256'][:8]}］")
            parts.append(mark + "\n" + "\n\n".join(t for _, t in keep[d["path"]]))
        return sources, "\n\n".join(parts)

    keep: dict = {}
    for d, c, req in order:
        if req:
            keep.setdefault(d["path"], []).append(c)
    need = len(assemble(keep, dict(ids))[1])
    if need > max_chars:
        raise ProjectPackError(f"必須の資料だけで上限（{max_chars} 字）を超える（{need} 字）。送らない")
    full = False
    dropped: list = []
    for d, c, req in order:
        if req:
            continue
        if not full:
            trial = {k: list(v) for k, v in keep.items()}
            trial.setdefault(d["path"], []).append(c)
            if len(assemble(trial, dict(ids))[1]) <= max_chars:
                keep = trial
                continue
            full = True
        dropped.append(f"{d['title']}#{c[0]}" if c[0] else d["title"])
    sources, text = assemble(keep, ids)
    ovs = next((s for s in sources if s["path"] == OVERVIEW), None)
    stale = stale_if_missing or bool(ovs)            # 現在地と計画が読めない・確認日（verified）が無いときも「古い」扱い（本線の話題で無いハブは除く）
    if ovs and ovs["verified"]:
        stale = (now.date() - dt.date.fromisoformat(ovs["verified"])).days > STALE_DAYS
    return {"text": text, "sources": sources, "withheld": withheld, "dropped": dropped,
            "stale": stale, "built_at": now.strftime("%Y-%m-%dT%H:%M:%S"), "source_ids": ids}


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
