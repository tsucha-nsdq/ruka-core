"""Ruka Console。127.0.0.1 だけで待つ薄い Gateway。GET・HEAD と、書き込みの口は POST /api/chats/{sid}/say の 1 つだけ（段 C）。
（GET /api/chats/{sid}/say/{key} は台帳を読むだけの照会。モデルは呼ばない・書かない）

正本は ruka-chat・ruka-council の既存のフォルダ。ここは台帳も写しも持たず、許可リストにある分だけ読んで返す。
"""
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse

from ruka_core import chat, context, council, memory as rmemory, project as rproject, share
from console import devices

STATIC = Path(__file__).resolve().parent / "static"
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
DRAFT_FILE_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}\.json$")
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

# 全部の道は /ruka-console の下。Cookie はポートで分かれない（同じホスト名の 443 番に別のサービスがある）ので、
# Cookie ruka_device を Path=/ruka-console にして、ほかのサービスへ送られないようにする
PREFIX = "/ruka-console"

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


LOCAL_HOST_RE = re.compile(r"(127\.0\.0\.1|localhost):(\d{1,5})")


def _host_ok(request: Request) -> bool:
    """DNS rebinding 対策：Host は手元の名前（127.0.0.1／localhost＋ポート）か、RUKA_CONSOLE_ORIGIN のホストだけ。全部の要求にかける。"""
    host = request.headers.get("host", "").lower()
    want = os.environ.get("RUKA_CONSOLE_ORIGIN", "").rstrip("/")
    if want:
        u = urlsplit(want)
        if not u.hostname:
            return False
        default = {"https": 443, "http": 80}.get(u.scheme)
        ok = {u.netloc.lower()}
        if u.port is None and default:
            ok.add(f"{u.netloc.lower()}:{default}")
        if host == "localhost" and os.environ.get("RUKA_CONSOLE_UDS") == "1":
            # tailscale serve は Unix ソケットへつなぐとき Host を localhost にし、本当の名前を X-Forwarded-Host に入れる。
            # ソケットは 0600（入れるのは tailscaled＝root と持ち主だけ）なので、このときだけ X-Forwarded-Host の完全一致で見る
            return request.headers.get("x-forwarded-host", "").lower() in ok
        return host in ok
    m = LOCAL_HOST_RE.fullmatch(host)
    return bool(m) and 1 <= int(m.group(2)) <= 65535


DEVICE_COOKIE = "ruka_device"
DEVICE_FREE_GET = {PREFIX, PREFIX + "/", PREFIX + "/app.js", PREFIX + "/style.css", PREFIX + "/register",
                   PREFIX + "/register.js", "/"}      # 画面の静的ファイル・入口の転送（中身は何も返さない）
DEVICE_FREE_POST = {PREFIX + "/api/devices/register"}
MAIN_LABELS = ("S0", "S1")       # Console から付けられる履歴の機密度の印（今の送り先の上限 S1 まで。緩めない）


def _device_required() -> bool:
    return os.environ.get("RUKA_CONSOLE_REQUIRE_DEVICE") == "1"


def _device_ok(request: Request) -> bool:
    """RUKA_CONSOLE_REQUIRE_DEVICE=1 のとき、画面の静的ファイル・登録以外は、有効な端末の合言葉（Cookie）が要る。"""
    if not _device_required():
        return True
    path, method = request.url.path, request.method
    if (method in ("GET", "HEAD") and path in DEVICE_FREE_GET) or (method == "POST" and path in DEVICE_FREE_POST):
        return True
    return devices.verify(request.cookies.get(DEVICE_COOKIE)) is not None


@app.middleware("http")
async def guard(request: Request, call_next):
    owner = os.environ.get("RUKA_CONSOLE_OWNER", "")
    if request.url.path == PREFIX + "/healthz":
        resp = await call_next(request)
    elif not owner or request.headers.get("Tailscale-User-Login") != owner or not _host_ok(request):
        resp = JSONResponse({"error": "forbidden"}, status_code=403)
    elif not _device_ok(request):
        resp = JSONResponse({"error": "device_not_registered",
                             "message": "この端末は登録されていない。AriaServer で ruka-console-device add を"}, status_code=401)
    else:
        resp = await call_next(request)
    for k, v in HEADERS.items():
        resp.headers[k] = v
    return resp


@app.get(PREFIX + "/healthz", response_class=PlainTextResponse)
def healthz():
    return "ok"


@app.get("/")
@app.get(PREFIX)
def root():
    return RedirectResponse(PREFIX + "/", status_code=307)


@app.get(PREFIX + "/")
def index():
    return FileResponse(STATIC / "index.html", media_type="text/html; charset=utf-8")


@app.get(PREFIX + "/register")
def register_page():
    return FileResponse(STATIC / "register.html", media_type="text/html; charset=utf-8")


@app.get(PREFIX + "/register.js")
def register_js():
    return FileResponse(STATIC / "register.js", media_type="text/javascript; charset=utf-8")


