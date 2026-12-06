"""Fixtures for the per-instance power domain tests (issue #8996).

A hermetic fake PDK holding one ``mylib`` cell, a three-inverter chain in the
shape ``klt extract --abstract-cells`` writes (as ``NetlistSpiceReader``
upper-cases it), and the request that compares it against a gate-level
Verilog reference. Two instances sit on the main supply domain; the third is
a switched domain on an unlabelled island.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema

_RESPONSE_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
    ).read_text()
)
#: The published ``power_connectivity`` sub-schema alone, with the response's
#: ``$defs`` beside it so its ``power_finding`` reference resolves.
POWER_SCHEMA = {
    "$defs": _RESPONSE_SCHEMA["$defs"],
    "$ref": "#/$defs/power_connectivity",
}

LIBRARY = ".subckt mylib__inv_1 A VGND VNB VPB VPWR Y\n.ends\n"
REFERENCE = """
module top(in, mid, out, swout);
  input in;
  output mid;
  output out;
  output swout;
  mylib__inv_1 u0 (.A(in), .Y(mid));
  mylib__inv_1 u1 (.A(mid), .Y(out));
  mylib__inv_1 u2 (.A(out), .Y(swout));
endmodule
"""

#: The chain: two instances on the main domain (``VPB`` tied to the ``VPWR``
#: rail) and the third, the switched domain, with ``VPWR`` and ``VPB`` on an
#: unlabelled island of their own.
CHAIN = """
.subckt top in mid out swout VPWR VGND
Xmylib__inv_1_0 in mid VGND VGND VPWR VPWR mylib__inv_1
Xmylib__inv_1_1 mid out VGND VGND VPWR VPWR mylib__inv_1
Xmylib__inv_1_2 out swout VGND VGND $7 $7 mylib__inv_1
.ends
.subckt mylib__inv_1 A Y VGND VNB VPB VPWR
.ends
"""
#: The same chain with every instance on the main rail: one domain, consistent.
ONE_DOMAIN = CHAIN.replace("VGND VGND $7 $7", "VGND VGND VPWR VPWR")
#: The switched domain's supply and body land on two different islands: the
#: swap a per-pin-name list of accepted nets could not tell from the intent.
SWAPPED = CHAIN.replace("VGND VGND $7 $7", "VGND VGND $7 $8")
#: The chain with a main-domain instance's supply off the rail: the instances
#: no entry claims are the ones `expected_nets` must then catch.
MISWIRED_MAIN = CHAIN.replace(
    "Xmylib__inv_1_1 mid out VGND VGND VPWR VPWR",
    "Xmylib__inv_1_1 mid out VGND VGND VPWR $9",
)

#: The switched domain of :data:`CHAIN`: its supply and its body pin each
#: anchor on the other, which names the island without spelling its ``$7``.
SWITCHED = [
    {
        "pin": "VPWR",
        "instances": "mylib__inv_1_2",
        "net": {"same_as": {"instance": "mylib__inv_1_2", "pin": "VPB"}},
    },
    {
        "pin": "VPB",
        "instances": "mylib__inv_1_2",
        "net": {"same_as": {"instance": "mylib__inv_1_2", "pin": "VPWR"}},
    },
]
#: The third instance declared a domain of its own, anchored on itself.
ON_MAIN_RAIL = {
    "pin": "VPWR",
    "instances": "mylib__inv_1_2",
    "net": {"same_as": {"instance": "mylib__inv_1_2", "pin": "VPWR"}},
}


def write(path: Path, text: str) -> str:
    path.write_text(text)
    return str(path)


def fake_pdk(tmp_path: Path, library: str) -> None:
    """A minimal install shaped like a real one, holding one ``mylib``."""
    (tmp_path / "myvariant/libs.ref/mylib/spice").mkdir(parents=True)
    (tmp_path / "myvariant/libs.tech").mkdir()
    (tmp_path / "myvariant/libs.ref/mylib/spice/mylib.spice").write_text(library)


def request(tmp_path, layout=CHAIN, **options):
    """A ``gate-level-verilog`` request on the pre-extracted ``layout.netlist``
    shape against the fake PDK."""
    tmp_path = Path(tmp_path)
    fake_pdk(tmp_path, LIBRARY)
    built = {
        "layout": {"netlist": write(tmp_path / "layout.spice", layout), "top": "top"},
        "reference": {
            "netlist": write(tmp_path / "ref.v", REFERENCE),
            "top": "top",
            "form": "gate-level-verilog",
            "library": "mylib",
            "pdk": "myvariant",
            "pdk_root": str(tmp_path),
        },
    }
    if options:
        built["options"] = options
    return built


def row(instance, pin, net, cell="MYLIB__INV_1"):
    """One :func:`~klayout_tools.lvs_power._power_pin_connections` row."""
    return {
        "circuit": "TOP",
        "instance": instance,
        "cell": cell,
        "pin": pin,
        "net": net,
        "well_layer": False,
    }


def validate(block):
    """The block against the published ``power_connectivity`` sub-schema."""
    jsonschema.validate(block, POWER_SCHEMA, cls=jsonschema.Draft202012Validator)
