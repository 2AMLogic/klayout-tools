"""The ``--rerun`` comparison view of :mod:`klayout_tools.equiv` (issues
#2224 + #2280): which report paths a drift must not fire on, which keys are
run-scoped bookkeeping, and the canonicalizer that drops them.

Split out of ``equiv_report`` (issue #11252) when that file reached its
file-size ceiling, the way ``equiv_aux`` was. Behaviour and JSON output are
unchanged: ``rerun_equiv_report_with`` still applies this view from
``equiv_report``, ``equiv.py`` re-exports every name moved here, and
:mod:`klayout_tools.evidence_canonicalize` still resolves the pairing through
the ``equiv`` facade. Leaf module: it imports only
:mod:`klayout_tools._report_verify` of the ``klt`` package.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._report_verify import VOLATILE_FLOW_PATHS, strip_keys

#: Run-scoped bookkeeping keys dropped from *both* sides of a ``--rerun``
#: diff, via :func:`klayout_tools._report_verify.strip_keys` -- the same
#: mechanism ``synthesize.RERUN_BOOKKEEPING_KEYS`` uses (issue #2224).
#:
#: ``elapsed_s`` differs between *every* pair of runs, including two runs of
#: the identical request on the identical host -- wall-clock time is not a
#: property of the evidence. ``resume`` is issue #2280's own run-scoped
#: block: it records what *this* invocation reused from on-disk stage
#: artifacts, which a fresh re-run (that did not pass ``--resume``) will
#: legitimately not carry, or carry with a different ``resumed_stage``.
#: Neither key is verdict-bearing: ``status``/``counterexample``/
#: ``diagnostics`` all stay in the diff.
RERUN_BOOKKEEPING_KEYS: frozenset[str] = frozenset({"elapsed_s", "resume"})

#: `klt equiv`'s own ``--rerun`` exclusion set: everything
#: :data:`klayout_tools._report_verify.VOLATILE_FLOW_PATHS` already covers,
#: plus the three host-local absolute binary paths issue #2423 added
#: (``yosys_binary`` and the counterexample-replay
#: ``counterexample.simulation.iverilog_binary``/``vvp_binary``) -- the same
#: "resolved against *this* host's PATH, not a property of the evidence"
#: reasoning ``lvs.py``'s own ``_LVS_RERUN_EXCLUDE_PATHS`` documents for
#: ``environment.netgen_binary`` (issue #2373): a second host resolving the
#: identical tool at a different path (or under an explicitly named build)
#: is not a change in what was proved/replayed. Deliberately module-local
#: rather than folded into the shared ``VOLATILE_FLOW_PATHS`` constant --
#: `klt synthesize`/`klt place-and-route` (that constant's other two
#: callers) have no analogous binary-path field to exclude, so widening it
#: would be correct here but dead configuration there (mirrors
#: `_LVS_RERUN_EXCLUDE_PATHS`'s own module-local-vs-shared reasoning).
#: A report committed before #2423 carries none of these three keys at all;
#: excluding them (rather than requiring presence) means such a report
#: re-runs clean instead of spuriously drifting on a field it never had --
#: the same "a field a report never carried cannot itself have drifted"
#: rule `_LVS_RERUN_EXCLUDE_PATHS`'s own docstring states, and the one
#: :data:`RERUN_TOLERATED_ABSENT_PATHS` below applies to fields that are
#: evidence and so stay diffed once a report carries them.
_EQUIV_RERUN_EXCLUDE_PATHS: frozenset[tuple[str, ...]] = VOLATILE_FLOW_PATHS | {
    ("artifacts", "attempt_dir"),  # a new directory every run (#11349)
    ("yosys_binary",),
    ("counterexample", "simulation", "iverilog_binary"),
    ("counterexample", "simulation", "vvp_binary"),
}

#: Additive report paths: issue #11252's ``coverage`` block and per-file
#: ``provenance.input.source_hashes``, and issue #12330's per-file
#: ``provenance.input.aux_hashes``. A report committed before them never
#: carried them, so there ``rerun_equiv_report_with`` excludes each one the
#: committed report lacks -- the pair-dependent ``extra_exclude``
#: ``rerun_lvs_report`` applies to the request-echo fields it grew (issues
#: #1952/#2692) -- and a fuller fresh report does not read as a changed
#: verdict. Everywhere else both are diffed like any other evidence: a
#: changed source still names its ``source_hashes`` entry beside
#: ``provenance.input.content_hash``.
RERUN_TOLERATED_ABSENT_PATHS: tuple[tuple[str, ...], ...] = (
    ("coverage",),
    ("provenance", "input", "source_hashes"),
    ("provenance", "input", "aux_hashes"),
)


def _canonicalize_equiv_report_for_rerun_diff(
    report: dict[str, Any],
) -> dict[str, Any]:
    """``report`` with :data:`RERUN_BOOKKEEPING_KEYS` removed at every depth
    -- the comparison view :func:`rerun_equiv_report` diffs, never what it
    embeds as ``fresh``. See
    :func:`klayout_tools._report_verify.strip_keys` for why the exclusion is
    keyed by name rather than by path."""
    return strip_keys(report, RERUN_BOOKKEEPING_KEYS)


def _carries(report: Mapping[str, Any], path: tuple[str, ...]) -> bool:
    """Whether every key of ``path`` is present: an explicit ``null`` is a
    value the report states, not a field it predates."""
    node: Any = report
    for key in path:
        if not isinstance(node, Mapping) or key not in node:
            return False
        node = node[key]
    return True


def tolerated_absent_paths(committed: Mapping[str, Any]) -> frozenset[tuple[str, ...]]:
    """The :data:`RERUN_TOLERATED_ABSENT_PATHS` entries ``committed`` does
    not carry -- ``rerun_equiv_report_with``'s ``extra_exclude``. Also
    tolerate additive fields from issues #12065 and #12078 when an older
    report has a ``transition_check`` block that lacks them."""
    absent = {
        path for path in RERUN_TOLERATED_ABSENT_PATHS if not _carries(committed, path)
    }
    block = committed.get("transition_check")
    if isinstance(block, Mapping):
        absent |= {
            ("transition_check", key)
            for key in ("proven", "unproven", "complemented_registers")
            if key not in block
        }
    return frozenset(absent)
