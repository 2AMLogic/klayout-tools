"""Guardrail tests for ``klt extract --engine klayout-runset`` (issue
#5481): the ``--check`` drift gate on runset reports, the refusal edges the
review round added (a literal zero flag value, a batch request document
selecting the engine), and the refused-flag table's integrity in both
directions.

Split out of ``tests/test_extract_runset.py`` (file-size ratchet: that file
carries the faked-subprocess engine tests and sits just under its limit).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import test_extract_runset as base
from klayout_tools import extract_runset
from klayout_tools.cli import main
from klayout_tools.env_provenance import lint_envelope_files
from klayout_tools.evidence_canonicalize import canonicalize
from klayout_tools.extract import check_extract_report, run_extract
from test_extract_runset import _inputs

fake_klayout = base.fake_klayout  # pytest collects the fixture by module-level name


def test_canonical_report_preserves_a_runset_variable_named_net_ids(
    tmp_path, fake_klayout
):
    report = base._run(tmp_path, deck_vars={"net_ids": "first"})
    first = canonicalize(report, "extract")
    assert first["deck_vars"]["net_ids"] == "first"
    assert first["provenance"]["runset"]["deck_vars"]["net_ids"] == "first"

    report["deck_vars"]["net_ids"] = "second"
    report["provenance"]["runset"]["deck_vars"]["net_ids"] = "second"
    assert canonicalize(report, "extract") != first


def test_check_report_matches_a_freshly_written_runset_report(
    tmp_path, fake_klayout, capsys
):
    """Read a request-relative deck, then verify the saved report from another cwd."""
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    design = checkout / "design"
    design.mkdir()
    _inputs(design)
    request = design / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.extract.request/1",
                "file": "l.gds",
                "engine": "klayout-runset",
                "deck_file": "pdk.lvs",
            }
        )
    )
    assert main(["extract", str(request), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    report_path = design / "out.extract.json"
    report_path.write_text(json.dumps(report))
    assert lint_envelope_files([str(report_path)])["finding_count"] == 0
    expected = {"path": "design/pdk.lvs", "scope": "repo"}
    assert (
        report["deck_file"] == report["provenance"]["runset"]["deck_file"] == expected
    )
    assert main(["extract", str(request), "--format", "text"]) == 0
    assert "deck_file: design/pdk.lvs" in capsys.readouterr().out.splitlines()
    assert main(["extract", "--check", str(report_path), "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "match"
    by_field = {check["field"]: check for check in result["checks"]}
    assert set(by_field) == {
        "provenance.input.content_hash",
        "provenance.runset.content_hash",
        "netlist_sha256",
    }
    assert all(check["match"] for check in result["checks"])

    (design / "pdk.lvs").write_text("# changed\n")
    assert main(["extract", "--check", str(report_path), "--format", "json"]) == 3
    drift = json.loads(capsys.readouterr().out)
    assert [c["field"] for c in drift["checks"] if not c["match"]] == [
        "provenance.runset.content_hash"
    ]


@pytest.mark.parametrize("layout_has_checkout", [True, False])
def test_deck_in_another_checkout_is_external(
    tmp_path, fake_klayout, capsys, layout_has_checkout
):
    layout_dir = tmp_path / "layout"
    layout_dir.mkdir()
    if layout_has_checkout:
        (layout_dir / ".git").mkdir()
    gds, _ = _inputs(layout_dir)
    vendor = tmp_path / "vendor"
    (vendor / ".git").mkdir(parents=True)
    deck = vendor / "test.lvs"
    deck.write_text("# runset\n")
    args = ["extract", gds, "--engine", "klayout-runset", "--deck-file", str(deck)]
    assert main([*args, "--format", "json"]) == 0
    report_path = layout_dir / "out.json"
    report_path.write_text(capsys.readouterr().out)
    report = json.loads(report_path.read_text())
    assert lint_envelope_files([str(report_path)])["finding_count"] == 0
    expected = {"path": None, "scope": "external"}
    assert (
        report["deck_file"] == report["provenance"]["runset"]["deck_file"] == expected
    )
    assert main([*args, "--format", "text"]) == 0
    assert "deck_file: <outside repo>" in capsys.readouterr().out.splitlines()
    result = check_extract_report(str(report_path), input_path=gds)
    assert result["status"] == "unverifiable"
    deck_check = next(
        c for c in result["checks"] if c["field"] == "provenance.runset.content_hash"
    )
    assert deck_check["status"] == "unverifiable"
    assert deck_check["actual"] is None


def test_engine_scopes_the_deck_it_resolved_from_request_dir(tmp_path, fake_klayout):
    (tmp_path / ".git").mkdir()
    gds, _ = _inputs(tmp_path)
    report = extract_runset.run_extract_klayout_runset(
        gds, deck_file="pdk.lvs", request_dir=str(tmp_path), no_netlist=True
    )
    assert report["deck_file"] == {"path": "pdk.lvs", "scope": "repo"}


@pytest.mark.parametrize("relative", [True, False])
def test_check_report_detects_a_changed_legacy_runset(
    tmp_path, fake_klayout, monkeypatch, relative
):
    """A schema-7 string still resolves against the caller's working directory."""
    gds, deck = _inputs(tmp_path)
    report = run_extract(
        gds,
        None,
        engine="klayout-runset",
        deck_file=deck,
        output=str(tmp_path / "out.spice"),
    )
    monkeypatch.chdir(tmp_path)
    report["schema_version"] = 7
    legacy_path = Path(deck).name if relative else deck
    report["deck_file"] = report["provenance"]["runset"]["deck_file"] = legacy_path
    saved = tmp_path / "evidence"
    saved.mkdir()
    report_path = saved / "out.extract.json"
    report_path.write_text(json.dumps(report))

    assert check_extract_report(str(report_path), input_path=gds)["status"] == "match"
    with open(deck, "a") as runset:
        runset.write("# changed after the report was committed\n")

    result = check_extract_report(str(report_path), input_path=gds)

    assert result["status"] == "drifted"
    by_field = {check["field"]: check for check in result["checks"]}
    assert by_field["provenance.input.content_hash"]["match"] is True
    assert by_field["provenance.runset.content_hash"]["match"] is False


