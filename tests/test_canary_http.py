"""canary-http：127.0.0.1 だけで待ち、目印だけを返し、記録に本文を残さない。"""
import importlib.machinery, importlib.util, io, os, tempfile
from pathlib import Path

from tests.helpers import ROOT, NoOutsideTestCase


def load():
    loader = importlib.machinery.SourceFileLoader("canary_http", str(ROOT / "tools" / "canary-http"))
    spec = importlib.util.spec_from_loader("canary_http", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    return m


class CanaryHttpTest(NoOutsideTestCase):
    def test_handler_answers_mark_and_logs_only_meta(self):
        m = load()
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "x.log")
            H = m.make_handler(log)
            h = H.__new__(H)
            h.command, h.path, h.client_address = "POST", "/secret?token=abc", ("127.0.0.1", 50000)
            h.request_version, h.requestline = "HTTP/1.1", "POST / HTTP/1.1"
            h.wfile = io.BytesIO()
            h._headers_buffer = []
            h._answer()
            self.assertIn(m.MARK.encode(), h.wfile.getvalue())
            line = Path(log).read_text(encoding="utf-8")
            self.assertEqual(line.split("\t")[1:], ["POST", "/secret?token=abc", "50000\n"])
            self.assertEqual(oct(os.stat(log).st_mode & 0o777), "0o600")

    def test_binds_loopback_only(self):
        src = (ROOT / "tools" / "canary-http").read_text(encoding="utf-8")
        self.assertIn('HTTPServer(("127.0.0.1", a.port)', src)

    def test_rejects_bad_port_and_seconds(self):
        m = load()
        for args in (["--port", "80"], ["--seconds", "0"], ["--seconds", "99999"]):
            with self.assertRaises(SystemExit):
                m.main(args)