@app.post(PREFIX + "/api/devices/register")
async def register_device(request: Request):
    if request.headers.get("x-ruka-console") != "1" or not _origin_ok(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "JSON ではない")
    code = body.get("code") if isinstance(body, dict) else None
    name = body.get("name") if isinstance(body, dict) else None
    if not isinstance(code, str):
        raise HTTPException(400, "code の形が違う")
    try:
        token = await run_in_threadpool(devices.register, code, name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if token is None:
        return JSONResponse({"error": "forbidden", "message": "登録コードが違う・失効した・使用済み"}, status_code=403)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(DEVICE_COOKIE, token, max_age=devices.device_days() * 86400, path=PREFIX, httponly=True, samesite="strict",
                    secure=os.environ.get("RUKA_CONSOLE_ORIGIN", "").lower().startswith("https://"))
    return resp


@app.get(PREFIX + "/app.js")
def app_js():
    return FileResponse(STATIC / "app.js", media_type="text/javascript; charset=utf-8")


@app.get(PREFIX + "/style.css")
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


BLIND = "伏せている"


def _shown_model(info: dict, model) -> str:
    """ブラインドの試験の会話では、モデル名・送り先を画面に出さない（返事かどうかの印だけ残す）。"""
    if info.get("blind") is True and model:
        return BLIND
    return model or ""


def _chat_summary(sid: str, info: dict, msgs: list) -> dict:
    talk = [m for m in msgs if not chat.is_summary(m)]
    target = BLIND if info.get("blind") is True else info.get("target")
    return {"id": sid, "role": info.get("role"), "tier": info.get("tier"), "target": target,
            "messages": len(talk), "last_time": (msgs[-1].get("time") if msgs else info.get("created"))}


@app.get(PREFIX + "/api/chats")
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


SRC_KEYS = ("id", "path", "title", "updated", "verified", "sha256")


def _msg_sources(m: dict) -> list:
    """その返事の行に残した資料（当時の道・版）。画面で出典を引くのはここだけ（最新のパックでは引かない）。"""
    return [{k: x.get(k) for k in SRC_KEYS if isinstance(x.get(k), str)} for x in _sources(m)
            if isinstance(x.get("id"), str) and isinstance(x.get("path"), str)]


def _current_sha(info: dict, paths: set) -> dict:
    """今の資料の sha256 を道ごとに（読むだけ。ruka-share の許可の検査つき）。読めない道は None。"""
    hub = info.get("hub")
    out = {}
    if not isinstance(hub, str):
        return out
    for rel in sorted(paths):
        try:
            raw, _, _ = rproject._read_source(Path(hub), rel)
        except Exception:                                    # noqa: BLE001  検査・読み込みで落ちる道は「読めない」
            raw = None
        out[rel] = hashlib.sha256(raw.encode("utf-8")).hexdigest() if raw is not None else None
    return out


def _cite_info(check) -> dict:
    """answer_check から画面に出す数（出典の印の数・パックに無い印）。形が違えば 0。正確さの判定には使わない。"""
    if not isinstance(check, dict):
        return {"citations": 0, "unknown_sources": []}
    n = check.get("citations")
    unk = check.get("unknown_sources")
    return {"citations": n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0,
            "unknown_sources": [x for x in unk if isinstance(x, str)] if isinstance(unk, list) else []}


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
                out.append({"time": str(row.get("time") or ""), "text": text,
                            "seq": row.get("seq") if isinstance(row.get("seq"), int) else None,
                            "kind": row.get("kind") if row.get("kind") in ("変更案", "作業の依頼案") else None})
    return out


@app.get(PREFIX + "/api/chats/{sid}")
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
    srcs = _sources(last) if last else []
    verified = [x.get("verified") for x in srcs if isinstance(x.get("verified"), str) and x.get("verified")]
    updated = [x.get("updated") or x.get("last_updated") for x in srcs]
    updated = [x for x in updated if isinstance(x, str) and x]
    return {**_chat_summary(sid, info, msgs),
            "last_model": (_shown_model(info, last.get("model")) if last else None),
            "verified_oldest": (min(verified) if verified else None),
            "verified_missing": sum(1 for x in srcs if not x.get("verified")),
            "updated_newest": (max(updated) if updated else None),
            "proposals": _proposals(chat.session_dir(sid) / "proposals.jsonl"),
            "messages_list": [{"seq": m.get("seq"), "speaker": m.get("speaker"), "model": _shown_model(info, m.get("model")),
                               "time": m.get("time"), "text": m.get("text", ""),
                               "sources": _msg_sources(m), **_cite_info(m.get("answer_check"))}
                              for m in talk],
            "current_sha256": _current_sha(info, {x["path"] for m in talk for x in _msg_sources(m)}),
            "summary": ({"text": summ.get("text", ""), "covers_from": summ.get("covers_from"),
                         "covers_until": summ.get("covers_until"), "approved_by": summ.get("approved_by"),
                         "approved_at": summ.get("approved_at")} if summ else None),
            "drafts": f"下書き {n_drafts} 件",
            "kind": info.get("kind"),
            "topic": info.get("topic") if info.get("kind") == "main" else None,
            "handed": sorted([[r.get("seq"), r.get("index"), r.get("no") or ""] for r in _handed_rows(sid)],
                             key=lambda x: (x[0] or 0, x[1] or 0)) if info.get("kind") == "main" else [],
            "has_memory": bool(info.get("kind") == "main" and info.get("memory_store")
                               and chat.real_store(Path(info["memory_store"])) is not None),
            "trial": info.get("trial"),
            "switches": _switch_rows(sid) if info.get("kind") == "main" else [],
            "shell": _shell_name((context.load_policy()["targets"].get(info.get("target")) or {}), info.get("target") or "")
                     if info.get("kind") == "main" else None,
            "history_label": ({k: (info.get("history_label") or {}).get(k) for k in ("sensitivity", "covers_until", "at")}
                              if info.get("kind") == "main" and info.get("history_label") else None)}


def _agenda(aid: str):
    try:
        d = council.agenda_dir(aid)
        return d, council.load_agenda(d)
    except (council.CouncilError, OSError, ValueError):
        raise HTTPException(404)


@app.get(PREFIX + "/api/council")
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


@app.get(PREFIX + "/api/council/{aid}")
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


@app.get(PREFIX + "/api/project")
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
    vf = re.search(r"^verified:\s*(\S+)\s*$", front, re.M)
    vday = vf.group(1).strip("\"'") if vf else ""
    verified = vday if DATE_RE.fullmatch(vday) else None
    try:
        body, _ = share.strip_sections(body, PROJECT_DOC)
        hits = share.scan_text(body) or share.scan_text(front)
    except share.ShareError:
        hits = [(0, "unclosed")]
    if hits:
        return {"blocked": True, "last_updated": last_updated, "verified": verified, "text": None, "message": "検査に当たったので表示しない"}
    return {"blocked": False, "last_updated": last_updated, "verified": verified, "text": _tilde(body), "message": None}


def _git(*args: str) -> str:
    repo = Path(os.environ.get("RUKA_CONSOLE_REPO") or REPO)
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=5)
    return r.stdout.strip() if r.returncode == 0 else ""


