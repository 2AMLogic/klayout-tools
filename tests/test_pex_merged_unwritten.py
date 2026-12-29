"""The merged runset leg's ``unwritten`` form for a net nothing mapped
(issue #12071): ``--unmapped-net-resistance unwritten`` leaves the net's R
out and hangs its capacitors on its own node, the report says so, and every
net kept in the screening ``shielding`` form is warned about."""

from __future__ import annotations

import json

import pytest

from helpers.merged_runset_fake import install_fake_runset
from klayout_tools.pex_asap7 import with_fidelity_warnings
from klayout_tools.pex_boundary_paths import _MERGED_RESISTANCE_SCOPE
from klayout_tools.pex_errors import PexError
from klayout_tools.pex_merged_cards import MERGED_MODEL_RESISTANCE
from klayout_tools.pex_merged_flags import (
    SHIELDING_RESISTANCE_WARNINGS,
    carry_shielding_resistance_warning,
    shielding_resistance_warnings,
)
from klayout_tools.pex_merged_leg import merge_parasitics
from klayout_tools.pex_merged_terminals import SHIELDING, UNWRITTEN, NetResistance
from klayout_tools.pex_runset import (
    PexExtractOptions,
    PexRunset,
    run_extract_leg,
)
from test_extract_runset import fake_klayout as fake_klayout
from test_pex_merged_cards import DRIVER, LEG, RECEIVER, _runset_devices, _write
from test_pex_net_correspondence import _merged


@pytest.fixture
def corr_klayout(monkeypatch, tmp_path):
    """``tests/test_pex_net_correspondence.py``'s fake runset, which leaves
    the gate metal apart from the poly so no terminal join maps a device."""
    state = {"isolate_metals": False, "bridge_terminals": False}
    install_fake_runset(monkeypatch, tmp_path, state)
    return state


NOTHING_MAPPED = dict(
    runset=_runset_devices(
        ("$1", {**RECEIVER["nets"], "b": "$7"}), ("$2", {**DRIVER["nets"], "b": "$7"})
    ),
    leg=LEG.replace("VGND NMOS", "$7 NMOS"),
)
_NO_DEVICES = {
    "runset_devices": None,
    "runset_nets": None,
    "curated_devices": None,
}


# --------------------------------------------------------------------------- #
# Writer layer: the cards and the report rows
# --------------------------------------------------------------------------- #


def test_a_net_with_nothing_mapped_keeps_its_capacitor_and_writes_no_r(tmp_path):
    """Issue #12071's acceptance case at the writer: the ground capacitor
    hangs on the net's own node, no series R or ``__kltph`` hub is written,
    and the row reports the whole R as not written."""
    text, corr, count = _write(
        tmp_path, **NOTHING_MAPPED, overrides={"unmapped_net_resistance": UNWRITTEN}
    )
    lines = text.splitlines()
    assert "X$2 VGND M N $7 NMOS" in lines  # every terminal stays on the net
    assert "CN_plc N vsubs 1e-15" in lines
    assert not any("_plr" in card or "__kltph" in card for card in lines)
    net = corr["series_resistance"][0]
    assert net["topology"] == "unwritten" and net["hub"] == "N"
    assert net["written_resistance_ohm"] == 0.0
    assert net["unwritten_resistance_ohm"] == net["resistance_ohm"] == 1.0
    assert net["legs"] == []
    # The unmapped terminals are still accounted for, with their reasons.
    assert [row["reason"] for row in net["unmapped_terminals"]] == [
        "device_mismatch",
        "device_mismatch",
        "device_mismatch",
        "device_mismatch",
        "child_circuit_pin",
    ]
    assert corr["shielding_resistance_nets"] == []
    # One R fewer than the shielding form: 3 other R/C pairs' capacitors and
    # this net's, plus the tie.
    assert count == 5  # 4 ground capacitors + the substrate tie


