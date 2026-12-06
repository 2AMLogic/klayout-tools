"""`klt gen res_array`'s `series=true` note rounds its jumper lengths (#9081).

Split from ``test_gen.py`` (file-size ratchet). The per-joint overhead the note
reports printed each jumper length as the raw float difference the layout
arithmetic left behind (``0.5004999999999997um in-row``), while every other
``um`` value in ``drc_hints`` is rounded. ``_res_array_series_note`` now rounds
both the ``in-row`` and the ``at a row fold`` lengths like the report's other
``um`` values (``round(v, 9)`` through ``:.12g``). Report text only: no
geometry, JSON field or schema change.
"""

from __future__ import annotations

import re
from functools import partial

import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen import generate

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_make_install = partial(make_install, assets=())


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, "sky130A")
    return root


def _series_report(tmp_path, pdk_root, name, **params):
    output = tmp_path / f"{name}.gds"
    report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )
    return output, report


@pytest.mark.parametrize("rows", [1, 2])
def test_res_array_series_note_rounds_jumper_length(tmp_path, pdk_root, rows):
    """Issue #9081 regression: every jumper length in the `series=true` note
    is rounded like the report's other `um` values, not printed as the raw
    float difference the layout arithmetic left (`0.5004999999999997um`).
    Asserts the digit count, not an exact value, so it holds whichever way
    the column pitch is snapped (#9076)."""
    _, report = _series_report(
        tmp_path,
        pdk_root,
        "r",
        length_um=2.001,
        width_um=2.0,
        spacing_um=0.5005,
        num=8,
        rows=rows,
        dummy=0,
        snap=False,
        series=True,
    )
    note = next(n for n in report["drc_hints"]["notes"] if "Per-joint overhead" in n)
    overhead = note.split("Per-joint overhead (jumper length): ", 1)[1]
    overhead = overhead.split(". Compare", 1)[0]
    printed = re.findall(r"([\d.]+)um (?:in-row|at a row fold)", overhead)
    assert len(printed) == rows, overhead
    for value in printed:
        assert len(value.partition(".")[2]) <= 9, overhead


def test_res_array_series_note_keeps_exact_jumper_length_short(tmp_path, pdk_root):
    """A jumper length that is already exact prints short (`0.5um`), not
    padded out to the rounding precision."""
    _, report = _series_report(
        tmp_path, pdk_root, "x", num=3, spacing_um=0.5, series=True
    )
    note = next(n for n in report["drc_hints"]["notes"] if "Per-joint overhead" in n)
    assert "jumper length): 0.5um in-row" in note, note
