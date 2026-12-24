"""SPICE card placement and cluster identity in the merged runset leg, and
that leg's ``--critical-net*`` selectors (issue #11075).

The selector cases run the whole merged route on the faked-subprocess layer
``tests/test_pex_net_correspondence.py`` uses: the runset subprocess is
stubbed and writes a real ``.lvsdb`` over a device-less layout of three
same-level wires, while the curated ``sg13g2`` leg, which curates
``metal_sidewalls``, runs for real in-process. ``AGR`` and ``VIC`` face each
other across 0.22 um, inside Metal2's own 0.42 um lookback, so that pair
couples; ``FAR`` sits 0.50 um from ``VIC`` and does not.
"""

from __future__ import annotations

import subprocess

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.pex import run_pex
from klayout_tools.pex_merged_leg import merge_parasitics, merged_runset_extract
from klayout_tools.pex_runset import PexExtractOptions, PexRunset, extraction_fields

#: The wire layout's layers, as ``tests/test_extract_lateral_coupling.py``
#: draws them for sg13g2: Metal2.drawing and Metal2.text.
METAL2, METAL2_TEXT = (10, 0), (10, 25)
#: 1 um of facing edge at Metal2's 0.040981 fF/um ``defaultsidewall``.
AGR_VIC_LATERAL_F = 4.0981e-17
#: The coupling card the lateral pass adds between the two matched hubs.
AGR_VIC_CARD = f"CAGR_VIC_plcc AGR__kltph VIC__kltph {AGR_VIC_LATERAL_F:g}"


def test_merge_writer_preserves_pin_order_and_untouched_nets(tmp_path):
    child = ".SUBCKT CHILD \\$1 A vsubs\nXsub \\$1 A vsubs nmos\n.ENDS CHILD\n"
    other = ".subckt OTHER \\$1\nXo \\$1 G nmos\n.ends\n"
    leg = tmp_path / "leg.spice"
    leg.write_text(
        "* extracted by klt extract --engine klayout-runset --deck-file p.lvs\n"
        "* no parasitics: this engine extracts devices and connectivity only\n"
        + child
        + "* cell TOP\n"
        ".SUBCKT TOP \\$1 \\$2 keepme\n"
        "X$1 \\$1 \\$2 keepme nmos\n"
        "Xsub \\$1\n+ keepme \\$1 p=1\n"
        ".ENDS TOP\n" + other
    )
    cards = merge_parasitics(
        str(leg),
        top="TOP",
        substrate="vsubs",
        curated_nets=[{"name": "A", "net_id": 1}],
        all_runset_nets=["\\$1", "\\$2", "keepme"],
        parasitics={
            "nets": [
                {
                    "net": "A",
                    "net_id": 1,
                    "resistance_ohm": 0.5,
                    "capacitance_ff": 2.0,
                    "coupled": [],
                },
                {  # unmatched curated net: its card is dropped, not guessed
                    "net": "B",
                    "net_id": 2,
                    "resistance_ohm": 9.0,
                    "capacitance_ff": 9.0,
                    "coupled": [],
                },
            ],
            "substrate_dc_tie": {
                "resistance_ohm": 1e12,
                "nets": [{"net": "vsubs", "device": "Rvsubs_dctie"}],
            },
        },
        deck_name="sg13cmos5l",
        report_block={
            "matched": [{"runset": "\\$1", "curated": "A", "cluster_id": 1}],
            "unmatched_runset_nets": ["\\$2"],
            "disagreements": [],
        },
    )
    text = leg.read_text()
    assert child in text and other in text
    assert text.index(child) < text.index("RA_plr") < text.index(".ENDS TOP")
    assert cards == 3  # R + C + the substrate tie; B contributed none
    assert ".SUBCKT TOP A \\$2 keepme\n" in text  # renamed in place, order kept
    assert "X$1 A \\$2 keepme nmos" in text
    assert "Xsub A\n+ keepme \\$1 p=1\n" in text
    assert "RA_plr A A__kltph 0.5" in text
    assert "CA_plc A__kltph vsubs_1 2e-15" in text
    assert "Rvsubs_1_dctie vsubs_1 0 1e+12" in text
    assert ".GLOBAL vsubs_1\n" in text
    assert not any(
        line.startswith(("R", "C")) and " 9" in line for line in text.splitlines()
    )


