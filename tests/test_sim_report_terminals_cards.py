"""How options.report_terminals reads real ngspice cards and hierarchies."""

from __future__ import annotations

import json

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim

pytestmark = [pytest.mark.usefixtures("real_build_identity_git"), _SKIP_NO_NGSPICE]


def _write(tmp_path, *, names):
    """A request for ``body.cir``, which each test writes itself."""
    request = {
        "netlist": "body.cir",
        "analysis": {"kind": "op"},
        "options": {"report_terminals": names},
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return str(path)


def test_commas_separate_device_fields(tmp_path):
    path = _write(tmp_path, names=["M1", "R1", "R2"])
    (tmp_path / "body.cir").write_text(
        """\
.model nm nmos level=1
V1 in 0 1
Vb sub! 0 -0.3
M1 in in 0,sub! nm w=1u l=10u
R1 in,0 1k
R2,in,0,1k
"""
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    mos, *resistors = corner["report_terminals"]
    assert mos["elements"][0]["terminals"] == [
        {"position": 1, "name": "drain", "node": "in"},
        {"position": 2, "name": "gate", "node": "in"},
        {"position": 3, "name": "source", "node": "0"},
        {"position": 4, "name": "bulk", "node": "sub!"},
    ]
    for resistor in resistors:
        assert resistor["elements"][0]["terminals"] == [
            {"position": 1, "name": "positive", "node": "in"},
            {"position": 2, "name": "negative", "node": "0"},
        ]


def test_equals_signs_separate_device_fields(tmp_path):
    """ngspice ends a node at "=" too, so `show rb` gives 1k for `Rb sub! 0=1k`."""
    nodes = {
        "M1 in in=0 sub! nm w=1u l=10u": ["in", "in", "0", "sub!"],
        "M2 in in=0 7 pm": ["in", "in", "0", "7"],
        "D1 0=7 dm": ["0", "7"],
        "Rb sub! 0=1k": ["sub!", "0"],
        "Rc sub! 0 = 1k": ["sub!", "0"],
        "Rd in 0=1k rmod l=1u w=1u": ["in", "0"],
        "Re 7 0 r = 1k": ["7", "0"],
        "Cb in 0=1p": ["in", "0"],
        "A1 11=12 inv": ["11", "12"],
    }
    models = ["nm", "pm", "dm", None, None, "rmod", None, None, "inv"]
    path = _write(tmp_path, names=[card.split()[0] for card in nodes])
    (tmp_path / "body.cir").write_text(
        """\
.model nm nmos level=1
.model pm vdmos (vto=0.7 kp=1)
.model dm d
.model rmod r rsh=1
.model inv d_inverter
V1 in 0 1
Vb sub! 0 -0.3
"""
        + "\n".join(nodes)
        + "\n"
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    assert not corner["diagnostics"]
    elements = [entry["elements"][0] for entry in corner["report_terminals"]]
    found = [[t["node"] for t in e["terminals"]] for e in elements]
    assert found == list(nodes.values())
    assert [e["model"] for e in elements] == models


def test_xspice_inversion_is_not_a_terminal(tmp_path):
    # ngspice leaves ~din attached at the top level and emits ~ x1.din inside X1.
    path = _write(tmp_path, names=["A2", "X1.A2"])
    (tmp_path / "body.cir").write_text(
        """\
V1 in 0 1
.model inv d_inverter
A2 ~din dout inv
.subckt blk
A2 ~din dout inv
.ends
X1 blk
"""
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    for entry, prefix in zip(corner["report_terminals"], ("", "x1."), strict=True):
        (element,) = entry["elements"]
        assert element["model"] == "inv"
        assert element["terminals"] == [
            {"position": 1, "node": prefix + "din"},
            {"position": 2, "node": prefix + "dout"},
        ]


@pytest.mark.parametrize(
    "other",
    [
        ".model body.1 d\nD1 0 in body.1",
        ".model body.1 nmos level=54 lmin=1u lmax=2u wmin=1u wmax=2u\n"
        "M2 in in 0 0 body w=1.5u l=1.5u",
    ],
)
def test_mos_bulk_can_name_another_models_bin_family(tmp_path, other):
    path = _write(tmp_path, names=["X1.M1"])
    (tmp_path / "body.cir").write_text(
        f"""\
.model nm nmos level=1
{other}
V1 in 0 1
Vb body 0 -0.3
.subckt blk a b
M1 a a 0 b nm w=1u l=10u
.ends
X1 in body blk
"""
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    (mos,) = corner["report_terminals"][0]["elements"]
    assert mos["model"] == "nm"
    assert mos["terminals"][3] == {"position": 4, "name": "bulk", "node": "body"}


@pytest.mark.parametrize("value", ["", " r=1k"])
def test_ignored_resistor_does_not_ground_the_substrate(tmp_path, value):
    path = _write(tmp_path, names=["X1", "X1.Rb"])
    (tmp_path / "body.cir").write_text(
        f"""\
.model nm nmos level=1
V1 in 0 1
.subckt blk a
M1 a a 0 sub! nm
Rb sub! 0{value}
.ends
X1 in blk
"""
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    parent, leaf = corner["report_terminals"]
    if value:
        mos, resistor = parent["elements"]
        assert leaf["elements"] == [resistor]
        assert [t["node"] for t in resistor["terminals"]] == ["x1.sub!", "0"]
    else:
        (mos,) = parent["elements"]
        assert leaf == {"instance": "X1.Rb", "status": "unmatched", "elements": []}
        (warning,) = corner["diagnostics"]
        assert warning["code"] == "terminal_instance_unmatched"
        assert "X1.Rb" in warning["message"]
    assert mos["terminals"][3]["node"] == "x1.sub!"


def test_dotted_device_names_match_only_the_full_leaf(tmp_path):
    names = ["X1", "X1.M1", "X1.M1.copy", "X1.R2", "X1.R2.sense"]
    path = _write(tmp_path, names=names)
    (tmp_path / "body.cir").write_text(
        """\
.model nm nmos level=1
V1 in 0 1
.subckt blk a
M1 a a 0 0 nm
M1.copy a a 0 sub! nm
R2.sense a 0 10k
.ends
X1 in blk
"""
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    parent, first, copy, absent, sense = corner["report_terminals"]
    assert [e["path"] for e in parent["elements"]] == [
        "x1.m1",
        "x1.m1.copy",
        "x1.r2.sense",
    ]
    for entry, device in zip((first, copy, sense), parent["elements"], strict=True):
        assert entry["elements"] == [device]
    assert absent == {"instance": "X1.R2", "status": "unmatched", "elements": []}
    (warning,) = corner["diagnostics"]
    assert warning["code"] == "terminal_instance_unmatched"
    assert "X1.R2" in warning["message"]


def test_dotted_call_names_are_not_split(tmp_path):
    """`X1.mos` holds `m.x1.mos.m1`, which also starts like an M inside X1, and
    `X1.xtal` looks like a call inside X1."""
    names = ["X1.mos", "X1", "X1.mos.M1", "X1.xtal", "X2", "X2.X3.y"]
    path = _write(tmp_path, names=names)
    (tmp_path / "body.cir").write_text(
        """\
.model nm nmos level=1
V1 in 0 1
.subckt blk a
M1 a a 0 sub! nm
R1 a 0 1k
.ends
.subckt outer a
X3.y a blk
.ends
X1.mos in blk
X1.xtal in blk
X2 in outer
"""
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    found = {
        entry["instance"]: [e["path"] for e in entry["elements"]]
        for entry in corner["report_terminals"]
    }
    assert found == {
        "X1.mos": ["x1.mos.m1", "x1.mos.r1"],
        "X1": [],
        "X1.mos.M1": ["x1.mos.m1"],
        "X1.xtal": ["x1.xtal.m1", "x1.xtal.r1"],
        "X2": ["x2.x3.y.m1", "x2.x3.y.r1"],
        "X2.X3.y": ["x2.x3.y.m1", "x2.x3.y.r1"],
    }
    bulk = corner["report_terminals"][0]["elements"][0]["terminals"][3]
    assert bulk == {"position": 4, "name": "bulk", "node": "x1.mos.sub!"}
    (warning,) = corner["diagnostics"]
    assert warning["code"] == "terminal_instance_unmatched"
    assert "'X1'" in warning["message"]


def test_nested_definitions_keep_the_path_of_their_calls(tmp_path):
    # ngspice flattens these to r.x1.r.x7.r1.b, r.x1.x7.x5.r1 and r.x1.rn.
    path = _write(tmp_path, names=["X1", "X1.X7", "X1.X7.X5", "X1.X7.R1.b"])
    (tmp_path / "body.cir").write_text(
        """\
V1 in 0 1
.subckt leaf a
R1 a 0 1k
.ends
.subckt outer a
.subckt nest b
R1.b b local 1k
X5 b leaf
.ends
X7 a nest
Rn a 0 1k
.ends
X1 in outer
"""
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    assert not corner["diagnostics"]
    found = [[e["path"] for e in x["elements"]] for x in corner["report_terminals"]]
    assert found == [
        ["x1.x7.r1.b", "x1.x7.x5.r1", "x1.rn"],
        ["x1.x7.r1.b", "x1.x7.x5.r1"],
        ["x1.x7.x5.r1"],
        ["x1.x7.r1.b"],
    ]


def test_disconnected_xspice_ports_keep_their_positions(tmp_path):
    path = _write(tmp_path, names=["X1.A1", "R1"])
    (tmp_path / "body.cir").write_text(
        """\
.model ff d_dff
V1 in 0 1
R1 null 0 1k
.subckt blk
A1 din clk null null dout null ff
.ends
X1 blk
"""
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    flip_flop, resistor = corner["report_terminals"]
    assert flip_flop["elements"][0]["terminals"] == [
        {"position": 1, "node": "x1.din"},
        {"position": 2, "node": "x1.clk"},
        {"position": 3, "node": None},
        {"position": 4, "node": None},
        {"position": 5, "node": "x1.dout"},
        {"position": 6, "node": None},
    ]
    assert resistor["elements"][0]["terminals"][0]["node"] == "null"


# Card, its model and its terminals as `(node, name)`. The bulk is local to X1.
_DEVICES = {
    "m.bin d g 0 sub! nm w=1u l=1u": (
        "nm",
        [("d", "drain"), ("g", "gate"), ("0", "source"), ("x1.sub!", "bulk")],
    ),
    "m.soi d g 0 sub! soi w=1u l=1u": (
        "soi",
        [("d", "drain"), ("g", "gate"), ("0", "source"), ("x1.sub!", None)],
    ),
    "m.pow d g 0 jt case pm thermal": (
        "pm",
        [
            ("d", "drain"),
            ("g", "gate"),
            ("0", "source"),
            ("x1.jt", None),
            ("x1.case", None),
        ],
    ),
    "d.cold 0 d dn": ("dn", [("0", "anode"), ("d", "cathode")]),
    "d.hot 0 d tj dm thermal": (
        "dm",
        [("0", "anode"), ("d", "cathode"), ("x1.tj", None)],
    ),
}


@pytest.mark.parametrize("soi_level", ["level=10", "level 10", "level,10"])
def test_ngspice_cards_resolve_models_and_roles(tmp_path, soi_level):
    """The model card of a binned MOS is `nm.1`. Two devices carry temperature
    nodes, and every name is dotted like ngspice's own hierarchy prefix.

    No model here may share a net's name. ngspice 42 then miscounts a card's
    nodes and connects it to a global `sub!`, so the expected nodes would
    depend on the version. `test_net_named_after_a_model_stays_a_net` covers
    that collision from a captured listing."""
    path = _write(tmp_path, names=["X1", "R.foo", "foo"])
    (tmp_path / "body.cir").write_text(
        f"""\
.model nm.1 nmos level=54 lmin=0.1u lmax=2u wmin=0.1u wmax=2u
.model soi nmos {soi_level}
.model pm vdmos (vto=0.7 kp=1 rthjc=0.1)
.model dn d
.model dm d (is=1e-14 rth0=100)
V1 d 0 1
V2 g 0 1
R.foo d 0 1k
.subckt block d g
"""
        + "\n".join(_DEVICES)
        + "\nRt jt 0 1\nRc case 0 1\nRj tj 0 1\nRb sub! 0 1k\n.ends\nX1 d g block\n"
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    cell, dotted, stripped = corner["report_terminals"]
    found = {
        e["path"]: (e["model"], [(t["node"], t.get("name")) for t in e["terminals"]])
        for e in cell["elements"]
    }
    for card, expected in _DEVICES.items():
        assert found[f"x1.{card.split()[0]}"] == expected
    assert [e["path"] for e in dotted["elements"]] == ["r.foo"]
    assert stripped["status"] == "unmatched"
