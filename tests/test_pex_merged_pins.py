"""The declared top interface of a merged runset PEX netlist."""

import json

import klayout.db as kdb
import pytest

import test_extract_runset as runset_fixtures
import test_pex_net_correspondence as fixtures
from helpers.extract_inverter_fixtures import (
    _make_sg13cmos5l_bare_gate_layout as _bare_gate_layout,
)
from klayout_tools.cli import main
from klayout_tools.pex_errors import PexError
from klayout_tools.pex_merged_pins import _resolve_ports, replace_port_header
from klayout_tools.pex_netlist_text import _subckt_interfaces
from test_asap7_finfet import M1, M1_PIN, _draw_device
from test_pex_net_correspondence import _merged
from test_pex_net_correspondence import fake_klayout as fake_klayout

fake_runset_process = runset_fixtures.fake_klayout


def test_curated_ports_reach_the_merged_spice_and_report(tmp_path, fake_klayout):
    report = _merged(tmp_path, fake_klayout, pins=frozenset({"VPWR", "A"}))
    source = (tmp_path / "leg.spice").read_text()
    assert _subckt_interfaces(source)["top"][1] == ["A", "VPWR"]
    assert report["pin_count"] == 2
    ports = report["net_correspondence"]["declared_ports"]
    assert [p["curated"] for p in ports] == ["A", "VPWR"]
    assert [(p["runset_cluster_id"], i) for i, p in enumerate(ports)] == sorted(
        [(n["net_id"], n["pin_index"]) for n in report["nets"] if n["pin"]],
        key=lambda pair: pair[1],
    )


@pytest.mark.parametrize(("pin", "cause"), [("MISSING", "missing"), ("Y", "ambiguous")])
def test_unresolved_declared_pin_refuses_atomic_output(
    tmp_path, fake_klayout, pin, cause
):
    target = tmp_path / "leg.spice"
    target.write_text("preserved\n")
    with pytest.raises(PexError, match=cause) as raised:
        _merged(tmp_path, fake_klayout, pins=frozenset({pin}))
    assert raised.value.code == "merged_pin_unresolved"
    assert ("--label-layer" in str(raised.value)) is (cause == "missing")
    assert target.read_text() == "preserved\n"


@pytest.mark.parametrize(
    ("texts", "drawn"),
    [
        ([(5, 25)], "The layout draws the text 'X' on 5/25, which is not read."),
        ([], "The layout draws no text 'X' on any layer."),
    ],
)
def test_missing_pin_names_the_label_layers_read_and_the_override(
    tmp_path, fake_klayout, texts, drawn
):
    target = tmp_path / "leg.spice"
    target.write_text("preserved\n")
    with pytest.raises(PexError) as raised:
        _merged(
            tmp_path,
            fake_klayout,
            pins=frozenset({"X"}),
            layout=lambda: _bare_gate_layout(*texts),
        )
    message = str(raised.value)
    assert raised.value.code == "merged_pin_unresolved"
    assert message.startswith("merged PEX pin 'X': missing")
    assert "no label 'X' was found on a net" in message
    assert "Label layers read: " in message
    assert "poly=5/2, metal0=8/2, " in message
    assert drawn in message
    assert "--label-layer <role>=<layer>/<datatype>" in message
    assert "replaces that role's label layer" in message
    assert target.read_text() == "preserved\n"


def test_missing_pin_lists_overridden_label_layers(tmp_path, fake_klayout):
    with pytest.raises(PexError) as raised:
        _merged(
            tmp_path,
            fake_klayout,
            pins=frozenset({"MISSING"}),
            label_layers={"poly": (5, 25), "metal0": None},
        )
    message = str(raised.value)
    assert "poly=5/25" in message
    assert "poly=5/2," not in message
    assert "metal0=" not in message


def test_missing_pin_text_on_a_read_layer_off_its_conductor(tmp_path, fake_klayout):
    with pytest.raises(PexError) as raised:
        _merged(
            tmp_path,
            fake_klayout,
            pins=frozenset({"X"}),
            layout=lambda: _bare_gate_layout((10, 2)),
        )
    message = str(raised.value)
    assert "draws the text 'X' on 10/2, which is read, but it names no net" in message
    assert "--label-layer" not in message


def test_missing_pin_whose_label_was_read_gets_no_layer_hint(tmp_path, fake_klayout):
    """A comma joins KLayout's label names, so this net is never promoted."""

    def layout_with_comma_label():
        layout = fixtures._make_sg13cmos5l_inverter_layout()
        layout.top_cell().shapes(layout.layer(8, 2)).insert(
            kdb.Text("P,Q", kdb.Trans(200, 500))
        )
        return layout

    with pytest.raises(PexError) as raised:
        _merged(
            tmp_path,
            fake_klayout,
            pins=frozenset({"P,Q"}),
            layout=layout_with_comma_label,
        )
    assert str(raised.value) == (
        "merged PEX pin 'P,Q': missing from the promoted curated nets"
    )


