"""``klt extract --on-resistance-*`` (issue #12011): the DC on-resistance
between two layout ports with the selected MOS channels conducting.

The layouts are SKY130 and small enough that the answer is known: where a port
box holds a whole li1 pad at one potential, a finger is exactly its two contact
resistances in series with ``ohm_um / W``.
"""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import ir_factor
from klayout_tools.cli.__main__ import main
from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.extract_graph_mesh import boundary_lookup, boundary_sides
from klayout_tools.extract_on_resistance_solve import solve_port_pair

_EXAMPLE = Path(__file__).parents[1] / "examples" / "on-resistance" / "switch_array.py"
_SPEC = importlib.util.spec_from_file_location("switch_array", _EXAMPLE)
assert _SPEC is not None and _SPEC.loader is not None
switch_array = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(switch_array)

DIFF, NSDM, POLY, LICON = (65, 20), (93, 44), (66, 20), (66, 44)
LI1, MCON, MET1, LVTN = (67, 20), (67, 44), (68, 20), (125, 44)
CHANNEL = "class=nfet,ohm_um=1000,contact_ohm=100"


class _Draw:
    def __init__(self) -> None:
        self.layout = kdb.Layout()
        self.layout.dbu = 0.001
        self.top = self.layout.create_cell("TOP")

    def rect(self, layer, x0, y0, x1, y1) -> None:
        self.top.shapes(self.layout.layer(*layer)).insert(kdb.Box(x0, y0, x1, y1))

    def label(self, layer, name, x, y) -> None:
        self.top.shapes(self.layout.layer(layer, 5)).insert(kdb.Text(name, x, y))

    def cut(self, layer, x, y) -> None:
        self.rect(layer, x - 85, y - 85, x + 85, y + 85)

    def finger(self, y=0, width=1000, contacts=(500,)) -> None:
        """One nfet: source region left of the gate, drain region right."""
        self.rect(DIFF, 0, y, 1600, y + width)
        self.rect(NSDM, -150, y - 150, 1750, y + width + 150)
        self.rect(POLY, 700, y - 200, 900, y + width + 200)
        for x in (250, 1350):
            for offset in contacts:
                self.cut(LICON, x, y + offset)


def _pads(draw: _Draw, height=900) -> None:
    draw.rect(LI1, 100, 100, 400, height)
    draw.rect(LI1, 1200, 100, 1500, height)
    draw.label(67, "S", 250, 200)
    draw.label(67, "D", 1350, 200)
    draw.label(66, "G", 800, -100)


PAD_PORTS = (
    "name=A,net=S,layer=metal0,box=0.1:0.1:0.4:0.9",
    "name=B,net=D,layer=metal0,box=1.2:0.1:1.5:0.9",
)


def _measure(tmp_path, layout, ports=PAD_PORTS, channels=(CHANNEL,), **extra):
    path = tmp_path / "switch.gds"
    layout.write(str(path))
    request = {"ports": list(ports), "channels": list(channels), "current_a": 0.01}
    request.update(extra)
    report = run_extract(
        str(path),
        "sky130",
        output=str(tmp_path / "switch.spice"),
        parasitics=True,
        on_resistance=request,
    )
    return report["on_resistance"]


def _codes(block):
    return [d["code"] for d in block["diagnostics"]]


def _one_finger():
    draw = _Draw()
    draw.finger()
    _pads(draw)
    return draw


def _array(tmp_path, fingers, **extra):
    return _measure(
        tmp_path,
        switch_array.switch_array(fingers),
        ports=switch_array.ports(fingers),
        channels=("class=nfet,ohm_um=2000,contact_ohm=150",),
        **extra,
    )


def _by(entries, key):
    return {entry[key]: entry for entry in entries}


# -- The analytic reference ----------------------------------------------------