def test_the_default_form_names_the_screened_nets_and_the_unwritten_form_does_not(
    tmp_path,
):
    """``shielding_resistance_nets`` is the writer's own list of the nets it
    left in the screening form: the net under the default, nobody under
    ``unwritten``."""
    _, default, _ = _write(tmp_path, **NOTHING_MAPPED)
    _, unwritten, _ = _write(
        tmp_path, **NOTHING_MAPPED, overrides={"unmapped_net_resistance": UNWRITTEN}
    )
    assert default["shielding_resistance_nets"] == ["N"]
    assert default["series_resistance"][0]["topology"] == SHIELDING
    assert unwritten["shielding_resistance_nets"] == []
    assert unwritten["series_resistance"][0]["topology"] == UNWRITTEN


def test_mapped_terminals_are_written_as_a_star_either_way(tmp_path):
    """A net with mapped terminals is a star under both forms, byte for
    byte, and the ports keep their names and order."""
    star, corr, count = _write(tmp_path)
    text, same, same_count = _write(
        tmp_path, overrides={"unmapped_net_resistance": UNWRITTEN}
    )
    assert text == star and same["series_resistance"] == corr["series_resistance"]
    assert same_count == count
    net = same["series_resistance"][0]
    assert net["topology"] == "star" and net["hub"] == "N"
    assert net["written_resistance_ohm"] == 1.0
    assert "RN_plt0 N__kltt0 N 0.5" in text and "RN_plt1 N__kltt1 N 0.5" in text
    assert "CN_plc N vsubs 1e-15" in text
    assert ".SUBCKT TOP N M\n" in text
    assert same["shielding_resistance_nets"] == []


def test_without_the_device_lists_nothing_is_mapped_and_nothing_is_written(tmp_path):
    """The pre-#11528 call shape (no ``devices[]``) maps nothing: under
    ``unwritten`` every net keeps only its capacitor, on its own node."""
    text, corr, count = _write(
        tmp_path, overrides={**_NO_DEVICES, "unmapped_net_resistance": UNWRITTEN}
    )
    assert "X$1 VGND N P VGND NMOS" in text
    assert "X$2 VGND M N VGND NMOS" in text
    assert not any("_plr" in card or "__kltph" in card for card in text.splitlines())
    plc = sorted(card.split()[:3] for card in text.splitlines() if "_plc " in card)
    assert plc == [
        ["CM_plc", "M", "vsubs"],
        ["CN_plc", "N", "vsubs"],
        ["CP_plc", "P", "vsubs"],
        ["CVGND_plc", "VGND", "vsubs"],
    ]
    assert corr["series_resistance"] == []
    assert corr["shielding_resistance_nets"] == []
    assert count == 5  # 4 ground capacitors + the substrate tie


def _merge_coupled(tmp_path, **overrides):
    """``tests/test_pex_merged_leg.py``'s coupling fixture -- two islands of
    ``Y`` and three single nets, one gate-sidewall coupling -- merged onto a
    bare circuit."""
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
            "coupled": [{"net": "B", "net_id": 15, "capacitance_ff": 5}]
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
        **overrides,
    )
    return leg.read_text(), corr, count


def test_couplings_hang_on_the_nets_own_nodes_each_once(tmp_path):
    """A coupling capacitor that involves an unwritten net attaches to that
    net's own node, exactly once, including one between two such nets."""
    text, corr, count = _merge_coupled(tmp_path, unmapped_net_resistance=UNWRITTEN)
    lines = text.splitlines()
    assert "Ca_b_plcc a b 5e-15\n" in text
    assert not any("__kltph" in card or "_plr" in card for card in lines)
    # Each capacitor exactly once, each on the node its net spells: the
    # ground capacitors of the two ``Y`` islands too, which the shielding
    # form put behind their own R.
    plc = sorted(card.split()[:3] for card in lines if "_plc" in card)
    assert plc == [
        ["Ca_b_plcc", "a", "b"],
        ["Ca_plc", "a", "body"],
        ["Cb_plc", "b", "body"],
        ["Cleft_plc", "left", "body"],
        ["Cright_plc", "right", "body"],
    ]
    assert "Cleft_plc left body 1.1e-13\n" in text
    assert "Cright_plc right body 1.2e-13\n" in text
    assert corr["shielding_resistance_nets"] == []
    assert corr["omitted_couplings"] == [
        {"curated_nets": ["B", "Y"], "reason": "ambiguous_label"}
    ]
    # Four R fewer than the shielding form's 10: 4 ground C + 1 coupling + the tie.
    assert count == 6
    assert "Rbody_dctie body 0 1e+12" in text