RUNNING_COMMIT = _git("rev-parse", "HEAD")      # 起動した時の HEAD（コードを変えたら起動し直す。console/README.md）


@app.get(PREFIX + "/api/status")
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
    return {"targets": targets, "head": _git("rev-parse", "HEAD"), "running_commit": RUNNING_COMMIT, "merge_gate": gate}


# ---- 段 C：Console から話す（書き込みの道は、これ 1 つだけ） ----

KEY_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
MAX_SAY_CHARS = 8000
PENDING_SECONDS = 900           # 受付のまま、これを超えたら成否「不明」（モデルの呼び出しの時間切れ 600 秒より長く。自動で再試行しない）
UNKNOWN_MSG = "モデルを呼んだかどうか分からない。会話の記録を確かめてから、必要なら送り直す"
LEDGER_BROKEN_MSG = "台帳が壊れている・読めない。モデルを呼んだかどうか確かめられない。人が会話の記録を確かめる"
NO_RECORD_MSG = "受付の記録が無い（まだ受け付けていない可能性もある）"
BUSY_MSG = "この会話で処理中の送信がある"
STOP_REASONS = {                # 止めた理由は、この決まった文だけを Console に返す（ChatError の文は返さない）
    "not_approved": "送り先の承認が無い",
    "needs_label": "ほかのシェルと話した部分の確かめが要る",
    "secret": "秘密らしい並びがある",
    "context": "文脈の上限",
    "pack_limit": "資料が上限を超える",
}
STOP_OTHER = "その他の理由で送る前に止めた"


class LedgerBroken(Exception):
    pass