def test_writer_uses_cluster_rc_and_only_unambiguous_couplings(tmp_path):
    leg = tmp_path / "leg.spice"
    leg.write_text(".subckt TOP body left right a b\n.ends\n")
    matches = [
        ("right", "Y", 12),
        ("left", "Y", 11),
        ("body", "vsubs", 13),
        ("a", "A", 14),
        ("b", "B", 15),
    ]
    corr = {
        "matched": [
            {"runset": node, "curated": label, "cluster_id": i}
            for node, label, i in matches
        ],
        "unmatched_runset_nets": [],
        "disagreements": [],
    }
    nets = [
        {
            "net": label,
            "net_id": i,
            "resistance_ohm": i,
            "capacitance_ff": 10 * i,
            "coupled": [{"net": "B", "capacitance_ff": 5}]
            if label in ("A", "Y")
            else [],
        }
        for _, label, i in reversed(matches)
        if label != "vsubs"
    ]
    count = merge_parasitics(
        str(leg),
        top="TOP",
        all_runset_nets=[m[0] for m in matches],
        curated_nets=[{"name": label, "net_id": i} for _, label, i in matches],
        substrate="vsubs",
        deck_name="fixture",
        report_block=corr,
        parasitics={
            "nets": nets,
            "substrate_dc_tie": {"nets": [{"net": "vsubs"}], "resistance_ohm": 1e12},
        },
    )
    text = leg.read_text()
    assert count == 10  # four R/C pairs, one coupling and one substrate tie
    assert "Rleft_plr left left__kltph 11\n" in text
    assert "Rright_plr right right__kltph 12\n" in text
    assert "Cleft_plc left__kltph body 1.1e-13\n" in text
    assert "Cright_plc right__kltph body 1.2e-13\n" in text
    assert "Ca_b_plcc a__kltph b__kltph 5e-15\n" in text
    assert corr["omitted_couplings"] == [
        {"curated_nets": ["B", "Y"], "reason": "ambiguous_label"}
    ]
    assert corr["substrate_return"]["runset"] == "body"
    assert "Rbody_dctie body 0 1e+12" in text
    assert ".GLOBAL" not in text


# --------------------------------------------------------------------------- #
# --critical-net* on the merged route (issue #11075)
# --------------------------------------------------------------------------- #


def _make_wire_layout() -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for name, left in (("AGR", 0), ("VIC", 2220), ("FAR", 4720)):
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
    state: dict = {"drop": None}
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
        args = dict(c.split("=", 1) for c in cmd if "=" in c and c != "-rd")
        _write_lvsdb(args["input"], args["schematic"], args["report"], state["drop"])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return state


def _inputs(tmp_path, name):
    work = tmp_path / name
    work.mkdir()
    gds = work / "wires.gds"
    _make_wire_layout().write(str(gds))
    deck_file = work / "pdk.lvs"
    deck_file.write_text("# runset\n")
    return str(gds), str(deck_file)


def _merged(tmp_path, name="leg", **selectors):
    """One merged run over the wires through the installed fake runset."""
    gds, deck_file = _inputs(tmp_path, name)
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
    plain, plain_text = _merged(tmp_path, "plain")
    selected, selected_text = _merged(tmp_path, "selected", critical_nets=["VIC"])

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
        report, text = _merged(tmp_path, f"p{index}", **selectors)

        assert report["parasitics"]["critical_nets"] == echoed
        assert report["parasitics"]["lateral_coupling"] == "computed"
        assert _plcc(text) == [AGR_VIC_CARD]


def test_selector_that_matches_no_net_is_reported_not_ignored(tmp_path, wire_runset):
    """A selector naming nothing is echoed and warned about, exactly as
    ``klt extract`` reports it, and adds no card."""
    report, text = _merged(tmp_path, "exact", critical_nets=["NOPE"])
    pattern, pattern_text = _merged(tmp_path, "pattern", critical_net_patterns=["Z*"])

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
    report, text = _merged(tmp_path, "dropped", critical_nets=["VIC"])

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
