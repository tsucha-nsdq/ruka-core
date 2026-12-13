"""端末の合言葉（Ruka Console）。標準ライブラリだけ（bin/ruka-console-device も使う）。

同じ Mac のほかのユーザーが、利用者の名前のヘッダー（Tailscale-User-Login）を偽って入るのを防ぐ。
  devices.json  [{id, name, token_sha256, created, expires_at, last_used, revoked_at}]（0600）。expires_at を過ぎた合言葉・expires_at の無い合言葉は、サーバー側で無効（延長しない。登録し直す）。合言葉そのものは保存しない
  pending.json  {"codes": [{code_sha256, name, expires}], "failures": n}（0600）。登録コードも sha256 だけ
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

CODE_TTL = 600            # 登録コードは 10 分で失効・1 回だけ
MAX_FAILURES = 5          # まちがいが 5 回に届いたら pending を全部消す
LAST_USED_EVERY = 600     # last_used は 10 分に 1 回まで更新
NAME_MAX = 40
DEVICE_DAYS_DEFAULT = 30  # 端末の合言葉の有効期間（RUKA_CONSOLE_DEVICE_DAYS で変える）


def device_days() -> int:
    try:
        n = int(os.environ.get("RUKA_CONSOLE_DEVICE_DAYS", ""))
    except ValueError:
        return DEVICE_DAYS_DEFAULT
    return n if n >= 1 else DEVICE_DAYS_DEFAULT


def state_dir() -> Path:
    return Path(os.environ.get("RUKA_CONSOLE_STATE") or Path.home() / ".local/state/ruka-console")


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _now() -> int:
    return int(time.time())


def _iso(t: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t))


def clean_name(name) -> str:
    if not isinstance(name, str):
        raise ValueError("名前は文字列")
    name = name.strip()
    if not name or len(name) > NAME_MAX or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValueError(f"名前は 1〜{NAME_MAX} 字の文字だけ")
    return name


@contextmanager
def _lock():
    d = state_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(d / "devices.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _read(name: str, default):
    try:
        v = json.loads((state_dir() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return v if isinstance(v, type(default)) else default


def _write(name: str, data) -> None:
    d = state_dir()
    fd, tmp = tempfile.mkstemp(prefix=name + ".", dir=d)        # mkstemp は 0600 で作る
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, d / name)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _pending() -> dict:
    p = _read("pending.json", {})
    codes = p.get("codes")
    fails = p.get("failures")
    return {"codes": [c for c in codes if isinstance(c, dict)] if isinstance(codes, list) else [],
            "failures": fails if isinstance(fails, int) else 0}


def _live(p: dict) -> dict:
    now = _now()
    p["codes"] = [c for c in p["codes"] if isinstance(c.get("expires"), int) and c["expires"] > now]
    return p


def _devices() -> list:
    return [d for d in _read("devices.json", []) if isinstance(d, dict)]


def add(name: str) -> str:
    """登録コードを作る。コードそのものは返すだけで、保存するのは sha256 だけ。"""
    name = clean_name(name)
    code = secrets.token_urlsafe(16)
    with _lock():
        p = _live(_pending())
        p["codes"].append({"code_sha256": _sha(code), "name": name, "expires": _now() + CODE_TTL})
        _write("pending.json", p)
    return code


def register(code, name=None):
    """登録コードを確かめ、長い合言葉を返す。だめなら None（まちがいは数え、5 回で pending を全部消す）。"""
    if not isinstance(code, str) or not code or len(code) > 200:
        code = ""
    given = None
    if name not in (None, ""):
        given = clean_name(name)
    with _lock():
        p = _live(_pending())
        h = _sha(code)
        hit = None
        for c in p["codes"]:
            if hmac.compare_digest(str(c.get("code_sha256", "")), h):
                hit = c
        if hit is None:
            p["failures"] += 1
            if p["failures"] >= MAX_FAILURES:
                p = {"codes": [], "failures": 0}
            _write("pending.json", p)
            return None
        p["codes"] = [c for c in p["codes"] if c is not hit]            # 1 回だけ
        p["failures"] = 0
        _write("pending.json", p)
        token = secrets.token_urlsafe(32)
        devs = _devices()
        now = _now()
        devs.append({"id": "d-" + secrets.token_hex(4), "name": given or hit.get("name") or "device",
                     "token_sha256": _sha(token), "created": now,
                     "expires_at": now + device_days() * 86400, "last_used": None, "revoked_at": None})
        _write("devices.json", devs)
        return token


def verify(token) -> dict | None:
    """有効な（失効していない・期限内の）合言葉か。last_used は 10 分に 1 回まで更新する。"""
    if not isinstance(token, str) or not token or len(token) > 200:
        return None
    h = _sha(token)
    found = None
    for d in _devices():
        if hmac.compare_digest(str(d.get("token_sha256", "")), h):
            found = d
    if found is None or found.get("revoked_at"):
        return None
    now = _now()
    exp = found.get("expires_at")
    if not isinstance(exp, int) or isinstance(exp, bool) or exp <= now:       # 期限切れ・期限の無い古い記録は無効
        return None
    last = found.get("last_used")
    if not isinstance(last, int) or now - last >= LAST_USED_EVERY:
        with _lock():
            devs = _devices()
            for d in devs:
                if d.get("id") == found.get("id") and not d.get("revoked_at"):
                    d["last_used"] = now
            _write("devices.json", devs)
    return found


def list_devices() -> list:
    return _devices()


def revoke(key: str) -> int:
    """名前か id で失効させる。失効させた数を返す。"""
    with _lock():
        devs = _devices()
        n = 0
        for d in devs:
            if not d.get("revoked_at") and key in (d.get("id"), d.get("name")):
                d["revoked_at"] = _now()
                n += 1
        if n:
            _write("devices.json", devs)
    return n


def revoke_all() -> int:
    with _lock():
        devs = _devices()
        n = 0
        for d in devs:
            if not d.get("revoked_at"):
                d["revoked_at"] = _now()
                n += 1
        if n:
            _write("devices.json", devs)
    return n


def fmt_time(t) -> str:
    return _iso(t) if isinstance(t, int) else "-"
