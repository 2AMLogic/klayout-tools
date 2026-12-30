"""The merged runset leg's ``--critical-net*`` selectors (issue #11075).

The cases run the whole merged route on the faked-subprocess layer
``tests/test_pex_net_correspondence.py`` uses: the runset subprocess is
stubbed and writes a real ``.lvsdb`` over a device-less layout of three
same-level wires, while the curated ``sg13g2`` leg, which curates
``metal_sidewalls``, runs for real in-process. ``AGR`` and ``VIC`` face each
other across 0.22 um, inside Metal2's own 0.42 um lookback, so that pair
couples; ``FAR`` sits 0.50 um from ``VIC`` and does not. Other wire sets are
``(name, left edge in dbu)`` rows of the same 2 x 1 um wire.
"""

from __future__ import annotations

import json
import subprocess

import klayout.db as kdb
import pytest

from helpers.parasitics_file_fixtures import curated_document, write_file
from klayout_tools.cli import main
from klayout_tools.pex import run_pex
from klayout_tools.pex_errors import PexError
from klayout_tools.pex_merged_leg import merged_runset_extract
from klayout_tools.pex_runset import PexExtractOptions, PexRunset, extraction_fields

#: The wire layout's layers, as ``tests/test_extract_lateral_coupling.py``
#: draws them for sg13g2: Metal2.drawing and Metal2.text.
METAL2, METAL2_TEXT = (10, 0), (10, 25)
#: 1 um of facing edge at Metal2's 0.040981 fF/um ``defaultsidewall``.
AGR_VIC_LATERAL_F = 4.0981e-17
#: The coupling card the lateral pass adds between the two matched hubs.
AGR_VIC_CARD = f"CAGR_VIC_plcc AGR__kltph VIC__kltph {AGR_VIC_LATERAL_F:g}"


WIRES = (("AGR", 0), ("VIC", 2220), ("FAR", 4720))


def _make_wire_layout(wires=WIRES) -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for name, left in wires:
        top.shapes(layout.layer(*METAL2)).insert(kdb.Box(left, 0, left + 2000, 1000))
        top.shapes(layout.layer(*METAL2_TEXT)).insert(
            kdb.Text(name, kdb.Trans(left + 1000, 500))
        )
    return layout


def _write_lvsdb(gds: str, schem: str, out: str, drop: kdb.Box | None) -> None:
    """Stand in for the PDK runset: one net per wire. ``drop`` erases every
    wire it overlaps from the runset's own view, a connectivity the two
    engines disagree about."""
    ly = kdb.Layout()
    ly.read(gds)
    top = ly.top_cell()
    if drop is not None:
        metal = top.shapes(ly.layer(*METAL2))
        for shape in list(metal.each()):
            if drop.overlaps(shape.bbox()):
                metal.erase(shape)
    l2n = kdb.LayoutVsSchematic(kdb.RecursiveShapeIterator(ly, ly.top_cell(), []))
    l2n.connect(l2n.make_layer(ly.layer(*METAL2), "Metal2"))
    l2n.extract_netlist()
    l2n.netlist().make_top_level_pins()
    ref = kdb.Netlist()
    ref.read(schem, kdb.NetlistSpiceReader())
    l2n.reference = ref
    l2n.compare(kdb.NetlistComparer())
    l2n.write(out)


@pytest.fixture
def wire_runset(monkeypatch, tmp_path):
    """Replace the runset subprocess; ``state["drop"]`` is the box the fake
    runset does not see."""
    state: dict = {"drop": None, "runs": 0}
    fake_bin = tmp_path / "klayout"
    fake_bin.write_text("#!/bin/sh\n")
    fake_bin.chmod(0o755)
    monkeypatch.setenv("KLT_KLAYOUT_BINARY", str(fake_bin))
    real_run = subprocess.run

    def fake_run(cmd, *a, **kw):
        if cmd[0] != str(fake_bin):
            return real_run(cmd, *a, **kw)
        if cmd[1:] == ["-v"]:
            return subprocess.CompletedProcess(cmd, 0, "KLayout 0.30.12\n", "")
        state["runs"] += 1
        args = dict(c.split("=", 1) for c in cmd if "=" in c and c != "-rd")
        _write_lvsdb(args["input"], args["schematic"], args["report"], state["drop"])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return state


def _inputs(tmp_path, name, wires=WIRES):
    work = tmp_path / name
    work.mkdir()
    gds = work / "wires.gds"
    _make_wire_layout(wires).write(str(gds))
    deck_file = work / "pdk.lvs"
    deck_file.write_text("# runset\n")
    return str(gds), str(deck_file)


