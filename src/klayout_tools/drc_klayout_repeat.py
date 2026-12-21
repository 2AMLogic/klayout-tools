"""``klt drc --engine klayout --repeat N`` (issue #8141): run the native deck
``N`` times, each in a fresh single-threaded KLayout subprocess, and record
whether the marker set was stable.

A marker count from ``--engine klayout`` is treated as a function of input,
deck and KLayout version, and is not one: two KLayout 0.30.12 builds that
print the same ``-v`` returned 0 and 3 markers on byte-identical input, and
one of them alternated between runs. A single run records whichever count
came out; ``--repeat`` makes the variance visible. klt's part is detection
and provenance -- the engine-side cause is not diagnosed here and is not yet
reported upstream (``docs/cli/drc.md``, 'Pinning the KLayout application').
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Any

from . import _warn
from ._jsonnum import is_int
from .drc import DrcError
from .drc_klayout_engine import run_drc_klayout_engine

#: Upper bound of ``--repeat N``: every repeat is a full, sequential deck run.
REPEAT_MAX = 50


def check_repeat_engine(engine: str) -> None:
    """Repeating a deck requires a native run, alone or in a cross-check."""
    if engine not in ("klayout", "both"):
        raise DrcError(
            f"--repeat is not supported with --engine {engine}: it repeats "
            "the native deck run only (see docs/cli/drc.md, 'Pinning the "
            "KLayout application')"
        )


def validated_repeat(repeat: int | str | None) -> int | None:
    """``repeat`` -- the argv flag's string, or the request field's integer
    -- as an integer in ``1..REPEAT_MAX``, or ``None`` when absent. Anything
    else (a non-integer, ``0``, a negative, an over-limit count) raises
    :class:`DrcError` before any deck runs, identically for both input forms:
    an argparse ``type=int`` would turn ``--repeat abc`` into a usage error
    (exit 2) while the request form's ``"abc"`` is an application error."""
    if repeat is None:
        return None
    value: int | None = None
    if isinstance(repeat, str):
        try:
            value = int(repeat)
        except ValueError:
            pass
    elif is_int(repeat):
        value = repeat
    if value is None or not 1 <= value <= REPEAT_MAX:
        raise DrcError(
            f"--repeat must be an integer from 1 to {REPEAT_MAX} (got {repeat!r})"
        )
    return value


def marker_set_digest(report: dict[str, Any]) -> str:
    """Bare-hex SHA-256 of the canonical JSON (sorted keys, compact
    separators) of a run's serialized ``rule_counts`` and ``violations``.

    Compared fields are the *serialized* ones: under ``--max-violations`` a
    difference hidden past the cap shows only through ``violation_count``
    and ``rule_counts``, which the per-run record carries beside the digest.
    """
    payload = {
        "rule_counts": report.get("rule_counts"),
        "violations": report.get("violations"),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _run_record(report: dict[str, Any]) -> dict[str, Any]:
    return {
        "violation_count": report.get("violation_count"),
        "marker_set_sha256": marker_set_digest(report),
    }


def _warn_unstable(runs: list[dict[str, Any]], repeat_path: str) -> None:
    distinct = len({run["marker_set_sha256"] for run in runs})
    tally = Counter(run["violation_count"] for run in runs)
    counts = ", ".join(
        f"{count} in {n} run{'s' if n != 1 else ''}"
        for count, n in sorted(tally.items())
    )
    _warn.warn(
        f"klt: warning: --repeat {len(runs)}: the native deck's marker set "
        f"varied across {len(runs)} runs ({distinct} distinct marker sets; "
        f"violation counts {counts}). The recorded verdict is run 1's; the "
        f"per-run fingerprints are in `{repeat_path}.runs`. This variance is KLayout "
        "engine behaviour that klt detects but does not diagnose -- see "
        "docs/cli/drc.md, 'Pinning the KLayout application'."
    )


def repeat_block(
    runs: list[dict[str, Any]], *, repeat_path: str = "repeat"
) -> dict[str, Any]:
    """The envelope's ``repeat`` block: the requested count, ``stable``
    (exactly one distinct marker set), that distinct count and the per-run
    records. An unstable set also emits the stderr warning, through
    :func:`klayout_tools._warn.warn` so ``--format json`` defers it (#6935)."""
    distinct = len({run["marker_set_sha256"] for run in runs})
    if distinct > 1:
        _warn_unstable(runs, repeat_path)
    return {
        "requested": len(runs),
        "stable": distinct == 1,
        "distinct_marker_sets": distinct,
        "runs": runs,
    }


def run_drc_klayout_engine_repeated(
    *args: Any,
    repeat: int | str | None = None,
    repeat_path: str = "repeat",
    **kwargs: Any,
) -> dict[str, Any]:
    """:func:`run_drc_klayout_engine(*args, **kwargs)`, run ``repeat`` times
    with identical arguments when ``repeat`` is given -- sequentially, no
    parallelism -- and returned as **run 1's envelope, unchanged**, plus one
    additive top-level ``repeat`` block from :func:`repeat_block`. Exit code
    and ``status`` are run 1's exactly as today; ``repeat.stable`` is the
    machine-readable signal. Without ``repeat`` the single run's envelope is
    returned as is, with no ``repeat`` key. The instability warning uses
    ``repeat_path`` to locate the block in the caller's report.

    Any run that raises -- a deck error ``--allow-deck-errors`` did not
    tolerate, a timeout -- fails the whole invocation with that error, as a
    single run would; it is never folded into ``stable``.
    """
    repeat = validated_repeat(repeat)
    first = run_drc_klayout_engine(*args, **kwargs)
    if repeat is None:
        return first
    # Later runs retain diagnostics only if the deck fails.
    if kwargs.get("keep_deck_artifacts") is not None:
        kwargs["_publish_artifacts_on_success"] = False
    runs = [_run_record(first)]
    for _ in range(repeat - 1):
        runs.append(_run_record(run_drc_klayout_engine(*args, **kwargs)))
    return {**first, "repeat": repeat_block(runs, repeat_path=repeat_path)}
