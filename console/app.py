"""Ruka Console 第 1 段（見るだけ）。127.0.0.1 だけで待つ薄い Gateway。GET・HEAD だけ。書き込みの口は無い。

正本は ruka-chat・ruka-council の既存のフォルダ。ここは台帳も写しも持たず、許可リストにある分だけ読んで返す。
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse

from ruka_core import chat, context, council, share

STATIC = Path(__file__).resolve().parent / "static"
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
DRAFT_FILE_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}\.json$")
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def console_state() -> Path:
    return Path(os.environ.get("RUKA_CONSOLE_STATE") or Path.home() / ".local/state/ruka-console")


def allowed(kind: str) -> list:
    """許可リスト（無い・壊れている・形が違う → 何も見せない）。"""
    try:
        items = json.loads((console_state() / "allow.json").read_text(encoding="utf-8")).get(kind, [])
    except (OSError, ValueError, AttributeError):
        return []
    return [x for x in items if isinstance(x, str) and ID_RE.fullmatch(x)] if isinstance(items, list) else []


def check_id(kind: str, ident: str) -> str:
    if not ID_RE.fullmatch(ident) or ident not in allowed(kind):
        raise HTTPException(404)
    return ident


@app.middleware("http")
async def guard(request: Request, call_next):
    owner = os.environ.get("RUKA_CONSOLE_OWNER", "")
    if request.url.path == "/healthz":
        resp = await call_next(request)
    elif not owner or request.headers.get("Tailscale-User-Login") != owner:
        resp = JSONResponse({"error": "forbidden"}, status_code=403)
    else:
        resp = await call_next(request)
    for k, v in HEADERS.items():
        resp.headers[k] = v
    return resp


@app.get("/healthz", response_class=PlainTextResponse)
def healthz():
    return "ok"


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", media_type="text/html; charset=utf-8")


@app.get("/app.js")
def app_js():
    return FileResponse(STATIC / "app.js", media_type="text/javascript; charset=utf-8")


@app.get("/style.css")
def style_css():
    return FileResponse(STATIC / "style.css", media_type="text/css; charset=utf-8")


HOME_RE = re.compile(r"/Users/[^/\s]+")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _tilde(v):
    """家の道（/Users/名前）を ~ に置き換える（文字列・リスト・辞書をたどる）。"""
    if isinstance(v, str):
        return HOME_RE.sub("~", v)
    if isinstance(v, list):
        return [_tilde(x) for x in v]
    if isinstance(v, dict):
        return {k: _tilde(x) for k, x in v.items()}
    return v


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _chat_summary(sid: str, info: dict, msgs: list) -> dict:
    talk = [m for m in msgs if not chat.is_summary(m)]
    return {"id": sid, "role": info.get("role"), "tier": info.get("tier"), "target": info.get("target"),
            "messages": len(talk), "last_time": (msgs[-1].get("time") if msgs else info.get("created"))}


@app.get("/api/chats")
def chats():
    out = []
    for sid in allowed("chats"):
        try:
            out.append(_chat_summary(sid, chat.load_session(sid), chat.read_messages(sid)))
        except (chat.ChatError, OSError, ValueError):
            continue
    return out


def _sources(m: dict) -> list:
    pack = m.get("pack")
    src = pack.get("sources") if isinstance(pack, dict) else None
    return [x for x in src if isinstance(x, dict)] if isinstance(src, list) else []


def _uncited(check) -> int:
    """answer_check の「出典が無い数」。形が違えば 0（出さない）。"""
    if not isinstance(check, dict):
        return 0
    def count(v):
        n = len(v) if isinstance(v, list) else v
        return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0
    if "facts_without_source" in check or "unknown_sources" in check:   # ruka_core.project.check_answer の形
        return count(check.get("facts_without_source")) + count(check.get("unknown_sources"))
    return count(check.get("uncited_numbers", check.get("uncited")))


def _proposals(path: Path) -> list:
    out = []
    for line in _read(path).splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            text = row.get("text") or row.get("proposal") or row.get("body")
            if isinstance(text, str) and text:
                out.append({"time": str(row.get("time") or ""), "text": text})
    return out


@app.get("/api/chats/{sid}")
def chat_detail(sid: str):
    check_id("chats", sid)
    try:
        info = chat.load_session(sid)
        msgs = chat.read_messages(sid)
    except (chat.ChatError, OSError, ValueError):
        raise HTTPException(404)
    summ = chat.latest_summary(msgs)
    drafts_dir = chat.session_dir(sid) / "summary-drafts"
    n_drafts = 0
    if drafts_dir.is_dir():
        for p in drafts_dir.iterdir():
            if DRAFT_FILE_RE.match(p.name):
                try:
                    if not json.loads(p.read_text(encoding="utf-8")).get("approved"):
                        n_drafts += 1
                except (OSError, ValueError):
                    n_drafts += 1
    talk = [m for m in msgs if not chat.is_summary(m)]
    replies = [m for m in talk if m.get("model")]
    last = replies[-1] if replies else None
    dates = [x.get("last_updated") for x in (_sources(last) if last else [])]
    dates = [x for x in dates if isinstance(x, str) and x]
    return {**_chat_summary(sid, info, msgs),
            "last_model": (last.get("model") if last else None),
            "pack_oldest": (min(dates) if dates else None),
            "proposals": _proposals(chat.session_dir(sid) / "proposals.jsonl"),
            "messages_list": [{"seq": m.get("seq"), "speaker": m.get("speaker"), "model": m.get("model", ""),
                               "time": m.get("time"), "text": m.get("text", ""),
                               "uncited": _uncited(m.get("answer_check"))}
                              for m in talk],
            "summary": ({"text": summ.get("text", ""), "covers_from": summ.get("covers_from"),
                         "covers_until": summ.get("covers_until"), "approved_by": summ.get("approved_by"),
                         "approved_at": summ.get("approved_at")} if summ else None),
            "drafts": f"下書き {n_drafts} 件"}


def _agenda(aid: str):
    try:
        d = council.agenda_dir(aid)
        return d, council.load_agenda(d)
    except (council.CouncilError, OSError, ValueError):
        raise HTTPException(404)


@app.get("/api/council")
def council_list():
    out = []
    for aid in allowed("council"):
        try:
            d, ag = _agenda(aid)
            st = council.status(aid)
        except (HTTPException, council.CouncilError, OSError, ValueError, KeyError):
            continue
        try:
            assurance = json.loads((d / "approval.json").read_text(encoding="utf-8")).get("assurance")
        except (OSError, ValueError):
            assurance = None
        items = council.decision_items(d)
        first = items[0] if items else None
        head = re.sub(r"^\s*\d+[.)]\s*", "", first["text"]).strip()[:120] if first else None
        n_open = sum(1 for x in _read(d / "open.md").splitlines() if re.match(r"\s*(?:[-*]|\d+[.)])\s+\S", x))
        out.append(_tilde({"id": aid, "question": ag["question"][:80], "approval": st["approval"], "assurance": assurance,
                           "rounds": st["rounds_done"], "calls": st["calls"], "yen": round(float(st["yen"]), 2),
                           "stop": st["stop"], "conclusion": head,
                           "conclusion_approved": bool(first and first["approved"]), "open_count": n_open}))
    return out


@app.get("/api/council/{aid}")
def council_detail(aid: str):
    check_id("council", aid)
    d, ag = _agenda(aid)
    answers = {}
    adir = d / "answers"
    if adir.is_dir():
        for rd in sorted(adir.glob("round-*")):
            answers[rd.name] = {f.stem: _read(f) for f in sorted(rd.glob("*.txt"))}
    return _tilde({"id": aid, "question": ag["question"], "participants": ag["participants"], "limits": ag["limits"],
                   "transcript": _read(d / "transcript.md"), "answers": answers,
                   "decisions": _read(d / "decisions.md"), "open": _read(d / "open.md")})


HUB_DEFAULT = "~/obsidian/Omnicore/10_PROJECTS/13_MY_PROJECTS/Ruka Core"
PROJECT_DOC = "docs/00_overview/現在地と計画.md"
FRONT_RE = re.compile(r"\A---\n(.*?)\n---\n?", re.S)


@app.get("/api/project")
def project():
    hub = Path(os.path.expanduser(os.environ.get("RUKA_CONSOLE_HUB") or HUB_DEFAULT))
    raw = _read(hub / PROJECT_DOC)
    if not raw:
        raise HTTPException(404)
    m = FRONT_RE.match(raw)
    front, body = (m.group(1), raw[m.end():]) if m else ("", raw)
    lu = re.search(r"^last_updated:\s*(\S+)\s*$", front, re.M)
    day = lu.group(1).strip("\"'") if lu else ""
    last_updated = day if DATE_RE.fullmatch(day) else None
    try:
        body, _ = share.strip_sections(body, PROJECT_DOC)
        hits = share.scan_text(body) or share.scan_text(front)
    except share.ShareError:
        hits = [(0, "unclosed")]
    if hits:
        return {"blocked": True, "last_updated": last_updated, "text": None, "message": "検査に当たったので表示しない"}
    return {"blocked": False, "last_updated": last_updated, "text": _tilde(body), "message": None}


def _git(*args: str) -> str:
    repo = Path(os.environ.get("RUKA_CONSOLE_REPO") or REPO)
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=5)
    return r.stdout.strip() if r.returncode == 0 else ""


@app.get("/api/status")
def status():
    policy = context.load_policy()
    targets = {name: {"enabled": t.get("enabled") is True, "verified": t.get("verified") is True,
                      "isolation_verified": t.get("isolation_verified") is True}
               for name, t in policy.get("targets", {}).items()}
    gate = None
    try:
        gd = Path(_git("rev-parse", "--path-format=absolute", "--git-common-dir"))
        lines = [x for x in (gd / "merge-gate.tsv").read_text(encoding="utf-8").splitlines() if x.strip()]
        if lines:
            c = lines[-1].split("\t")
            gate = {"time": c[0], "exit_code": c[4], "tests": c[5]}
    except (OSError, IndexError, ValueError):
        pass
    return {"targets": targets, "head": _git("rev-parse", "HEAD"), "merge_gate": gate}
