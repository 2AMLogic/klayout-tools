"""Shared two-drain fixture and runner for the ``probe:<name>`` net-selector
tests (issue #10207)."""

from __future__ import annotations

import klayout.db as kdb

from klayout_tools.extract import run_extract
from test_extract import _write_gds

_A_DRAIN = {"name": "a_drain", "layer": "metal0", "x": 1.8, "y": 0.5}
_B_DRAIN = {"name": "b_drain", "layer": "metal0", "x": 7.8, "y": 0.5}


def _make_two_drain_layout(drain_b_label: str | None = None) -> kdb.Layout:
    """Two sky130 NMOS devices whose drains are the two nets of interest.

    Device A's drain (li1 around x=1.8 um) is never labelled, so it keeps
    KLayout's ``\\$N`` placeholder; device B's drain (x=7.8 um) is labelled
    only when ``drain_b_label`` is given. Both drains carry a device
    terminal, so the purge keeps them; neither is addressable by a stable
    name unless labelled.
    """
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer, datatype, text, x, y):
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )

    def build_nmos(x0, gate_label, drain_label, source_label):
        draw(65, 20, kdb.Box(x0, 0, x0 + 2000, 1000))  # diff.drawing (active)
        draw(66, 20, kdb.Box(x0 + 800, -200, x0 + 1200, 1300))  # poly.drawing
        draw(66, 44, kdb.Box(x0 + 100, 300, x0 + 300, 700))  # licon1 (S)
        draw(67, 20, kdb.Box(x0, 200, x0 + 400, 800))  # li1 (S)
        draw(66, 44, kdb.Box(x0 + 1700, 300, x0 + 1900, 700))  # licon1 (D)
        draw(67, 20, kdb.Box(x0 + 1600, 200, x0 + 2000, 800))  # li1 (D)
        draw(66, 44, kdb.Box(x0 + 900, 1000, x0 + 1100, 1200))  # licon1 (G)
        draw(67, 20, kdb.Box(x0 + 850, 950, x0 + 1150, 1250))  # li1 (G)
        label(67, 5, source_label, x0 + 200, 500)
        if drain_label is not None:
            label(67, 5, drain_label, x0 + 1800, 500)
        label(67, 5, gate_label, x0 + 1000, 1100)

    build_nmos(0, "AG", None, "AS")
    build_nmos(6000, "BG", drain_b_label, "BS")
    return layout


def _probe_by_name(report):
    return {entry["name"]: entry for entry in report["probes"]}


def _two_drain_run(tmp_path, name, **kwargs):
    path = _write_gds(_make_two_drain_layout(), tmp_path / f"{name}.gds")
    return run_extract(
        path,
        "sky130",
        output=str(tmp_path / f"{name}.spice"),
        parasitics=True,
        probes=kwargs.pop("probes", [_A_DRAIN, _B_DRAIN]),
        **kwargs,
    )
