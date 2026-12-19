"""Verify relocated netlist snapshots with ``klt sim --check --netlist-at``."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from helpers.sim_report_check import _edit_report, _identity, _raw, _write
from helpers.sim_report_check import tree as tree
from klayout_tools.cli import main
from klayout_tools.sim_report_check import SimCheckUsageError, check_sim_report
from klayout_tools.sim_staging import netlist_closure, netlist_identity


def _relocate(source, snapshot_dir, name):
    """Move ``source`` to a byte-identical snapshot outside the repo."""
    snapshot = snapshot_dir / name
    snapshot.write_bytes(source.read_bytes())
    source.unlink()
    return snapshot


def test_netlist_at_verifies_relocated_deck(tree, tmp_path_factory, capsys):
    """The issue's reproduction: the recorded build path is gone from a clean
    checkout, a committed snapshot hashes to the recorded value."""
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    snapshot = _relocate(top, tmp_path_factory.mktemp("evidence"), "netlist.spice")

    assert main(["sim", "--check", report, "--format", "json"]) == 3
    envelope = json.loads(capsys.readouterr().out)
    assert (envelope["status"], envelope["diagnosis"]) == ("drifted", "indeterminate")
    assert envelope["checks"][0]["actual"] is None

    rc = main(
        ["sim", "--check", report, "--netlist-at", f"0={snapshot}", "--format", "json"]
    )
    assert rc == 0
    envelope = json.loads(capsys.readouterr().out)
    assert (envelope["status"], envelope["diagnosis"]) == ("match", "intact")
    deck, include, identity = envelope["checks"]
    assert deck["match"] and deck["actual"] == deck["expected"] == _raw(snapshot)
    assert include["match"] and include["actual"] == include["expected"] == _raw(inc)
    assert identity["match"]
    assert identity["actual"] == identity["expected"] == _identity([snapshot, inc])
    assert envelope["skipped"] == []


def test_netlist_at_reverse_order_keeps_report_closure_order(
    tree, tmp_path_factory, capsys
):
    """Both files relocated; selectors given in reverse. The identity follows
    the report's closure order, not the flag order."""
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    evidence = tmp_path_factory.mktemp("evidence")
    inc_snapshot = _relocate(inc, evidence, "models.spice")
    top_snapshot = _relocate(top, evidence, "netlist.spice")

    rc = main(
        [
            "sim",
            "--check",
            report,
            "--netlist-at",
            f"1={inc_snapshot}",
            "--netlist-at",
            f"0={top_snapshot}",
            "--format",
            "json",
        ]
    )
    assert rc == 0
    envelope = json.loads(capsys.readouterr().out)
    assert (envelope["status"], envelope["diagnosis"]) == ("match", "intact")
    deck, include, identity = envelope["checks"]
    assert deck["field"] == "environment.netlist_closure[0].sha256"
    assert deck["actual"] == _raw(top_snapshot)
    assert include["field"] == "environment.netlist_closure[1].sha256"
    assert include["actual"] == _raw(inc_snapshot)
    assert identity["actual"] == _identity([top_snapshot, inc_snapshot])
    assert identity["actual"] != _identity([inc_snapshot, top_snapshot])


def test_netlist_at_writer_round_trip_relocated_closure(tree, tmp_path_factory):
    """Closure and identity recorded by ``sim_staging`` itself (not the
    ``_write`` helpers), every file then moved to committed snapshots."""
    tmp, top, inc = tree
    identity, error = netlist_identity({}, str(top))
    assert error is None
    report = tmp / "report.json"
    report.write_text(
        json.dumps(
            {
                "environment": {
                    "netlist_closure": netlist_closure({}, str(top)),
                    "netlist_identity": identity,
                }
            }
        )
    )
    evidence = tmp_path_factory.mktemp("evidence")
    inc_snapshot = _relocate(inc, evidence, "models.spice")
    top_snapshot = _relocate(top, evidence, "netlist.spice")

    assert check_sim_report(str(report))["status"] == "drifted"
    result = check_sim_report(
        str(report), netlist_at={0: str(top_snapshot), 1: str(inc_snapshot)}
    )
    assert (result["status"], result["diagnosis"]) == ("match", "intact")
    deck, include, identity_check = result["checks"]
    assert [c["match"] for c in (deck, include, identity_check)] == [True] * 3
    assert identity_check["actual"] == identity