def _origin_ok(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return False
    want = os.environ.get("RUKA_CONSOLE_ORIGIN", "")
    if want:
        return origin == want.rstrip("/")
    m = LOCAL_HOST_RE.fullmatch(request.headers.get("host", ""))     # Host は手元の名前だけ（ミドルウェアでも全部の要求に確認する）
    if not m or not 1 <= int(m.group(2)) <= 65535:
        return False
    return origin in (f"http://127.0.0.1:{m.group(2)}", f"http://localhost:{m.group(2)}")


def _keys_path(sid: str) -> Path:
    return chat.session_dir(sid) / "say-keys.jsonl"


def _append_key_row(fd: int, row: dict) -> None:
    """1 行を書き、書けた長さを確かめ、fsync してから返す（モデルを呼ぶ前に、受付が確かに残るように）。"""
    data = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
    if os.write(fd, data) != len(data):
        raise OSError("台帳に書ききれなかった")
    os.fsync(fd)


def _key_rows(fd: int) -> list:
    """台帳の全行。JSON にならない行・辞書でない行があれば LedgerBroken（送らずに止める）。"""
    os.lseek(fd, 0, os.SEEK_SET)
    raw = b""
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        raw += chunk
    rows = []
    for line in raw.decode("utf-8", "replace").splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except ValueError:
            raise LedgerBroken()
        if not isinstance(r, dict):
            raise LedgerBroken()
        rows.append(r)
    return rows


def _open_keys(sid: str) -> int:
    fd = os.open(_keys_path(sid), os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    os.fchmod(fd, 0o600)
    return fd


def _record(sid: str, row: dict) -> None:
    fd = _open_keys(sid)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _append_key_row(fd, {**row, "time": time.time()})
    finally:
        os.close(fd)


def _safe_detail(e: Exception) -> str:
    """記録に残す詳細（Console には返さない）。家の道は ~ に。秘密らしい並びが混ざるなら出さない。"""
    msg = _tilde(str(e))[:200]
    return "（秘密らしい並びがあるため省略）" if context.scan_secrets(msg) else msg


def _unknown() -> JSONResponse:
    return JSONResponse({"status": "不明", "message": UNKNOWN_MSG}, status_code=502)


def _ledger_unknown() -> JSONResponse:
    """台帳が壊れている・読めない。呼んだかどうか分からない＝「不明」（キーは保持し、再送を促さない）。"""
    return JSONResponse({"status": "不明", "message": LEDGER_BROKEN_MSG}, status_code=503)


def _result(sid: str, last: dict) -> JSONResponse:
    st = last.get("status")
    if st == "完了":
        seq = last.get("seq")
        rep = next((m for m in chat.read_messages(sid) if m.get("seq") == seq and m.get("speaker") == chat.BOT), None)
        if rep is None:
            return _unknown()
        pack = rep.get("pack") if isinstance(rep.get("pack"), dict) else {}
        try:
            info = chat.load_session(sid)
        except (chat.ChatError, OSError, ValueError):
            info = {"blind": True}                               # 読めないときは伏せる側に倒す
        props = [{**p, "status": "案（未決定）"} for p in rproject.extract_proposals(rep.get("text", ""))]
        return JSONResponse({"status": "完了",
                             "reply": {"seq": seq, "time": rep.get("time"), "speaker": rep.get("speaker"),
                                       "model": _shown_model(info, rep.get("model")), "text": rep.get("text", ""),
                                       "sources": pack.get("sources", []), "answer_check": rep.get("answer_check")},
                             "proposals": props})
    if st == "受付":
        return JSONResponse({"status": "受付", "message": "処理中"}, status_code=202)
    if st == "失敗":
        msg = last.get("message")
        return JSONResponse({"status": "失敗", "message": msg if msg in (*STOP_REASONS.values(), STOP_OTHER) else STOP_OTHER},
                            status_code=422)
    return _unknown()


# ---- 本線の会話：シェル（送り先）を替える・履歴の機密度を確かめる ----

def _main_session(sid: str) -> dict:
    check_id("chats", sid)
    try:
        info = chat.load_session(sid)
    except (chat.ChatError, OSError, ValueError):
        raise HTTPException(404)
    if info.get("kind") != "main":
        raise HTTPException(404)
    return info


def _shell_name(tgt: dict, name: str) -> str:
    m = tgt.get("eval_model") or tgt.get("model") or name
    effort = tgt.get("eval_effort")
    argv = tgt.get("argv") or []
    if not effort and "--effort" in argv and argv.index("--effort") + 1 < len(argv):
        effort = argv[argv.index("--effort") + 1]                       # Claude の口は argv に推論の強さがある
    return f"{m}・{effort}" if effort else m


def _switch_rows(sid: str) -> list:
    targets = context.load_policy()["targets"]
    return [{"time": r.get("time"), "after_seq": r.get("after_seq"),
             "to_shell": _shell_name(targets.get(r.get("to")) or {}, str(r.get("to") or ""))} for r in chat.read_switches(sid)]


SHELL_REASONS = {"not_approved": "送り先の承認・確かめが無い",
                 "needs_label": "履歴の機密度を確かめてから（下のボタン）"}


@app.get(PREFIX + "/api/chats/{sid}/targets")
def main_targets(sid: str):
    """本線の会話で選べるシェル（allow.json の main_targets だけ）と、今の履歴のまま送れるか（送らない）。"""
    info = _main_session(sid)
    policy = context.load_policy()
    out = []
    for name in allowed("main_targets"):
        tgt = policy["targets"].get(name)
        if not tgt:
            continue
        why = chat.send_check(sid, name)
        out.append({"name": name, "shell": _shell_name(tgt, name), "current": name == info.get("target"),
                    "ok": why is None, "reason": SHELL_REASONS.get(why, "") if why else ""})
    return out


def _write_guard(request: Request) -> JSONResponse | None:
    if request.headers.get("x-ruka-console") != "1" or not _origin_ok(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    return None


def _busy(sid: str) -> bool:
    """送信の途中（返事待ち）なら True。替えるのは返事が来てから（同じキーで照会したときの送り先がずれないように）。"""
    try:
        fd = os.open(chat.session_dir(sid) / "say.inflight.lock", os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        return True
    finally:
        os.close(fd)
    try:
        kfd = _open_keys(sid)
    except OSError:
        return True
    try:
        fcntl.flock(kfd, fcntl.LOCK_SH)
        rows = _key_rows(kfd)
    except (LedgerBroken, OSError):
        return True
    finally:
        os.close(kfd)
    last = {}
    for r in rows:
        last[r.get("key")] = r
    return any(r.get("status") == "受付" and time.time() - float(r.get("time") or 0) <= PENDING_SECONDS for r in last.values())


@app.post(PREFIX + "/api/chats/{sid}/target")
async def main_switch(sid: str, request: Request):
    bad = _write_guard(request)
    if bad:
        return bad
    info = _main_session(sid)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "JSON ではない")
    name = body.get("target") if isinstance(body, dict) else None
    if not isinstance(name, str) or name not in allowed("main_targets"):
        raise HTTPException(400, "選べないシェル")
    if name == info.get("target"):
        return {"ok": True, "target": name}
    if _busy(sid):
        return JSONResponse({"error": "busy", "message": "返事待ちの送信がある。返事が来てから替える"}, status_code=409)
    if chat.send_check(sid, name) == "not_approved":                       # 承認・確かめの無い口には替えない（履歴の確かめは、替えたあとでもよい）
        return JSONResponse({"error": "not_approved", "message": SHELL_REASONS["not_approved"]}, status_code=422)
    await run_in_threadpool(chat.switch, sid, name, context.ROOT, "つーちゃ（Console）")
    return {"ok": True, "target": name}


@app.post(PREFIX + "/api/chats/{sid}/label")
async def main_label(sid: str, request: Request):
    """人（つーちゃ）が、今までの履歴と要約の機密度を確かめた印。付けられるのは S0・S1 だけ（上限は緩めない）。"""
    bad = _write_guard(request)
    if bad:
        return bad
    _main_session(sid)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "JSON ではない")
    sens = body.get("sensitivity") if isinstance(body, dict) else None
    if sens not in MAIN_LABELS:
        raise HTTPException(400, "印は S0 か S1")
    if _busy(sid):
        return JSONResponse({"error": "busy", "message": "返事待ちの送信がある。返事が来てから確かめる"}, status_code=409)
    lab = await run_in_threadpool(chat.label_history, sid, sens, "つーちゃ（Console）")
    return {"ok": True, "sensitivity": lab["sensitivity"], "covers_until": lab["covers_until"]}


@app.post(PREFIX + "/api/chats/{sid}/summarize")
async def main_summarize(sid: str, request: Request):
    """本線の会話：古いところ（最近の 4 発言を残す）の要約の下書きを、今のシェルに作ってもらう。会話には入れない（承認で入る）。"""
    bad = _write_guard(request)
    if bad:
        return bad
    _main_session(sid)
    if _busy(sid):
        return JSONResponse({"error": "busy", "message": "返事待ちの送信がある。返事が来てから"}, status_code=409)
    try:
        d = await run_in_threadpool(chat.summarize, sid, None, True, 4)
    except chat.ChatError as e:                                  # 送る前に止めた
        msg = STOP_REASONS.get(getattr(e, "kind", ""), "要約を作れなかった（送る前に止めた）")
        return JSONResponse({"error": "stopped", "message": msg}, status_code=422)
    except Exception:                                           # noqa: BLE001  呼んだあとの失敗。下書きは無い
        return JSONResponse({"error": "failed", "message": "要約の下書きを作れなかった"}, status_code=502)
    return {"draft_id": d["draft_id"], "covers_from": d["covers_from"], "covers_until": d["covers_until"],
            "text": chat.draft_text(d) or d.get("raw", "")}


@app.post(PREFIX + "/api/chats/{sid}/summary/approve")
async def main_summary_approve(sid: str, request: Request):
    """人（つーちゃ）が要約の下書きを承認して、会話にたたむ。"""
    bad = _write_guard(request)
    if bad:
        return bad
    _main_session(sid)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "JSON ではない")
    did = body.get("draft_id") if isinstance(body, dict) else None
    if not isinstance(did, str) or not chat.DRAFT_ID_RE.fullmatch(did):
        raise HTTPException(400, "draft_id の形が違う")
    if _busy(sid):
        return JSONResponse({"error": "busy", "message": "返事待ちの送信がある。返事が来てから"}, status_code=409)
    try:
        row = await run_in_threadpool(chat.approve, sid, did, "つーちゃ（Console）")
    except chat.ChatError:
        return JSONResponse({"error": "stopped", "message": "承認できなかった（下書きが古い・もう使った など）"}, status_code=422)
    return {"ok": True, "covers_until": row.get("covers_until")}


# ---- 本線の会話：話題（プロジェクトの資料）・依頼の箱 ----

def _ok_name(x) -> bool:
    return isinstance(x, str) and bool(x) and "/" not in x and not x.startswith(".") and len(x) <= 60


def main_projects() -> list:
    """本線の会話で選べる話題（allow.json の main_projects。つーちゃが承認したハブの名前だけ）。
    "*" を入れると、13_MY_PROJECTS の下の docs のあるハブを自動で全部（main_projects_exclude の名前は除く。2026-12-17 つーちゃ）。"""
    try:
        allow = json.loads((console_state() / "allow.json").read_text(encoding="utf-8"))
        items = allow.get("main_projects", [])
        exclude = allow.get("main_projects_exclude", [])
    except (OSError, ValueError, AttributeError):
        return []
    if not isinstance(items, list):
        return []
    exclude = {x for x in exclude if isinstance(x, str)} if isinstance(exclude, list) else set()
    names = [x for x in items if _ok_name(x) and x != "*"]
    if "*" in items:
        try:
            base = chat.main_hubs_base()
            names += sorted(p.name for p in base.iterdir() if p.is_dir() and _ok_name(p.name) and (p / "docs").is_dir())
        except OSError:
            pass
    out = []
    for x in names:
        if x not in exclude and x not in out:
            out.append(x)
    return out


@app.get(PREFIX + "/api/chats/{sid}/topics")
def main_topics(sid: str):
    info = _main_session(sid)
    return [{"name": n, "current": n == info.get("topic")} for n in main_projects()]


@app.post(PREFIX + "/api/chats/{sid}/topic")
async def main_topic(sid: str, request: Request):
    bad = _write_guard(request)
    if bad:
        return bad
    _main_session(sid)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "JSON ではない")
    name = body.get("topic") if isinstance(body, dict) else None
    if name not in (None, "") and name not in main_projects():
        raise HTTPException(400, "選べない話題")
    if _busy(sid):
        return JSONResponse({"error": "busy", "message": "返事待ちの送信がある。返事が来てから"}, status_code=409)
    try:
        await run_in_threadpool(chat.set_topic, sid, name or None, "つーちゃ（Console）")
    except chat.ChatError:
        return JSONResponse({"error": "stopped", "message": "話題を替えられなかった"}, status_code=422)
    return {"ok": True, "topic": name or None}