def test_a_literal_zero_flag_value_is_refused_not_read_as_unset():
    """`0 == False` in Python, so an "unset" test built on plain equality
    against the default spellings would swallow a literal zero the caller
    *did* give -- the narrow hole in "silence here would be worse than
    refusal" the review measured. Only a real `False`/`None`/empty default
    means "flag not given"."""
    assert extract_runset.refused_flags({"substrate_tie_ohms": 0}) == [
        "--substrate-tie-ohms"
    ]
    assert extract_runset.refused_flags({"resistance_graph_r_cut_ohm": 0.0}) == [
        "--resistance-graph-r-cut"
    ]
    assert extract_runset.refused_flags({"resistance_path_max_nodes": 0}) == [
        "--resistance-path-max-nodes"
    ]


def test_cli_refuses_batch_backend_for_a_request_document_engine(
    tmp_path, capsys, monkeypatch
):
    """The argv-form batch guard runs before the request document is applied,
    so a request carrying `"engine": "klayout-runset"` used to sail past it
    into `_run_batch` -- failing later on a missing `deck` or en route to a
    submit, never with the designed message. The guard is re-run on the
    engine the request itself declares."""
    _, deck = _inputs(tmp_path)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.extract.request/1",
                "file": "l.gds",
                "engine": "klayout-runset",
                "deck_file": deck,
                "output": str(tmp_path / "o.spice"),
            }
        )
    )
    monkeypatch.setenv("KLT_EXTRACT_BACKEND", "batch")
    rc = main(["extract", str(request), "--format", "json"])
    assert rc == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "--backend batch cannot run engine 'klayout-runset'" in message


def test_refused_flag_table_names_real_run_extract_parameters():
    """`run_extract` reads the refused set out of its own `locals()` against
    this table, so a key that is not a parameter would silently never be
    checked -- and a flag the runset engine cannot honour would be accepted
    and dropped, which is the one outcome issue #5481 rules out. Both
    directions are checked: a parameter absent from the table must be
    classified in ``allowed`` below (honoured, runset-only, or a named
    exception), so a new curated-only parameter cannot slip in unrefused."""
    import inspect

    parameters = set(inspect.signature(run_extract).parameters)
    table = set(extract_runset.REFUSED_FLAG_BY_PARAM)
    unknown = sorted(table - parameters)
    assert unknown == [], unknown

    allowed = {
        # Shared inputs the runset engine honours itself, then the engine's
        # own parameters (`engine` selects it).
        *(
            "path",
            "output",
            "top",
            "no_netlist",
            "engine",
            "deck_file",
            "deck_vars",
            "device_models",
            "device_params",
            "klayout_binary",
            "runset_timeout",
        ),
        # `--mom-background-permittivity` tunes the mom parasitics model,
        # and `mom_net` (the switch that turns it on) is itself refused, so
        # the value can never take effect; its non-unset default (3.9)
        # would also defeat the locals()-driven table.
        "mom_background_permittivity",
    }
    unclassified = sorted(parameters - table - allowed)
    assert unclassified == [], unclassified
