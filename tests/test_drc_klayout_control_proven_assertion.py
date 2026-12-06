"""A passed negative control proving manifest names for a finding-only deck
(issue #8979).

``klt drc --engine klayout`` reports a finding-free run as
``coverage_unknown`` (exit 4) whenever it cannot measure which rules
executed. A deck that declares a rule category only when it fires (global
density rules are the common shape) declares nothing on a layout that
passes, so ``--expect-rule-categories-file`` failed it as ``missing`` while
a ``--negative-control`` alone left it unknown. With both in one run, the
control's ``rules_found`` is the execution evidence that accepts the
undeclared name.

Split from ``test_drc_klayout_engine`` (file-size ratchet: that module sits
at its comparison size); the layouts, RDB fixtures and helpers are its own.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

import klayout_tools.drc as drc_module
import klayout_tools.drc_klayout_engine as engine_module
from helpers.subprocess_fakes import fake_completed
from klayout_tools.cli import main
from klayout_tools.drc import DrcError, run_drc_klayout_engine
from test_drc_klayout_engine import (
    _DECK_ABORT_STDERR,
    _EMPTY_RDB,
    _POLYGON_RDB,
    _SKIP_NO_KLAYOUT_BINARY,
    _categories_rdb,
    _manifest,
    _write_deck_file,
    _write_gds,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: One polygon finding under `R.1`: the control fixture's report for a deck
#: that declares its category only when it fires. A layout that passes gets
#: `_EMPTY_RDB` -- no category declared at all.
_R1_FINDING_RDB = _POLYGON_RDB.replace("L1", "R.1")

#: A two-layer deck declaring `R.1` only on a finding (issue #8979's deck):
#: a clean layout leaves its report without a single category.
_FINDING_ONLY_DECK = """
if $input
  source($input)
end
if $report
  report("finding-only coverage check", $report)
end
if input(1, 0).area < input(2, 0).area * 0.3
  extent.output("R.1", "R.1 : layer 1/0 coverage below 30%")
end
"""


def _stub_by_input(monkeypatch, reports, returncode=0, stderr=""):
    """Stub klayout so each launch's report depends on the ``input=`` layout
    (``reports`` maps the file name to RDB text) and every launch exits with
    ``returncode``/``stderr``."""

    def fake_run(cmd, capture_output, text, timeout, *, errors=None):
        if cmd[1:] == ["-v"]:
            return fake_completed(stdout="KLayout 0.30.12\n")
        report_path = next(a for a in cmd if a.startswith("report=")).split("=", 1)[1]
        input_path = next(a for a in cmd if a.startswith("input=")).split("=", 1)[1]
        Path(report_path).write_text(reports[Path(input_path).name], encoding="utf-8")
        return fake_completed(returncode=returncode, stderr=stderr)

    monkeypatch.setattr(engine_module.subprocess, "run", fake_run)


def _finding_only_setup(tmp_path, monkeypatch, real_rdb=_EMPTY_RDB, **completed):
    """`real.gds` under test (report ``real_rdb``), `bad.gds` as the control
    fixture (it fires `R.1`), a stub deck and a one-name manifest. The
    `.git` marker makes the input repo-scoped, so `--check --rerun` replays."""
    _stub_by_input(
        monkeypatch, {"real.gds": real_rdb, "bad.gds": _R1_FINDING_RDB}, **completed
    )
    (tmp_path / ".git").mkdir()
    return (
        _write_gds(tmp_path / "real.gds"),
        _write_deck_file(tmp_path / "deck.drc"),
        _write_gds(tmp_path / "bad.gds"),
        _manifest(tmp_path, "R.1\n"),
    )


def _controlled(bad, *names):
    """The manifest-plus-control invocation: the control must fire `R.1`."""
    return {
        "negative_control": bad,
        "negative_control_categories": ["R.1"],
        "expected_rule_category_names": list(names),
    }


def _write_two_layer_gds(path: Path, covered: int) -> str:
    """A 1 µm² layer (2,0) square under a `covered` nm-wide layer (1,0)
    strip; `_FINDING_ONLY_DECK` fires below 30 % coverage."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(2, 0)).insert(kdb.Box(0, 0, 1000, 1000))
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, covered, 1000))
    layout.write(str(path))
    return str(path)


