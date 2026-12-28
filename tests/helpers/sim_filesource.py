"""Shared netlist and sample record for the filesource tests."""

from __future__ import annotations

# Plain numbers: ngspice 42 does not read a `10u` suffix in a data file.
DATA = "0 0\n10e-6 0.5\n20e-6 1\n30e-6 0.5\n40e-6 0\n"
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
