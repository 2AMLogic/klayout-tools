"""``--unmapped-net-resistance`` (issue #12071) through the ``klt pex`` CLI,
end to end: runset-only passives on a port net in both forms, and the refusals
and usage error. The writer, warning and route layers are in
``tests/test_pex_merged_unwritten.py``."""

from __future__ import annotations

import json

import pytest

from klayout_tools.pex_merged_terminals import SHIELDING
from test_extract_runset import fake_klayout as fake_klayout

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
