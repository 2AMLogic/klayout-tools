"""Hierarchical execution of the packaged ASAP7 DRC deck (issue #12088).

``--deck-var execution_mode=hierarchical`` turns on KLayout's deep mode. These
tests hold it to the flat mode: same declared rules, same verdict, no flat
violation absent, and every count difference accounted for. Tests that run the
deck are gated on the ``klayout`` application binary.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from helpers import asap7_drc_fixtures as fx
from helpers import asap7_hierarchy_fixtures as hx
from helpers.asap7_shipped_cells import place_between_neighbours
from klayout_tools.cli import main
from klayout_tools.decks.asap7_execution import FLAT_RULES, deck_execution_fields
from klayout_tools.decks.asap7_rules import DECK_PATH, RULE_IDS
from klayout_tools.drc import DrcError, run_drc_klayout_engine

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DOCS = _REPO_ROOT / "docs" / "cli" / "drc.md"
_SHIPPED_GDS = _REPO_ROOT.joinpath(
    "pdks/lambdapdk/lambdapdk/asap7/libs/asap7sc7p5t_rvt/gds",
    "asap7sc7p5t_28_R.gds.gz",
)
_needs_klayout = pytest.mark.skipif(
    shutil.which("klayout") is None,
    reason="klayout binary is not installed on this machine",
)
_HIERARCHICAL = {"execution_mode": "hierarchical"}
_FALLBACK = "magnified_or_non_orthogonal_placement"


def _run(gds: Path, deck_vars: dict[str, str] | None = None, **kwargs):
    return run_drc_klayout_engine(
        str(gds), str(DECK_PATH), deck_vars=deck_vars, **kwargs
    )


# --------------------------------------------------------------------------
# No binary needed
# --------------------------------------------------------------------------


def test_flat_rules_are_declared_sorted_and_documented():
    assert set(FLAT_RULES) <= set(RULE_IDS)
    assert list(FLAT_RULES) == sorted(FLAT_RULES)
    docs = _DOCS.read_text(encoding="utf-8")
    section = docs.split("### Hierarchical execution", 1)[1].split("\n### ", 1)[0]
    listed = section.split("**Rules evaluated flat.**", 1)[1].split("**", 1)[0]
    assert set(re.findall(r"`([A-Z0-9]+(?:\.[A-Z0-9]+)+)`", listed)) == set(FLAT_RULES)


@pytest.mark.parametrize(
    ("deck_vars", "stdout", "expected"),
    [
        (None, "", {"mode": "flat", "requested_mode": "flat"}),
        (
            _HIERARCHICAL,
            "asap7 execution_mode: hierarchical\n",
            {
                "mode": "hierarchical",
                "requested_mode": "hierarchical",
                "flat_rules": list(FLAT_RULES),
            },
        ),
        (
            _HIERARCHICAL,
            f"asap7 execution_mode: flat ({_FALLBACK})\n",
            {
                "mode": "flat",
                "requested_mode": "hierarchical",
                "fallback_reason": _FALLBACK,
            },
        ),
        # No echo: the deck never turned deep mode on.
        (_HIERARCHICAL, None, {"mode": "flat", "requested_mode": "hierarchical"}),
    ],
)
def test_execution_block_follows_the_deck_echo(deck_vars, stdout, expected):
    fields = deck_execution_fields(str(DECK_PATH), deck_vars, stdout)
    assert fields == {"deck_execution": expected}


def test_only_the_packaged_deck_gets_an_execution_block(tmp_path):
    edited = tmp_path / "asap7.drc"
    edited.write_text(DECK_PATH.read_text(encoding="utf-8") + "# edited\n")
    assert deck_execution_fields(str(edited), _HIERARCHICAL, "") == {}
    assert deck_execution_fields(str(tmp_path / "absent.drc"), None, "") == {}


# --------------------------------------------------------------------------
# The repeated / rotated / mirrored fixture
# --------------------------------------------------------------------------


@_needs_klayout
def test_default_run_stays_flat(tmp_path):
    gds = tmp_path / "repeated.gds"
    hx.write_repeated(gds)
    report = _run(gds)
    assert report["deck_execution"] == {"mode": "flat", "requested_mode": "flat"}
    assert report["deck_output"]["stdout"] == ""
    assert "warnings" not in report  # the new deck global has a default
    assert report["rule_counts"] == {"M1.S.4": 11, "M1.S.6": 1, "M1.W.1": 10}
    assert {v["cell"] for v in report["violations"]} == {"TOP"}


@_needs_klayout
def test_hierarchical_report_keeps_coverage_and_verdict(tmp_path):
    gds = tmp_path / "repeated.gds"
    hx.write_repeated(gds)
    flat = _run(gds, expected_rule_categories=272)
    hier = _run(gds, _HIERARCHICAL, expected_rule_categories=272)

    assert hier["deck_execution"] == {
        "mode": "hierarchical",
        "requested_mode": "hierarchical",
        "flat_rules": list(FLAT_RULES),
    }
    assert hier["coverage"]["rule_categories"] == flat["coverage"]["rule_categories"]
    assert hier["coverage"]["rules_checked"] == flat["coverage"]["rules_checked"]
    assert hier["status"] == flat["status"] == "violations"

    # Count differences, all of them.
    assert set(hier["rule_counts"]) == set(flat["rule_counts"])
    # 1. A violation inside a repeated cell is reported once per cell variant,
    #    with the placements in `placement_count`.
    inside = [v for v in hier["violations"] if v["rule"] == "M1.W.1"]
    # KLayout names a variant `BAD:r90` (0.30) or `BAD$VAR1` (0.28).
    assert {re.split(r"[:$]", v["cell"])[0] for v in inside} == {"BAD"}
    assert len(inside) < flat["rule_counts"]["M1.W.1"]
    # 2. One violation between two differently placed instances is reported by
    #    both cell variants.
    twice = [v for v in hier["violations"] if v["rule"] == "M1.S.6"]
    once = [v for v in flat["violations"] if v["rule"] == "M1.S.6"]
    assert len(once) == 1 and len(twice) == 2
    assert len({v["cell"] for v in twice}) == 2
    assert hier["rule_counts"]["M1.S.4"] == flat["rule_counts"]["M1.S.4"]
    # `klt` places 0.30's variant names, not 0.28's (null there).
    if not any("$VAR" in v["cell"] for v in [*inside, *twice]):
        assert sum(v["placement_count"] for v in inside) == 10
        assert [v["top_bbox"] for v in twice] == [once[0]["bbox"]] * 2


@_needs_klayout
def test_repeated_fixture_locations_match_at_every_placement(tmp_path):
    gds = tmp_path / "repeated.gds"
    hx.write_repeated(gds)
    flat, missing, spurious, stdout = hx.compare_modes(gds, tmp_path)
    assert stdout == "asap7 execution_mode: hierarchical\n"
    assert flat
    assert (missing, spurious) == ([], [])


# --------------------------------------------------------------------------
# Magnified and 45-degree placements (the #11248 failures)
# --------------------------------------------------------------------------


@_needs_klayout
@pytest.mark.parametrize(
    ("write", "rule"),
    [(hx.write_magnified, "M1.S.4"), (hx.write_angled, "M1.S.3")],
    ids=["magnified", "45-degree"],
)
def test_magnified_and_angled_placements_are_checked_flat(tmp_path, write, rule):
    gds = tmp_path / "complex.gds"
    write(gds)
    flat = _run(gds)
    hier = _run(gds, _HIERARCHICAL)
    assert hier["deck_execution"] == {
        "mode": "flat",
        "requested_mode": "hierarchical",
        "fallback_reason": _FALLBACK,
    }
    assert rule in flat["rule_counts"]
    assert hier["violations"] == flat["violations"]


# --------------------------------------------------------------------------
# The netter-based, vwidth_not_multiple and other flat-evaluated rules
# --------------------------------------------------------------------------


def _flat_rule_cases() -> list[fx.Case]:
    """For each flat-evaluated rule, two failing fixtures and one passing one;
    plus every fixture with a holed polygon that trips one of them."""
    every = fx.all_cases()
    picked: list[fx.Case] = []
    for rule in FLAT_RULES:
        mine = [c for c in every if c.rule == rule]
        picked += [c for c in mine if c.kind == "fail"][:2]
        picked += [c for c in mine if c.kind == "pass"][:1]
    picked += [
        c
        for c in every
        if c not in picked
        and c.expect & set(FLAT_RULES)
        and any(len(shape) == 3 and shape[2] for shape in c.shapes)
    ]
    return picked


@_needs_klayout
def test_flat_rule_cases_in_a_hierarchy_lose_no_violation(tmp_path):
    cases = _flat_rule_cases()
    gds = tmp_path / "cases.gds"
    hx.write_case_hierarchy(gds, cases)
    flat, missing, spurious, stdout = hx.compare_modes(gds, tmp_path)
    assert stdout == "asap7 execution_mode: hierarchical\n"
    assert set(FLAT_RULES) <= set(flat), "a flat rule has no input here"
    assert (missing, spurious) == ([], [])


@_needs_klayout
def test_every_rule_fixture_gives_the_same_violations(tmp_path):
    gds = tmp_path / "all.gds"
    fx.write_cases(str(gds), fx.all_cases())
    flat = _run(gds)
    hier = _run(gds, _HIERARCHICAL)
    assert hier["deck_execution"]["mode"] == "hierarchical"
    assert set(flat["rule_counts"]) == set(RULE_IDS)
    assert hier["violations"] == flat["violations"]


@_needs_klayout
@pytest.mark.skipif(
    not _SHIPPED_GDS.is_file(),
    reason="pinned ASAP7 cells not found -- run scripts/fetch-pdks.sh",
)
def test_shipped_cells_give_the_same_markers(tmp_path):
    gds = tmp_path / "cells.gds"
    place_between_neighbours(_SHIPPED_GDS, "FILLERxp5_ASAP7_75t_R", gds)
    flat, missing, spurious, stdout = hx.compare_modes(gds, tmp_path)
    assert stdout == "asap7 execution_mode: hierarchical\n"
    assert flat
    assert (missing, spurious) == ([], [])


# --------------------------------------------------------------------------
# Selection, replay, text
# --------------------------------------------------------------------------


@_needs_klayout
def test_unknown_mode_is_an_error(tmp_path):
    gds = tmp_path / "repeated.gds"
    hx.write_repeated(gds)
    with pytest.raises(DrcError, match="execution_mode must be"):
        _run(gds, {"execution_mode": "deep"})


@_needs_klayout
def test_check_rerun_replays_the_hierarchical_mode(tmp_path, capsys):
    gds = tmp_path / "repeated.gds"
    hx.write_repeated(gds)
    command = ["drc", str(gds), "--engine", "klayout", "--deck-file", str(DECK_PATH)]
    command += ["--deck-var", "execution_mode=hierarchical"]
    assert main([*command, "--format", "json"]) == 3
    path = tmp_path / "report.json"
    path.write_text(capsys.readouterr().out)

    # The input is named: a file outside any checkout is recorded as external.
    rerun = ["drc", str(gds), "--check", str(path), "--rerun", "--format", "json"]
    assert main(rerun) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "match"
    assert result["fresh"]["deck_execution"]["mode"] == "hierarchical"

    assert main(command) == 3
    line = f"execution mode: hierarchical ({len(FLAT_RULES)} rules evaluated flat)"
    assert line in capsys.readouterr().out