def test_control_alone_leaves_a_clean_finding_only_run_unknown(tmp_path, monkeypatch):
    """The hazard the manifest guards: a control alone names whatever the
    caller picked, so it never lifts `coverage_unknown` (exit 4)."""
    gds, deck, bad, _ = _finding_only_setup(tmp_path, monkeypatch)

    report = run_drc_klayout_engine(
        gds, deck, negative_control=bad, negative_control_categories=["R.1"]
    )

    assert report["negative_control"]["rules_found"] == ["R.1"]
    assert report["status"] == "coverage_unknown"
    assert drc_module.drc_exit_code(report) == 4
    assert report["coverage"]["known"] is False
    assert "coverage_assertion" not in report


def test_missing_name_still_fails_without_a_control(tmp_path, monkeypatch):
    gds, deck, bad, _ = _finding_only_setup(tmp_path, monkeypatch)

    with pytest.raises(DrcError) as exc:
        run_drc_klayout_engine(gds, deck, expected_rule_category_names=["R.1"])

    assert 'missing (expected, not declared): ["R.1"]' in str(exc.value)


def test_count_assertion_is_not_proven_by_a_control(tmp_path, monkeypatch):
    """A count cannot tell a swap from a match: only the set form takes a
    control's evidence."""
    gds, deck, bad, _ = _finding_only_setup(tmp_path, monkeypatch)

    with pytest.raises(DrcError, match="expected 1 unique rule categories"):
        run_drc_klayout_engine(
            gds,
            deck,
            negative_control=bad,
            negative_control_categories=["R.1"],
            expected_rule_categories=1,
        )


def test_control_proves_a_missing_expected_name(tmp_path, monkeypatch):
    gds, deck, bad, _ = _finding_only_setup(tmp_path, monkeypatch)

    report = run_drc_klayout_engine(gds, deck, **_controlled(bad, "R.1"))

    assert report["status"] == "clean"
    assert drc_module.drc_exit_code(report) == 0
    assert report["coverage"]["known"] is True
    assert report["coverage"]["unknown"] == []
    assert report["coverage"]["checked"] == ["R.1"]
    # The declaration list stays what the RDB said; the proven name is
    # checked work.
    assert report["coverage"]["rule_categories"] == []
    assert report["coverage"]["rules_checked"] == ["R.1"]
    assert report["coverage_assertion"] == {
        "kind": "expected_rule_category_names",
        "expected_names": ["R.1"],
        "observed_names": [],
        "missing_names": [],
        "unexpected_names": [],
        "proven_by_negative_control": ["R.1"],
        "satisfied": True,
    }


def test_control_proven_name_on_a_violating_layout_is_still_violations(
    tmp_path, monkeypatch
):
    gds, deck, bad, _ = _finding_only_setup(
        tmp_path, monkeypatch, real_rdb=_R1_FINDING_RDB
    )

    report = run_drc_klayout_engine(gds, deck, **_controlled(bad, "R.1"))

    assert report["status"] == "violations"
    assert drc_module.drc_exit_code(report) == 3
    assertion = report["coverage_assertion"]
    assert assertion["satisfied"] is True
    # The real run declared `R.1` itself: the control proved nothing extra.
    assert assertion["observed_names"] == ["R.1"]
    assert "proven_by_negative_control" not in assertion


def test_control_does_not_prove_a_name_it_did_not_fire(tmp_path, monkeypatch):
    gds, deck, bad, _ = _finding_only_setup(tmp_path, monkeypatch)

    with pytest.raises(DrcError) as exc:
        run_drc_klayout_engine(gds, deck, **_controlled(bad, "R.1", "R.2"))

    assert "rule-category coverage assertion failed" in str(exc.value)
    assert 'missing (expected, not declared): ["R.2"]' in str(exc.value)


def test_control_proven_name_does_not_excuse_an_unexpected_name(tmp_path, monkeypatch):
    gds, deck, bad, _ = _finding_only_setup(
        tmp_path, monkeypatch, real_rdb=_categories_rdb("R.1", "S.1")
    )

    with pytest.raises(DrcError) as exc:
        run_drc_klayout_engine(gds, deck, **_controlled(bad, "R.1"))

    assert 'unexpected (declared, not expected): ["S.1"]' in str(exc.value)


def test_control_proven_name_never_satisfied_after_tolerated_deck_errors(
    tmp_path, monkeypatch
):
    gds, deck, bad, _ = _finding_only_setup(
        tmp_path, monkeypatch, returncode=1, stderr=_DECK_ABORT_STDERR
    )

    report = run_drc_klayout_engine(
        gds, deck, allow_deck_errors=True, **_controlled(bad, "R.1")
    )

    assert report["status"] == "coverage_unknown"
    assert report["coverage"]["known"] is False
    assert report["coverage"]["rules_checked"] == []
    assert report["coverage_assertion"]["satisfied"] is False


