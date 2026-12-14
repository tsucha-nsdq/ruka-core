"""ruka-convert の入口：今の記憶を読むだけの写しにして、段 0 の形へ変換してみる（C2 段 1）。正式な記憶には採らない。"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import sys
from pathlib import Path

from . import convert

VAULT = Path.home() / "obsidian"


def _private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ruka-convert", allow_abbrev=False,
                                 description="今の記憶を読むだけの写しにして、段 0 の形へ変換してみる。元は変えない・正式にしない・送らない。")
    ap.add_argument("--src", required=True, help="今の記憶のフォルダ（読むだけ）")
    ap.add_argument("--out", required=True, help="出力のフォルダ（新しく作る。Vault の外）")
    a = ap.parse_args(argv)
    src, out = Path(a.src).resolve(), Path(a.out).resolve()
    if out.exists():
        print("ruka-convert: 出力のフォルダがもうある（使い回さない）", file=sys.stderr)
        return 1
    if VAULT.resolve() in out.parents or src in out.parents or out == src:
        print("ruka-convert: 出力は Vault・元のフォルダの外に置く", file=sys.stderr)
        return 1
    out.mkdir(parents=True)
    os.chmod(out, 0o700)
    copy = out / "src-copy"                                   # 読むだけの写し（元は以後触らない）
    copy.mkdir()
    for p in sorted(src.glob("*.md")):
        shutil.copyfile(p, copy / p.name)
        os.chmod(copy / p.name, stat.S_IRUSR)
    os.chmod(copy, stat.S_IRUSR | stat.S_IXUSR)
    res = convert.run(copy)
    _private(out / "result.json", json.dumps(res, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    _private(out / "compare.md", convert.compare_md(res))
    _private(out / "summary.json", json.dumps({"summary": res["summary"], "input_sha256": res["input_sha256"],
                                               "output_sha256": res["output_sha256"]}, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(res["summary"], ensure_ascii=False, indent=2))
    print(f"出力 {out}（本物の本文が入る。手元だけ）／output_sha256 {res['output_sha256'][:16]}")
    return 0
