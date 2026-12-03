"""``klt sim --check`` netlist-evidence re-check (issue #5821)."""

from __future__ import annotations

import errno
import hashlib
import json
import os

import pytest

from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_report_check import SimCheckUsageError, check_sim_report
from klayout_tools.sim_staging import (
    _normalized_netlist_text,
    netlist_closure,
    netlist_identity,
)


def _raw(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _identity(paths) -> str:
    digest = hashlib.sha256()
    for p in paths:
        digest.update(_normalized_netlist_text(p.read_text()).encode())
        digest.update(b"\0")
    return f"sha256:{digest.hexdigest()}"


@pytest.fixture
def tree(tmp_path):
    (tmp_path / ".git").mkdir()
    top = tmp_path / "top.cir"
    inc = tmp_path / "models_a.spice"
    inc.write_text(".model d d\n")
    top.write_text(".include models_a.spice\nr1 n1 0 1k\n")
    return tmp_path, top, inc


def _write(tmp_path, top, inc, **env_over):
    paths = [top, inc]
    env = {
        "netlist_closure": [
            {"path": p.name, "scope": "repo", "sha256": _raw(p)} for p in paths
        ],
        "netlist_identity": _identity(paths),
    }
    env.update(env_over)
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"environment": env}))
    return str(report)


def _edit_report(report, mutate):
    data = json.loads(open(report).read())
    mutate(data["environment"])
    open(report, "w").write(json.dumps(data))


def test_clean_tree_matches(tree):
    tmp, top, inc = tree
    result = check_sim_report(_write(tmp, top, inc))
    assert result["status"] == "match"
    assert result["diagnosis"] == "intact"


def test_comment_edit_is_cosmetic(tree):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    inc.write_text("* note\n.model d d\n")
    result = check_sim_report(report)
    assert result["status"] == "drifted"
    assert result["diagnosis"] == "cosmetic"
    ident = [c for c in result["checks"] if c["field"].endswith("netlist_identity")]
    assert ident[0]["match"]


def test_value_edit_is_electrical(tree):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    top.write_text(".include models_a.spice\nr1 n1 0 2k\n")
    assert check_sim_report(report)["diagnosis"] == "electrical"


def test_edit_inside_include_is_electrical(tree):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    inc.write_text(".model d d is=1\n")
    result = check_sim_report(report)
    assert result["status"] == "drifted"
    assert result["diagnosis"] == "electrical"


def test_repointed_include_caught_by_raw_hash(tree):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    top.write_text(".include models_b.spice\nr1 n1 0 1k\n")
    result = check_sim_report(report)
    assert result["status"] == "drifted"
    assert not result["checks"][0]["match"]


def test_normalization_change_named(tree):
    tmp, top, inc = tree
    report = _write(tmp, top, inc, netlist_identity="sha256:" + "0" * 64)
    result = check_sim_report(report)
    assert result["status"] == "drifted"
    assert result["diagnosis"] == "normalization_changed"
    assert "normalization" in result["note"]


@pytest.mark.parametrize("sibling_changed", [False, True])
def test_identity_input_disappears_after_raw_hash(tree, monkeypatch, sibling_changed):
    from klayout_tools import sim_report_check

    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    if sibling_changed:
        top.write_text(".include models_a.spice\nr1 n1 0 2k\n")

    read_text = sim_report_check._read_text

    def read_after_removal(path):
        if path == str(inc):
            inc.unlink()
        return read_text(path)

    monkeypatch.setattr(sim_report_check, "_read_text", read_after_removal)
    result = check_sim_report(report, root=str(tmp))
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    sibling, removed, identity = result["checks"]
    assert sibling["match"] is (not sibling_changed)
    assert sibling["actual"] == _raw(top)
    assert removed["match"] and removed["actual"] == removed["expected"]
    assert identity["actual"] is None
    assert str(inc) in identity["error"]
    assert "cannot read netlist file" in identity["error"]
    assert "note" not in result


def test_identity_read_error_keeps_recorded_identity_error(tree, monkeypatch):
    from klayout_tools import sim_report_check

    tmp, top, inc = tree
    report = _write(tmp, top, inc, netlist_identity=None, netlist_identity_error="boom")

    read_text = sim_report_check._read_text

    def read_after_removal(path):
        if path == str(inc):
            inc.unlink()
        return read_text(path)

    monkeypatch.setattr(sim_report_check, "_read_text", read_after_removal)
    result = check_sim_report(report, root=str(tmp))
    identity = result["checks"][-1]
    assert identity["actual"] is None
    assert identity["error"].startswith("boom")
    assert "cannot read netlist file" in identity["error"]
    assert result["diagnosis"] == "indeterminate"


