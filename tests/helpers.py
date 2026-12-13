"""テストの共通の道具。本物のコマンド・ネットワークを呼んだら、その場で失敗させる。"""
import shutil
import subprocess
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _forbidden(*a, **k):
    raise AssertionError("テストの中で本物のコマンド・ネットワークを呼ぼうとした")


class NoOutsideTestCase(unittest.TestCase):
    """全部のテストの土台。コマンド・ネットワークの入口を止めておく（要るテストだけ、自分でモックに差し替える）。"""

    def setUp(self):
        for target in ("subprocess.run", "urllib.request.urlopen", "urllib.request.OpenerDirector.open",
                       "subprocess.Popen", "socket.create_connection", "socket.socket.connect",
                       "socket.socket.connect_ex"):
            p = mock.patch(target, side_effect=_forbidden)
            p.start()
            self.addCleanup(p.stop)
        self.tmp = Path(tempfile.mkdtemp(prefix="ruka-core-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def copy_root(self) -> Path:
        """人格・問い・ポリシーを一時フォルダに写す（本物を書き換えないため）。"""
        dst = self.tmp / "root"
        for d in ("persona", "eval", "policy"):
            shutil.copytree(ROOT / d, dst / d)
        return dst
