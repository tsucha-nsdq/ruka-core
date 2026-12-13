"""ruka-chat の入口。使い方は ruka-chat --help。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import chat
from .context import ROLES


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ruka-chat", description="るかとの会話を、モデルを手で替えながら続ける（モックだけ）。")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new", help="会話を作る")
    n.add_argument("session_id")
    n.add_argument("--role", choices=ROLES, default="work")
    n.add_argument("--target", default="mock")
    n.add_argument("--tier", default="T2")
    s = sub.add_parser("say", help="1 発言を送る")
    s.add_argument("session_id")
    s.add_argument("text")
    s.add_argument("--target", help="この発言から送り先を替える")
    s.add_argument("--send", action="store_true", help="本物のモデルに送る許可（モックには要らない）")
    w = sub.add_parser("switch", help="次の発言からの送り先を替える")
    w.add_argument("session_id")
    w.add_argument("target")
    m = sub.add_parser("summarize", help="古い発言を要約にまとめる（自動では作らない）")
    m.add_argument("session_id")
    m.add_argument("--target", help="要約を作らせる送り先（既定は今の送り先）")
    m.add_argument("--send", action="store_true", help="本物のモデルに送る許可（モックには要らない）")
    m.add_argument("--keep", type=int, default=4, help="要約に含めない直近の発言の数")
    m.add_argument("--text-file", help="人が書いた要約のファイル（モデルは呼ばない）")
    h = sub.add_parser("show", help="会話の記録を見る")
    h.add_argument("session_id")
    a = ap.parse_args(argv)

    try:
        if a.cmd == "new":
            info = chat.new_session(a.session_id, a.role, a.target, a.tier)
            print(f"会話 {a.session_id} を作った（送り先 {info['target']}）")
        elif a.cmd == "say":
            r = chat.say(a.session_id, a.text, a.target, a.send)
            note = f"（古い {r['dropped']} 件は外して送った）\n" if r["dropped"] else ""
            print(f"{note}{r['speaker']}（{r['model']}）: {r['text']}")
        elif a.cmd == "summarize":
            text = None
            if a.text_file:
                try:
                    text = Path(a.text_file).read_text(encoding="utf-8")
                except OSError as e:
                    raise chat.ChatError(f"--text-file を読めない：{e}")
            r = chat.summarize(a.session_id, a.target, a.send, a.keep, text)
            print(f"要約を足した（発言 {r['covers_until']} まで・{r['made_by']}）")
        elif a.cmd == "switch":
            chat.switch(a.session_id, a.target)
            print(f"送り先を {a.target} に替えた")
        else:
            chat.load_session(a.session_id)
            print((chat.session_dir(a.session_id) / "transcript.md").read_text(encoding="utf-8"))
    except chat.ChatError as e:
        print(f"ruka-chat: 止めた：{e}", file=sys.stderr)
        return 2
    return 0
