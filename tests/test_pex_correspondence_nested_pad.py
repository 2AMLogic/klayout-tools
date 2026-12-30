"""A via landing pad nested inside the two conductors it joins (issue #12276).

The stand-in runset saves every conductor on an unnamed layer, as the IHP
runset does, so only geometry says which metal a layer is. The Metal4 pad of
this Metal3/4/5 stack on a MIM bottom lead has Metal4's outline alone, but
Metal3 and Metal5 cover it too. The database is built with the pip
``klayout.db`` API and the ``sg13g2`` leg runs for real, so neither a PDK
install nor a ``klayout`` binary is needed.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.merged_runset_fake import install_fake_runset
from klayout_tools.cli import main
from klayout_tools.pex_net_correspondence import correspondence

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

METAL3, VIA3, METAL4, VIA4, METAL5 = 30, 49, 50, 66, 67
MIM, VMIM, TOPMETAL1 = 36, 129, 126
PAD = kdb.Box(-8000, 0, -4000, 4000)


def _stack(*, via3: bool = True, pad_copy: bool = False) -> kdb.Layout:
    """``cap_cmim`` whose bottom lead (``BOT``) drops from Metal5 to a Metal3
    lead through a Metal4 pad. ``via3=False`` leaves the Metal3 lead a net of
    its own under the pad, and ``pad_copy`` repeats the pad on ``50/7``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("STACK")
    boxes = [
        (MIM, kdb.Box(0, 0, 7000, 7000)),
        (TOPMETAL1, kdb.Box(0, 0, 10000, 7000)),
        (VMIM, kdb.Box(3000, 3000, 3420, 3420)),
        (METAL5, kdb.Box(-10000, -600, 7600, 7600)),
        (METAL4, PAD),
        (VIA4, kdb.Box(-6280, 2200, -6020, 2460)),
        (METAL3, kdb.Box(-13200, -500, -3500, 4500)),
    ]
    if via3:
        boxes.append((VIA3, kdb.Box(-6370, 1580, -6110, 1840)))
    for number, box in boxes:
        top.shapes(layout.layer(number, 0)).insert(box)
    if pad_copy:
        top.shapes(layout.layer(METAL4, 7)).insert(PAD)
    for number, text, x, y in [
        (TOPMETAL1, "PLUS", 8500, 3500),
        (METAL3, "BOT", -8500, 3000),
    ]:
        label = kdb.Text(text, kdb.Trans(x, y))
        top.shapes(layout.layer(number, 25)).insert(label)
    return layout


def _write_database(layout: kdb.Layout, path: Path) -> None:
    """The runset database of :func:`_stack`, with no layer keeping its stream
    layer/datatype."""
    lvs = kdb.LayoutVsSchematic(
        kdb.RecursiveShapeIterator(layout, layout.top_cell(), [])
    )

    def unnamed(number: int):
        drawn = lvs.make_layer(layout.layer(number, 0), f"drawn{number}")
        derived = drawn & drawn
        lvs.register(derived, f"derived{number}")
        return derived

    stack = [unnamed(n) for n in (METAL3, VIA3, METAL4, VIA4, METAL5)]
    mim, vmim, top_metal = (unnamed(n) for n in (MIM, VMIM, TOPMETAL1))
    lvs.extract_devices(
        kdb.DeviceExtractorCapacitor("cap_cmim", 1.5),
        {"P1": stack[-1], "P2": mim},
    )
    for region in (*stack, mim, vmim, top_metal):
        lvs.connect(region)
    for lower, upper in [
        *zip(stack, stack[1:], strict=False),
        (mim, vmim),
        (vmim, top_metal),
    ]:
        lvs.connect(lower, upper)
    for conductor, number in [(stack[0], METAL3), (top_metal, TOPMETAL1)]:
        text = lvs.make_text_layer(layout.layer(number, 25), f"text{number}")
        lvs.connect(conductor, text)
    lvs.extract_netlist()
    lvs.netlist().make_top_level_pins()
    lvs.write(str(path))


