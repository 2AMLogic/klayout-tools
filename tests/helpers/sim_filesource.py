"""Shared netlist and sample record for the filesource tests."""

from __future__ import annotations

DATA = "0 0\n10u 0.5\n20u 1\n30u 0.5\n40u 0\n"
MODEL = (
    ".model filesrc filesource (file={file}\n"
    "+ amploffset=[0] amplscale=[1] timescale=1)\n"
    "a1 %vd([n 0]) filesrc\n"
    "r1 n 0 1k\n"
)


def _write(tmp_path, name: str, text: str):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _deck(tmp_path, file: str = '"noise.dat"', body: str = MODEL):
    _write(tmp_path, "noise.dat", DATA)
    return _write(tmp_path, "tb.cir", f"* tb\n{body.format(file=file)}.end\n")