def test_an_unknown_form_is_refused(tmp_path):
    with pytest.raises(ValueError, match="unmapped_net_resistance"):
        _write(tmp_path, overrides={"unmapped_net_resistance": "dropped"})


def test_the_row_reports_the_whole_r_as_unwritten():
    net = NetResistance(
        runset="A", runset_cluster_id=1, curated="A", cluster_id=1, resistance_ohm=30e3
    )
    net.topology = UNWRITTEN
    assert net.written_resistance_ohm == 0.0
    assert net.unwritten_resistance_ohm == 30e3
    json.dumps(net.report())


# --------------------------------------------------------------------------- #
# The warning
# --------------------------------------------------------------------------- #


def test_the_warning_names_the_screened_nets_and_says_what_the_form_does():
    report = {"warnings": [], "net_correspondence": {"shielding_resistance_nets": []}}
    carry_shielding_resistance_warning(report)
    assert report["warnings"] == [] and SHIELDING_RESISTANCE_WARNINGS not in report
    assert shielding_resistance_warnings(report) == []

    report["net_correspondence"]["shielding_resistance_nets"] = ["IN", "OUT"]
    carry_shielding_resistance_warning(report)
    (warning,) = report["warnings"]
    assert warning == shielding_resistance_warnings(report)[0]
    assert "IN, OUT" in warning and "shielding form" in warning
    assert "AC and transient" in warning
    assert "screens the net's own capacitance" in warning
    assert "--unmapped-net-resistance unwritten" in warning
    assert report[SHIELDING_RESISTANCE_WARNINGS] == [warning]
    # `klt pex` carries it into its own warnings, and nothing when absent.
    assert with_fidelity_warnings({}, None, (), report)["warnings"] == [warning]
    assert "warnings" not in with_fidelity_warnings({}, None, (), {"warnings": []})


# --------------------------------------------------------------------------- #
# The whole route, over the faked runset
# --------------------------------------------------------------------------- #


def test_every_net_of_the_default_fake_is_unwritten_under_the_option(
    tmp_path, corr_klayout
):
    """The default fake keeps every device's gate apart, so no terminal of
    any net maps: under the option every net keeps only its capacitors on
    its own node, the report says so, and nothing is warned about."""
    report = _merged(tmp_path, corr_klayout, unmapped_net_resistance=UNWRITTEN)
    corr = report["net_correspondence"]
    text = (tmp_path / "leg.spice").read_text()
    rows = corr["series_resistance"]
    assert rows and {row["topology"] for row in rows} == {UNWRITTEN}
    for row in rows:
        assert row["hub"] == row["runset"] or row["hub"] == row["curated"]
        assert row["written_resistance_ohm"] == 0.0
        assert row["unwritten_resistance_ohm"] == row["resistance_ohm"] > 0.0
        assert f"C{row['hub']}_plc {row['hub']} vsubs" in text
    assert not any("__kltph" in line or "_plr " in line for line in text.splitlines())
    assert corr["shielding_resistance_nets"] == []
    assert SHIELDING_RESISTANCE_WARNINGS not in report
    assert all("shielding" not in w for w in report.get("warnings", []))
    # Capacitors alone still count as attached parasitics.
    assert corr["attached_card_count"] == len(rows) + 1  # one C per net + the tie


def test_the_default_fake_warns_about_every_net_it_leaves_in_the_shielding_form(
    tmp_path, corr_klayout
):
    report = _merged(tmp_path, corr_klayout)
    corr = report["net_correspondence"]
    text = (tmp_path / "leg.spice").read_text()
    rows = corr["series_resistance"]
    assert {row["topology"] for row in rows} == {SHIELDING}
    screened = corr["shielding_resistance_nets"]
    # One screening R per listed net, from that net's node to its hub, and
    # the list names exactly the nets the netlist wrote that way.
    plr = [card.split()[1:3] for card in text.splitlines() if "_plr " in card]
    assert sorted(node for node, _ in plr) == sorted(screened)
    assert all(hub == f"{node}__kltph" for node, hub in plr)
    assert len(screened) == len(rows)
    (warning,) = shielding_resistance_warnings(report)
    assert all(node in warning for node in screened)
    assert report["warnings"][-1] == warning


