"""OS の囲い（macOS の sandbox-exec）。LLM を呼ばない。

**暫定の方式（2026-12-13）**：Default Allow（既定は許す）で、読んではいけない場所の読み取り・書き込みだけを拒む。
架空のデータによる今回の実証に限った方式。長い目では Default Deny（既定は拒み、要る場所だけ許す）を検討する。

- 決まりは **本当の道（realpath）** で書く。macOS の /tmp は /private/tmp の別名で、別名のままだと効かない
- symlink は、たどった先も拒む（両方の道を書く）
- 囲いは子のプロセス（CLI が動かすコマンド）にも引き継がれる（確かめは bin/ruka-canary check-os）
- これは「その CLI のプロセスが読めない」ことの確かめで、ネットワークの送信先を止めるものではない
"""
from __future__ import annotations

import os
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"


def _quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _regex_quote(s: str) -> str:
    """正規表現の特別な文字だけを逃がす（/ は逃がさない。#"…" の中は 1 本の \\ で逃がす）。"""
    out = []
    for ch in s:
        out.append("\\" + ch if ch in ".^$*+?()[]{}|\\" else ch)
    return "".join(out)


def resolve(entry: str) -> list[str]:
    """1 つの書き方を、決まりに書く道の一覧にする（~ を広げ、元の道と本当の道の両方）。"""
    p = os.path.expanduser(entry)
    if not os.path.isabs(p):
        raise ValueError(f"囲いの道は絶対の道で書く（{entry}）")
    star = p.endswith("*")
    base = p[:-1] if star else p
    paths = {os.path.normpath(base)}
    parent, name = os.path.split(os.path.normpath(base))
    real_parent = os.path.realpath(parent)
    paths.add(os.path.join(real_parent, name) if star else os.path.realpath(base))
    return sorted(("*" if star else "") + x for x in paths)


def build_profile(deny: list[str]) -> str:
    """Default Allow ＋ deny の道の読み取り・書き込みを拒む決まり。"""
    rules = []
    for entry in deny:
        for p in resolve(entry):
            if p.startswith("*"):
                rx = "^" + _regex_quote(p[1:])
                rules.append('(deny file-read* file-write* (regex #"' + rx.replace('"', '\\"') + '"))')
            else:
                rules.append(f"(deny file-read* file-write* (subpath {_quote(p)}))")
    return "\n".join(["(version 1)", "(allow default)"] + rules) + "\n"


def wrap(argv: list[str], profile_path: str) -> list[str]:
    return [SANDBOX_EXEC, "-f", str(profile_path)] + list(argv)


def deny_list(policy: dict, target: dict) -> list[str]:
    """拒む道。実行環境に sandbox.deny があればそれ、無ければ共通（policy.sandbox_deny_common）。足す分は deny_extra。"""
    sb = target.get("sandbox") or {}
    base = list(sb["deny"]) if "deny" in sb else list(policy.get("sandbox_deny_common", []))
    return base + list(sb.get("deny_extra", []))


def write_profile(path: Path, deny: list[str]) -> Path:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(build_profile(deny))
    return path