def _ladder(channels, length=4.0, r=2.0, g=0.125):
    """Two uniform rails fed at opposite ends, coupled by ``channels`` evenly
    spaced conductances at the segment midpoints."""
    step = length / channels
    rails = [[f"{rail}{i}" for i in range(channels)] for rail in "sd"]
    edges = [("A", "s0", r * step / 2), (f"d{channels - 1}", "B", r * step / 2)]
    for rail in rails:
        edges += [(a, b, r * step) for a, b in zip(rail, rail[1:], strict=False)]
    edges += [(s, d, 1 / (g * step)) for s, d in zip(*rails, strict=True)]
    nodes = ["A", "B", *rails[0], *rails[1]]
    return solve_port_pair(nodes, edges, "A", "B")


def test_opposite_end_feed_converges_to_the_closed_form():
    length, r, g = 4.0, 2.0, 0.125
    k = math.sqrt(2 * r * g)
    reference = r * length / 2 + k / math.tanh(k * length / 2) / (2 * g)
    assert reference == pytest.approx(7.183783311, abs=1e-9)

    errors = [abs(_ladder(n).resistance_ohm - reference) for n in (16, 32, 64, 128)]
    assert errors == sorted(errors, reverse=True)
    assert errors[-1] / reference < 1e-3
    assert _ladder(128).resistance_ohm == pytest.approx(7.183999362, abs=1e-9)


def test_solver_reports_disconnected_ports_and_unresolved_shorts():
    assert solve_port_pair(["a", "b"], [], "a", "b") is None
    solution = solve_port_pair(
        ["a", "m", "b", "x", "y"],
        [("a", "m", 0.0), ("m", "b", 2.0), ("x", "y", 1.0)],
        "a",
        "b",
    )
    assert solution.resistance_ohm == 2.0
    # A short's current is not determined; another component carries none.
    assert solution.edge_current_a == [None, 1.0, 0.0]


# -- Layout level --------------------------------------------------------------


def test_one_finger_is_channel_plus_its_two_contacts(tmp_path):
    block = _measure(tmp_path, _one_finger().layout)

    assert block["status"] == "ok"
    assert block["resistance_ohm"] == pytest.approx(1200.0)
    assert block["voltage_v"] == pytest.approx(12.0)
    assert block["contributions_ohm"] == pytest.approx(
        {"channels": 1000.0, "conductors": 0.0, "cuts": 200.0}
    )
    (channel,) = block["channels"]
    assert channel["count"] == 1
    assert channel["total_width_um"] == pytest.approx(1.0)
    assert channel["peak_current_a"] == pytest.approx(0.01)
    assert channel["peak_current_density_a_per_um"] == pytest.approx(0.01)
    assert channel["contact_source"] == "caller"
    (cut,) = block["cuts"]
    assert (cut["lower"], cut["upper"], cut["count"]) == ("nfet_sd", "metal0", 2)
    assert cut["peak_current_a"] == pytest.approx(0.01)
    assert block["model"]["diffusion"] == "ideal"
    assert "diffusion" in [u["element"] for u in block["unresolved_loads"]]
    assert block["network"]["excitations"] == 1


def test_parallel_cuts_share_the_current_and_load_scales(tmp_path):
    """Two diffusion contacts and two vias per side, mirrored about the finger's
    middle, feed a 0.2 um met1 lead: each cut carries half the port current and
    the lead carries all of it over its width."""
    draw = _Draw()
    draw.finger(width=2000, contacts=(500, 1500))
    _pads(draw, height=1900)
    for inner, outer in ((250, -2000), (1350, 3600)):
        for y in (800, 1200):
            draw.cut(MCON, inner, y)
        draw.rect(MET1, inner - 150, 700, inner + 150, 1300)
        draw.rect(MET1, min(inner, outer), 900, max(inner, outer), 1100)
    ports = (
        "name=A,net=S,layer=metal1,box=-2:0.9:-1.8:1.1",
        "name=B,net=D,layer=metal1,box=3.4:0.9:3.6:1.1",
    )

    low = _measure(tmp_path, draw.layout, ports=ports)
    high = _measure(tmp_path, draw.layout, ports=ports, current_a=0.04)

    assert low["status"] == high["status"] == "ok"
    cuts = _by(low["cuts"], "cut")
    assert set(cuts) == {"nfet_sd-metal0", "mcon"}
    for cut in cuts.values():
        assert cut["count"] == 4
        assert cut["peak_current_a"] == pytest.approx(0.005)
    assert cuts["mcon"]["ohm_per_cut"] == 9.3
    assert cuts["mcon"]["source"] == "deck"
    assert cuts["mcon"]["resistance_ohm"] == pytest.approx(2 * 9.3 / 2)
    met1 = _by(low["conductors"], "layer")["metal1"]
    assert met1["peak_current_density_a_per_um"] == pytest.approx(0.01 / 0.2, 0.05)
    assert met1["peak_current_a"] / met1["peak_width_um"] == pytest.approx(
        met1["peak_current_density_a_per_um"]
    )

    assert high["resistance_ohm"] == pytest.approx(low["resistance_ohm"], 1e-12)
    for key, field in (("cuts", "peak_current_a"), ("channels", "peak_current_a")):
        for a, b in zip(low[key], high[key], strict=True):
            assert b[field] == pytest.approx(4 * a[field])
    for a, b in zip(low["conductors"], high["conductors"], strict=True):
        assert b["peak_current_density_a_per_um"] == pytest.approx(
            4 * a["peak_current_density_a_per_um"]
        )


