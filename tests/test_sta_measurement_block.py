"""The one per-entry slack-measurement reader ``constraints.path_delays`` and
``constraints.multicycle_paths`` share (issue #12298). Each feature used to
carry its own copy of the block reader and row folder, and path delays
imported multicycle's private row check, so a rule for a malformed row or a
missing measurement had two places to change. Every rule here runs against
both features' entry points."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from klayout_tools import _sta_exceptions, post_route_sta_multicycle
from klayout_tools._sta_exceptions import PD_BEGIN, PD_END
from klayout_tools._sta_multicycle import MCP_BEGIN, MCP_END
from klayout_tools._sta_request_diag import parse_measurement_block


@dataclass(frozen=True)
class _Feature:
    parse: Callable[[str, list[dict[str, Any]]], dict[int, dict[str, Any]]]
    begin: str
    end: str
    row: str
    err: str
    missing: str

    def line(self, template: str) -> str:
        return template.format(row=self.row, err=self.err)

    def read(self, *templates: str, indices: tuple[int, ...] = (0,)):
        """Parse a block of ``templates`` (``{row}``/``{err}`` stand for this
        feature's tags) for the entries ``indices``."""
        block = "\n".join([self.begin, *map(self.line, templates), self.end])
        return self.parse(f"noise\n{block}\nmore", [{"index": i} for i in indices])


_FEATURES = [
    _Feature(
        _sta_exceptions.parse_path_delay_measurements,
        PD_BEGIN,
        PD_END,
        "PD",
        "PDERR",
        "path delay measurements absent from engine output",
    ),
    _Feature(
        post_route_sta_multicycle.parse_multicycle_measurements,
        MCP_BEGIN,
        MCP_END,
        "MCP",
        "MCPERR",
        "multicycle path measurements absent from engine output",
    ),
]


@pytest.fixture(params=_FEATURES, ids=["path_delays", "multicycle_paths"])
def feature(request) -> _Feature:
    return request.param


@pytest.mark.parametrize(
    "module",
    [_sta_exceptions, post_route_sta_multicycle],
    ids=lambda m: m.__name__.rsplit(".", 1)[-1],
)
def test_both_features_read_through_the_shared_parser(module):
    # Guards against re-duplication, like the marker extractor's own guard.
    assert module.parse_measurement_block is parse_measurement_block
    assert not hasattr(module, "_fold_measure_row")
    assert not hasattr(module, "_measure_row_problem")


def test_missing_block_leaves_every_side_unmeasured(feature):
    unmeasured = {"setup": None, "hold": None, "reason": feature.missing}
    entries = [{"index": 0}, {"index": 1}]
    truncated = f"{feature.begin}\n" + feature.line("{row}\t0\tmax\t1.5\tff_b/D\n")
    for stdout in ("", "no markers here", truncated):
        assert feature.parse(stdout, entries) == {0: unmeasured, 1: unmeasured}


def test_empty_block_is_no_timed_path_not_a_failure(feature):
    assert feature.read() == {0: {"setup": [], "hold": [], "reason": None}}


def test_rows_keep_engine_order_per_entry_and_side(feature):
    parsed = feature.read(
        "{row}\t0\tmax\t1.5\tff_b/D",
        "{row}\t2\tmin\t-0.25\tff_a/D",
        "{row}\t0\tmax\t1.4\tff_c/D",
        "{row}\t0\tmin\t0.2\tff_b/D",
        indices=(2, 0),
    )
    assert list(parsed) == [2, 0]  # request order, not block order
    assert parsed == {
        2: {"setup": [], "hold": [(-0.25, "ff_a/D")], "reason": None},
        0: {
            "setup": [(1.5, "ff_b/D"), (1.4, "ff_c/D")],
            "hold": [(0.2, "ff_b/D")],
            "reason": None,
        },
    }


def test_error_row_fails_its_side_and_keeps_the_other(feature):
    parsed = feature.read(
        "{row}\t0\tmax\t1.5\tff_b/D",
        "{err}\t0\tmin\t sta engine\texploded ",
    )
    assert parsed == {
        0: {
            "setup": [(1.5, "ff_b/D")],
            "hold": None,
            "reason": "hold: engine query failed: sta engine\texploded",
        }
    }


def test_error_row_naming_no_side_fails_both(feature):
    assert feature.read("{row}\t0\tmax\t1.5\tff_b/D", "{err}\t0") == {
        0: {
            "setup": None,
            "hold": None,
            "reason": "hold: engine query failed: ; setup: engine query failed: ",
        }
    }


@pytest.mark.parametrize(
    ("columns", "problem"),
    [
        ("1.5", "malformed engine row"),
        ("1.5\tff_b/D\textra", "malformed engine row"),
        ("1.5\t ", "malformed engine row"),
        ("fast\tff_b/D", "malformed engine slack"),
        ("\tff_b/D", "malformed engine slack"),
        ("nan\tff_b/D", "non-finite engine slack"),
        ("-inf\tff_b/D", "non-finite engine slack"),
        ("1e999\tff_b/D", "non-finite engine slack"),
    ],
)
def test_malformed_row_fails_its_side_and_quotes_the_row(feature, columns, problem):
    template = "{row}\t0\tmax\t" + columns
    parsed = feature.read("{row}\t0\tmin\t0.2\tff_b/D", template)
    assert parsed == {
        0: {
            "setup": None,
            "hold": [(0.2, "ff_b/D")],
            "reason": f"setup: {problem}: {feature.line(template)!r}",
        }
    }


def test_good_row_after_a_failure_does_not_revive_the_side(feature):
    parsed = feature.read("{err}\t0\tmax\tboom", "{row}\t0\tmax\t1.5\tff_b/D")
    assert parsed[0]["setup"] is None
    assert parsed[0]["reason"] == "setup: engine query failed: boom"


def test_failed_sides_are_reported_in_sorted_order(feature):
    template = "{row}\t0\tmax\tnan\tff_b/D"
    parsed = feature.read(template, "{err}\t0\tmin\tboom")
    assert parsed[0]["reason"] == (
        "hold: engine query failed: boom; "
        f"setup: non-finite engine slack: {feature.line(template)!r}"
    )


def test_lines_that_are_not_this_entrys_rows_are_ignored(feature):
    other = next(f for f in _FEATURES if f is not feature)
    parsed = feature.read(
        "stray engine warning",
        "",
        "{row}",  # the tag alone
        "{row}\tzero\tmax\t1.5\tff_b/D",  # not an index
        "{row}\t9\tmax\t1.5\tff_b/D",  # not a requested entry
        "{err}\t9\tmax\tboom",
        "{row}\t0",  # a measurement naming no side
        "{row}\t0\tworst\t1.5\tff_b/D",
        " {row}\t0\tmax\t1.5\tff_b/D",  # the tag must start the line
        other.line("{row}\t0\tmax\t1.5\tff_b/D"),  # the other feature's tags
        other.line("{err}\t0\tmax\tboom"),
    )
    assert parsed == {0: {"setup": [], "hold": [], "reason": None}}


def test_markers_tags_and_missing_reason_are_the_callers():
    read = dict(
        begin="<<",
        end=">>",
        row_tag="ROW",
        error_tag="BAD",
        missing_reason="nothing measured",
    )
    entries = [{"index": 7}]
    assert parse_measurement_block("PD\t7\tmax\t1\tp/D", entries, **read) == {
        7: {"setup": None, "hold": None, "reason": "nothing measured"}
    }
    stdout = "<<\nROW\t7\tmax\t1\tp/D\nPD\t7\tmax\t2\tq/D\nBAD\t7\tmin\tboom\n>>"
    assert parse_measurement_block(stdout, entries, **read) == {
        7: {
            "setup": [(1.0, "p/D")],
            "hold": None,
            "reason": "hold: engine query failed: boom",
        }
    }
