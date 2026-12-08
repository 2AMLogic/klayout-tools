"""Shared fixtures for comparing an ideal schematic passive with a deck-typed
layout passive under ``klt lvs`` (issue #9361).

An ideal schematic passive -- a plain ``R1 a b 300k`` or ``C1 a vss 100f``
card, which KLayout's reader files under its generic ``RES``/``CAP`` class --
against a deck-typed layout passive. ``NetlistComparer`` pairs device classes
by name only, so before that issue no request could reach ``match``. Three
request-level mechanisms close it, each with its own test module:
``options.device_class_pairs`` (``tests/test_lvs_device_class_pairs.py``),
the topology-only ``options.compare_parameters: []`` scope
(``tests/test_lvs_compare_parameters_empty_scope.py``) and the layout-side
placeholder exclusion (``tests/test_lvs_layout_placeholder.py``).

Lifted into ``helpers/`` so those three modules can each stay under the
file-size ratchet's 500-line limit.
"""

from __future__ import annotations

import json
from pathlib import Path

from klayout_tools.lvs import run_lvs

#: A ``klt extract --deck sky130`` capacitor class, recovered from the
#: writer's own `* device instance ... <class>` comment on read-back.
DECK_CAP = "sky130_fd_pr__cap_mim_m3_1"
#: A ``klt extract --deck sky130`` two-terminal resistor class.
DECK_RES = "res_xhigh_po"

IDEAL_CAP_LAYOUT = f"""\
.subckt cap_net A VSS
* device instance $1 r0 *1 5,5 {DECK_CAP}
C$1 A VSS 1.007478e-13
.ends
"""

IDEAL_CAP_REFERENCE = ".subckt cap_net A VSS\nC1 A VSS 100f m=1\n.ends\n"

#: Two deck-typed resistors on their own net pairs against ideal cards: enough
#: surrounding structure for the comparer to pair the devices before it
#: compares their values, so a value defect surfaces as ``device.property``.
#: The ideal cards state the same geometry, so only the value can differ.
RESISTOR_PAIR_LAYOUT = f"""\
.subckt res_net A B C
R1 A B 120000 {DECK_RES} L=48.2U W=1U
R2 B C 60000 {DECK_RES} L=24.1U W=1U
.ends
"""
IDEAL_RESISTOR_PAIR_REFERENCE = (
    ".subckt res_net A B C\nR1 A B 120k L=48.2U W=1U\nR2 B C 60k L=24.1U W=1U\n.ends\n"
)

#: A Magic-style deck-typed resistor call (three terminals, a deck-computed
#: ``r``) against the schematic's ideal two-terminal card. ``device_map``
#: gives the converted card the reference's class name and ``device_bulk``
#: reconciles the reference's terminal list; before this issue the remaining
#: ``device.property`` errors on ``r``/``l_um``/``w_um`` then had no fix.
RESISTOR_CALL_LAYOUT = {
    "netlist": (
        ".subckt res_net A B VSS\n"
        "X1 A B VSS sky130_fd_pr__res_high_po_0p35 r=251639.7 L=269.99U W=0.35U\n"
        ".ends\n"
    ),
    "top": "res_net",
    "form": "subckt-call",
    "deck": "sky130",
    "device_map": {
        "sky130_fd_pr__res_high_po_0p35": {"kind": "resistor", "class": "RES"}
    },
}
IDEAL_RESISTOR_REFERENCE = {
    "netlist": ".subckt res_net A B VSS\nR1 A B 300k m=1\n.ends\n",
    "top": "res_net",
    "device_bulk": {"RES": "VSS"},
}


def request(layout: dict, reference: dict, *path: Path, **options) -> str:
    """A request document; a spec whose ``netlist`` is inline SPICE is
    written under ``path`` (when given) and replaced by its path."""

    def resolve(spec: dict, name: str) -> dict:
        spec = dict(spec)
        if "\n" in spec["netlist"] and path:
            (path[0] / f"{name}.spice").write_text(spec["netlist"])
            spec["netlist"] = str(path[0] / f"{name}.spice")
        return spec

    request = {
        "layout": resolve(layout, "layout"),
        "reference": resolve(reference, "ref"),
    }
    if options:
        request["options"] = options
    return json.dumps(request)


def run(tmp_path: Path, layout: dict, reference: dict, **options) -> dict:
    return run_lvs(request(layout, reference, tmp_path, **options))


def cap_request(tmp_path: Path, **options) -> str:
    return request(
        {"netlist": IDEAL_CAP_LAYOUT, "top": "cap_net"},
        {"netlist": IDEAL_CAP_REFERENCE, "top": "cap_net"},
        tmp_path,
        **options,
    )


def entries(report: dict, category: str) -> list[dict]:
    return [e for e in report["mismatches"] if e["category"] == category]


def property_names(report: dict) -> set[str]:
    return {e["property"]["name"] for e in entries(report, "device.property")}