def _merged_wires(tmp_path, name="leg", wires=WIRES, **selectors):
    """One merged run over the wires through the installed fake runset."""
    gds, deck_file = _inputs(tmp_path, name, wires)
    report = merged_runset_extract(
        layout_path=gds,
        output=str(tmp_path / name / "leg.spice"),
        runset=PexRunset(deck_file=deck_file),
        deck_name="sg13g2",
        options=PexExtractOptions(top="TOP", **selectors),
    )
    return report, (tmp_path / name / "leg.spice").read_text()


def _plcc(text):
    return [line for line in text.splitlines() if "_plcc" in line]


def test_selector_adds_the_lateral_term_to_the_coupling_card(tmp_path, wire_runset):
    """The one line a selector adds is the coupling card between the two
    matched hubs; every other card is the one the unselected leg wrote."""
    plain, plain_text = _merged_wires(tmp_path, "plain")
    selected, selected_text = _merged_wires(tmp_path, "selected", critical_nets=["VIC"])

    assert _plcc(plain_text) == []
    assert _plcc(selected_text) == [AGR_VIC_CARD]
    assert [
        line for line in selected_text.splitlines() if line != AGR_VIC_CARD
    ] == plain_text.splitlines()
    assert selected["parasitics"]["critical_nets"] == ["VIC"]
    assert selected["parasitics"]["lateral_coupling"] == "computed"
    assert selected["net_correspondence"]["attached_card_count"] == 8
    assert plain["net_correspondence"]["attached_card_count"] == 7
    assert plain["parasitics"] == {"model": selected["parasitics"]["model"]}
    assert "critical_net_warnings" not in plain
    assert selected["net_correspondence"]["omitted_couplings"] == []


def test_pattern_and_all_forms_echo_the_curated_names_they_resolved_to(
    tmp_path, wire_runset
):
    """The selectors resolve against the curated leg's net names, and the
    echo is the resolved set, as on the default engine."""
    cases = [
        ({"critical_net_patterns": ["V*"]}, ["VIC"]),
        ({"critical_net_all": True}, ["AGR", "FAR", "VIC"]),
        ({"critical_net_all": True, "critical_net_excludes": ["F*"]}, ["AGR", "VIC"]),
    ]
    for index, (selectors, echoed) in enumerate(cases):
        report, text = _merged_wires(tmp_path, f"p{index}", **selectors)

        assert report["parasitics"]["critical_nets"] == echoed
        assert report["parasitics"]["lateral_coupling"] == "computed"
        assert _plcc(text) == [AGR_VIC_CARD]


def test_selector_that_matches_no_net_is_reported_not_ignored(tmp_path, wire_runset):
    """A selector naming nothing is echoed and warned about, exactly as
    ``klt extract`` reports it, and adds no card."""
    report, text = _merged_wires(tmp_path, "exact", critical_nets=["NOPE"])
    pattern, pattern_text = _merged_wires(
        tmp_path, "pattern", critical_net_patterns=["Z*"]
    )

    assert report["parasitics"]["critical_nets"] == ["NOPE"]
    assert report["warnings"][-1].startswith(
        "--critical-net name(s) 'NOPE' match no net"
    )
    assert pattern["parasitics"]["critical_nets"] == []
    assert pattern["warnings"][-1].startswith(
        "--critical-net-pattern pattern(s) 'Z*' match no net"
    )
    assert _plcc(text) == []
    assert _plcc(pattern_text) == []
    for run in (report, pattern):
        # Requested-ness, not matched-ness: the pass ran and found nothing.
        assert run["parasitics"]["lateral_coupling"] == "computed"
        assert run["net_correspondence"]["attached_card_count"] == 7


def test_unmatched_endpoint_stays_in_omitted_couplings(tmp_path, wire_runset):
    """The runset does not see ``VIC``, so the pair the lateral pass found
    has an endpoint no hub names: it is listed, never guessed onto a node."""
    wire_runset["drop"] = kdb.Box(2220, 0, 4220, 1000)
    report, text = _merged_wires(tmp_path, "dropped", critical_nets=["VIC"])

    curated = [entry["curated"] for entry in report["net_correspondence"]["matched"]]
    assert curated == ["AGR", "FAR"]
    assert report["net_correspondence"]["unmatched_curated_nets"] == ["VIC"]
    assert report["net_correspondence"]["omitted_couplings"] == [
        {"curated_nets": ["AGR", "VIC"], "reason": "unmatched_endpoint"}
    ]
    assert report["parasitics"]["critical_nets"] == ["VIC"]
    assert _plcc(text) == []