# --------------------------------------------------------------------------- #
# The option is the merged route's alone
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("runset", [None, "plain"])
def test_the_option_is_refused_off_the_merged_route(tmp_path, runset):
    """The curated engine and a plain runset leg never write a net's R
    behind a capacitor hub, so the flag is refused before anything is
    read; the flag not given changes nothing."""
    deck = PexRunset(deck_file=str(tmp_path / "pdk.lvs"))
    options = PexExtractOptions(unmapped_net_resistance=UNWRITTEN)
    with pytest.raises(PexError, match="--unmapped-net-resistance is only used"):
        run_extract_leg(
            "unused.gds",
            None if runset else "sg13cmos5l",
            runset=deck if runset else None,
            options=options,
        )
    with pytest.raises(PexError, match="--unmapped-net-resistance is only used"):
        run_extract_leg("unused.gds", None, runset=None, options=options)


def test_the_option_does_not_reach_run_extract():
    """It is a route option, not a ``run_extract`` parameter: the all-defaults
    bundle still maps onto ``run_extract``'s own keyword set."""
    assert "unmapped_net_resistance" not in PexExtractOptions().run_extract_kwargs()
    assert PexExtractOptions().unmapped_net_resistance is None


# --------------------------------------------------------------------------- #
# Docs the writer must match
# --------------------------------------------------------------------------- #


def test_the_scope_texts_describe_both_forms_and_the_ac_effect():
    for text in (MERGED_MODEL_RESISTANCE, _MERGED_RESISTANCE_SCOPE):
        assert "shielding" not in text.lower() or "screens" in text
        assert "AC and transient" in text or "AC" in text
        assert "unmapped-net-resistance unwritten" in text
    assert "no signal crosses" in _MERGED_RESISTANCE_SCOPE


# --------------------------------------------------------------------------- #
# The CLI: runset-only passives on a port net, end to end
# --------------------------------------------------------------------------- #


def _run_passives(tmp_path, capsys, monkeypatch, *extra, merged=True):
    """``tests/test_parasitics_file_runset_passives.py``'s run -- a resistor
    and a capacitor in series behind two ports, so no runset device terminal
    has a curated counterpart -- with or without the merged route's inputs."""
    import test_extract_runset
    import test_parasitics_file_runset_passives as passives
    from helpers.parasitics_file_fixtures import document, write_file
    from klayout_tools.cli import main

    gds = tmp_path / "passives.gds"
    passives._write_layout(gds, None)
    deck = tmp_path / "passives.lvs"
    deck.write_text("# runset\n")
    monkeypatch.setattr(
        test_extract_runset, "_write_lvsdb", passives._write_passive_lvsdb
    )
    output = tmp_path / "out.spice"
    merged_args = (
        ["--parasitics-file", str(write_file(tmp_path, document()))] if merged else []
    )
    code = main(
        [
            "pex",
            str(gds),
            "--engine",
            "klayout-runset",
            "--deck-file",
            str(deck),
            *merged_args,
            "--device-param",
            "RES:R=r",
            "--device-param",
            "CAP:C=c",
            "--pins",
            "IN,OUT",
            "--extract-only",
            "--format",
            "json",
            "--output",
            str(output),
            "--outdir",
            str(tmp_path / "artifacts"),
            *extra,
        ]
    )
    captured = capsys.readouterr()
    # A finished run prints its report on stdout; a refusal prints its
    # error envelope on stderr.
    report = json.loads(captured.out or captured.err)
    return code, report, output.read_text() if output.exists() else None