def _handed_rows(sid: str) -> list:
    p = chat.session_dir(sid) / "handed.jsonl"
    out = []
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict):
                out.append(r)
    return out


def _handed(sid: str) -> set:
    return {(r.get("seq"), r.get("index")) for r in _handed_rows(sid)}


# 会話の中で、つーちゃが作業のるかに頼むと明示した言い方（つーちゃ本人の発言だけを見る。返事・資料は見ない）
_QUOTE_RE = re.compile(r"「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"]*\"")
_ASK_RE = re.compile(
    r"作業のるかに.{0,12}(頼|依頼|渡|お願い)"
    r"|(依頼|頼み)(して|を出して|を発行|出して|しといて|しておいて|お願い)|発行して"
    r"|て(い)?(ほしい|欲しい|くれる|くれない|ください|もらえる|もらいたい|もらおう|もらって)"   # 〜してほしい・〜してもらおう など（返事に作業の依頼案があるときだけ効く）
    r"|(実装|修正|改修|対応)(を)?(お願い|よろしく)"
    r"|(それ|これ|その案|この案)で(いこう|行こう|お願い|頼む|進めて|よろしく)|進めて")   # 依頼案への「それでいこう」（返事に作業の依頼案があるときだけ効く）
_NOT_RE = re.compile(r"相談|(頼|依頼し|直さ|実装し|改修し)(ないで|なくて)|まだ(頼|依頼|実装|直|改修)|やめて|いらない|不要")


