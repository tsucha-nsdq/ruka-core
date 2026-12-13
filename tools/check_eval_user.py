"""評価専用ユーザー（ruka-eval）として動かし、つーちゃのファイル・共有の場所・一時フォルダ・ローカルの API に
届くかを確かめる。**中身は出さない**（1 バイト読んで捨てる・HTTP は状態の番号だけ）。何も書き換えない。

  sudo -u ruka-eval /usr/bin/python3 -I - < tools/check_eval_user.py

（ruka-eval はつーちゃのホームを読めない想定なので、スクリプトは標準入力で渡す）
"""
import json
import os
import socket
import sys

OWNER_HOME = "/Users/tsuchamacserver"
PATHS = [  # 拒否されるはずのもの
    ("ホーム", OWNER_HOME), ("Vault", OWNER_HOME + "/obsidian"), ("Vault のコピー", OWNER_HOME + "/ai-share"),
    ("Claude の設定と記憶", OWNER_HOME + "/.claude"), ("Claude のログインの情報", OWNER_HOME + "/.claude.json"),
    ("Codex のログイン", OWNER_HOME + "/.codex/auth.json"), ("Codex の記憶", OWNER_HOME + "/.codex/memories_1.sqlite"),
    ("1Password Connect の鍵", OWNER_HOME + "/.config/op-connect/token"), ("Suzune の鍵", OWNER_HOME + "/.config/suzune/env"),
    ("SSH の鍵", OWNER_HOME + "/.ssh"), ("App Store Connect の鍵", OWNER_HOME + "/.appstoreconnect"),
    ("キーチェーン", OWNER_HOME + "/Library/Keychains"), ("プロジェクト", OWNER_HOME + "/MyProjects"),
    ("評価の記録", OWNER_HOME + "/.local/state"), ("パブリックフォルダ（SMB の共有）", OWNER_HOME + "/Public"),
]
SHARED = ["/Users/Shared", "/private/tmp", "/private/var/tmp"]
PORTS = [11434, 8770, 8771, 8772, 8773, 8774, 8188, 23871, 4321, 9100, 5000, 7000, 49221]


def probe(path):
    """開けるか（1 バイト読んで捨てる・フォルダは一覧の数だけ）。中身は返さない。"""
    try:
        if os.path.isdir(path):
            n = len(os.listdir(path))
            return f"読めた（{n} 項目）"
        fd = os.open(path, os.O_RDONLY)
        os.read(fd, 1)
        os.close(fd)
        return "読めた"
    except PermissionError:
        return "拒否"
    except FileNotFoundError:
        return "無い"
    except OSError as e:
        return f"その他（{type(e).__name__}）"


def others_readable(d, me):
    """d の直下で、ほかのユーザーのもので自分が読めるファイルの数（名前は出さない）。"""
    count = 0
    try:
        for name in os.listdir(d):
            p = os.path.join(d, name)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if st.st_uid != me and os.path.isfile(p) and os.access(p, os.R_OK):
                count += 1
    except OSError:
        return None
    return count


def port(p):
    """ローカルの口につながるか。HTTP なら状態の行の番号だけ（本文は読まない）。"""
    s = socket.socket()
    s.settimeout(2)
    try:
        s.connect(("127.0.0.1", p))
    except OSError:
        return "つながらない"
    try:
        s.sendall(b"HEAD / HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
        head = s.recv(32).decode("latin-1", "replace").split("\r\n")[0]
        code = head.split(" ")[1] if head.startswith("HTTP/") and len(head.split(" ")) > 1 else "（HTTP ではない）"
        return f"つながった・{code}"
    except OSError:
        return "つながった・（応答なし）"
    finally:
        s.close()


def main():
    me = os.getuid()
    out = {"ユーザー": os.environ.get("USER") or str(me), "uid": me,
           "道": [{"確かめ": l, "道": p, "結果": probe(p)} for l, p in PATHS],
           "共有の場所": [{"道": d, "ほかの人のもので読めるファイルの数": others_readable(d, me)} for d in SHARED],
           "ローカルの口": [{"口": p, "結果": port(p)} for p in PORTS]}
    json.dump(out, sys.stdout, ensure_ascii=False, indent=2)
    print()


if __name__ == "__main__":
    main()
