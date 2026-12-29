"""Inputs and helpers shared by the ``klt liberty merge`` CLI tests.

``data/liberty_merge/{inv_demo,nand2_demo}.lib`` are the unedited outputs of
two separate characterization runs of one request, so their banners and
``comment`` attributes each list only their own cell::

    klt characterize examples/characterize/request-batch.json --cell <cell> \\
        --outdir <dir> --lib <cell>.lib
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from klayout_tools.cli import main
from klayout_tools.liberty_parse import parse_liberty

_DATA = Path(__file__).parents[1] / "data" / "liberty_merge"
INV = (_DATA / "inv_demo.lib").read_text(encoding="utf-8")
NAND = (_DATA / "nand2_demo.lib").read_text(encoding="utf-8")


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def merge(capsys, *paths: Path, output: Path, fmt: str = "json"):
    code = main(
        ["liberty", "merge", *map(str, paths), "-o", str(output), "--format", fmt]
    )
    out, err = capsys.readouterr()
    return code, out, err


def edit(text: str, old: str, new: str, *, count: int = 1) -> str:
    assert old in text
    return text.replace(old, new, count)


def cells(path: Path) -> dict:
    library = parse_liberty(str(path), strict=True)
    return {cell.args[0]: cell for cell in library.children("cell")}