def test_cli_check_identity_read_failure_text_and_recovery(tree, capsys, monkeypatch):
    from klayout_tools import sim_report_check

    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    read_text = sim_report_check._read_text
    armed = True

    def read_after_removal(path):
        if armed and path == str(inc):
            inc.unlink()
        return read_text(path)

    monkeypatch.setattr(sim_report_check, "_read_text", read_after_removal)
    assert main(["sim", "--check", report, "--format", "text"]) == 3
    out = capsys.readouterr().out
    assert "diagnosis: indeterminate" in out
    assert "cannot read netlist file" in out
    assert str(inc) in out
    assert "normalization" not in out

    armed = False
    inc.write_text(".model d d\n")
    assert main(["sim", "--check", report, "--format", "json"]) == 0
    envelope = json.loads(capsys.readouterr().out)
    assert (envelope["status"], envelope["diagnosis"]) == ("match", "intact")


def test_identity_error_never_matches(tree):
    tmp, top, inc = tree
    report = _write(tmp, top, inc, netlist_identity=None, netlist_identity_error="boom")
    result = check_sim_report(report)
    assert result["status"] == "drifted"
    assert result["checks"][-1]["error"] == "boom"


def test_closure_error_drifts(tmp_path):
    rep = tmp_path / "r.json"
    rep.write_text(json.dumps({"environment": {"netlist_closure_error": "bad"}}))
    result = check_sim_report(str(rep))
    assert result["status"] == "drifted"
    assert result["checks"][0]["error"] == "bad"


def test_no_closure_at_all_never_matches(tmp_path):
    rep = tmp_path / "r.json"
    rep.write_text(json.dumps({}))
    assert check_sim_report(str(rep))["status"] == "drifted"


def test_host_resolved_entry_skipped(tree):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    _edit_report(
        report,
        lambda env: env["netlist_closure"].append(
            {"target": "$PDK/x.lib", "sha256": None, "unhashed_reason": "env_var"}
        ),
    )
    result = check_sim_report(report)
    assert result["status"] == "drifted"
    assert "env_var" in result["skipped"][0]["reason"]


def test_external_scope_skipped(tree):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)

    def mutate(env):
        env["netlist_closure"][1] = {
            "path": None,
            "scope": "external",
            "sha256": "ab" * 32,
        }

    _edit_report(report, mutate)
    result = check_sim_report(report)
    assert result["status"] == "drifted"
    assert result["skipped"]


def test_missing_file_drifts(tree):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    os.remove(inc)
    result = check_sim_report(report)
    assert result["status"] == "drifted"
    assert "not found" in result["checks"][1]["error"]


def test_unusable_recorded_path_keeps_missing_file_diagnostic(tree):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    _edit_report(report, lambda env: env["netlist_closure"][1].update(path="bad\0name"))
    result = check_sim_report(report, root=str(tmp))
    assert result["diagnosis"] == "indeterminate"
    assert "not found" in result["checks"][1]["error"]


