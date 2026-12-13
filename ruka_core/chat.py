"""るかとの会話を、モデルを手で切り替えながら続ける（モックだけ）。LLM もネットワークも呼ばない。

置き場：<RUKA_CHAT_STATE か ~/.local/state/ruka-chat>/<session_id>/
  session.json    … 会話の情報（役・格・記憶・人格の sha256・文脈の上限・いまの送り先）
  messages.jsonl  … 正本。1 行 1 発言。ここにだけ追記する
  transcript.md   … 人が読む用。messages.jsonl から毎回作り直す（読み戻さない）

モデルを替えても、履歴は messages.jsonl から取るので、そのまま続きになる（手で切り替えるだけ。自動では替えない）。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from . import adapters, context
from .evalcli import NOT_SAVED, RUN_ID_RE, private_dir, write_private

USER = "つーちゃ"
BOT = "るか"
DEFAULT_MAX_CONTEXT = 8000
PACK = "eval"        # 作り物の記憶だけ。本物の記憶を入れる口はこの版には無い


class ChatError(Exception):
    """止めた（送らない・書かない）。"""


def state_dir() -> Path:
    return Path(os.environ.get("RUKA_CHAT_STATE") or Path.home() / ".local/state/ruka-chat")


def session_dir(session_id: str) -> Path:
    if not RUN_ID_RE.fullmatch(session_id):
        raise ChatError("session_id は英数字・-・_ だけ（64 字まで、頭は英数字）")
    return state_dir() / session_id


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _write_json(path: Path, data: dict) -> None:
    """session.json は更新するので、作り直して置き換える（0600）。"""
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    write_private(tmp, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, path)


def _target(policy: dict, name: str) -> dict:
    if name not in policy["targets"]:
        raise ChatError(f"送り先 {name} は policy.json に無い（{sorted(policy['targets'])}）")
    return policy["targets"][name]


def load_session(session_id: str) -> dict:
    p = session_dir(session_id) / "session.json"
    if not p.exists():
        raise ChatError(f"会話 {session_id} は無い")
    return json.loads(p.read_text(encoding="utf-8"))


def read_messages(session_id: str) -> list[dict]:
    p = session_dir(session_id) / "messages.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def new_session(session_id: str, role: str = "work", target: str = "mock", tier: str = "T2",
                max_context: int = DEFAULT_MAX_CONTEXT, root: Path = context.ROOT) -> dict:
    d = session_dir(session_id)
    policy = context.load_policy(root)
    _target(policy, target)
    if d.exists():
        raise ChatError(f"会話 {session_id} はもうある（使い回さない）")
    try:
        ctx = context.build(role, tier, PACK, root=root, policy=policy)
    except (context.GateError, ValueError) as e:
        raise ChatError(f"組み立てで止めた：{e}")
    private_dir(state_dir())
    private_dir(d)
    info = {"session_id": session_id, "created": _now(), "role": role, "tier": tier, "pack": PACK,
            "persona_sha256": ctx.sha, "max_context_chars": max_context, "target": target}
    _write_json(d / "session.json", info)
    write_private(d / "messages.jsonl", "")
    _render(session_id, info, [])
    return info


def switch(session_id: str, target: str, root: Path = context.ROOT) -> dict:
    info = load_session(session_id)
    _target(context.load_policy(root), target)
    info["target"] = target
    _write_json(session_dir(session_id) / "session.json", info)
    return info


def render_history(messages: list[dict]) -> str:
    return "\n".join(f"{m['speaker']}: {m['text']}" for m in messages)


def _render(session_id: str, info: dict, messages: list[dict]) -> None:
    """transcript.md を messages.jsonl から作り直す（人が読む用。読み戻さない）。"""
    lines = [f"# 会話 {session_id}", "",
             f"役 {info['role']}／格 {info['tier']}／記憶 {info['pack']}（作り物）", ""]
    for m in messages:
        who = m["speaker"] if m["speaker"] == USER else f"{m['speaker']}（{m['model']}）"
        lines += [f"## {m['seq']} {who} {m['time']}", "", m["text"], ""]
    d = session_dir(session_id)
    tmp = d / "transcript.md.tmp"
    tmp.unlink(missing_ok=True)
    write_private(tmp, "\n".join(lines))
    os.replace(tmp, d / "transcript.md")


def say(session_id: str, text: str, target: str | None = None, send: bool = False,
        root: Path = context.ROOT) -> dict:
    """1 発言を送って返事をもらい、両方を記録する。止めたら ChatError（何も書かない）。"""
    info = load_session(session_id)
    policy = context.load_policy(root)
    name = target or info["target"]
    tgt = _target(policy, name)
    try:
        adapters.check_send(name, tgt, send, policy)          # 送る前の関所（本物は承認が要る）
    except adapters.NotApproved as e:
        raise ChatError(str(e))
    try:
        ctx = context.build(info["role"], tgt.get("tier", info["tier"]), PACK, root=root, policy=policy)
    except (context.GateError, ValueError) as e:
        raise ChatError(f"組み立てで止めた：{e}")
    system = ctx.body

    history = read_messages(session_id)
    new_line = f"{USER}: {text}"
    budget = info["max_context_chars"] - len(system)
    if len(new_line) > budget:
        raise ChatError("今回の発言だけで文脈の上限を超える。短くする")
    start = 0                                                   # 古いほうから外す（messages.jsonl は触らない）
    while start < len(history) and len(render_history(history[start:]) + "\n" + new_line) > budget:
        start += 1
    user = "\n".join(filter(None, [render_history(history[start:]), new_line]))
    hits = context.scan_secrets(user)
    if hits:
        raise ChatError("秘密の値らしい並びがある（" + "・".join(hits) + "）。送らない・記録しない")

    reply = adapters.make_adapter(tgt, policy).ask(system, user)

    seq = len(history) + 1
    common = {"target": name, "context_sha": ctx.sha}
    u = {"seq": seq, "time": _now(), "speaker": USER, "model": "", "route": "", "in_tokens": None,
         "out_tokens": None, "chars": len(text), **common, "text": text}
    reply_text = reply.text
    if context.scan_secrets(reply_text):
        reply_text = NOT_SAVED                                  # 秘密らしい答えは原文を残さない
    r = {"seq": seq + 1, "time": _now(), "speaker": BOT, "model": reply.model or tgt.get("model", name),
         "route": tgt.get("route", ""), "in_tokens": reply.in_tokens, "out_tokens": reply.out_tokens,
         "chars": len(reply_text), **common, "dropped": start, "text": reply_text}
    path = session_dir(session_id) / "messages.jsonl"
    with open(path, "a", encoding="utf-8") as f:
        for m in (u, r):
            f.write(json.dumps(m, ensure_ascii=False) + "\n")
    if name != info["target"]:
        info["target"] = name
        _write_json(session_dir(session_id) / "session.json", info)
    _render(session_id, info, history + [u, r])
    return r