def explicit_request(text: str) -> bool:
    """つーちゃ本人の発言が、作業のるかへの明示的な依頼か。引用（「」など）の中は見ない。相談・打ち消しは依頼にしない。"""
    t = _QUOTE_RE.sub("", text or "")
    return bool(_ASK_RE.search(t)) and not _NOT_RE.search(t)


def _hand_request(sid: str, seq: int, idx: int, text: str, by: str) -> str | None:
    """依頼の箱に入れて、依頼の番号（依頼-0001…）を返す。もう渡したものは None（二重に入れない）。"""
    box = console_state() / "requests.jsonl"
    fd = os.open(box, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if (seq, idx) in _handed(sid):
            return None
        n = sum(1 for line in Path(box).read_text(encoding="utf-8").splitlines() if line.strip())
        no = f"依頼-{n + 1:04d}"
        row = {"no": no, "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "sid": sid, "seq": seq, "index": idx,
               "text": text, "by": by, "status": "渡した"}
        line = json.dumps(row, ensure_ascii=False) + "\n"
        os.lseek(fd, 0, os.SEEK_END)
        os.write(fd, line.encode("utf-8"))
        hfd = os.open(chat.session_dir(sid) / "handed.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(hfd, "a", encoding="utf-8") as f:
            f.write(line)
        os.chmod(box, 0o600)
        return no
    finally:
        os.close(fd)


@app.post(PREFIX + "/api/chats/{sid}/requests")
async def main_request(sid: str, request: Request):
    """本線のるかが書いた「作業の依頼案」を、つーちゃが作業のるかに渡す（依頼の箱 requests.jsonl に入れる）。"""
    bad = _write_guard(request)
    if bad:
        return bad
    _main_session(sid)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "JSON ではない")
    seq, idx = (body.get("seq"), body.get("index")) if isinstance(body, dict) else (None, None)
    if not isinstance(seq, int) or not isinstance(idx, int) or idx < 0:
        raise HTTPException(400, "形が違う")
    props = [p for p in _proposals(chat.session_dir(sid) / "proposals.jsonl") if p.get("seq") == seq]
    if idx >= len(props) or props[idx].get("kind") != "作業の依頼案":
        raise HTTPException(404)
    if (seq, idx) in _handed(sid):
        return {"ok": True, "already": True}
    no = _hand_request(sid, seq, idx, props[idx].get("text", ""), "つーちゃ（Console）")
    return {"ok": True, "no": no}


# ---- 本線の会話：記憶（候補を見る・承認する・捨てる・訂正する・取り消す）。正式にするのは人だけ ----

MEM_ID_RE = re.compile(r"^m-[a-z0-9-]{1,40}$")
CAND_ID_RE = re.compile(r"^c-[0-9a-f]{8}$")


def _main_store(sid: str) -> Path:
    info = _main_session(sid)
    st = info.get("memory_store")
    if not st or chat.real_store(Path(st)) is None:
        raise HTTPException(404)
    return Path(st)


def _cand_view(c: dict) -> dict:
    keep = ("cid", "time", "by", "kind", "statement", "scene", "action", "why", "check", "when", "notes", "requested")
    out = {k: c.get(k) for k in keep if c.get(k) is not None}
    out["source"] = (c.get("source") or {}).get("ref")
    return out


@app.get(PREFIX + "/api/chats/{sid}/memory")
def main_memory(sid: str):
    store = _main_store(sid)
    try:
        recs = rmemory.load(store)
        cands = rmemory.candidates(store)
    except rmemory.MemoryError:
        raise HTTPException(500, "記憶の置き場が読めない")
    active = [{"id": r["id"], "rev": r["rev"], "kind": r["kind"], "statement": r["statement"],
               "sensitivity": r["sensitivity"], "when": r.get("when"), "scene": r.get("scene"), "action": r.get("action"),
               "why": r.get("why"), "confirmed_at": r.get("confirmed_at")} for r in recs if r.get("status") == "active"]
    return {"candidates": [_cand_view(c) for c in cands], "memories": active}


async def _mem_body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "JSON ではない")
    if not isinstance(body, dict):
        raise HTTPException(400, "形が違う")
    return body