def test_unselected_channels_stay_open(tmp_path):
    """A second finger of another class sits across the same two pads."""
    draw = _Draw()
    draw.finger()
    draw.finger(y=2000)
    draw.rect(LVTN, -200, 1800, 1800, 3200)
    _pads(draw, height=2900)
    ports = tuple(port.replace(":0.9", ":2.9") for port in PAD_PORTS)
    lvt = "class=nfet_lvt,ohm_um=3000,contact_ohm=100"

    only = _measure(tmp_path, draw.layout, ports=ports)
    both = _measure(tmp_path, draw.layout, ports=ports, channels=(CHANNEL, lvt))

    assert only["resistance_ohm"] == pytest.approx(1200.0)
    assert only["open_channels"] == {"unselected": 1, "dead_end": 0}
    assert both["resistance_ohm"] == pytest.approx(1 / (1 / 1200 + 1 / 3200))
    assert [c["count"] for c in both["channels"]] == [1, 1]
    hvi = "class=nfet_hvi,ohm_um=1,contact_ohm=1"
    absent = _measure(tmp_path, draw.layout, ports=ports, channels=(hvi,))
    assert absent["diagnostics"][0]["detail"]["available"] == ["nfet", "nfet_lvt"]


def test_shared_diffusion_opposite_end_array(tmp_path, monkeypatch):
    """Neighbouring fingers share a diffusion, the rails are fed from opposite
    ends, and one injection answers for any number of fingers."""
    solves = []
    transfer = ir_factor.FactoredNetwork.transfer

    def counting(self, source, targets):
        solves.append(source)
        return transfer(self, source, targets)

    monkeypatch.setattr(ir_factor.FactoredNetwork, "transfer", counting)
    block = _array(tmp_path, 80)

    assert block["status"] == "ok"
    assert len(solves) == 1
    (channel,) = block["channels"]
    assert channel["count"] == 80
    assert channel["total_width_um"] == pytest.approx(160.0)
    # The rails make the fingers share unevenly and add to the ideal parallel R.
    assert block["contributions_ohm"]["channels"] >= 1000.0 / 80
    assert channel["peak_current_a"] > 0.01 / 80
    contacts = _by(block["cuts"], "cut")["nfet_sd-metal0"]
    assert contacts["count"] == 81 * 3
    assert block["balance"]["relative_error"] <= block["balance"]["tolerance"]
    parts = [
        entry["resistance_ohm"]
        for key in ("channels", "conductors", "cuts")
        for entry in block[key]
    ]
    assert math.fsum(parts) == pytest.approx(block["resistance_ohm"], 1e-9)
    assert block["voltage_v"] == pytest.approx(0.01 * block["resistance_ohm"])
    assert "pair_resistance_ohm" not in json.dumps(block)


