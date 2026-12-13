"""Unix ソケットを先に作って（0600）、そのまま uvicorn に渡して置き換わる（run.sh から呼ぶ）。
uvicorn の --uds は、待ち受けのあとにソケットを 0666 に変えてしまうので、自分で作って --fd で渡す。

  python bind_uds.py <ソケットの道> <uvicorn> <uvicorn の引数...>
"""
import os
import socket
import sys

path, uvicorn, args = sys.argv[1], sys.argv[2], sys.argv[3:]
old = os.umask(0o177)                                  # bind の時点から 0600 にする（作ってから直すまでの隙間を作らない）
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.bind(path)
os.umask(old)
os.chmod(path, 0o600)
s.listen(128)
s.set_inheritable(True)
os.execv(uvicorn, [uvicorn, *args, "--fd", str(s.fileno())])