@pytest.fixture
def merged(tmp_path, monkeypatch, capsys):
    """Run the merged route over a :func:`_stack`; return the report's
    ``extraction`` block and the netlist's lines."""

    def run(*flags: str, **stack):
        layout = _stack(**stack)
        database = tmp_path / "stack.lvsdb"
        _write_database(layout, database)
        install_fake_runset(monkeypatch, tmp_path, {"database": database})
        gds = tmp_path / "stack.gds"
        layout.write(str(gds))
        deck = tmp_path / "sg13g2.lvs"
        deck.write_text("# runset\n")
        argv = ["pex", str(gds), "--top", "STACK", "--engine", "klayout-runset"]
        argv += ["--deck-file", str(deck), "--deck", "sg13g2", "--extract-only"]
        argv += ["--output", str(tmp_path / "leg.spice"), "--format", "json"]
        argv += ["--outdir", str(tmp_path / "art"), *flags]
        assert main(argv) == 4
        extraction = json.loads(capsys.readouterr().out)["extraction"]
        return extraction, (tmp_path / "leg.spice").read_text().splitlines()

    return run


def _matched(corr: dict) -> set[str]:
    return {entry["curated"] for entry in corr["matched"]}


@pytest.mark.parametrize(
    "flags",
    [(), ("--pins", "BOT,PLUS", "--rename-declared-pins")],
    ids=["no-pins", "declared-pins"],
)
def test_nested_pad_on_one_via_stack_is_matched_and_carries_its_rc(merged, flags):
    extraction, cards = merged(*flags)

    corr = extraction["net_correspondence"]
    assert _matched(corr) == {"BOT", "PLUS"}
    assert corr["unmatched_runset_nets"] == []
    assert corr["incomplete_geometry"] == []
    assert corr["disagreements"] == []
    (device,) = [c.split() for c in cards if c.startswith("X")]
    assert device[3] == "cap_cmim"
    # The capacitor's terminals sit on legs of BOT and PLUS, through their R.
    words = [c.split() for c in cards]
    for net in ("BOT", "PLUS"):
        (resistor,) = [w for w in words if w and w[0] == f"R{net}_plt0"]
        assert resistor[2] == net and resistor[1] in device[1:3]
        assert float(resistor[3]) > 0
        (capacitor,) = [w for w in words if w and w[0] == f"C{net}_plc"]
        assert capacitor[1] == net and float(capacitor[3]) > 0
    if flags:
        assert {p["declared"] for p in corr["declared_ports"]} == {"BOT", "PLUS"}
        assert ".SUBCKT STACK BOT PLUS" in cards


def test_pad_whose_probes_reach_another_net_stays_ambiguous(merged):
    """Without Via3 the Metal3 lead under the pad is another net, so which
    metal the pad is decides which net it reaches."""
    extraction, _ = merged(via3=False)

    corr = extraction["net_correspondence"]
    assert _matched(corr) == {"PLUS"}
    (gap,) = corr["incomplete_geometry"]
    assert gap["reason"] == "ambiguous_layer"
    assert sorted(gap["candidate_roles"]) == ["metal2", "metal3", "metal4"]
    assert "lone_outline" not in gap


def test_a_copy_of_the_nested_pad_is_still_disclosed(merged):
    """A second source layer with the pad's outline is a coincidence, which no
    probe agreement sets aside."""
    extraction, _ = merged(pad_copy=True)

    corr = extraction["net_correspondence"]
    assert _matched(corr) == {"PLUS"}
    (gap,) = corr["incomplete_geometry"]
    assert gap["coincident_layers"] == ["50/0", "50/7"]


@pytest.mark.parametrize(
    ("confirmed", "maybes", "settled"),
    [
        ([1], [1, 1], True),
        ([1], [1, None], False),  # one candidate role finds nothing there
        ([1], [1, 2], False),  # or another curated net
        ([], [1, 1], False),  # candidate probes alone never make a match
        ([1, 2], [1, 1], False),  # a split is not settled either
    ],
)
def test_lone_outline_settles_only_on_unanimous_agreement(confirmed, maybes, settled):
    def result(prefix, fragment, index, cluster):
        return {
            "name": f"{prefix}|metal{index}|1|{fragment}-0",
            "found": cluster is not None,
            "net": f"N{cluster}",
            "cluster_id": cluster,
        }

    probes = [result("kltcorr", 3, i, c) for i, c in enumerate(confirmed)]
    probes += [result("kltmaybe", 7, i, c) for i, c in enumerate(maybes)]
    gap = {"runset_cluster_id": 1, "layer_index": 7, "reason": "ambiguous_layer"}

    corr = correspondence(
        [{"name": "BUS", "net_id": 1}], probes, [], [{**gap, "lone_outline": True}]
    )

    assert corr["incomplete_geometry"] == (
        [] if settled else [gap | {"runset_net": "BUS"}]
    )
    assert bool(corr["matched"]) is settled
    assert corr["probe_count"] == len(probes)