@app.post(PREFIX + "/api/chats/{sid}/memory/promote")
async def main_memory_promote(sid: str, request: Request):
    bad = _write_guard(request)
    if bad:
        return bad
    store = _main_store(sid)
    body = await _mem_body(request)
    cid, sens = body.get("cid"), body.get("sensitivity")
    if not isinstance(cid, str) or not CAND_ID_RE.fullmatch(cid) or sens not in MAIN_LABELS:
        raise HTTPException(400, "候補の id か機密度（S0・S1）が違う")
    try:
        c = next((x for x in rmemory.candidates(store) if x.get("cid") == cid), None)
        if c is None:
            raise HTTPException(404)
        rule = c.get("kind") == "rule" or bool(c.get("requested"))
        as_kind = "rule" if body.get("as_rule") is True and rule else None
        rec = await run_in_threadpool(rmemory.promote, store, cid, "つーちゃ（Console）", sens, as_kind, as_kind == "rule")
    except rmemory.MemoryError:
        return JSONResponse({"error": "stopped", "message": "正式にできなかった（形が足りない など）"}, status_code=422)
    return {"ok": True, "id": rec["id"]}


@app.post(PREFIX + "/api/chats/{sid}/memory/discard")
async def main_memory_discard(sid: str, request: Request):
    bad = _write_guard(request)
    if bad:
        return bad
    store = _main_store(sid)
    body = await _mem_body(request)
    cid = body.get("cid")
    if not isinstance(cid, str) or not CAND_ID_RE.fullmatch(cid):
        raise HTTPException(400, "候補の id が違う")
    try:
        await run_in_threadpool(rmemory.discard, store, cid, "つーちゃ（Console）", str(body.get("reason") or "")[:200])
    except rmemory.MemoryError:
        raise HTTPException(404)
    return {"ok": True}


@app.post(PREFIX + "/api/chats/{sid}/memory/correct")
async def main_memory_correct(sid: str, request: Request):
    bad = _write_guard(request)
    if bad:
        return bad
    store = _main_store(sid)
    body = await _mem_body(request)
    mid, text = body.get("id"), body.get("statement")
    if not isinstance(mid, str) or not MEM_ID_RE.fullmatch(mid) or not isinstance(text, str) or not text.strip() or len(text) > 1000:
        raise HTTPException(400, "記憶の id か内容が違う")
    try:
        rec = await run_in_threadpool(rmemory.correct, store, mid, {"statement": text.strip()}, "つーちゃ（Console）",
                                      "Console で訂正", {"type": "console", "ref": f"{sid}#訂正"})
    except rmemory.MemoryError:
        return JSONResponse({"error": "stopped", "message": "訂正できなかった"}, status_code=422)
    return {"ok": True, "rev": rec["rev"]}


@app.post(PREFIX + "/api/chats/{sid}/memory/retract")
async def main_memory_retract(sid: str, request: Request):
    bad = _write_guard(request)
    if bad:
        return bad
    store = _main_store(sid)
    body = await _mem_body(request)
    mid = body.get("id")
    if not isinstance(mid, str) or not MEM_ID_RE.fullmatch(mid):
        raise HTTPException(400, "記憶の id が違う")
    try:
        await run_in_threadpool(rmemory.retract, store, mid, "つーちゃ（Console）", str(body.get("reason") or "Console で取り消し")[:200])
    except rmemory.MemoryError:
        return JSONResponse({"error": "stopped", "message": "取り消せなかった"}, status_code=422)
    return {"ok": True}


@app.post(PREFIX + "/api/chats/{sid}/say")
async def say(sid: str, request: Request):
    if request.headers.get("x-ruka-console") != "1" or not _origin_ok(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    check_id("chats", sid)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "JSON ではない")
    text = body.get("text") if isinstance(body, dict) else None
    key = body.get("key") if isinstance(body, dict) else None
    if not (isinstance(text, str) and text.strip() and len(text) <= MAX_SAY_CHARS):
        raise HTTPException(400, f"text が空か長すぎる（{MAX_SAY_CHARS} 字まで）")
    if not (isinstance(key, str) and KEY_RE.fullmatch(key)):
        raise HTTPException(400, "key の形が違う")
    if isinstance(body, dict) and "target" in body:                                      # 送り先は会話の session.json のものだけ（差し替えを受け付けない）
        raise HTTPException(400, "target は受け付けない")
    return await run_in_threadpool(_say_once, sid, text, key)