def test_unwritten_leaves_the_port_capacitors_on_the_ports(
    tmp_path, capsys, monkeypatch, fake_klayout
):
    """Issue #12071's acceptance case through the CLI: each port keeps its
    ground capacitor on its own node, no R or hub is written, the row reports
    the R as not written, and the capacitors alone still count as carried."""
    code, report, text = _run_passives(
        tmp_path, capsys, monkeypatch, "--unmapped-net-resistance", "unwritten"
    )
    assert code == 4, text  # extract-only
    extraction = report["extraction"]
    corr = extraction["net_correspondence"]
    rows = {row["runset"]: row for row in corr["series_resistance"]}
    assert set(rows) == {"IN", "OUT"}
    for port in ("IN", "OUT"):
        row = rows[port]
        assert row["topology"] == "unwritten" and row["hub"] == port
        assert row["written_resistance_ohm"] == 0.0
        assert row["unwritten_resistance_ohm"] == row["resistance_ohm"] == 4.0
        assert f"C{port}_plc {port} vsubs 2.5e-16" in text
        assert row["unmapped_terminals"][0]["reason"] == "no_curated_terminal"
    assert "__kltph" not in text and "_plr" not in text
    assert [
        card.split()[:3] for card in text.splitlines() if card[:1] in ("R", "C")
    ] == [
        ["CIN_plc", "IN", "vsubs"],
        ["COUT_plc", "OUT", "vsubs"],
        ["Rvsubs_dctie", "vsubs", "0"],
    ]
    assert corr["attached_card_count"] == 3
    assert extraction["parasitics_carried"] is True
    assert corr["shielding_resistance_nets"] == []
    assert "warnings" not in report or not any(
        "shielding" in warning for warning in report["warnings"]
    )
    # The ports are the runset's own, as before.
    assert ".SUBCKT TOP IN OUT" in text
    assert "AC and transient" in extraction["model"]["resistance"]


def test_the_default_warns_about_the_ports_it_leaves_in_the_shielding_form(
    tmp_path, capsys, monkeypatch, fake_klayout
):
    code, report, text = _run_passives(tmp_path, capsys, monkeypatch)
    assert code == 4
    corr = report["extraction"]["net_correspondence"]
    assert corr["shielding_resistance_nets"] == ["IN", "OUT"]
    assert {row["topology"] for row in corr["series_resistance"]} == {SHIELDING}
    assert "RIN_plr IN IN__kltph 4" in text and "ROUT_plr OUT OUT__kltph 4" in text
    (warning,) = [
        warning for warning in report.get("warnings", []) if "shielding form" in warning
    ]
    assert "IN, OUT" in warning and "AC and transient" in warning
    assert report["extraction"]["parasitics_carried"] is True
    # The explicit default is the same run.
    _, explicit, same = _run_passives(
        tmp_path, capsys, monkeypatch, "--unmapped-net-resistance", "shielding"
    )
    assert explicit["extraction"]["net_correspondence"] == corr and same == text


def test_the_flag_is_refused_on_a_plain_runset_leg(tmp_path, capsys, monkeypatch):
    """A plain runset leg (no ``--deck`` or ``--parasitics-file``) never
    reaches the merged route: the flag is refused by name, before anything
    is extracted."""
    code, report, text = _run_passives(
        tmp_path,
        capsys,
        monkeypatch,
        "--unmapped-net-resistance",
        "unwritten",
        merged=False,
    )
    assert code != 0 and text is None
    assert "--unmapped-net-resistance is only used" in report["error"]["message"]


def test_the_flag_is_refused_on_a_dry_run(tmp_path, capsys):
    """A dry run never reaches the runset engine, so the one flag only its
    merged route honours is refused by name before any preflight."""
    from klayout_tools.cli import main

    code = main(
        [
            "pex",
            str(tmp_path / "none.gds"),
            "--deck",
            "sg13cmos5l",
            "--dry-run",
            "--format",
            "json",
            "--unmapped-net-resistance",
            "unwritten",
        ]
    )
    captured = capsys.readouterr()
    assert code != 0
    assert (
        "--unmapped-net-resistance is only used"
        in json.loads(captured.err)["error"]["message"]
    )


def test_an_unknown_form_is_a_usage_error(tmp_path, capsys):
    """argparse's own refusal: exit 2, no envelope, before any extraction."""
    from klayout_tools.cli import main

    with pytest.raises(SystemExit) as exc:
        main(
            ["pex", str(tmp_path / "none.gds"), "--unmapped-net-resistance", "dropped"]
        )
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