def test_netlist_at_relative_path_resolves_from_cwd(tree, monkeypatch):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    (tmp / "evidence").mkdir()
    snapshot = tmp / "evidence" / "netlist.spice"
    snapshot.write_bytes(top.read_bytes())
    top.unlink()
    monkeypatch.chdir(tmp)
    result = check_sim_report(report, netlist_at={0: "evidence/netlist.spice"})
    assert (result["status"], result["diagnosis"]) == ("match", "intact")
    assert result["checks"][0]["actual"] == _raw(snapshot)


def test_netlist_at_wins_over_recorded_path_and_root(tree):
    """An explicit mapping always hashes the named file, even when the
    recorded path exists and ``--root`` could resolve it."""
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    wrong = tmp / "other.cir"
    wrong.write_text(".include models_a.spice\nr1 n1 0 2k\n")
    result = check_sim_report(report, root=str(tmp), netlist_at={0: str(wrong)})
    assert (result["status"], result["diagnosis"]) == ("drifted", "electrical")
    deck, include, identity = result["checks"]
    assert deck["match"] is False and deck["actual"] == _raw(wrong)
    assert deck["expected"] == _raw(top)
    assert include["match"] is True
    assert identity["match"] is False


@pytest.mark.parametrize("name", ["top.cir ", " top.cir"])
def test_cli_netlist_at_preserves_filename_whitespace(tree, monkeypatch, capsys, name):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    snapshot = tmp / name
    snapshot.write_text(top.read_text().replace("1k", "2k"))
    monkeypatch.chdir(tmp)

    argv = ["sim", "--check", report, "--netlist-at", f"0={name}", "--format", "json"]
    assert main(argv) == 3
    result = json.loads(capsys.readouterr().out)
    assert (result["status"], result["diagnosis"]) == ("drifted", "electrical")
    deck, _, identity = result["checks"]
    assert deck["expected"] == _raw(top)
    assert deck["actual"] == _raw(snapshot)
    assert identity["actual"] == _identity([snapshot, inc])


def test_netlist_at_unmapped_include_resolved_with_root(tree, tmp_path_factory):
    """Only the deck is mapped; the include still goes through ``--root``."""
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    moved = elsewhere / "report.json"
    moved.write_text(open(report).read())
    snapshot = _relocate(top, elsewhere, "netlist.spice")

    # Without --root the unmapped include has no repo to anchor to.
    result = check_sim_report(str(moved), netlist_at={0: str(snapshot)})
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    assert result["checks"][0]["match"] is True
    assert result["skipped"][0]["field"] == "environment.netlist_closure[1].sha256"

    result = check_sim_report(str(moved), root=str(tmp), netlist_at={0: str(snapshot)})
    assert (result["status"], result["diagnosis"]) == ("match", "intact")
    assert result["checks"][1]["actual"] == _raw(inc)


