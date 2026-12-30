"""``--unmapped-net-resistance`` (issue #12071) through the ``klt pex`` CLI,
end to end: runset-only passives on a port net in both forms, a bare
``--attach`` of each, and the refusals and usage error. The writer, warning and
route layers are in ``tests/test_pex_merged_unwritten.py``."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from klayout_tools.pex_errors import PexError
from klayout_tools.pex_merged_flags import check_attached_form
from klayout_tools.pex_merged_terminals import SHIELDING
from test_extract_runset import fake_klayout as fake_klayout

# --------------------------------------------------------------------------- #
# The CLI: runset-only passives on a port net, end to end
# --------------------------------------------------------------------------- #


def _run_passives(
    tmp_path,
    capsys,
    monkeypatch,
    *extra,
    merged=True,
    measure=("--extract-only",),
    coefficients=None,
):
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
    coefficients = coefficients or document()
    merged_args = (
        ["--parasitics-file", str(write_file(tmp_path, coefficients))] if merged else []
    )
    code = main(
        [
            "pex",
            str(gds),
            # A testbench, when `measure` leads with one, is the next positional.
            *measure,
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


def test_a_shielding_net_with_no_capacitor_behind_its_r_is_not_warned_about(
    tmp_path, capsys, monkeypatch, fake_klayout
):
    """Sheet R with no capacitance: the R still runs to a hub, and the rows
    say so, but nothing crosses it, so no net loads its driver through it."""
    from helpers.parasitics_file_fixtures import document

    coefficients = document()
    coefficients["metals"][0].update(cap_area_ff_um2=0.0, cap_perim_ff_um=0.0)
    code, report, text = _run_passives(
        tmp_path, capsys, monkeypatch, coefficients=coefficients
    )
    assert code == 4
    corr = report["extraction"]["net_correspondence"]
    assert "RIN_plr IN IN__kltph 4" in text and "ROUT_plr OUT OUT__kltph 4" in text
    assert text.count("IN__kltph") == text.count("OUT__kltph") == 1
    assert {row["topology"] for row in corr["series_resistance"]} == {SHIELDING}
    assert corr["shielding_resistance_nets"] == []
    assert not any("shielding form" in w for w in report.get("warnings", []))


def _submit_passives(tmp_path, capsys, monkeypatch, *extra):
    """``--submit-only`` the passives run with the batch backend stubbed; the
    manifest path, and the list every later attach adds its job ids to."""
    import klayout_tools.pex as pex_module
    from test_pex import _leg_report, _write_request

    attached = []

    def _run_sim(request_path, **kwargs):
        if kwargs.get("submit_only"):
            side = os.path.basename(kwargs["artifacts_dir"])
            return {"status": "submitted", "job_id": f"job-{side}", "unit_count": 1}
        attached.append(kwargs["attach_job_id"])
        return _leg_report(1.0)

    monkeypatch.setattr(pex_module, "run_sim", _run_sim)
    dut = tmp_path / "dut.spice"
    # The extracted leg's own two models, so the sides are comparable.
    dut.write_text(".SUBCKT TOP IN OUT\nXR IN MID RES\nXC MID OUT CAP\n.ENDS TOP\n")
    testbench = tmp_path / "tb.spice"
    testbench.write_text(
        f'.include "{dut}"\nVin IN 0 DC 1.8\nXdut IN OUT TOP\nRload OUT 0 1000\n'
    )
    request = _write_request(tmp_path / "request.json", testbench, node="OUT")
    code, report, _ = _run_passives(
        tmp_path,
        capsys,
        monkeypatch,
        *extra,
        measure=(str(request), "--submit-only", "--backend", "batch"),
    )
    assert code == 0, report
    return Path(report["manifest_path"]), attached


def _bare_attach(capsys, manifest, *extra):
    from klayout_tools.cli import main

    code = main(["pex", "--attach", str(manifest), "--format", "json", *extra])
    captured = capsys.readouterr()
    return code, json.loads(captured.out or captured.err)


@pytest.mark.parametrize(
    "submitted, predates_option, form",
    [
        ((), False, "shielding"),
        (("--unmapped-net-resistance", "shielding"), False, "shielding"),
        (("--unmapped-net-resistance", "unwritten"), False, "unwritten"),
        ((), True, "shielding"),
    ],
)
def test_a_bare_attach_collects_only_the_submitted_form(
    tmp_path, capsys, monkeypatch, fake_klayout, submitted, predates_option, form
):
    """The attach restores the recorded request over the typed flags, so a
    typed form that is not the submitted one is refused before any leg is
    collected; omitting the flag or repeating the form collects."""
    manifest, attached = _submit_passives(tmp_path, capsys, monkeypatch, *submitted)
    if predates_option:
        recorded = json.loads(manifest.read_text())
        del recorded["request"]["unmapped_net_resistance"]
        manifest.write_text(json.dumps(recorded))
    other = "unwritten" if form == "shielding" else "shielding"
    code, report = _bare_attach(capsys, manifest, "--unmapped-net-resistance", other)
    assert code == 1
    assert report["error"]["code"] == "resume_fingerprint_mismatch"
    assert (
        f"'--unmapped-net-resistance {other}' is not the submitted "
        f"'--unmapped-net-resistance {form}'"
    ) in report["error"]["message"]
    assert attached == []
    for typed in ((), ("--unmapped-net-resistance", form)):
        attached.clear()
        code, report = _bare_attach(capsys, manifest, *typed)
        assert code == 0, report
        corr = report["extraction"]["net_correspondence"]
        assert {row["topology"] for row in corr["series_resistance"]} == {form}
        assert sorted(attached) == ["job-extracted", "job-schematic"]


@pytest.mark.parametrize(
    "request_",
    [{"engine": "klayout", "deck": "sky130"}, {"engine": "klayout-runset"}],
)
def test_a_bare_attach_refuses_the_flag_off_the_merged_route(request_):
    check_attached_form(None, request_, "pex-submit.json")
    with pytest.raises(PexError, match="only used by the merged runset route"):
        check_attached_form("shielding", request_, "pex-submit.json")


@pytest.mark.parametrize("recorded", ["", False, 0, "distributed", ["unwritten"]])
def test_a_bare_attach_refuses_an_unsupported_recorded_form(
    tmp_path, capsys, monkeypatch, fake_klayout, recorded
):
    """Only a missing key or ``null`` means the legacy default; any other
    value is an invalid manifest, typed flag or not, and nothing is
    collected."""
    manifest, attached = _submit_passives(tmp_path, capsys, monkeypatch)
    stored = json.loads(manifest.read_text())
    stored["request"]["unmapped_net_resistance"] = recorded
    manifest.write_text(json.dumps(stored))
    for typed in ((), ("--unmapped-net-resistance", "shielding")):
        code, report = _bare_attach(capsys, manifest, *typed)
        assert code == 1
        assert report["error"]["code"] == "pex_manifest_invalid"
        assert json.dumps(recorded) in report["error"]["message"]
        assert attached == []


def test_a_bare_attach_reads_a_null_recorded_form_as_shielding():
    request_ = {
        "engine": "klayout-runset",
        "deck": "sky130",
        "unmapped_net_resistance": None,
    }
    check_attached_form("shielding", request_, "pex-submit.json")


def test_the_flag_is_refused_by_check(tmp_path, capsys):
    """``--check`` re-hashes inputs and reads no form, so it cannot verify
    one: a usage error before the report is read."""
    from klayout_tools.cli import main

    report = str(tmp_path / "none.json")
    code = main(
        ["pex", "--check", report, "--unmapped-net-resistance", "unwritten"]
        + ["--format", "json"]
    )
    captured = capsys.readouterr()
    assert code == 2
    message = json.loads(captured.out or captured.err)["error"]["message"]
    assert "cannot be combined with --unmapped-net-resistance (unwritten)" in message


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


@pytest.mark.parametrize(
    "route",
    [
        ("--deck", "sg13g2", "--extract-only"),
        ("--engine", "klayout-runset", "--deck-file", "x.lvs", "--extract-only"),
        ("--deck", "sg13g2", "--dry-run"),
    ],
    ids=["curated", "plain-runset", "dry-run"],
)
def test_the_flag_is_refused_before_the_def_is_read(tmp_path, capsys, route):
    from klayout_tools.cli import main

    code = main(
        ["pex", str(tmp_path / "none.gds"), *route]
        + ["--def-pins", str(tmp_path / "missing.def"), "--format", "json"]
        + ["--unmapped-net-resistance", "unwritten"]
    )
    captured = capsys.readouterr()

    assert code == 1
    message = json.loads(captured.out or captured.err)["error"]["message"]
    assert "--unmapped-net-resistance is only used" in message


def test_an_unknown_form_is_a_usage_error(tmp_path, capsys):
    """argparse's own refusal: exit 2, no envelope, before any extraction."""
    from klayout_tools.cli import main

    with pytest.raises(SystemExit) as exc:
        main(
            ["pex", str(tmp_path / "none.gds"), "--unmapped-net-resistance", "dropped"]
        )
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
