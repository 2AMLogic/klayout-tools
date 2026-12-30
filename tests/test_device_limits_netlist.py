"""``klt device-limits``: which cards the simulator would instantiate, and
with which sizes (issue #12236).

Nested ``.subckt`` scoping, ``.if`` blocks and exact ``.option scale``
arithmetic, each as measured on ngspice-47, plus the strictness of the JSON.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.device_limits import run_device_limits

PDK = "ihp-sg13g2"


def _write(tmp_path, text, name="deck.spice"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def _report(tmp_path, *cards):
    return run_device_limits(_write(tmp_path, "\n".join(("* t", *cards, ""))), PDK)


def _rules(report):
    return [(f["instance"], f["rule"]) for f in report["findings"]]


def _reasons(report):
    return [(e["instance"], e["reason"]) for e in report["not_evaluated"]]


def _deck_of(*definitions):
    """``.subckt`` blocks of ``cap_cmim``, one per header parameter string."""
    return [
        line
        for params in definitions
        for line in (f".subckt cap_cmim p m {params}", ".ends")
    ]


def test_a_nested_definition_does_not_hide_the_outer_one(tmp_path):
    report = _report(
        tmp_path,
        *_deck_of("w=100u l=100u"),
        ".subckt wrapper a",
        *_deck_of("w=7u l=7u"),
        "XC2 a 0 cap_cmim",  # sees the definition beside it
        ".ends",
        "XC1 a 0 cap_cmim",  # sees the top-level one
    )

    assert _rules(report) == [("XC1", "MIM.g")]
    assert report["findings"][0]["measured"] == 10000.0
    assert report["evaluated_count"] == 2


def test_a_definition_is_found_outward_and_is_not_visible_outside(tmp_path):
    report = _report(
        tmp_path,
        ".subckt wrapper a",
        "XC2 a 0 cap_cmim",  # the definition follows its use
        *_deck_of("w=100u l=100u"),
        ".subckt inner a",
        "XC3 a 0 cap_cmim",
        ".ends",
        ".subckt helper a",
        ".ends",
        ".ends",
        "XC1 a 0 cap_cmim",  # the PDK model, not the wrapper's local one
        "XH a helper",  # `helper` is local to `wrapper`
    )

    assert _rules(report) == [("XC2", "MIM.g"), ("XC3", "MIM.g")]
    assert report["unchecked_devices"] == ["helper"]


def test_conflicting_definitions_in_one_body_are_not_evaluated(tmp_path):
    report = _report(
        tmp_path,
        *_deck_of("w=100u l=1u", "w=2u l=1u"),
        "XC1 a 0 cap_cmim",
        "XC2 a 0 cap_cmim w=100u",  # `l` agrees, so it can be evaluated
    )

    assert _reasons(report) == [("XC1", "ambiguous_definition")]
    assert [(f["instance"], f["measured"]) for f in report["findings"]] == []
    assert report["evaluated_count"] == 1


@pytest.mark.parametrize(
    "first, second",
    [("500n", "5e-7"), ("500n", None), ("5e-7", None), ("0.5u", "500n")],
)
def test_equivalent_scales_compare_exactly_at_the_maximum(tmp_path, first, second):
    options = [f".option scale={s}" for s in (first, second) if s is not None]
    report = _report(tmp_path, *options, "XC1 a b cap_cmim w=150 l=150")

    assert report["status"] == "clean"
    assert report["scale"] == 5e-7
    assert report["evaluated_count"] == 1


@pytest.mark.parametrize("scale", ["0", "-1u", "1e-999", "1e308t", "{1u}"])
def test_a_scale_outside_the_positive_floats_is_invalid(tmp_path, scale):
    report = _report(tmp_path, f".option scale={scale}", "XC1 a b cap_cmim w=80 l=80")

    assert report["scale"] is None
    assert _reasons(report) == [("XC1", "invalid_scale")]


BIG = "XCbad a 0 cap_cmim w=80u l=80u"
SMALL = "XC{n} a 0 cap_cmim w=10u l=10u"


def test_a_card_in_a_false_branch_is_not_an_instance(tmp_path):
    report = _report(
        tmp_path, ".if (0)", BIG, "XU a 0 other", ".endif", SMALL.format(n=1)
    )

    assert report["status"] == "clean"
    assert report["instance_count"] == 1
    assert report["unchecked_devices"] == []


@pytest.mark.parametrize(
    "lines, taken",
    [
        ([".if (1)", "A", ".elseif (1)", "B", ".else", "C", ".endif"], "A"),
        ([".if (0)", "A", ".elseif (1)", "B", ".else", "C", ".endif"], "B"),
        ([".IF(0.0)", "A", ".ELSEIF((0))", "B", ".ELSE", "C", ".ENDIF"], "C"),
        (
            [".if (0)", ".if (1)", "A", ".endif", "B", ".else"]
            + ["C", ".if (0)", "D", ".else", "E", ".endif", ".endif"],
            "CE",
        ),
    ],
)
def test_only_the_taken_branches_are_checked(tmp_path, lines, taken):
    cards = [
        f"X{line} a 0 cap_cmim w=80u l=80u" if len(line) == 1 else line
        for line in lines
    ]

    report = _report(tmp_path, *cards)

    assert [f["instance"] for f in report["findings"]] == [f"X{c}" for c in taken]
    assert report["not_evaluated"] == []


@pytest.mark.parametrize(
    "lines",
    [
        [".if (sel == 1)", BIG, ".endif"],
        [".if (sel)", ".else", BIG, ".endif"],
        [".if (0)", ".elseif (sel)", BIG, ".endif"],
        [".if (sel)", ".elseif (1)", BIG, ".endif"],
        [".if (1) == (0)", BIG, ".endif"],
    ],
)
def test_a_card_under_an_unresolved_condition_is_not_evaluated(tmp_path, lines):
    report = _report(tmp_path, *lines)

    assert report["status"] == "incomplete"
    assert report["findings"] == []
    assert _reasons(report) == [("XCbad", "unresolved_condition")]


def test_a_branch_after_an_unresolved_one_that_was_taken_is_still_known(tmp_path):
    # Whatever `sel` is, the branch after a literally true one is never taken.
    report = _report(
        tmp_path, ".if (sel)", ".elseif (1)", ".elseif (sel)", BIG, ".endif"
    )

    assert report["instance_count"] == 0


def test_blocks_apply_within_one_subckt_body(tmp_path):
    report = _report(
        tmp_path,
        ".if (0)",
        ".subckt dead a",
        BIG,  # ngspice still instantiates this when `dead` is called
        ".ends",
        ".endif",
        ".subckt live a",
        ".if (0)",
        "XC2 a 0 cap_cmim w=80u l=80u",
        ".endif",
        ".ends",
    )

    assert _rules(report) == [("XCbad", "MIM.g")]
    assert report["instance_count"] == 1


def test_an_include_is_read_under_the_condition_around_it(tmp_path):
    _write(tmp_path, f"{BIG}\n", "leaf.inc")

    skipped = _report(tmp_path, ".if (0)", ".include leaf.inc", ".endif")
    again = _report(
        tmp_path, ".if (0)", ".include leaf.inc", ".endif", ".include leaf.inc"
    )

    assert skipped["instance_count"] == 0
    assert _rules(again) == [("XCbad", "MIM.g")]


def test_an_unbalanced_conditional_card_is_ignored(tmp_path):
    report = _report(tmp_path, ".endif", ".else", BIG)

    assert _rules(report) == [("XCbad", "MIM.g")]


@pytest.mark.parametrize(
    "size", ["w=1e307 l=1e-305", "w=1e-305 l=1e307", "w=1e303 l=1e-303"]
)
def test_a_dimension_too_large_to_report_keeps_the_json_strict(tmp_path, capsys, size):
    deck = _write(tmp_path, f"* t\nXC1 a b cap_cmim {size}\n")

    def _reject(constant):
        raise AssertionError(f"not strict JSON: {constant}")

    code = main(["device-limits", deck, "--pdk", PDK, "--format", "json"])
    report = json.loads(capsys.readouterr().out, parse_constant=_reject)

    assert (code, report["status"]) == (4, "incomplete")
    assert _reasons(report) == [("XC1", "out_of_range")]