def test_envelope_echoes_the_selector_and_its_warnings(tmp_path, wire_runset):
    """``klt pex`` reads the merged leg's echo into ``extraction`` and its
    selector warnings into the envelope's own ``warnings``."""
    gds, deck_file = _inputs(tmp_path, "envelope")
    envelope = run_pex(
        gds,
        [],
        "sg13g2",
        output=str(tmp_path / "envelope" / "out.spice"),
        artifacts_dir=str(tmp_path / "envelope" / "art"),
        extract_only=True,
        runset=PexRunset(deck_file=deck_file),
        critical_nets=["VIC", "NOPE"],
    )

    extraction = envelope["extraction"]
    assert extraction["critical_nets"] == ["VIC", "NOPE"]
    assert extraction["lateral_coupling"] == "computed"
    assert extraction["parasitics_carried"] is True
    assert any(
        "--critical-net name(s) 'NOPE' match no net" in w for w in envelope["warnings"]
    )
    assert AGR_VIC_CARD in (tmp_path / "envelope" / "out.spice").read_text()


def test_text_output_states_the_lateral_capability(tmp_path, wire_runset, capsys):
    gds, deck_file = _inputs(tmp_path, "text")
    code = main(
        [
            "pex",
            gds,
            "--engine",
            "klayout-runset",
            "--deck-file",
            deck_file,
            "--deck",
            "sg13g2",
            "--critical-net",
            "VIC",
            "--extract-only",
        ]
    )

    assert code == 4  # extract-only: ran, graded nothing (`not_checked`)
    out = capsys.readouterr().out
    assert "critical_nets: VIC\n" in out
    assert "lateral_coupling: computed\n" in out


def test_lateral_coupling_is_absent_without_a_selector_or_off_the_merged_route():
    """The field is additive: only a merged leg given a selector carries it,
    so a plain runset leg and an unselected merged leg read as before."""
    stub = {
        "engine": "klayout-runset",
        "device_counts": {},
        "params_not_carried": {},
        "extra_circuits": [],
    }
    assert "lateral_coupling" not in extraction_fields(stub)
    merged = {**stub, "net_correspondence": {"attached_card_count": 0}}
    assert "lateral_coupling" not in extraction_fields(merged)
    unmodelled = {**merged, "parasitics": {"lateral_coupling": "unmodelled"}}
    assert extraction_fields(unmodelled)["lateral_coupling"] == "unmodelled"


def test_pairs_that_join_to_one_spelling_get_distinct_instance_names(
    tmp_path, wire_runset
):
    """``(A, B_C)`` and ``(A_B, C)`` both join to ``CA_B_C_plcc``; a repeated
    instance name makes the simulator reject the whole circuit."""
    wires = (("A", 0), ("B_C", 2220), ("A_B", 10000), ("C", 12220))
    report, text = _merged_wires(tmp_path, "pairs", wires=wires, critical_net_all=True)

    value = f"{AGR_VIC_LATERAL_F:g}"
    assert _plcc(text) == [
        f"CA_B_C_plcc A__kltph B_C__kltph {value}",
        f"CA_B_C_plcc_1 A_B__kltph C__kltph {value}",
    ]
    assert report["net_correspondence"]["omitted_couplings"] == []
    names = [
        line.split()[0].casefold()
        for line in text.splitlines()
        if line.startswith(("R", "C"))
    ]
    assert len(names) == len(set(names))


@pytest.mark.parametrize("name", ["kltcorr|metal1|2|1-0", "clock"])
def test_probe_selector_is_refused_before_any_extraction(tmp_path, wire_runset, name):
    """The correspondence's internal probes are not caller inputs: neither a
    guessed internal name nor an unknown one reaches the curated leg."""
    with pytest.raises(PexError) as refused:
        _merged_wires(tmp_path, "probe", critical_nets=["VIC", f"probe:{name}"])

    message = str(refused.value)
    assert "`klt pex` takes no --probe" in message
    assert f"literal:probe:{name}" in message
    assert message.count("kltcorr") == (3 if name.startswith("kltcorr") else 0)
    assert wire_runset["runs"] == 0
    assert not (tmp_path / "probe" / "leg.spice").exists()


def test_literal_prefix_names_a_net_spelled_like_a_probe_selector(
    tmp_path, wire_runset
):
    wires = (("probe:clk", 0), ("VIC", 2220))
    report, text = _merged_wires(
        tmp_path, "literal", wires=wires, critical_nets=["literal:probe:clk"]
    )

    assert report["parasitics"]["critical_nets"] == ["probe:clk"]
    assert len(_plcc(text)) == 1
    assert report["net_correspondence"]["omitted_couplings"] == []


