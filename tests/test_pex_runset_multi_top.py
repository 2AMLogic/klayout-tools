"""A runset leg's ``body_bias`` across several ``--top`` values (issue #11088).

Each top numbers its own anonymous nets, so the combined verdict is a
reduction of the per-top verdicts, never of the tops' ``devices[]``. A runset
multi-top run is refused twice today -- ``run_pex`` refuses the engine beside
two ``--top`` values, and ``extract_every_top`` refuses a second top because
every runset report carries ``instantiated_device_counts`` -- so the reduction
is pinned where it is built, on hand-built runset reports through
``_combine_extract_reports``, and the refusal that keeps it out of reach is
pinned beside it with the faked-subprocess layer of
``tests/test_extract_runset.py``.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

import test_extract_runset
from klayout_tools.extract_runset_flags import RUNSET_ENGINE
from klayout_tools.pex_body_bias import (
    BODY_BIAS_REASON_HIERARCHICAL,
    _body_bias_report,
)
from klayout_tools.pex_errors import PexError
from klayout_tools.pex_multi_top import extract_every_top
from klayout_tools.pex_multi_top_flags import MULTI_TOP_UNSUPPORTED_CODE
from klayout_tools.pex_multi_top_report import _combine_extract_reports
from klayout_tools.pex_runset import PexExtractOptions, PexRunset
from test_extract_runset import fake_klayout as fake_klayout
from test_pex_runset_body_bias import _circuit, _device

BIASED = {
    "status": "biased",
    "unbiased_device_count": 0,
    "unbiased_nets": [],
    "unbiased_pmos_body_nets": [],
}
NOT_ASSESSED = {
    "status": "not_assessed",
    "reason": BODY_BIAS_REASON_HIERARCHICAL,
    "unbiased_device_count": None,
    "unbiased_nets": None,
    "unbiased_pmos_body_nets": None,
}
UNBIASED = {
    "status": "unbiased",
    "unbiased_device_count": 1,
    "unbiased_nets": ["\\$4"],
    "unbiased_pmos_body_nets": [{"device": "$1", "net": "\\$4"}],
}


def _runset_top(top, *, tap=False, extra=()):
    """A runset extract report for one PMOS over the anonymous well ``\\$4``,
    tied to ``VDD`` through a tap device when ``tap`` is given."""
    devices = [
        {
            "name": "$1",
            "class": "PMOS",
            "nets": {"s": "\\$1", "g": "\\$2", "d": "\\$3", "b": "\\$4"},
            "params": {},
        }
    ]
    nets = ["\\$1", "\\$2", "\\$3", "\\$4"]
    if tap:
        devices.append(
            {
                "name": "$2",
                "class": "ntap1",
                "nets": {"tie": "VDD", "well": "\\$4"},
                "params": {},
            }
        )
        nets.append("VDD")
    return {
        "top": top,
        "engine": RUNSET_ENGINE,
        "netlist_path": f"/stage/{top}.spice",
        "netlist_sha256": f"sha256:{top}",
        "device_count": len(devices),
        "net_count": len(nets),
        "provenance": {"deck": None},
        "parasitics": None,
        "device_class_kinds": {"PMOS": "mos4", "ntap1": "resistor"},
        "extra_circuits": list(extra),
        "devices": devices,
        "nets": [
            {
                "name": name,
                "pin": False,
                "device_count": 1,
                "structural_id": None if name == "VDD" else "$anon<$1.b>",
                "net_id": index,
                "pin_index": None,
            }
            for index, name in enumerate(nets, start=1)
        ],
    }


def _combine(*reports):
    return _combine_extract_reports(
        list(reports),
        netlist_path="/out/combined.spice",
        netlist_sha256="sha256:combined",
    )


@pytest.mark.parametrize(
    ("tops", "expected"),
    [
        (("clean", "tapped"), BIASED),
        (("tapped", "floating"), UNBIASED),
        (("floating", "tapped"), UNBIASED),
        (("clean", "hierarchical"), NOT_ASSESSED),
        (("hierarchical", "clean"), NOT_ASSESSED),
        (("tapped", "hierarchical", "floating"), UNBIASED),
    ],
    ids=[
        "clean",
        "unbiased-second",
        "unbiased-first",
        "open-second",
        "open-first",
        "mixed",
    ],
)
def test_a_combined_runset_verdict_is_never_cleaner_than_the_worst_top(tops, expected):
    shapes = {
        "clean": _runset_top("A", tap=True),
        "tapped": _runset_top("B", tap=True),
        "floating": _runset_top("C"),
        # The selected circuit's well is tapped; the bodies in ``LEAF`` are unseen.
        "hierarchical": _runset_top("D", tap=True, extra=["LEAF"]),
    }

    assert _body_bias_report(_combine(*(shapes[shape] for shape in tops))) == expected


def test_each_top_numbers_its_own_anonymous_nets():
    """Both tops call their well ``\\$4``; only the first one floats. Reducing
    the per-top verdicts, rather than the tops' ``devices[]``, keeps the
    tapped ``\\$4`` from being joined to the floating one -- and vice versa."""
    combined = _combine(_runset_top("FLOAT"), _runset_top("TAPPED", tap=True))

    assert _body_bias_report(combined) == UNBIASED
    reversed_order = _combine(_runset_top("TAPPED", tap=True), _runset_top("FLOAT"))
    assert _body_bias_report(reversed_order) == UNBIASED


def test_a_curated_multi_top_report_carries_no_reduced_block():
    curated = {
        "top": "A",
        "netlist_path": "/stage/A.spice",
        "netlist_sha256": "sha256:A",
        "device_count": 1,
        "net_count": 2,
        "unbiased_pmos_body_nets": [{"device": "$1", "net": "\\$8"}],
        "parasitics": {"model": "lumped"},
    }

    combined = _combine(curated)

    assert "combined_body_bias" not in combined
    assert _body_bias_report(combined)["unbiased_nets"] == ["\\$8"]


def _two_top_layout(path):
    layout = kdb.Layout()
    for name in ("FLOAT", "TAPPED"):
        layout.create_cell(name)
    layout.write(path)


def _top_aware_runset(monkeypatch, state):
    """A fake runset that writes one PMOS into whichever circuit ``-rd top=``
    names, over a well a tap ties to ``VDD`` in ``TAPPED`` only."""

    def write(gds, schem, out, extract=True, extra_circuit=False):
        source = kdb.Layout()
        source.read(gds)
        l2n = kdb.LayoutVsSchematic(
            kdb.RecursiveShapeIterator(source, source.cell(0), [])
        )
        l2n.extract_netlist()
        netlist = l2n.netlist()
        for circuit in list(netlist.each_circuit()):
            netlist.purge_circuit(circuit)
        top = state["args"]["top"]
        circuit = _circuit(netlist, top)
        _device(
            netlist,
            circuit,
            "DeviceClassMOS4Transistor",
            "PMOS",
            ("S", "G", "D", "B"),
            s="$1",
            g="$2",
            d="$3",
            b="$4",
        )
        if top == "TAPPED":
            _device(
                netlist,
                circuit,
                "DeviceClassResistor",
                "ntap1",
                ("TIE", "WELL"),
                tie="VDD",
                well="$4",
            )
        l2n.write(out)

    monkeypatch.setattr(test_extract_runset, "_write_lvsdb", write)


def test_a_second_runset_top_is_refused_before_any_combine(
    tmp_path, fake_klayout, monkeypatch
):
    """Every runset report carries ``instantiated_device_counts``, flat or
    not, so ``extract_every_top`` refuses the second ``--top`` as a retained
    hierarchy -- the combine-level verdicts above are what a lifted refusal
    would inherit, and nothing downstream reaches them today."""
    _top_aware_runset(monkeypatch, fake_klayout)
    gds = str(tmp_path / "two.gds")
    _two_top_layout(gds)
    deck = str(tmp_path / "pdk.lvs")
    open(deck, "w").write("# runset\n")

    with pytest.raises(PexError) as raised:
        extract_every_top(
            gds,
            None,
            ["FLOAT", "TAPPED"],
            output=str(tmp_path / "combined.spice"),
            artifacts_dir=str(tmp_path / "art"),
            runset=PexRunset(deck_file=deck),
            options=PexExtractOptions(),
        )

    assert raised.value.code == MULTI_TOP_UNSUPPORTED_CODE
    assert not (tmp_path / "combined.spice").exists()
