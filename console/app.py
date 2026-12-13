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

from ruka_core import chat, context, council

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
    return {**_chat_summary(sid, info, msgs),
            "messages_list": [{"seq": m.get("seq"), "speaker": m.get("speaker"), "model": m.get("model", ""),
                               "time": m.get("time"), "text": m.get("text", "")}
                              for m in msgs if not chat.is_summary(m)],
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
        out.append({"id": aid, "question": ag["question"][:80], "approval": st["approval"], "assurance": assurance,
                    "rounds": st["rounds_done"], "calls": st["calls"], "yen": st["yen"], "stop": st["stop"]})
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
    return {"id": aid, "question": ag["question"], "participants": ag["participants"], "limits": ag["limits"],
            "transcript": _read(d / "transcript.md"), "answers": answers,
            "decisions": _read(d / "decisions.md"), "open": _read(d / "open.md")}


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
