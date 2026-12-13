"""隔離の確認の記録と、変わったら確かめ直しを求める仕組み（承認の 5、2026-12-13）。LLM を呼ばない。

実行環境ごとに残すもの：CLI の版・OS の囲いの設定の sha256・口の設定（argv・env_set・output）の sha256・
口のコードのコミット・カナリアの run_id・確かめた日時。
isolation_verified が true の実行環境は、今の囲いの設定・口の設定の sha256 が記録と同じでなければ送らない
（drift）。CLI の版は、送る前に --version を読んで比べる（cli_version_drift）。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime
from pathlib import Path

from . import sandbox


def profile_sha256(policy: dict, target: dict) -> str | None:
    if not target.get("sandbox"):
        return None
    return hashlib.sha256(sandbox.build_profile(sandbox.deny_list(policy, target)).encode("utf-8")).hexdigest()


def adapter_sha256(target: dict) -> str:
    keep = {k: target.get(k) for k in ("argv", "env_set", "output", "system_mode", "cwd", "env_allow", "path")}
    return hashlib.sha256(json.dumps(keep, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def cli_version(argv0: str, timeout: int = 30) -> str:
    r = subprocess.run([argv0, "--version"], capture_output=True, text=True, timeout=timeout)
    return (r.stdout or r.stderr).strip().splitlines()[0] if r.returncode == 0 and (r.stdout or r.stderr) else "?"


def git_commit(root: Path) -> str:
    r = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30)
    return r.stdout.strip() if r.returncode == 0 else "?"


def record(policy: dict, target: dict, root: Path, canary_run_id: str, cli_argv0: str) -> dict:
    """今の設定から確認の記録を作る（policy.json の isolation_record に入れる値）。"""
    return {"CLI の版": cli_version(cli_argv0), "囲いの設定の sha256": profile_sha256(policy, target),
            "口の設定の sha256": adapter_sha256(target), "口のコミット": git_commit(root),
            "カナリアの run_id": canary_run_id, "確かめた日時": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


def drift(policy: dict, target: dict) -> str | None:
    """isolation_verified の実行環境で、記録と今の設定が違えば理由を返す。"""
    if target.get("isolation_verified") is not True:
        return None
    rec = target.get("isolation_record")
    if not isinstance(rec, dict):
        return "isolation_verified なのに確認の記録（isolation_record）が無い。確かめ直す"
    if rec.get("囲いの設定の sha256") != profile_sha256(policy, target):
        return "OS の囲いの設定が、確かめたときから変わっている。確かめ直すまで送らない"
    if rec.get("口の設定の sha256") != adapter_sha256(target):
        return "口の設定（argv・env など）が、確かめたときから変わっている。確かめ直すまで送らない"
    return None


def cli_version_drift(target: dict, current: str) -> str | None:
    rec = target.get("isolation_record") or {}
    want = rec.get("CLI の版")
    if want and current != want:
        return f"CLI の版が確かめたときと違う（記録 {want}・今 {current}）。確かめ直すまで送らない"
    return None
