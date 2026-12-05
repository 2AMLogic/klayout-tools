"""A rule category the negative control fires outside the
``--expect-rule-categories-file`` manifest fails the run (issue #8982).

The set assertion compares only the layout under test's *declared*
categories with the manifest, and a deck that declares a category only when
it fires declares nothing on a layout that passes it. Such a rule left out of
the manifest was therefore invisible: the run reported ``clean`` while
``negative_control.rules_found`` held a name neither the manifest nor the
report vouched for. The one place the omission can show is the control, so a
passed control that fired a name outside the manifest now fails the run
(exit 1) before the layout under test is run at all.

The stubbed deck declares ``_ALWAYS`` on every run and ``_FINDING_ONLY`` only
when it fires; ``_MANIFEST`` vouches for the first and omits the second.

Kept out of ``tests/test_drc_klayout_engine.py``, which sits at its
per-file size ceiling (the helpers are imported from there, the same
cross-module pattern ``tests/test_drc_negative_control_top.py`` uses).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import klayout_tools.drc_klayout_engine as engine_module
from helpers.subprocess_fakes import fake_completed
from klayout_tools.cli import main
from klayout_tools.drc import DrcError, run_drc_klayout_engine
from test_drc import _negative_control_pair
from test_drc_klayout_engine import (
    _DECK_ABORT_STDERR,
    _manifest,
    _write_deck_file,
    _write_gds,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

REPO_ROOT = Path(__file__).parent.parent

_ALWAYS = "R.1"
_FINDING_ONLY = "R.2"
_MANIFEST = [_ALWAYS]


def _rdb(*, declared=(), fired=()):
    """An RDB declaring ``declared`` and carrying one finding under each name
    in ``fired``. A finding-only category is declared by its own ``<item>``
    and by nothing else, so a run without the finding does not declare it."""
    categories = "".join(
        f"  <category>\n   <name>{name}</name>\n"
        "   <description>d</description>\n  </category>\n"
        for name in declared
    )
    items = "".join(
        f"   <item>\n    <category>'{name}'</category>\n"
        "    <cell>TOP</cell>\n    <values>\n"
        "     <value>polygon: (0,0;0,1;0.2,1;0.2,0)</value>\n"
        "    </values>\n   </item>\n"
        for name in fired
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<report-database>\n'
        " <description>stub</description>\n <categories>\n"
        f"{categories} </categories>\n <cells>\n"
        "  <cell><name>TOP</name></cell>\n </cells>\n <items>\n"
        f"{items} </items>\n</report-database>\n"
    )


_CLEAN = _rdb(declared=(_ALWAYS,))
_CONTROL = _rdb(declared=(_ALWAYS,), fired=(_ALWAYS, _FINDING_ONLY))


def _stub_by_input(monkeypatch, rdb_by_input, *, returncode=0, stderr=""):
    """Stub klayout so each run's report depends on its ``input=`` layout;
    returns the input names launched, in launch order."""

    launched: list[str] = []

    def fake_run(cmd, capture_output, text, timeout, *, errors=None):
        if cmd[1:] == ["-v"]:
            return fake_completed(stdout="KLayout 0.30.12\n")
        input_path = next(a for a in cmd if a.startswith("input=")).split("=", 1)[1]
        launched.append(Path(input_path).name)
        report_path = next(a for a in cmd if a.startswith("report=")).split("=", 1)[1]
        Path(report_path).write_text(
            rdb_by_input[Path(input_path).name], encoding="utf-8"
        )
        return fake_completed(stderr=stderr, returncode=returncode)

    monkeypatch.setattr(engine_module.subprocess, "run", fake_run)
    return launched


def _setup(tmp_path, monkeypatch, *, clean=_CLEAN, control=_CONTROL, **stub):
    """``real.gds`` under test, ``bad.gds`` as its control and a deck; the
    stubbed klayout answers each from ``clean``/``control``. Returns the
    ``(gds, control, deck)`` paths and the list of launched input names."""
    gds = _write_gds(tmp_path / "real.gds")
    bad = _write_gds(tmp_path / "bad.gds")
    deck = _write_deck_file(tmp_path / "deck.lydrc")
    launched = _stub_by_input(
        monkeypatch, {"real.gds": clean, "bad.gds": control}, **stub
    )
    return gds, bad, deck, launched


@pytest.mark.parametrize(
    "clean_declares", [(_ALWAYS,), ()], ids=["always", "finding-only"]
)
def test_unvouched_control_fired_name_fails_the_run(
    tmp_path, monkeypatch, clean_declares
):
    """``always`` is the issue's reproduce: R.1 always declared, so the set
    assertion itself passes and only the control names R.2. ``finding-only``
    is the original report's two-finding-only-rule deck: the set assertion
    used to fail it for ``missing R.1`` with nothing naming R.2 either."""
    gds, bad, deck, _ = _setup(
        tmp_path, monkeypatch, clean=_rdb(declared=clean_declares)
    )

    with pytest.raises(DrcError) as exc:
        run_drc_klayout_engine(
            gds,
            deck,
            expected_rule_category_names=_MANIFEST,
            negative_control=bad,
        )

    message = str(exc.value)
    assert 'unvouched (control-fired, not expected): ["R.2"]' in message
    assert "--expect-rule-categories-file" in message
    assert "incomplete" in message
    assert bad in message
    assert exc.value.code is None


def test_unvouched_control_fired_names_are_listed_sorted(tmp_path, monkeypatch):
    control = _rdb(declared=(_ALWAYS,), fired=("R.3", _ALWAYS, _FINDING_ONLY))
    gds, bad, deck, _ = _setup(tmp_path, monkeypatch, control=control)

    with pytest.raises(DrcError) as exc:
        run_drc_klayout_engine(
            gds, deck, expected_rule_category_names=_MANIFEST, negative_control=bad
        )

    assert 'unvouched (control-fired, not expected): ["R.2", "R.3"]' in str(exc.value)


def test_unvouched_check_runs_before_the_layout_under_test(tmp_path, monkeypatch):
    """The manifest is known to be incomplete once the control has passed,
    so the real layout's deck run -- minutes to hours on a real deck -- is
    never launched. Its missing input would otherwise fail the run first."""
    bad = _write_gds(tmp_path / "bad.gds")
    deck = _write_deck_file(tmp_path / "deck.lydrc")
    launched = _stub_by_input(monkeypatch, {"bad.gds": _CONTROL})

    with pytest.raises(DrcError) as exc:
        run_drc_klayout_engine(
            str(tmp_path / "real.gds"),
            deck,
            expected_rule_category_names=_MANIFEST,
            negative_control=bad,
        )

    assert 'unvouched (control-fired, not expected): ["R.2"]' in str(exc.value)
    assert launched == ["bad.gds"]


def test_control_names_within_the_manifest_leave_the_report_unchanged(
    tmp_path, monkeypatch
):
    """A proper subset: the control fires one of the two vouched names."""
    clean = _rdb(declared=(_ALWAYS, "R.0"))
    control = _rdb(declared=(_ALWAYS,), fired=(_ALWAYS,))
    gds, bad, deck, launched = _setup(
        tmp_path, monkeypatch, clean=clean, control=control
    )

    report = run_drc_klayout_engine(
        gds,
        deck,
        expected_rule_category_names=["R.0", _ALWAYS],
        negative_control=bad,
        negative_control_categories=[_ALWAYS],
    )

    assert launched == ["bad.gds", "real.gds"]
    assert report["status"] == "clean"
    assert report["negative_control"] == {
        "file": bad,
        "status": "passed",
        "violation_count": 1,
        "rules_found": [_ALWAYS],
        "expected_categories": [_ALWAYS],
    }
    assert report["coverage_assertion"] == {
        "kind": "expected_rule_category_names",
        "expected_names": ["R.0", _ALWAYS],
        "observed_names": ["R.0", _ALWAYS],
        "missing_names": [],
        "unexpected_names": [],
        "satisfied": True,
    }


def test_count_assertion_with_a_control_is_unchanged(tmp_path, monkeypatch):
    """The count form has no names to compare: the control firing a second
    category beyond the vouched count of 1 is not an error."""
    gds, bad, deck, _ = _setup(tmp_path, monkeypatch)

    report = run_drc_klayout_engine(
        gds, deck, expected_rule_categories=1, negative_control=bad
    )

    assert report["status"] == "clean"
    assert report["negative_control"]["rules_found"] == [_ALWAYS, _FINDING_ONLY]
    assert report["coverage_assertion"] == {
        "kind": "expected_rule_categories",
        "expected": 1,
        "observed": 1,
        "satisfied": True,
    }


def test_unvouched_control_name_is_not_waived_by_allow_deck_errors(
    tmp_path, monkeypatch
):
    """The set assertion records a mismatch instead of raising on a run that
    tolerated deck errors, because a partial report may under-declare. A
    finding the control fired is not a partial-report artefact, so the
    unvouched name fails the run all the same. The vouched manifest is the
    baseline: the same tolerated run then reaches its report, so the
    unvouched name was the only thing that failed it."""
    gds, bad, deck, _ = _setup(
        tmp_path, monkeypatch, returncode=1, stderr=_DECK_ABORT_STDERR
    )
    kwargs = {"allow_deck_errors": True, "negative_control": bad}

    report = run_drc_klayout_engine(
        gds, deck, expected_rule_category_names=[_ALWAYS, _FINDING_ONLY], **kwargs
    )
    assert report["status"] == "coverage_unknown"
    # The vouched finding-only name is proven by the control (issue #8979),
    # not missing; the tolerated deck error still keeps it unsatisfied.
    assert report["coverage_assertion"]["missing_names"] == []
    assert report["coverage_assertion"]["proven_by_negative_control"] == [_FINDING_ONLY]
    assert report["coverage_assertion"]["satisfied"] is False

    with pytest.raises(DrcError) as exc:
        run_drc_klayout_engine(
            gds, deck, expected_rule_category_names=_MANIFEST, **kwargs
        )
    assert 'unvouched (control-fired, not expected): ["R.2"]' in str(exc.value)


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_cli_unvouched_control_name_exits_one(tmp_path, monkeypatch, capsys, fmt):
    gds, bad, deck, _ = _setup(tmp_path, monkeypatch)
    manifest = _manifest(tmp_path, "R.1\n")

    code = main(
        [
            "drc",
            gds,
            "--engine",
            "klayout",
            "--deck-file",
            deck,
            "--negative-control",
            bad,
            "--expect-rule-categories-file",
            manifest,
            "--format",
            fmt,
        ]
    )

    assert code == 1
    captured = capsys.readouterr()
    out = captured.out + captured.err
    assert "status: clean" not in out
    if fmt == "json":
        assert captured.out == ""
        error = json.loads(captured.err)["error"]
        assert 'unvouched (control-fired, not expected): ["R.2"]' in error["message"]
        assert "code" not in error
    else:
        assert 'unvouched (control-fired, not expected): ["R.2"]' in out


def test_request_document_unvouched_control_name_exits_one(
    tmp_path, monkeypatch, capsys
):
    gds, bad, deck, _ = _setup(tmp_path, monkeypatch)
    manifest = _manifest(tmp_path, "R.1\n")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.drc.request/1",
                "file": gds,
                "engine": "klayout",
                "deck_file": deck,
                "expect_rule_categories_file": manifest,
                "negative_control": bad,
            }
        ),
        encoding="utf-8",
    )

    assert main(["drc", str(request), "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert 'unvouched (control-fired, not expected): ["R.2"]' in error["message"]


def test_rerun_fails_closed_once_the_control_fires_an_unvouched_name(
    tmp_path, monkeypatch, capsys
):
    """A controlled report re-verifies only while its control keeps firing
    names inside the recorded manifest."""
    control = _rdb(declared=(_ALWAYS,), fired=(_ALWAYS,))
    gds, bad, deck, _ = _setup(tmp_path, monkeypatch, control=control)
    (tmp_path / ".git").mkdir()
    manifest = _manifest(tmp_path, "R.1\n")

    assert (
        main(
            [
                "drc",
                gds,
                "--engine",
                "klayout",
                "--deck-file",
                deck,
                "--negative-control",
                bad,
                "--expect-rule-categories-file",
                manifest,
                "--format",
                "json",
            ]
        )
        == 0
    )
    report_path = tmp_path / "report.json"
    report_path.write_text(capsys.readouterr().out, encoding="utf-8")

    _stub_by_input(monkeypatch, {"real.gds": _CLEAN, "bad.gds": _CONTROL})

    code = main(["drc", "--check", str(report_path), "--rerun", "--format", "json"])

    assert code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert 'unvouched (control-fired, not expected): ["R.2"]' in error["message"]


def test_crosscheck_reports_the_unvouched_name_as_a_native_failure(
    tmp_path, monkeypatch, capsys
):
    """``--engine both`` reports every native-side error instead of
    raising, this one included, so no verdict is reached (exit 4)."""
    gds, bad, deck, _ = _setup(tmp_path, monkeypatch)
    manifest = _manifest(tmp_path, "R.1\n")

    code = main(
        [
            "drc",
            gds,
            "--engine",
            "both",
            "--deck",
            "sky130",
            "--deck-file",
            deck,
            "--negative-control",
            bad,
            "--expect-rule-categories-file",
            manifest,
            "--format",
            "json",
        ]
    )

    assert code == 4
    comparison = json.loads(capsys.readouterr().out)["comparison"]
    assert comparison["state"] == "engine_failed"
    assert (
        'unvouched (control-fired, not expected): ["R.2"]'
        in comparison["error"]["message"]
    )


def test_curated_engine_still_ignores_the_manifest_with_a_control(tmp_path, capsys):
    """Only the klayout engine has the set assertion: a curated run never
    reads the manifest, so its control is checked for findings only."""
    good, bad = _negative_control_pair(tmp_path)
    manifest = _manifest(tmp_path, "not.a.category\n")

    code = main(
        [
            "drc",
            good,
            "--deck",
            "sky130",
            "--negative-control",
            bad,
            "--expect-rule-categories-file",
            manifest,
            "--format",
            "json",
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "clean"
    assert "coverage_assertion" not in payload
    assert payload["negative_control"]["rules_found"] == ["poly.width.1"]


def test_doc_sample_error_is_what_the_code_emits():
    """The sample under "Opt-in rule-category set assertion" in
    ``docs/cli/drc.md`` is the real message, so the two cannot drift apart.

    Imported here, not at module level: this is the one post-fix pin, so the
    behavioural tests above still collect (and fail for their behavioural
    reasons) on a tree without the fix."""
    from klayout_tools.drc_klayout_assertion import check_control_fired_names

    with pytest.raises(DrcError) as exc:
        check_control_fired_names(
            ["A", "B"], {"file": "bad.gds", "rules_found": ["B", "D"]}
        )

    samples = [
        line
        for line in (REPO_ROOT / "docs" / "cli" / "drc.md")
        .read_text(encoding="utf-8")
        .splitlines()
        if "unvouched (control-fired, not expected): " in line
    ]
    assert samples == [f"    klt drc: {exc.value}"]
