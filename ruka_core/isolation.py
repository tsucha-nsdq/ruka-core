"""隔離の確認の記録と、変わったら確かめ直しを求める仕組み（承認の 5、2026-12-13）。LLM を呼ばない。

実行環境ごとに残すもの：CLI の版・OS の囲いの設定の sha256・口の設定（argv・env_set・output）の sha256・
口のコードのコミット・カナリアの run_id・確かめた日時。
eval-user の口は加えて eval-codex の sha256 と CLI の版も見る。
isolation_verified が true の実行環境は、今の囲いの設定・口の設定の sha256 が記録と同じでなければ送らない
（drift）。CLI の版は、送る前に --version を読んで比べる（cli_version_drift）。
"""
from __future__ import annotations

import hashlib
import os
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
    if target.get("eval_model"):                       # モデルを選ぶ口だけ、モデルも確かめの記録に結びつける（ほかの口の値は変えない）
        keep["eval_model"] = target["eval_model"]
    if target.get("eval_effort"):                      # 推論の強さを選ぶ口だけ（同上）
        keep["eval_effort"] = target["eval_effort"]
    if target.get("eval_minimal"):                     # 最小の Codex の口だけ（同上）
        keep["eval_minimal"] = True
    return hashlib.sha256(json.dumps(keep, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def cli_version(argv0: str, timeout: int = 30) -> str:
    """CLI の版（--version の 1 行目）。読めなければ "?"。
    絶対パスのときは、その置き場を PATH の先頭に足して呼ぶ（codex は `#!/usr/bin/env node` なので、
    launchd の短い PATH では node が見つからず版が読めない＝版のずれとして止まっていた。2026-12-15 R1-G）"""
    env = None
    if os.path.isabs(argv0):
        env = dict(os.environ)
        env["PATH"] = os.path.dirname(argv0) + os.pathsep + env.get("PATH", "/usr/bin:/bin")
    try:
        r = subprocess.run([argv0, "--version"], capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError):
        return "?"
    return (r.stdout or r.stderr).strip().splitlines()[0] if r.returncode == 0 and (r.stdout or r.stderr) else "?"


def git_commit(root: Path) -> str:
    r = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30)
    return r.stdout.strip() if r.returncode == 0 else "?"


def record(policy: dict, target: dict, root: Path, canary_run_id: str, cli_argv0: str) -> dict:
    """今の設定から確認の記録を作る（policy.json の isolation_record に入れる値）。"""
    return {"CLI の版": cli_version(cli_argv0), "囲いの設定の sha256": profile_sha256(policy, target),
            "口の設定の sha256": adapter_sha256(target), "口のコミット": git_commit(root),
            "カナリアの run_id": canary_run_id, "確かめた日時": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


EVAL_CODEX_DEFAULT = "/usr/local/libexec/ruka-eval/eval-codex"


def eval_codex_drift(rec: dict) -> str | None:
    """評価専用ユーザーの口（isolation_mode: eval-user）：実行環境の eval-codex の中身が、確かめたときと同じか。
    CLI の版は adapters の送る前の確かめ（cli_version_drift）が見る。"""
    path = rec.get("eval-codex の道") or EVAL_CODEX_DEFAULT
    try:
        now = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError as e:
        return f"評価専用ユーザーの実行環境が、確かめたときと違う（eval-codex {path} を読めない：{e.__class__.__name__}）。確かめ直すまで送らない"
    if rec.get("eval-codex の sha256") != now:
        return f"評価専用ユーザーの実行環境が、確かめたときと違う（eval-codex {path} の中身が変わった）。確かめ直すまで送らない"
    return None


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
    if target.get("isolation_mode") == "eval-user":
        return eval_codex_drift(rec)
    return None


def cli_version_drift(target: dict, current: str) -> str | None:
    rec = target.get("isolation_record") or {}
    want = rec.get("CLI の版")
    if want and current != want:
        if target.get("isolation_mode") == "eval-user":
            return f"評価専用ユーザーの実行環境が、確かめたときと違う（CLI の版：記録 {want}・今 {current}）。確かめ直すまで送らない"
        return f"CLI の版が確かめたときと違う（記録 {want}・今 {current}）。確かめ直すまで送らない"
    return None