def test_node_spelled_like_a_card_does_not_rename_that_card(tmp_path, wire_runset):
    """Node and instance names are separate SPICE namespaces. A testbench
    addresses a card by name, so a net label must not move it."""
    wires = (("A", 0), ("RA_plr", 2220))
    _, text = _merged_wires(tmp_path, "namespaces", wires=wires)

    cards = [line.split() for line in text.splitlines()]
    assert [c[1:3] for c in cards if c[:1] == ["RA_plr"]] == [["A", "A__kltph"]]
    assert not any(c[0].startswith("RA_plr_") for c in cards if c)


@pytest.mark.parametrize(
    ("deck", "pins", "selector", "expected"),
    [
        ("sg13g2", ["--pins", "VIC"], "VIC", []),
        ("sg13g2", ["--pins", "VIC"], "NOPE", ["name(s) 'NOPE' match no net"]),
        # This deck reads `.pin` labels, so the `.text` ones name nothing.
        (
            "sg13cmos5l",
            [],
            "VIC",
            ["name(s) 'VIC' match no net", "curates no lateral (same-layer) coupling"],
        ),
    ],
)
def test_only_the_selections_own_warnings_reach_the_envelope(
    tmp_path, wire_runset, capsys, deck, pins, selector, expected
):
    """Another diagnostic quoting a layout label that spells the flag is not
    a selector warning."""
    wires = (("VIC", 0), ("aux--critical-net", 2220))
    gds, deck_file = _inputs(tmp_path, "source", wires)
    engine = ["--engine", "klayout-runset", "--deck-file", deck_file, "--deck", deck]
    selection = [*pins, "--critical-net", selector]
    code = main(["pex", gds, *engine, *selection, "--extract-only", "--format", "json"])

    captured = capsys.readouterr()
    assert code == 4, captured.err  # extract-only: ran, graded nothing
    warnings = json.loads(captured.out).get("warnings", [])
    assert not any("kept 1 net(s) internal" in w for w in warnings)
    selected = [w for w in warnings if "--critical-net" in w]
    assert len(selected) == len(expected)
    assert all(fragment in w for fragment, w in zip(expected, selected, strict=True))


@pytest.mark.parametrize(
    "sidewall_ff_um, value, carried", [(1e-8, "0", False), (0.04, "4e-17", True)]
)
def test_a_coupling_value_that_rounds_to_zero_is_written_but_carries_nothing(
    tmp_path, wire_runset, sidewall_ff_um, value, carried
):
    """Issue #12071: with no ground C and the R unwritten, a sidewall term
    the curated report rounds to zero leaves an electrically empty leg, which
    must not count towards signoff's parasitics."""
    doc = curated_document("sg13g2")
    for metal in doc["metals"]:
        metal.update(cap_area_ff_um2=0.0, cap_perim_ff_um=0.0)
    doc["metal_overlaps"] = [None] * len(doc["metal_overlaps"])
    doc["metal_sidewalls"][1] = sidewall_ff_um
    report, text = _merged_wires(
        tmp_path,
        critical_nets=["VIC"],
        unmapped_net_resistance="unwritten",
        parasitics_file=str(write_file(tmp_path, doc)),
    )

    corr = report["net_correspondence"]
    assert {row["topology"] for row in corr["series_resistance"]} == {"unwritten"}
    assert _plcc(text) == [f"CAGR_VIC_plcc AGR VIC {value}"]
    assert corr["attached_card_count"] == int(carried)
    assert extraction_fields(report)["parasitics_carried"] is carried


def test_the_default_form_writes_the_cards_a_submitted_manifest_fingerprints(
    tmp_path, wire_runset
):
    """The literal cards the writer before ``--unmapped-net-resistance`` wrote
    for this run, zero-valued coupling card included. A bare ``--attach`` of a
    manifest submitted then rebuilds the netlist and compares its hash, so
    these must not change."""
    doc = curated_document("sg13g2")
    doc["metal_sidewalls"][1] = 1e-8
    report, text = _merged_wires(
        tmp_path,
        critical_nets=["VIC"],
        parasitics_file=str(write_file(tmp_path, doc)),
    )

    assert text[text.index(".GLOBAL") :].splitlines() == [
        ".GLOBAL vsubs",
        ".SUBCKT TOP",
        "RAGR_plr AGR AGR__kltph 0.176",
        "CAGR_plc AGR__kltph vsubs 2.45148e-16",
        "RFAR_plr FAR FAR__kltph 0.176",
        "CFAR_plc FAR__kltph vsubs 2.45148e-16",
        "RVIC_plr VIC VIC__kltph 0.176",
        "CVIC_plc VIC__kltph vsubs 2.45148e-16",
        "CAGR_VIC_plcc AGR__kltph VIC__kltph 0",
        "Rvsubs_dctie vsubs 0 1e+12",
        ".ENDS TOP",
    ]
    # The zero capacitor is the one card of the eight that carries nothing.
    assert report["net_correspondence"]["attached_card_count"] == 7
