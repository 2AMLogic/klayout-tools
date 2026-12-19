"""Per-rule timing and slow-rule progress for the curated ``klt drc`` engine
(issue #8307).

The curated engine checks every rule against the whole layout flattened per
top cell, so on a large macro a single rule can run for minutes with no
signal -- indistinguishable from a hang. :func:`run_rules` is the deck-order
dispatch loop :func:`klayout_tools.drc.run_drc` drives: it times each rule
and, for one that took :data:`SLOW_RULE_SECONDS` or more, writes one line to
**stderr** as the rule *finishes* -- ``drc: rule <id> took <n>s``.

stdout and the JSON report are untouched: elapsed times are non-deterministic
and would churn committed reports and ``--check --rerun``, so a run with no
slow rule is byte-identical to an untimed one. A rule that never returns
prints nothing; it is identified by elimination -- the last line printed
plus the deterministic deck order.

The line is progress, not a warning, so it bypasses the
:mod:`klayout_tools._warn` deferral and prints live under ``--format json``
like the ``klt sim`` batch heartbeat (``docs/json-contract.md`` → "Error
shape").
"""

from __future__ import annotations

import sys
import time
from typing import TYPE_CHECKING

from . import drc_checkpoint

if TYPE_CHECKING:
    from .drc import DrcRule, _DrcSetup, _DrcState

#: A rule whose evaluation took at least this many wall seconds is reported.
SLOW_RULE_SECONDS = 5.0


def slow_rule_line(rule_id: str, elapsed_s: float) -> str:
    """The one stderr record a slow rule earns: its id and elapsed seconds."""
    return f"drc: rule {rule_id} took {elapsed_s:.1f}s"


def _report_slow_rule(rule_id: str, elapsed_s: float) -> None:
    try:
        print(slow_rule_line(rule_id, elapsed_s), file=sys.stderr, flush=True)
    except (OSError, ValueError):
        # A closed/broken stderr must never fail a DRC run.
        pass


def run_rules(rules: list[DrcRule], setup: _DrcSetup, state: _DrcState) -> None:
    """Evaluate ``rules`` one after another, in the given deck order, timing
    each and reporting the slow ones (module docstring).

    Issue #2768: a rule left out of a ``--rules`` subset never reaches this
    loop -- it is not run-and-filtered (``drc._dispatched_rules`` removes it)
    -- and is recorded separately from ``rules_skipped`` (absent-layer skips)
    so the omission cannot be reclassified as inapplicable work.
    """
    from .drc import _evaluate_rule  # local: `drc` imports this module

    # Issue #9786: when `$KLT_DRC_CHECKPOINT` names a file (only the batch job
    # command sets it), each rule's findings are made durable as it finishes.
    checkpoint = drc_checkpoint.begin(rules, setup)
    try:
        for rule in rules:
            checkpoint.start(rule.id, state)
            started = time.monotonic()
            _evaluate_rule(rule, setup, state)
            elapsed_s = time.monotonic() - started
            checkpoint.done(rule.id, setup, state)
            if elapsed_s >= SLOW_RULE_SECONDS:
                _report_slow_rule(rule.id, elapsed_s)
    finally:
        checkpoint.close()
