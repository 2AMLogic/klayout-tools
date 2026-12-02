"""Coverage assertions on a narrowed GF180 native deck selection (issue #8338).

Split from ``test_drc_gf180mcu_native_deck`` (500-line test-file limit).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.drc import DrcError
from klayout_tools.pdk import PdkNotFoundError
from klayout_tools.pdk_native_drc import native_drc_main_script
from test_drc_gf180mcu_native_deck import _installed_gf180_script
from test_drc_klayout_engine import _write_gds

# Issue #8338: a `decks=all,-<tag>` exclusion run and its coverage assertion.
_SUCCESS = "DRC RESULT: SUCCESS (0 violations)\n"


def _exclusion_run(
    tmp_path, monkeypatch, *, registry, log, categories=("A", "B"), **kw
):
    import subprocess

    from klayout_tools import drc_klayout_engine as engine
    from klayout_tools import drc_klayout_selection

    monkeypatch.setattr(drc_klayout_selection, "_registry", lambda *args: registry)
    names = "".join(f"<category><name>{c}</name></category>" for c in categories)
    xml = f"<report-database><categories>{names}</categories><items/></report-database>"

    def launch(*args, report_path, **kwargs):
        Path(report_path).write_text(xml)
        return subprocess.CompletedProcess(args, 0, log, "")

    monkeypatch.setattr(engine, "launch_klayout_deck", launch)
    monkeypatch.setattr(engine, "_preflight_klayout_version", lambda *args: "0.30.12")
    return engine.run_drc_klayout_engine(
        _write_gds(tmp_path / "test.gds"),
        _installed_gf180_script(tmp_path),
        deck_vars={"decks": "all,-density"},
        **kw,
    )


_ALL = (["mt", "density", "m1"], ["mt", "m1"])
_BOTH_STARTED = (
    "Starting DRC: executing 2 deck(s).\n"
    "Executing deck mt from /mt.rb\nExecuting deck m1 from /m1.rb\n" + _SUCCESS
)


def test_exclusion_run_without_assertion_stays_unknown(tmp_path, monkeypatch):
    report = _exclusion_run(tmp_path, monkeypatch, registry=_ALL, log=_BOTH_STARTED)
    assert (report["status"], report["violation_count"]) == ("coverage_unknown", 0)
    assert report["coverage"]["rules_checked"] == []
    assert report["native_deck"]["deck_selection"]["omitted"] == ["density"]
    assert report["deck_output"]["stdout"].endswith(_SUCCESS)
    assert "coverage_assertion" not in report


@pytest.mark.parametrize("kind", ["count", "names"])
def test_measured_exclusion_with_satisfied_assertion_is_clean_partial(
    tmp_path, monkeypatch, kind
):
    from klayout_tools.coverage import work_id

    expect = (
        {"expected_rule_categories": 2}
        if kind == "count"
        else {"expected_rule_category_names": ["A", "B"]}
    )
    report = _exclusion_run(
        tmp_path, monkeypatch, registry=_ALL, log=_BOTH_STARTED, **expect
    )
    assert report["status"] == "clean_partial"
    assertion = report["coverage_assertion"]
    assert assertion["satisfied"] is True
    assert assertion["omitted_decks"] == ["density"]
    assert "unsatisfied_reason" not in assertion
    assert report["coverage"]["rules_checked"] == ["A", "B"]
    assert report["coverage"]["skipped"] == [
        {"id": work_id("native_deck", "density"), "reason": "not_selected"}
    ]


@pytest.mark.parametrize(
    ("registry", "log", "omitted"),
    [
        # A selected deck never started (sequential abort prefix measured).
        (
            _ALL,
            "Starting DRC: executing 2 deck(s).\nExecuting deck mt from /mt.rb\n"
            "ERROR: deck m1 failed\n",
            ["density"],
        ),
        # Start evidence missing: `not_reached` unmeasured.
        (_ALL, _SUCCESS, ["density"]),
        # Registry unreadable: `omitted` unmeasured.
        (None, _BOTH_STARTED, None),
    ],
)
def test_unmeasured_narrowed_selection_never_satisfies(
    tmp_path, monkeypatch, registry, log, omitted
):
    from klayout_tools import drc_klayout_engine as engine

    monkeypatch.setattr(engine, "_check_klayout_run", lambda *a, **k: ([], False))
    report = _exclusion_run(
        tmp_path, monkeypatch, registry=registry, log=log, expected_rule_categories=2
    )
    assertion = report["coverage_assertion"]
    assert assertion["satisfied"] is False
    assert assertion["unsatisfied_reason"] == "unmeasured_deck_selection"
    assert assertion["omitted_decks"] == omitted
    assert report["status"] == "coverage_unknown"
    assert report["coverage"]["known"] is False


@pytest.mark.parametrize(("registry", "log"), [(_ALL, _BOTH_STARTED), (None, _SUCCESS)])
def test_exclusion_count_mismatch_still_fails(tmp_path, monkeypatch, registry, log):
    # The selection gate never masks a mismatch, measured or not.
    with pytest.raises(DrcError, match="expected 3 unique rule categories"):
        _exclusion_run(
            tmp_path,
            monkeypatch,
            registry=registry,
            log=log,
            expected_rule_categories=3,
        )


def test_unnarrowed_selection_assertion_is_unchanged(tmp_path, monkeypatch):
    full = (["mt", "m1"], ["mt", "m1"])
    report = _exclusion_run(
        tmp_path,
        monkeypatch,
        registry=full,
        log=_BOTH_STARTED,
        expected_rule_categories=2,
    )
    assert report["status"] == "clean"
    assert report["coverage_assertion"] == {
        "kind": "expected_rule_categories",
        "expected": 2,
        "observed": 2,
        "satisfied": True,
    }


def test_real_gf180d_exclusion_and_metal1_control(tmp_path):
    """GF180MCU D, one thread: the clean exclusion run reaches `clean_partial`
    only with its reviewed count, and a narrow-metal1 control on the same
    selection fires `M1.1` (issue #8338)."""
    import os
    import shutil

    from klayout import db as kdb

    from klayout_tools.drc_klayout_app import _preflight_klayout_version
    from klayout_tools.drc_klayout_engine import run_drc_klayout_engine

    binary = shutil.which("klayout")
    try:
        deck = native_drc_main_script(
            variant="gf180mcuD", root=os.environ.get("PDK_ROOT")
        )
    except PdkNotFoundError:
        pytest.skip("gf180mcuD is not installed in the configured PDK root")
    if not binary or not deck:
        pytest.skip("needs KLayout and the gf180mcuD native deck")
    try:
        _preflight_klayout_version(binary, "0.30.9")
    except DrcError as exc:
        pytest.skip(str(exc))
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell("TOP")
    metal1 = cell.shapes(layout.layer(34, 0))
    metal1.insert(kdb.Box(0, 0, 1000, 5000))
    gds = tmp_path / "m1.gds"
    layout.write(str(gds))

    def run(expected=None):
        return run_drc_klayout_engine(
            str(gds),
            deck["deck_file"],
            top="TOP",
            klayout_binary=binary,
            deck_vars={"variant": "D", "decks": "all,-density", "threads": "1"},
            expected_rule_categories=expected,
        )

    bare = run()
    assert (bare["status"], bare["violation_count"]) == ("coverage_unknown", 0)
    selection = bare["native_deck"]["deck_selection"]
    assert selection["omitted"] == ["density"] and selection["not_reached"] == []
    observed = len(set(bare["coverage"]["rule_categories"]))
    vouched = run(observed)
    assert vouched["status"] == "clean_partial"
    assert vouched["coverage_assertion"]["omitted_decks"] == ["density"]
    with pytest.raises(DrcError, match="rule-category coverage assertion failed"):
        run(observed + 1)
    metal1.insert(kdb.Box(3000, 0, 3100, 5000))
    layout.write(str(gds))
    control = run()
    assert control["status"] == "violations" and "M1.1" in control["rule_counts"]