def test_unreadable_include_reports_drift_and_checks_other_files(
    tree, monkeypatch, capsys
):
    from klayout_tools import sim_report_check

    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    original = sim_report_check.sha256_file

    def read_digest(path):
        if os.path.samefile(path, inc):
            raise PermissionError("permission denied")
        return original(path)

    monkeypatch.setattr(sim_report_check, "sha256_file", read_digest)
    assert main(["sim", "--check", report, "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted"
    assert result["diagnosis"] == "indeterminate"
    first, failed, identity = result["checks"]
    assert first["match"] is True
    assert failed["match"] is False and failed["actual"] is None
    assert inc.name in failed["error"] and "permission denied" in failed["error"]
    assert identity["match"] is False and identity["actual"] is None


def test_lookup_permission_error_is_not_reported_as_a_missing_include(
    tree, monkeypatch
):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    real_stat = os.stat

    def deny_lookup(path, *args, **kwargs):
        if path == str(inc):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", deny_lookup)
    top.write_text(".include models_a.spice\nr1 n1 0 2k\n")
    result = check_sim_report(report, root=str(tmp))
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    changed, inaccessible, identity = result["checks"]
    assert not changed["match"] and changed["actual"] is not None
    assert inaccessible["actual"] is None and identity["actual"] is None
    assert str(inc) in inaccessible["error"]
    assert os.strerror(errno.EACCES) in inaccessible["error"]


def test_include_removed_during_hash_keeps_missing_file_diagnostic(tree, monkeypatch):
    from klayout_tools import sim_report_check

    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    original = sim_report_check.sha256_file

    def disappear(path):
        if path == str(inc):
            raise FileNotFoundError(path)
        return original(path)

    monkeypatch.setattr(sim_report_check, "sha256_file", disappear)
    result = check_sim_report(report, root=str(tmp))
    assert result["diagnosis"] == "indeterminate"
    assert result["checks"][1]["error"] == f"closure file not found: {inc}"


def test_root_reanchors(tree, tmp_path_factory):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    moved = tmp_path_factory.mktemp("elsewhere") / "report.json"
    moved.write_text(open(report).read())
    assert check_sim_report(str(moved), root=str(tmp))["status"] == "match"


def test_unreadable_report_raises(tmp_path):
    with pytest.raises(SimError):
        check_sim_report(str(tmp_path / "nope.json"))


def test_writer_identity_and_closure_round_trip(tree):
    """The fixture evidence is recorded by ``sim_staging`` itself, not the
    ``_raw``/``_identity`` helpers: if the writer's digest loop ever changes
    (separator, ordering, which files it walks), this fails instead of the
    checker silently reporting false drift on every intact report."""
    tmp, top, _ = tree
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
    result = check_sim_report(str(report))
    assert result["status"] == "match"
    assert result["diagnosis"] == "intact"


def test_cli_check_exit_codes_and_text_rendering(tree, capsys):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    assert main(["sim", "--check", report, "--format", "json"]) == 0
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["status"] == "match"
    assert envelope["diagnosis"] == "intact"

    top.write_text(".include models_a.spice\nr1 n1 0 2k\n")
    assert main(["sim", "--check", report, "--format", "text"]) == 3
    assert "diagnosis: electrical" in capsys.readouterr().out


def test_cli_check_text_renders_check_error(tree, capsys):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    os.remove(inc)
    assert main(["sim", "--check", report, "--format", "text"]) == 3
    out = capsys.readouterr().out
    assert "error: closure file not found" in out
    assert "diagnosis: indeterminate" in out


def test_cli_check_text_renders_skipped(tree, capsys):
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    _edit_report(
        report,
        lambda env: env["netlist_closure"].append(
            {"target": "$PDK/x.lib", "sha256": None, "unhashed_reason": "env_var"}
        ),
    )
    assert main(["sim", "--check", report, "--format", "text"]) == 3
    out = capsys.readouterr().out
    assert "[SKIPPED]" in out
    assert "env_var" in out


def test_cli_check_text_renders_note(tree, capsys):
    tmp, top, inc = tree
    report = _write(tmp, top, inc, netlist_identity="sha256:" + "0" * 64)
    assert main(["sim", "--check", report, "--format", "text"]) == 3
    out = capsys.readouterr().out
    assert "diagnosis: normalization_changed" in out
    assert "note:" in out


def test_cli_unreadable_report_exits_1(tree):
    tmp, _, _ = tree
    assert main(["sim", "--check", str(tmp / "nope.json")]) == 1


def test_cli_root_without_check_is_usage_error(tree):
    tmp, _, _ = tree
    assert main(["sim", "--root", str(tmp)]) == 2


def test_cli_check_with_request_is_usage_error(tree):
    tmp, _, _ = tree
    report = _write(tmp, tmp / "top.cir", tmp / "models_a.spice")
    assert main(["sim", "--check", report, "req.request.json"]) == 2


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


def test_cli_netlist_at_negative_selector_is_usage_error(tree, capsys):
    """A leading ``-`` is refused by argparse itself before the verb runs."""
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    with pytest.raises(SystemExit) as usage:
        main(
            ["sim", "--check", report, "--netlist-at", "-1=top.cir", "--format", "json"]
        )
    assert usage.value.code == 2
    assert "expected one argument" in capsys.readouterr().err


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
