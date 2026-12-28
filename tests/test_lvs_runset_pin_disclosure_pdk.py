"""Issue #9438 reproduced through ``klt lvs --engine klayout-runset`` on
the **pinned** IHP ``ihp-sg13g2`` runset, with the measured behaviour
asserted and the control run.

Everything here skips cleanly when the standalone ``klayout`` binary or a
matching IHP install is absent -- the hermetic coverage of the same rules
lives in ``tests/test_lvs_runset_pin_disclosure.py``. The measured record
this file pins (KLayout 0.30.12, IHP sg13g2 v0.3.0 runset at commit
``5cccb161``, digest ``sha256:e01bcb1e...``):

- **A layout whose port texts sit on ``Metal1.pin`` (8/2) -- the curated
  ``sg13cmos5l`` deck's label purpose -- extracts with no pin under the
  runset**, which reads ``Metal1.text`` (8/25; ``layers_definitions.lvs``,
  ``metal1_text = labels(8, 25)``). The compare itself is clean (both
  devices and all four nets pair), and the runset's strict-port mode then
  fails it with one ``port.name_mismatch`` error per port against an
  anonymous ``$n`` layout net. The report now names the cause in
  ``warnings``; its ``status`` is whatever the runset reported.
- **The same layout against a reference that mismatches elsewhere** (a
  device width changed, so the circuit pair is not ``Match``) logs no
  ``port.name_mismatch``: the strict-port check has nothing to say until
  the compare succeeds, and only the ``pin.unmatched`` warnings remain --
  the shape the issue found easy to misread. The same disclosure fires.
- **Control: labels also on 8/25** and the ports are read -- ``match``,
  four pins paired, no disclosure.

The fixture is the PDK's own ``sg13g2_inv_1`` standard cell with its four
port texts re-purposed; see ``tests/fixtures/runset_pins/README.md``.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from klayout_tools import lvs_runset_label_layers as label_layers
from klayout_tools import lvs_runset_ports as ports
from klayout_tools.lvs import run_lvs
from klayout_tools.signoff_runset import PINNED_RUNSETS

FIXTURES = Path(__file__).parent / "fixtures" / "runset_pins"

#: The pinned ihp-sg13g2 runset entry (signoff_runset.PINNED_RUNSETS), as
#: ``(content_hash, commit)`` -- the test refuses to run an unpinned deck.
_IHP_HASH = next(h for h, e in PINNED_RUNSETS.items() if e.get("pdk") == "ihp-sg13g2")

_PORT_ROWS = [
    "Port mismatch '$1' vs. 'VSS'",
    "Port mismatch '$2' vs. 'VDD'",
    "Port mismatch '$3' vs. 'Y'",
    "Port mismatch '$4' vs. 'A'",
]


def _pinned_ihp_deck() -> str:
    from klayout_tools import pdk

    try:
        root = pdk.find_pdk(variant="ihp-sg13g2")["assets"]["klayout"]
    except Exception:  # any resolution failure means "absent"
        pytest.skip("no ihp-sg13g2 PDK install")
    deck = os.path.join(root, "tech", "lvs", "sg13g2.lvs")
    if not os.path.isfile(deck):
        pytest.skip("ihp-sg13g2 install lacks the sg13g2.lvs runset")
    from klayout_tools._provenance import sha256_file

    if sha256_file(deck) != _IHP_HASH.removeprefix("sha256:"):
        pytest.skip(f"installed sg13g2.lvs does not hash to the pin ({_IHP_HASH})")
    return deck


@pytest.fixture(scope="module")
def deck() -> str:
    return _pinned_ihp_deck()


def _request(deck: str, gds: str, cdl: str) -> str:
    return json.dumps(
        {
            "engine": "klayout-runset",
            "deck_file": deck,
            "layout": {"file": str(FIXTURES / gds), "top": "SG13G2_INV_1"},
            "reference": {"netlist": str(FIXTURES / cdl), "top": "SG13G2_INV_1"},
        }
    )


@pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout binary absent")
def test_pin_purpose_labels_extract_no_pin_and_are_disclosed(deck):
    report = run_lvs(_request(deck, "inv1_pin_labels.gds", "inv1.cdl"))
    # As measured: the compare itself is clean; only the ports differ.
    assert report["status"] == "mismatch"
    assert report["counts"]["pins"] == {"layout": 0, "reference": 4, "matched": 0}
    assert report["counts"]["devices"] == {"layout": 2, "reference": 2, "matched": 2}
    assert report["counts"]["nets"] == {"layout": 4, "reference": 4, "matched": 4}
    findings = [
        m
        for m in report["mismatches"]
        if m["category"] == ports.CATEGORY_PORT_NAME_MISMATCH
    ]
    assert sorted(m["description"] for m in findings) == _PORT_ROWS
    assert all(m["severity"] == "error" for m in findings)
    assert report["category_counts"] == {"pin.unmatched": 4, "port.name_mismatch": 4}
    assert report["provenance"]["runset"]["strict_top_port_mode"] is True
    # The disclosure names the cause and rides beside the rows, never
    # grading them: the status and the counts above are the runset's own.
    (warning,) = report["warnings"]
    assert warning.startswith(
        "the runset extracted 0 pins on layout top 'SG13G2_INV_1' while the "
        "reference top declares 4"
    )
    assert "8/25 Metal1.text" in warning
    assert "4 label(s) on 8/2 Metal1.pin ('A', 'VDD', 'VSS', 'Y')" in warning
    assert "for layer 8 it reads 8/25 Metal1.text" in warning
    assert "those labels were not read" in warning


@pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout binary absent")
def test_otherwise_failing_pair_is_disclosed_too(deck, tmp_path):
    """The strict-port check is silent until the compare succeeds: against a
    reference that mismatches elsewhere the pinless layout shows only
    ``pin.unmatched`` warnings -- the disclosure explains those as well."""
    cdl = tmp_path / "inv1_wrong_width.cdl"
    cdl.write_text(
        (FIXTURES / "inv1.cdl").read_text().replace("w=740.00n", "w=800.00n")
    )
    report = run_lvs(
        json.dumps(
            {
                "engine": "klayout-runset",
                "deck_file": deck,
                "layout": {
                    "file": str(FIXTURES / "inv1_pin_labels.gds"),
                    "top": "SG13G2_INV_1",
                },
                "reference": {"netlist": str(cdl), "top": "SG13G2_INV_1"},
            }
        )
    )
    assert report["status"] == "mismatch"
    assert report["counts"]["pins"] == {"layout": 0, "reference": 4, "matched": 0}
    assert not [
        m
        for m in report["mismatches"]
        if m["category"] == ports.CATEGORY_PORT_NAME_MISMATCH
    ]
    pins = [m for m in report["mismatches"] if m["category"] == "pin.unmatched"]
    assert len(pins) == 4 and all(m["severity"] == "warning" for m in pins)
    assert report["error_count"] > 0  # the real (device) failure stands
    (warning,) = report["warnings"]
    assert "4 label(s) on 8/2 Metal1.pin" in warning
    assert "or a pin.unmatched warning when it is not" in warning


@pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout binary absent")
def test_control_labels_on_the_runset_text_layer_match_silently(deck):
    report = run_lvs(_request(deck, "inv1_pin_and_text_labels.gds", "inv1.cdl"))
    assert report["status"] == "match"
    assert report["counts"]["pins"] == {"layout": 4, "reference": 4, "matched": 4}
    assert report["mismatches"] == []
    assert report["warnings"] == []


def test_pinned_deck_text_layers_come_from_the_include_closure(deck):
    """The deck proper declares no ``labels(...)``; they live in the
    ``# %include``d rule decks, and the PDK's ``.lyp`` names them."""
    layers = label_layers.runset_label_layers(deck)
    by_key = {(r["layer"], r["datatype"]): r["deck_name"] for r in layers}
    assert by_key[(8, 25)] == "metal1_text"
    assert by_key[(27, 25)] == "ind_text"
    assert by_key[(134, 25)] == "topmetal2_text"
    assert (8, 2) not in by_key  # the pin shapes are not a text layer
    names = label_layers._layer_map_names(deck)
    assert names[(8, 25)] == "Metal1.text"
    assert names[(8, 2)] == "Metal1.pin"