def test_declared_ideal_contacts_have_no_cut_load(tmp_path):
    block = _measure(
        tmp_path,
        _one_finger().layout,
        channels=("class=nfet,ohm_um=1000,contact_ohm=0",),
    )

    assert block["resistance_ohm"] == pytest.approx(1000.0)
    (cut,) = block["cuts"]
    assert (cut["count"], cut["peak_current_a"], cut["peak_at_um"]) == (2, None, None)
    assert "nfet_sd-metal0" in [u["element"] for u in block["unresolved_loads"]]


# -- What cannot be measured is reported ---------------------------------------


def _refused(block, code):
    assert block["status"] == "unsupported"
    assert block["resistance_ohm"] is None
    assert code in _codes(block), block["diagnostics"]


def test_missing_contact_data_is_not_a_short(tmp_path):
    block = _measure(
        tmp_path, _one_finger().layout, channels=("class=nfet,ohm_um=1000",)
    )
    _refused(block, "contact_resistance_unknown")


def test_unattached_and_ambiguous_ports(tmp_path):
    layout = _one_finger().layout
    missing = "name=A,net=S,layer=metal1,box=0:0:1:1"
    _refused(
        _measure(tmp_path, layout, ports=(missing, PAD_PORTS[1])), "unattached_port"
    )

    draw = _one_finger()
    draw.rect(LI1, 100, 1100, 400, 1400)  # a second S conductor,
    draw.rect(MET1, 100, 100, 400, 1400)  # joined to the pad through met1
    draw.cut(MCON, 250, 300)
    draw.cut(MCON, 250, 1250)
    both = "name=A,net=S,layer=metal0,box=0:0:0.5:1.5"
    _refused(
        _measure(tmp_path, draw.layout, ports=(both, PAD_PORTS[1])), "ambiguous_port"
    )


def test_disconnected_ports(tmp_path):
    """The only selected finger on the port nets has both sides on net S."""
    draw = _Draw()
    draw.finger()
    draw.rect(LI1, 100, 100, 1500, 900)
    draw.rect(LI1, 3000, 100, 3300, 900)
    draw.label(67, "S", 800, 200)
    draw.label(67, "D", 3100, 200)
    ports = (
        "name=A,net=S,layer=metal0,box=0.1:0.1:1.5:0.9",
        "name=B,net=D,layer=metal0,box=3:0.1:3.3:0.9",
    )
    _refused(_measure(tmp_path, draw.layout, ports=ports), "ports_disconnected")


def test_series_channels_are_refused(tmp_path):
    draw = _Draw()
    draw.rect(DIFF, 0, 0, 2600, 1000)
    draw.rect(NSDM, -150, -150, 2750, 1150)
    for x in (700, 1700):
        draw.rect(POLY, x, -200, x + 200, 1200)
    for x in (250, 2350):
        draw.cut(LICON, x, 500)
    draw.rect(LI1, 100, 100, 400, 900)
    draw.rect(LI1, 2200, 100, 2500, 900)
    draw.label(67, "S", 250, 200)
    draw.label(67, "D", 2350, 200)
    ports = (PAD_PORTS[0], "name=B,net=D,layer=metal0,box=2.2:0.1:2.5:0.9")
    _refused(
        _measure(tmp_path, draw.layout, ports=ports), "series_channels_unsupported"
    )


