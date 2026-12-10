"""Cheap-mode ``klt equiv <request> --check <report>`` compares each side's
``defines``/``parameters`` echo against the request (issue #9668).

Both are request values, not files, so no content hash covers them. Cheap
mode used to compare only ``provenance.input.content_hash``, and a committed
``equivalent`` report read as reproducing from a request whose define change
flips the verdict. Pinned here: one ``checks[]`` entry per side per field,
placed after the content hash, and a report predating the echo read as
``{}`` -- so an override it never recorded is ``drifted``, never a silent
``match``.

Its own module because ``tests/test_equiv_resume.py``, home of the other
``--check`` tests, sits at its ``file-size-baseline.json`` ceiling.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools._provenance import combined_content_hash
from klayout_tools.cli import main
from klayout_tools.equiv import check_equiv_report, run_equiv

HAVE_YOSYS = shutil.which("yosys") is not None

#: The issue's reproduction pair: gold is an inverter under ``-D INV`` and a
#: buffer without it, so dropping the define flips the verdict.
_GOLD_IFDEF_INV = """\
module top(input a, output y);
`ifdef INV
  assign y = ~a;
`else
  assign y = a;
`endif
endmodule
"""

#: The same flip through a parameter override: ``INV`` defaults to 0, so
#: only ``{"INV": 1}`` elaborates gold as the gate's inverter.
_GOLD_PARAMETER_INV = """\
module top #(parameter INV = 0)(input a, output y);
  assign y = INV ? ~a : a;
endmodule
"""

_GATE_INVERTER = """\
module top(input a, output y);
  assign y = ~a;
endmodule
"""

_CONTENT_HASH = "provenance.input.content_hash"

_CHECK_FIELDS = [
    _CONTENT_HASH,
    "gold.defines",
    "gate.defines",
    "gold.parameters",
    "gate.parameters",
]

_ECHOED_FIELDS = ("defines", "parameters")

#: Recorded vs. requested values that differ: dropped, added and changed.
_DIFFERING_VALUES = [
    ("defines", {"INV": None}, {}),
    ("defines", {}, {"INV": None}),
    ("defines", {"INV": None}, {"INV": "1"}),
    ("parameters", {"WIDTH": 8}, {}),
    ("parameters", {}, {"WIDTH": 8}),
    ("parameters", {"WIDTH": 8}, {"WIDTH": 4}),
]

#: Each override elaborates gold as the gate's inverter; without it the same
#: two sources prove non-equivalent.
_FLIPPING_OVERRIDES = [
    ("defines", {"INV": None}, _GOLD_IFDEF_INV),
    ("parameters", {"INV": 1}, _GOLD_PARAMETER_INV),
]


def _write_sources(tmp_path: Path, gold_rtl: str = _GOLD_IFDEF_INV) -> list[str]:
    """Write the reproduction pair and return both absolute paths."""
    (tmp_path / "gold.v").write_text(gold_rtl, encoding="utf-8")
    (tmp_path / "gate.v").write_text(_GATE_INVERTER, encoding="utf-8")
    return [str(tmp_path / "gold.v"), str(tmp_path / "gate.v")]


def _request(
    tmp_path: Path,
    name: str = "r.json",
    *,
    gold_rtl: str = _GOLD_IFDEF_INV,
    **side_fields: dict,
) -> str:
    """A request over the reproduction pair. A ``gold``/``gate`` keyword
    carries extra request fields for that side."""
    _write_sources(tmp_path, gold_rtl)
    path = tmp_path / name
    path.write_text(
        json.dumps(
            {
                label: {
                    "sources": [f"{label}.v"],
                    "top": "top",
                    **side_fields.get(label, {}),
                }
                for label in ("gold", "gate")
            }
        ),
        encoding="utf-8",
    )
    return str(path)


def _side_echo(tmp_path: Path, label: str) -> dict:
    """The ``gold``/``gate`` block a run writes for that side, both echoed
    fields empty."""
    return {
        "top": "top",
        "sources": [str(tmp_path / f"{label}.v")],
        "liberty": None,
        "parameters": {},
        "defines": {},
    }


def _commit(tmp_path: Path, report: dict) -> str:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    return str(path)


def _committed_run(
    tmp_path: Path, *, gold_rtl: str = _GOLD_IFDEF_INV, **recorded: dict
) -> str:
    """A committed report carrying the ``gold``/``gate`` echo a run of the
    request writes, written out by hand rather than derived from the builder
    under test. A ``gold``/``gate`` keyword replaces that side's recorded
    ``defines``/``parameters``."""
    _write_sources(tmp_path, gold_rtl)
    sides = {
        label: {**_side_echo(tmp_path, label), **recorded.get(label, {})}
        for label in ("gold", "gate")
    }
    return _commit(
        tmp_path,
        {
            "schema_version": 1,
            "status": "equivalent",
            **sides,
            "provenance": {
                "input": {
                    "content_hash": combined_content_hash(
                        [sides["gold"]["sources"][0], sides["gate"]["sources"][0]]
                    ),
                    "role": "source",
                }
            },
        },
    )


def _drifted(result: dict) -> list[str]:
    return [check["field"] for check in result["checks"] if not check["match"]]


@pytest.mark.parametrize("side", ["gold", "gate"])
@pytest.mark.parametrize(("field", "recorded", "requested"), _DIFFERING_VALUES)
def test_check_drifts_naming_the_side_and_field(
    tmp_path, side, field, recorded, requested
):
    """A define or parameter that differs between the committed report's
    echo and the request is `drifted` on ``<side>.<field>`` alone: the
    sources did not move, so the content hash still matches."""
    committed = _committed_run(tmp_path, **{side: {field: recorded}})
    request_path = _request(tmp_path, **{side: {field: requested}})

    result = check_equiv_report(committed, request_path)

    assert result["status"] == "drifted"
    assert _drifted(result) == [f"{side}.{field}"]
    assert result["checks"][_CHECK_FIELDS.index(f"{side}.{field}")] == {
        "field": f"{side}.{field}",
        "expected": recorded,
        "actual": requested,
        "match": False,
    }


def test_check_keeps_the_two_sides_apart(tmp_path):
    """An override moved from one side to the other is drift on both sides:
    the same names occur across the pair either way, so only a per-side
    comparison sees the move."""
    committed = _committed_run(tmp_path, gold={"defines": {"INV": None}})
    request_path = _request(
        tmp_path, gold={"defines": {}}, gate={"defines": {"INV": None}}
    )

    result = check_equiv_report(committed, request_path)

    assert _drifted(result) == ["gold.defines", "gate.defines"]


def test_unchanged_request_matches_with_the_side_entries_after_the_hash(
    tmp_path,
):
    overrides = {"gold": {"defines": {"INV": None}, "parameters": {"W": 8}}}
    committed = _committed_run(tmp_path, **overrides)
    request_path = _request(tmp_path, **overrides)

    result = check_equiv_report(committed, request_path)

    assert result["status"] == "match"
    assert [check["field"] for check in result["checks"]] == _CHECK_FIELDS
    assert all(check["match"] for check in result["checks"])
    assert result["checks"][0]["expected"] == result["checks"][0]["actual"]


@pytest.mark.parametrize("with_side_blocks", [True, False])
def test_report_predating_the_echo_counts_as_no_override(tmp_path, with_side_blocks):
    """A report written before a side echoed these fields records no value
    and is read as ``{}`` (the ``klt synthesize --check`` rule): a match
    against a request with no override, and `drifted` naming the field
    against one whose override the report never recorded."""
    sources = _write_sources(tmp_path)
    report: dict = {
        "schema_version": 1,
        "status": "equivalent",
        "provenance": {
            "input": {
                "content_hash": combined_content_hash(sources),
                "role": "source",
            }
        },
    }
    if with_side_blocks:
        for label in ("gold", "gate"):
            echo = _side_echo(tmp_path, label)
            report[label] = {
                key: value for key, value in echo.items() if key not in _ECHOED_FIELDS
            }
    committed = _commit(tmp_path, report)

    unchanged = check_equiv_report(committed, _request(tmp_path))

    assert unchanged["status"] == "match"
    assert all(check["expected"] == {} for check in unchanged["checks"][1:])

    overridden = check_equiv_report(
        committed, _request(tmp_path, name="with.json", gold={"defines": {"INV": None}})
    )

    assert _drifted(overridden) == ["gold.defines"]
    assert overridden["checks"][_CHECK_FIELDS.index("gold.defines")]["expected"] == {}


def test_cli_exits_three_and_names_the_field(tmp_path, capsys):
    committed = _committed_run(tmp_path, gold={"defines": {"INV": None}})
    request_path = _request(tmp_path)

    exit_code = main(["equiv", request_path, "--check", committed, "--format", "json"])
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 3
    assert _drifted(payload) == ["gold.defines"]


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.parametrize(
    ("field", "override", "gold_rtl"),
    _FLIPPING_OVERRIDES,
    ids=["defines", "parameters"],
)
def test_a_dropped_override_that_flips_the_verdict_is_drifted(
    tmp_path, field, override, gold_rtl
):
    """The issue's reproduction against a report a real run wrote, for the
    define and for the parameter override alike: the report verifies against
    its own request, and reports `drifted` on ``gold.<field>`` once the
    override is dropped -- the change that turns the same two sources from
    ``equivalent`` into ``counterexample``."""
    request_path = _request(tmp_path, gold_rtl=gold_rtl, gold={field: override})
    report = run_equiv(request_path)
    assert report["status"] == "equivalent"
    committed = _commit(tmp_path, report)

    assert check_equiv_report(committed, request_path)["status"] == "match"

    dropped = _request(tmp_path, name="dropped.json", gold_rtl=gold_rtl)
    assert run_equiv(dropped)["status"] == "counterexample"

    result = check_equiv_report(committed, dropped)

    assert _drifted(result) == [f"gold.{field}"]
    assert result["checks"][0]["match"] is True
