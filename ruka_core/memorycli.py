"""ruka-memory の入口。使い方は ruka-memory --help。段 0 は作り物の記憶だけ（置き場に FICTIONAL の印が要る）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import context, memory
from .chat import FICTIONAL_MARK


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ruka-memory", description="るかの記憶（C2 段 0）を見る・上げる・直す。モデルは使わない。",
                                 allow_abbrev=False)
    ap.add_argument("--store", required=True, help="記憶の置き場（段 0 は作り物だけ）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="作り物の置き場を作る（FICTIONAL の印を置く）")
    sub.add_parser("check", help="形・出典・期限を確かめる")
    sub.add_parser("list", help="正式な記憶の一覧")
    sub.add_parser("candidates", help="候補の一覧")
    p = sub.add_parser("promote", help="人が候補を正式にする", allow_abbrev=False)
    p.add_argument("cid")
    p.add_argument("--by", required=True)
    p.add_argument("--sensitivity", default="S1", choices=context.SENSITIVITIES)
    p.add_argument("--as", dest="as_kind", choices=memory.KINDS)
    p.add_argument("--confirm-rule", action="store_true", help="約束にするのは人が確かめたときだけ")
    p.add_argument("--critical", action="store_true", help="渡せない送り先では、この場面の操作を保留する")
    p.add_argument("--valid-until")
    c = sub.add_parser("correct", help="直す（版を上げる・古い版は残す）", allow_abbrev=False)
    c.add_argument("id")
    c.add_argument("--statement")
    c.add_argument("--action")
    c.add_argument("--by", required=True)
    c.add_argument("--reason", required=True)
    c.add_argument("--source", required=True, help="出典（どの会話の何番・どの資料）")
    r = sub.add_parser("retract", help="取り消す（消さない）")
    r.add_argument("id")
    r.add_argument("--by", required=True)
    r.add_argument("--reason", required=True)
    h = sub.add_parser("history", help="古い版を見る")
    h.add_argument("id")
    s = sub.add_parser("select", help="この発言・この格なら何を渡すか（送らない）")
    s.add_argument("text")
    s.add_argument("--tier", default="T2")
    a = ap.parse_args(argv)
    store = Path(a.store)
    try:
        if a.cmd == "init":
            store.mkdir(parents=True, exist_ok=True)
            (store / FICTIONAL_MARK).write_text("作り物の記憶の置き場（段 0）。本物の記憶を入れない\n", encoding="utf-8")
            print(f"作った：{store}")
            return 0
        if not (store / FICTIONAL_MARK).is_file():
            raise memory.MemoryError(f"{FICTIONAL_MARK} の印が無い。段 0 は作り物の記憶だけ")
        if a.cmd == "check":
            recs = memory.load(store)
            print(f"正式 {len(recs)} 件・候補 {len(memory.candidates(store))} 件・形の誤り 0")
        elif a.cmd == "list":
            for x in memory.load(store):
                print(f"{x['id']} 版{x['rev']} {x['status']} {memory.KIND_LABEL[x['kind']]} {x['sensitivity']}：{x['statement']}")
        elif a.cmd == "candidates":
            for x in memory.candidates(store):
                note = f"（{'・'.join(x['notes'])}）" if x["notes"] else ""
                print(f"{x['cid']} {memory.KIND_LABEL[x['kind']]} 出典 {x['source']['ref']} by {x['by']}：{x['statement']}{note}")
        elif a.cmd == "promote":
            x = memory.promote(store, a.cid, a.by, a.sensitivity, a.as_kind, a.confirm_rule, a.critical,
                               valid_until=a.valid_until)
            print(f"正式にした：{x['id']}（{memory.KIND_LABEL[x['kind']]}）")
        elif a.cmd == "correct":
            ch = {k: v for k, v in (("statement", a.statement), ("action", a.action)) if v}
            x = memory.correct(store, a.id, ch, a.by, a.reason, {"type": "human", "ref": a.source})
            print(f"直した：{x['id']} 版{x['rev']}")
        elif a.cmd == "retract":
            memory.retract(store, a.id, a.by, a.reason)
            print(f"取り消した：{a.id}")
        elif a.cmd == "history":
            for x in memory.history(store, a.id):
                print(f"版{x['rev']}：{x['statement']}")
        elif a.cmd == "select":
            sel = memory.select(store, a.tier, a.text, context.load_policy())
            print(json.dumps(sel.trace(), ensure_ascii=False, indent=2))
    except memory.MemoryError as e:
        print(f"ruka-memory: {e}", file=sys.stderr)
        return 1
    return 0