@pytest.mark.parametrize(
    "snapshot_text, diagnosis",
    [
        ("* note\n.include models_a.spice\nr1 n1 0 1k\n", "cosmetic"),
        (".include models_a.spice\nr1 n1 0 2k\n", "electrical"),
    ],
    ids=["comment-only", "circuit-edit"],
)
def test_netlist_at_edited_snapshot_drifts(
    tree, tmp_path_factory, capsys, snapshot_text, diagnosis
):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    snapshot = tmp_path_factory.mktemp("evidence") / "netlist.spice"
    snapshot.write_text(snapshot_text)
    top.unlink()
    argv = ["sim", "--check", report, "--netlist-at", f"0={snapshot}"]
    assert main([*argv, "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert (result["status"], result["diagnosis"]) == ("drifted", diagnosis)
    deck, include, identity = result["checks"]
    assert deck["match"] is False and deck["actual"] == _raw(snapshot)
    assert include["match"] is True
    assert identity["match"] is (diagnosis == "cosmetic")
    assert main([*argv, "--format", "text"]) == 3
    assert f"diagnosis: {diagnosis}" in capsys.readouterr().out


def test_netlist_at_missing_snapshot_is_indeterminate(tree, tmp_path_factory, capsys):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    top.unlink()
    snapshot = tmp_path_factory.mktemp("evidence") / "netlist.spice"
    assert main(["sim", "--check", report, "--netlist-at", f"0={snapshot}"]) == 3
    out = capsys.readouterr().out
    assert "status: drifted" in out
    assert "diagnosis: indeterminate" in out
    assert f"error: closure file not found: {snapshot}" in out


def test_netlist_at_unreadable_snapshot_is_indeterminate(
    tree, tmp_path_factory, capsys, monkeypatch
):
    from klayout_tools import sim_report_check

    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    snapshot = tmp_path_factory.mktemp("evidence") / "netlist.spice"
    snapshot.write_bytes(top.read_bytes())
    top.unlink()
    original = sim_report_check.sha256_file

    def deny(path):
        if path == str(snapshot):
            raise PermissionError("permission denied")
        return original(path)

    monkeypatch.setattr(sim_report_check, "sha256_file", deny)
    assert main(["sim", "--check", report, "--netlist-at", f"0={snapshot}"]) == 3
    out = capsys.readouterr().out
    assert "diagnosis: indeterminate" in out
    assert f"error: could not read closure file {snapshot}: permission denied" in out


def test_netlist_at_matching_deck_cannot_mask_changed_include(tree, tmp_path_factory):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    snapshot = _relocate(top, tmp_path_factory.mktemp("evidence"), "netlist.spice")
    inc.write_text(".model d d is=1\n")
    result = check_sim_report(report, netlist_at={0: str(snapshot)})
    assert (result["status"], result["diagnosis"]) == ("drifted", "electrical")
    deck, include, identity = result["checks"]
    assert deck["match"] is True
    assert include["match"] is False and include["actual"] == _raw(inc)
    assert identity["match"] is False


def test_netlist_at_matching_deck_cannot_mask_missing_include(tree, tmp_path_factory):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    snapshot = _relocate(top, tmp_path_factory.mktemp("evidence"), "netlist.spice")
    inc.unlink()
    result = check_sim_report(report, netlist_at={0: str(snapshot)})
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    deck, include, identity = result["checks"]
    assert deck["match"] is True
    assert include["match"] is False and include["actual"] is None
    assert include["error"] == f"closure file not found: {inc}"
    assert identity["actual"] is None


def test_netlist_at_legacy_report_without_identity_stays_indeterminate(
    tree, tmp_path_factory
):
    tmp, top, inc = tree
    report = _write(tmp, top, inc, netlist_identity=None)
    snapshot = _relocate(top, tmp_path_factory.mktemp("evidence"), "netlist.spice")
    result = check_sim_report(report, netlist_at={0: str(snapshot)})
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    deck, include, identity = result["checks"]
    assert deck["match"] is True and include["match"] is True
    assert identity["match"] is False and identity["expected"] is None
    assert identity["actual"] == _identity([snapshot, inc])


@pytest.mark.parametrize(
    "selector", ["0", "top.cir", "=top.cir", "0=", "0=  ", "1.0=top.cir", "+1=top.cir"]
)
def test_cli_netlist_at_malformed_selector_is_usage_error(tree, capsys, selector):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    assert (
        main(["sim", "--check", report, "--netlist-at", selector, "--format", "json"])
        == 2
    )
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "--netlist-at" in message
    assert "INDEX=PATH" in message


def test_cli_netlist_at_negative_selector_is_usage_error(tree):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    # argparse and the sim handler can each reject this value, depending on
    # the Python version. Both must report a usage error to the caller.
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "klayout_tools.cli",
            "sim",
            "--check",
            report,
            "--netlist-at",
            "-1=top.cir",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2, result.stderr
    assert "--netlist-at" in result.stderr


def test_netlist_at_api_rejects_report_without_selector_target(tree):
    """The library boundary enforces what the CLI reports as a usage error."""
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    with pytest.raises(SimCheckUsageError, match="netlist_closure\\[-1\\]"):
        check_sim_report(report, netlist_at={-1: str(top)})
    with pytest.raises(SimCheckUsageError, match="netlist_closure\\[7\\]"):
        check_sim_report(report, netlist_at={7: str(top)})
    with pytest.raises(SimCheckUsageError, match="names no file"):
        check_sim_report(report, netlist_at={0: "  "})
    # Nothing was hashed under an invalid selector: the report still fails
    # for the reason it did before, once the selector is dropped.
    assert check_sim_report(report)["status"] == "match"


def test_cli_netlist_at_duplicate_selector_is_usage_error(tree, capsys):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    rc = main(
        [
            "sim",
            "--check",
            report,
            "--netlist-at",
            "0=a.cir",
            "--netlist-at",
            "0=b.cir",
            "--format",
            "json",
        ]
    )
    assert rc == 2
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "--netlist-at" in message
    assert "entry 0 twice" in message
    assert "'a.cir'" in message and "'b.cir'" in message


def test_cli_netlist_at_out_of_range_selector_is_usage_error(tree, capsys):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    rc = main(
        ["sim", "--check", report, "--netlist-at", "2=snap.cir", "--format", "json"]
    )
    assert rc == 2
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "--netlist-at 2" in message
    assert "netlist_closure[2]" in message
    assert "2 entries" in message


def test_cli_netlist_at_oversized_index_is_usage_error(tree, capsys):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    selector = "9" * 4301 + "=snap.cir"
    argv = ["sim", "--check", report, "--netlist-at", selector, "--format", "json"]
    assert main(argv) == 2
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "--netlist-at" in message and "index" in message


def test_cli_netlist_at_without_closure_is_usage_error(tmp_path, capsys):
    report = tmp_path / "r.json"
    report.write_text(json.dumps({}))
    assert (
        main(
            [
                "sim",
                "--check",
                str(report),
                "--netlist-at",
                "0=snap.cir",
                "--format",
                "json",
            ]
        )
        == 2
    )
    assert (
        "no netlist_closure" in json.loads(capsys.readouterr().err)["error"]["message"]
    )


def test_cli_netlist_at_hashless_entry_is_usage_error(tree, capsys):
    """An entry with no recorded hash cannot be made verifiable by a file."""
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    _edit_report(
        report,
        lambda env: env["netlist_closure"].append(
            {"target": "$PDK/x.lib", "sha256": None, "unhashed_reason": "env_var"}
        ),
    )
    rc = main(
        [
            "sim",
            "--check",
            report,
            "--netlist-at",
            "2=evidence/x.lib",
            "--format",
            "json",
        ]
    )
    assert rc == 2
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "--netlist-at 2" in message
    assert "no recorded sha256" in message


@pytest.mark.parametrize(
    "argv",
    [
        ["sim", "--netlist-at", "0=top.cir"],
        ["sim", "--netlist-at", "0=top.cir", "req.request.json"],
    ],
    ids=["bare", "with-request"],
)
def test_cli_netlist_at_without_check_is_usage_error(tree, capsys, argv):
    tmp, top, inc = tree
    assert main([*argv, "--format", "json"]) == 2
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert message == "--netlist-at only applies with --check"


def test_cli_netlist_at_with_regrade_is_usage_error(tree, capsys):
    tmp, top, inc = tree
    rc = main(
        [
            "sim",
            "--regrade",
            "baseline.json",
            "--netlist-at",
            "0=top.cir",
            "--format",
            "json",
        ]
    )
    assert rc == 2
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert message == "--netlist-at only applies with --check"