def test_promoted_asap7_pin_without_label_positions(
    tmp_path, monkeypatch, capsys, fake_runset_process
):
    gds = str(tmp_path / "device.gds")
    _draw_device().write(gds)
    assert (
        main(
            [
                "extract",
                gds,
                "--deck",
                "asap7",
                "--pins",
                "D",
                "--parasitics",
                "--no-netlist",
                "--format",
                "json",
            ]
        )
        == 0
    )
    curated = json.loads(capsys.readouterr().out)
    (drain,) = [net for net in curated["nets"] if net["name"] == "D"]
    assert drain["pin"] is True
    assert drain["pin_index"] == 0
    assert drain["label_positions_um"] == []

    def write_metal_lvsdb(gds, _schematic, output, *_options):
        layout = kdb.Layout()
        layout.read(gds)
        lvs = kdb.LayoutVsSchematic(
            kdb.RecursiveShapeIterator(layout, layout.top_cell(), [])
        )
        metal = lvs.make_layer(layout.layer(*M1), "m1")
        labels = lvs.make_text_layer(layout.layer(*M1_PIN), "m1_labels")
        lvs.connect(metal)
        lvs.connect(metal, labels)
        lvs.extract_netlist()
        lvs.write(output)

    monkeypatch.setattr(runset_fixtures, "_write_lvsdb", write_metal_lvsdb)
    deck_file = tmp_path / "metal.lvs"
    deck_file.write_text("# runset\n")
    target = tmp_path / "leg.spice"
    target.write_text("preserved\n")
    assert (
        main(
            [
                "pex",
                gds,
                "--engine",
                "klayout-runset",
                "--deck-file",
                str(deck_file),
                "--deck",
                "asap7",
                "--pins",
                "D",
                "--extract-only",
                "--output",
                str(target),
                "--outdir",
                str(tmp_path / "art"),
                "--format",
                "json",
            ]
        )
        == 1
    )
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "merged_pin_unresolved"
    assert error["message"] == (
        "merged PEX pin 'D': cannot bind the declared port: label positions "
        "are unavailable from curated FinFET extraction"
    )
    assert target.read_text() == "preserved\n"


def test_split_or_unmatched_cluster_cannot_supply_a_port(tmp_path, fake_klayout):
    fake_klayout["bridge_terminals"] = True
    fake_klayout["isolate_metals"] = True
    with pytest.raises(PexError, match="correspondence") as raised:
        _merged(tmp_path, fake_klayout, pins=frozenset({"A", "VGND"}))
    assert raised.value.code == "merged_pin_unresolved"
    assert "--label-layer" not in str(raised.value)
    # A probe did reach the cluster; its merge is the cause, not a missing one.
    assert "no probe reached" not in str(raised.value)


def test_a_bare_poly_gate_is_a_port_on_the_merged_leg(tmp_path, fake_klayout):
    """Issue #11841: the gate has no contact, metal or pin label, only a
    text on the deck's poly label layer. The curated leg promotes ``X``;
    with nothing in the metal stack to probe, the correspondence probes the
    runset cluster's own poly. ``X`` reaches the top header bound to the
    node the runset devices' gates sit on, and the source/drain nets are
    neither merged with nor matched to it."""
    report = _merged(
        tmp_path,
        fake_klayout,
        pins=frozenset({"X"}),
        layout=lambda: _bare_gate_layout((5, 2)),
    )
    corr = report["net_correspondence"]
    (port,) = corr["declared_ports"]
    assert (port["declared"], port["curated"]) == ("X", "X")
    # The bound runset node is the one every runset device's gate sits on,
    # and the written cards spell it with the port's name.
    assert {device["nets"]["g"] for device in report["devices"]} == {"X"}
    assert _subckt_interfaces((tmp_path / "leg.spice").read_text())["top"][1] == ["X"]
    assert [
        (net["name"], net["pin_index"]) for net in report["nets"] if net["pin"]
    ] == [("X", 0)]
    assert [
        (m["curated"], m["runset"]) for m in corr["matched"] if m["curated"] == "X"
    ] == [("X", port["runset"])]
    assert {m["curated"] for m in corr["matched"]} == {"VGND", "VPWR", "X", "Y"}
    assert corr["disagreements"] == []