@pytest.mark.parametrize(
    "not_reached, status, satisfied",
    [([], "clean_partial", True), (["m1"], "coverage_unknown", False)],
)
def test_control_proven_name_is_gated_on_a_narrowed_selection(
    tmp_path, monkeypatch, not_reached, status, satisfied
):
    """The proven path still reaches `gate_assertion_on_selection`: a
    narrowed selection withholds satisfaction unless fully measured."""
    gds, deck, bad, _ = _finding_only_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(
        engine_module,
        "native_selection",
        lambda *args: {
            "requested": "all,-density",
            "selected": ["m1"],
            "omitted": ["density"],
            "narrowed": True,
            "started": [],
            "not_reached": not_reached,
        },
    )

    report = run_drc_klayout_engine(gds, deck, **_controlled(bad, "R.1"))

    assertion = report["coverage_assertion"]
    assert assertion["proven_by_negative_control"] == ["R.1"]
    assert assertion["omitted_decks"] == ["density"]
    assert assertion["satisfied"] is satisfied
    assert report["status"] == status
    assert (report["coverage"]["rules_checked"] == ["R.1"]) is satisfied
    if not satisfied:
        assert assertion["unsatisfied_reason"] == "unmeasured_deck_selection"


def _manifest_plus_control_cli(gds, deck, bad, manifest, fmt):
    return [
        "drc",
        gds,
        "--engine",
        "klayout",
        "--deck-file",
        deck,
        "--expect-rule-categories-file",
        manifest,
        "--negative-control",
        bad,
        "--negative-control-categories",
        "R.1",
        "--format",
        fmt,
    ]


def test_cli_manifest_plus_control_is_clean_and_reverifies(
    tmp_path, monkeypatch, capsys
):
    gds, deck, bad, manifest = _finding_only_setup(tmp_path, monkeypatch)

    code = main(_manifest_plus_control_cli(gds, deck, bad, manifest, "json"))

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "clean"
    assert payload["coverage_assertion"]["proven_by_negative_control"] == ["R.1"]
    from test_drc import _drc_response_validator

    _drc_response_validator().validate(payload)
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(payload), encoding="utf-8")
    # The rerun replays the embedded names and the recorded control, so the
    # manifest file need not exist any more.
    Path(manifest).unlink()

    assert main(["drc", "--check", str(report_path), "--format", "json"]) == 0
    capsys.readouterr()
    assert (
        main(["drc", "--check", str(report_path), "--rerun", "--format", "json"]) == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "match"


def test_cli_manifest_plus_control_text_output(tmp_path, monkeypatch, capsys):
    gds, deck, bad, manifest = _finding_only_setup(tmp_path, monkeypatch)

    code = main(_manifest_plus_control_cli(gds, deck, bad, manifest, "text"))

    assert code == 0
    out = capsys.readouterr().out
    assert "status: clean" in out
    assert "rule-category set assertion: satisfied (1 expected, 0 declared)" in out
    assert "proven by negative control: R.1" in out


@_SKIP_NO_KLAYOUT_BINARY
def test_klayout_engine_real_binary_finding_only_deck_clean_with_control(tmp_path):
    deck_file = _write_deck_file(tmp_path / "finding-only.drc", _FINDING_ONLY_DECK)
    clean = _write_two_layer_gds(tmp_path / "clean.gds", covered=500)
    bad = _write_two_layer_gds(tmp_path / "bad.gds", covered=100)
    control = {"negative_control": bad, "negative_control_categories": ["R.1"]}

    bare = run_drc_klayout_engine(clean, deck_file, timeout_s=60.0, **control)
    assert (bare["status"], bare["violation_count"]) == ("coverage_unknown", 0)

    report = run_drc_klayout_engine(
        clean,
        deck_file,
        timeout_s=60.0,
        expected_rule_category_names=["R.1"],
        **control,
    )
    assert report["status"] == "clean"
    assert drc_module.drc_exit_code(report) == 0
    assert report["coverage"]["known"] is True
    assert report["coverage"]["rules_checked"] == ["R.1"]
    assert report["coverage_assertion"]["proven_by_negative_control"] == ["R.1"]