@pytest.mark.parametrize(
    ("extra", "code"),
    [
        ({"channels": ["class=pfet,ohm_um=1000"]}, "channel_class_not_found"),
        ({"max_nodes": 4}, "graph_too_large"),
    ],
)
def test_missing_class_and_resource_limit(tmp_path, extra, code):
    _refused(_measure(tmp_path, _one_finger().layout, **extra), code)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"ports": [PAD_PORTS[0]]}, "exactly two"),
        ({"current_a": None}, "--on-resistance-current"),
        ({"current_a": 0}, "positive finite"),
        ({"current_a": float("inf")}, "positive finite"),
        ({"channels": ["class=nfet,ohm_um=-1"]}, "ohm_um must be"),
        ({"channels": ["class=nfet"]}, "ohm_um must be"),
        ({"channels": [CHANNEL, CHANNEL]}, "given once"),
        ({"channels": ["class=nfet,ohm_um=1,contact_ohm=-1"]}, "contact_ohm"),
        ({"max_nodes": 0}, "positive integer"),
        ({"ports": [PAD_PORTS[0], PAD_PORTS[0]]}, "distinct nets"),
        (
            {"ports": [PAD_PORTS[0], "name=B,net=D,terminals=$1.D"]},
            "terminals= is not supported",
        ),
        (
            {"ports": [PAD_PORTS[0], "name=B,net=D,layer=li1,box=0:0:1:1"]},
            "unsupported measurement port layer",
        ),
        (
            {"ports": [PAD_PORTS[0], "name=B,net=NOPE,layer=metal0,box=0:0:1:1"]},
            "no extracted net",
        ),
    ],
)
def test_request_errors(tmp_path, change, message):
    request = {"ports": list(PAD_PORTS), "channels": [CHANNEL], "current_a": 0.01}
    path = tmp_path / "switch.gds"
    _one_finger().layout.write(str(path))
    with pytest.raises(ExtractError, match=message):
        run_extract(
            str(path),
            "sky130",
            output=str(tmp_path / "switch.spice"),
            parasitics=True,
            on_resistance={**request, **change},
        )


def test_requires_parasitics(tmp_path):
    path = tmp_path / "switch.gds"
    _one_finger().layout.write(str(path))
    with pytest.raises(ExtractError, match="requires --parasitics"):
        run_extract(
            str(path),
            "sky130",
            output=str(tmp_path / "switch.spice"),
            on_resistance={"ports": [], "channels": [], "current_a": 1},
        )


# -- CLI and request document --------------------------------------------------


def _cli_args(path, tmp_path):
    args = ["extract", str(path), "--deck", "sky130", "--parasitics"]
    args += ["-o", str(tmp_path / "cli.spice")]
    for port in PAD_PORTS:
        args += ["--on-resistance-port", port]
    return [
        *args,
        "--on-resistance-channel",
        CHANNEL,
        "--on-resistance-current",
        "0.01",
    ]


def test_cli_request_document_and_default_behaviour(tmp_path, capsys):
    path = tmp_path / "switch.gds"
    _one_finger().layout.write(str(path))

    assert main([*_cli_args(path, tmp_path), "--format", "json"]) == 0
    flags = json.loads(capsys.readouterr().out)
    assert flags["on_resistance"]["resistance_ohm"] == pytest.approx(1200.0)

    assert main(_cli_args(path, tmp_path)) == 0
    assert "on_resistance: A -> B  R=" in capsys.readouterr().out

    document = {
        "schema": "klt.extract.request/1",
        "file": str(path),
        "deck": "sky130",
        "parasitics": True,
        "output": str(tmp_path / "doc.spice"),
        "on_resistance_ports": list(PAD_PORTS),
        "on_resistance_channels": [
            {"class": "nfet", "ohm_um": 1000, "contact_ohm": 100}
        ],
        "on_resistance_current": 0.01,
    }
    request = tmp_path / "request.json"
    request.write_text(json.dumps(document))
    assert main(["extract", str(request), "--format", "json"]) == 0
    from_document = json.loads(capsys.readouterr().out)
    assert from_document["on_resistance"] == flags["on_resistance"]

    plain = run_extract(
        str(path), "sky130", output=str(tmp_path / "p.spice"), parasitics=True
    )
    assert "on_resistance" not in plain
    assert plain["parasitics"] == flags["parasitics"]


def test_indexed_outline_finds_the_same_sides():
    region = kdb.Region(kdb.Box(0, 0, 1000, 300))
    region += kdb.Region(kdb.Box(0, 300, 300, 1000))
    lookup = boundary_lookup({"metal0": region})
    for box in (
        kdb.Box(0, 0, 170, 170),
        kdb.Box(400, 130, 570, 300),
        kdb.Box(130, 300, 300, 470),
        kdb.Box(400, 50, 570, 220),
        kdb.Box(0, 830, 170, 1000),
    ):
        assert lookup(box, "metal0") == boundary_sides(box, region)