def test_a_metal_less_pin_nothing_could_probe_is_refused_with_its_cause(
    tmp_path, fake_klayout
):
    """The runset stores a poly layer the correspondence cannot identify, so
    the gate gets no probe at all. The refusal says so, before simulation,
    and does not point at ``--label-layer``: the label was read."""
    fake_klayout["shaved_poly"] = True
    target = tmp_path / "leg.spice"
    target.write_text("preserved\n")
    with pytest.raises(PexError) as raised:
        _merged(
            tmp_path,
            fake_klayout,
            pins=frozenset({"X"}),
            layout=lambda: _bare_gate_layout((5, 2)),
        )
    message = str(raised.value)
    assert raised.value.code == "merged_pin_unresolved"
    assert message.startswith(
        "merged PEX pin 'X': no unique runset correspondence: no probe reached "
        "this net from the runset side"
    )
    assert "no metal or contact landing" in message
    assert "--label-layer" not in message
    assert target.read_text() == "preserved\n"


def test_unmatched_pin_refusal_names_its_cause():
    """A pin whose curated cluster matched nothing is refused with the
    cause: no probe reached it, the coordinate frame disagreed, or -- when a
    probe did reach it -- a split or merge, which keeps the bare text."""
    nets = [{"net_id": 3, "pin_index": 0, "label_positions_um": [{"text": "X"}]}]
    hit = [{"name": "kltcorr|metal0|1|0-0", "found": True, "net": "X", "cluster_id": 3}]
    cases = [
        (False, [], "no probe reached this net from the runset side", True),
        (False, [{"reason": "coordinate_mismatch"}], "(coordinate_mismatch)", False),
        (True, [], ": no unique runset correspondence", False),
    ]
    for reached, gaps, text, unprobed in cases:
        corr = {"matched": [], "disagreements": [], "incomplete_geometry": gaps}
        with pytest.raises(PexError) as raised:
            _resolve_ports(
                frozenset({"X"}), nets, corr, None, hit if reached else [], {1: "N"}
            )
        message = str(raised.value)
        assert raised.value.code == "merged_pin_unresolved"
        assert text in message
        assert ("no probe reached" in message) is unprobed
        assert "--label-layer" not in message


@pytest.mark.parametrize(("gapped", "implicated"), [(1, True), (2, False)])
def test_coincident_layers_are_named_only_for_the_nets_reaching_the_pin(
    gapped, implicated
):
    """Runset cluster 1 probes the pin's curated cluster; cluster 2 does not."""
    nets = [{"net_id": 3, "pin_index": 0, "label_positions_um": [{"text": "X"}]}]
    hit = {"name": "kltmaybe|metal1|1|0-0", "found": True, "cluster_id": 3}
    gap = {
        "runset_cluster_id": gapped,
        "runset_net": "N",
        "coincident_layers": ["8/0", "8/7"],
    }
    corr = {"matched": [], "incomplete_geometry": [gap]}
    with pytest.raises(PexError) as raised:
        _resolve_ports(frozenset({"X"}), nets, corr, None, [hit], {1: "N", 2: "M"})
    message = str(raised.value)
    assert message.startswith("merged PEX pin 'X': no unique runset correspondence")
    assert ("8/0, 8/7" in message) is implicated
    assert ("correspondence_ignore_layers" in message) is implicated
    assert message.endswith(". Runset nets whose probes reached this pin: N")


def test_runset_nets_reaching_a_pin_are_listed_once_in_name_order():
    """Confirmed and tentative probes both count as evidence; repeated hits and
    a net that reached only another cluster add nothing. A respelled net also
    gets the name the runset database carries."""
    nets = [{"net_id": 3, "pin_index": 0, "label_positions_um": [{"text": "X"}]}]
    probes = [
        {"name": f"{kind}|metal0|{runset}|0-{i}", "found": True, "cluster_id": hit}
        for i, (kind, runset, hit) in enumerate(
            [
                ("kltcorr", 2, 3),
                ("kltmaybe", 7, 3),
                ("kltcorr", 7, 3),
                ("kltcorr", 2, 3),
                ("kltcorr", 5, 4),
            ]
        )
    ]
    corr = {
        "matched": [],
        "incomplete_geometry": [],
        "runset_node_renames": [{"runset_cluster_id": 7, "original": "XB.vb1"}],
    }
    names = {2: "\\$2", 5: "OTHER", 7: "XB_vb1"}
    with pytest.raises(PexError) as raised:
        _resolve_ports(frozenset({"X"}), nets, corr, None, probes, names)
    assert str(raised.value) == (
        "merged PEX pin 'X': no unique runset correspondence. Runset nets whose "
        "probes reached this pin: XB_vb1 ('XB.vb1' in the runset database), \\$2"
    )