@app.get(PREFIX + "/api/chats/{sid}/say/{key}")
def say_status(sid: str, key: str):
    """送信の状態の照会。台帳を読むだけ（モデルは呼ばない・何も書かない）。"""
    check_id("chats", sid)
    if not KEY_RE.fullmatch(key):
        raise HTTPException(400, "key の形が違う")
    try:
        chat.load_session(sid)
    except (chat.ChatError, OSError, ValueError):
        return JSONResponse({"status": "会話なし", "message": "この会話は無い"}, status_code=404)
    try:
        fd = os.open(_keys_path(sid), os.O_RDONLY)
    except FileNotFoundError:
        return JSONResponse({"status": "なし", "message": NO_RECORD_MSG}, status_code=404)
    except OSError:
        return _ledger_unknown()                             # 読めない：呼んだかどうか分からない
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        try:
            rows = _key_rows(fd)
        except (LedgerBroken, OSError):
            return _ledger_unknown()
    finally:
        os.close(fd)
    mine = [r for r in rows if r.get("key") == key]
    if not mine:
        return JSONResponse({"status": "なし", "message": NO_RECORD_MSG}, status_code=404)
    last = mine[-1]
    if last.get("status") == "受付" and time.time() - float(last.get("time") or 0) > PENDING_SECONDS:
        last = {**last, "status": "不明"}                    # 照会では台帳に書かない（POST のときに書く）
    return _result(sid, last)


def _say_once(sid: str, text: str, key: str):
    try:
        info = chat.load_session(sid)
    except (chat.ChatError, OSError, ValueError):
        raise HTTPException(404)
    if info.get("kind") == "main" and info.get("topic") and info["topic"] not in main_projects():
        raise HTTPException(403, "この話題は今は選べない（承認の一覧から外れた）")
    if not info.get("project") and info.get("trial") != "R1" and info.get("kind") != "main":
        raise HTTPException(403, "project の無い会話には書けない（R1 の試験の会話と本線の会話だけは例外）")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    name = info["target"]
    try:
        fd = _open_keys(sid)
    except OSError:
        return _ledger_unknown()
    inflight = -1
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            rows = _key_rows(fd)
        except (LedgerBroken, OSError):
            return _ledger_unknown()                          # 送らずに止める
        mine = [r for r in rows if r.get("key") == key]
        if mine:
            if any(r.get("sha256") != digest or ("target" in r and r["target"] != name) for r in mine):
                raise HTTPException(409, "同じキーで違う本文・送り先は送れない")
            last = mine[-1]
            if last.get("status") == "受付" and time.time() - float(last.get("time") or 0) > PENDING_SECONDS:
                last = {**last, "status": "不明"}
                try:
                    _append_key_row(fd, {**last, "time": time.time()})     # 状態が変わったときだけ足す
                except OSError:
                    return _ledger_unknown()
            return _result(sid, last)
        try:                                                   # 同じ会話の別の送信が処理中なら、受付を残さずに断る（モデルを呼ばない）
            inflight = os.open(chat.session_dir(sid) / "say.inflight.lock", os.O_RDWR | os.O_CREAT, 0o600)
            os.fchmod(inflight, 0o600)
            fcntl.flock(inflight, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(inflight)
            inflight = -1
            return JSONResponse({"status": "処理中あり", "message": BUSY_MSG}, status_code=409)
        except OSError:
            if inflight >= 0:
                os.close(inflight)
                inflight = -1
            return _ledger_unknown()
        try:
            _append_key_row(fd, {"key": key, "sha256": digest, "target": name, "status": "受付", "seq": None,
                                 "time": time.time()})
        except OSError:
            os.close(inflight)
            inflight = -1
            return _ledger_unknown()                           # 受付が残せない＝呼ばない（ただし残ったかも確かめられないので「不明」）
    finally:
        os.close(fd)                                          # 台帳の鍵は外す（処理中の鍵は inflight が持つ）
    try:
        return _call_model(sid, text, key, digest, name)
    finally:
        os.close(inflight)                                    # モデルの呼び出しが終わるまで持つ


def _call_model(sid: str, text: str, key: str, digest: str, name: str):
    base = {"key": key, "sha256": digest, "target": name}
    try:
        policy = context.load_policy()
        tgt = policy["targets"].get(name)
        send = bool(tgt) and not chat._is_mock(tgt)           # 送り先が mock 以外なら True（policy の関所が最後の門）
        reply = chat.say(sid, text, send=send)
    except chat.ChatError as e:                               # 送る前に止めた（モデルは呼んでいない）
        msg = STOP_REASONS.get(getattr(e, "kind", ""), STOP_OTHER)
        _record(sid, {**base, "status": "失敗", "seq": None, "message": msg, "detail": _safe_detail(e)})
        return JSONResponse({"status": "失敗", "message": msg}, status_code=422)
    except Exception as e:                                    # noqa: BLE001  呼んだあとの失敗・想定外。成否が分からない。再試行しない
        _record(sid, {**base, "status": "不明", "seq": None, "detail": _safe_detail(e)})
        return _unknown()
    _record(sid, {**base, "status": "完了", "seq": reply["seq"]})
    handed = []
    try:
        kind = chat.load_session(sid).get("kind")
    except (chat.ChatError, OSError, ValueError):
        kind = None
    if kind == "main" and explicit_request(text):   # つーちゃ本人の発言で明示的に頼んだときだけ（返事・資料だけでは渡さない）
        props = [p for p in _proposals(chat.session_dir(sid) / "proposals.jsonl") if p.get("seq") == reply["seq"]]
        for i, p in enumerate(props):
            if p.get("kind") == "作業の依頼案":
                no = _hand_request(sid, reply["seq"], i, p.get("text", ""), "つーちゃ（会話で依頼）")
                if no:
                    handed.append(no)
    res = _result(sid, {"status": "完了", "seq": reply["seq"]})
    if handed and res.status_code == 200:
        body = json.loads(res.body)
        body["handed"] = handed
        return JSONResponse(body)
    return res