@pytest.mark.parametrize("isolate_metals", [False, True])
def test_cli_names_the_runset_nets_competing_for_a_declared_pin(
    tmp_path, fake_klayout, capsys, isolate_metals
):
    """Issue #12348: isolating the metals leaves runset nets \\$1 and \\$10 on
    the curated net ``A``. The other labelled nets are split the same way and
    must not be listed. The joined control binds ``A`` to \\$1."""
    fake_klayout["isolate_metals"] = isolate_metals
    gds = tmp_path / "inv.gds"
    fixtures._write_fixture(str(gds))
    deck_file = tmp_path / "pdk.lvs"
    deck_file.write_text("# runset\n")
    target = tmp_path / "leg.spice"
    target.write_bytes(b"preserved\n")
    code = main(
        ["pex", str(gds), "--engine", "klayout-runset", "--deck", "sg13cmos5l"]
        + ["--deck-file", str(deck_file), "--top", "TOP", "--critical-net-all"]
        + ["--pins", "A", "--extract-only", "--format", "json"]
        + ["--output", str(target), "--outdir", str(tmp_path / "art")]
    )
    captured = capsys.readouterr()
    if not isolate_metals:
        assert code == 4  # extract-only grades nothing
        corr = json.loads(captured.out)["extraction"]["net_correspondence"]
        (port,) = corr["declared_ports"]
        assert (port["declared"], port["runset"]) == ("A", "\\$1")
        assert _subckt_interfaces(target.read_text())["top"][1] == ["A"]
        return
    assert code == 1
    error = json.loads(captured.err)["error"]
    assert error["code"] == "merged_pin_unresolved"
    assert error["message"] == (
        "merged PEX pin 'A': no unique runset correspondence. Runset nets whose "
        "probes reached this pin: \\$1, \\$10"
    )
    assert target.read_bytes() == b"preserved\n"


@pytest.mark.parametrize(
    ("rename", "expected"), [(False, "SUPPLY|VPWR"), (True, "VPWR")]
)
def test_pin_alias_uses_curated_spelling(
    tmp_path, fake_klayout, monkeypatch, rename, expected
):
    def fixture_with_alias(path):
        layout = fixtures._make_sg13cmos5l_inverter_layout()
        layout.top_cell().shapes(layout.layer(8, 2)).insert(
            kdb.Text("SUPPLY", kdb.Trans(200, 2500))
        )
        layout.write(path)

    monkeypatch.setattr(fixtures, "_write_fixture", fixture_with_alias)
    report = _merged(
        tmp_path, fake_klayout, pins=frozenset({"A", "VPWR"}), rename=rename
    )
    assert report["rename_declared_pins"] is rename
    spice = (tmp_path / "leg.spice").read_text()
    assert _subckt_interfaces(spice)["top"][1] == ["A", expected]
    assert [p["curated"] for p in report["net_correspondence"]["declared_ports"]] == [
        "A",
        expected,
    ]
    # The port's node reaches the devices as the hub or as one of its legs.
    assert any(
        token.split("__kltt")[0] == expected
        for line in spice.splitlines()
        if line.startswith("X")
        for token in line.split()[1:-1]
    )


def test_pin_name_collision_on_an_unrelated_runset_net_is_refused(
    tmp_path, fake_klayout
):
    baseline = _merged(tmp_path, fake_klayout)
    matches = baseline["net_correspondence"]["matched"]
    other = next(m["runset"] for m in matches if m["curated"] == "VGND")
    fake_klayout["net_labels"] = {other.lstrip("\\"): "VPWR"}
    original = (tmp_path / "leg.spice").read_bytes()
    with pytest.raises(PexError, match="ambiguous SPICE node name") as raised:
        _merged(tmp_path, fake_klayout, pins=frozenset({"VPWR"}))
    assert "--label-layer" not in str(raised.value)
    assert (tmp_path / "leg.spice").read_bytes() == original


def test_port_header_retains_parameter_defaults_and_wraps_long_lists():
    names = [f"PORT_{i:02}" for i in range(40)]
    lines = [
        ".SUBCKT TOP OLD1\n",
        "+ OLD2 params: gain=2\n",
        "R1 OLD1 OLD2 5\n",
        ".ENDS TOP\n",
    ]
    replace_port_header(lines, 0, "TOP", [{"curated": n} for n in names])
    assert _subckt_interfaces("".join(lines))["top"][1] == names
    assert "+ params: gain=2\n" in lines
    assert max(len(line.rstrip()) for line in lines) <= 80
    assert lines[-2:] == ["R1 OLD1 OLD2 5\n", ".ENDS TOP\n"]
