"""The ``timingcheck`` dropped class of ``klt functional-verification``
(issues #1102, #10257): counted from the SDF text ``$sdf_annotate`` reads,
and reconciled with the transcript scan by :func:`_reconcile_sdf_dropped`
-- the one function :func:`functional_verification_sdf_pipeline.verify_sdf_diagnostics`
calls in place of its own dict merge.

Its own leaf (issue #10257, following the ``functional_verification_sdf_*``
splits) because it is neither a transcript scan nor an SDF-text drop pass:
nothing is removed from the SDF, and the simulator still prints one warning
per section. It imports only ``sdf_syntax`` and ``_text``, so the pipeline
imports it at module level beside the scan it reconciles.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from . import sdf_syntax
from ._text import read_text

#: One ``TIMINGCHECK`` section head. Icarus matches the keyword without
#: regard to case or to whitespace after its parenthesis (both measured live
#: on 13.0), and so does this; the masked syntax has already blanked every
#: quoted string and comment, where the word is not a section.
_SDF_TIMINGCHECK_RE = re.compile(r"\(\s*TIMINGCHECK\b", re.IGNORECASE)


def _count_sdf_timingchecks(sdf_paths: Sequence[str]) -> int | None:
    """The number of ``TIMINGCHECK`` sections across ``sdf_paths`` -- the
    files ``$sdf_annotate`` reads -- or ``None`` when one of them cannot be
    read.

    Icarus prints one ``SDF WARNING: <file>:<line>: TIMINGCHECK not
    supported.`` per *section*, whatever the section holds: on 13.0 a
    section carrying a ``SETUP``, a ``HOLD`` and a ``WIDTH`` warns once, and
    three single-check sections warn three times. That makes this count the
    one the transcript scan observes whenever the transcript is intact. On
    the cocotb path it often is not: ``vvp``'s C-level ``printf`` and the
    embedded Python's logging share one captured stdout, a flush from
    either can split a warning line, and the scan discards that line from
    both buckets (issues #1136, #2996) -- right for the gate, one short for
    the reported class. Every warning echoes the SDF's absolute path, so
    which line a run loses follows the length of the run directory (issue
    #10257). The SDF text has neither problem: each section in it is one the
    simulator does not implement, wherever the run directory sits.

    SDF places the group only directly under a ``CELL``; elsewhere it is a
    syntax error Icarus reports before annotating anything, so this counts
    the masked syntax whole rather than walking ``CELL`` clauses. A file
    that cannot be read yields no partial total: a count missing one
    file's sections would be the undercount this exists to remove.
    """
    total = 0
    for sdf_path in sdf_paths:
        text = read_text(sdf_path)
        if text is None:
            return None
        total += len(_SDF_TIMINGCHECK_RE.findall(sdf_syntax.mask_syntax(text)))
    return total


def _reconcile_sdf_dropped(
    sdf: dict[str, Any], recorded: dict[str, int], scanned: dict[str, int]
) -> dict[str, int]:
    """The SDF gate's per-class ``environment.sdf.dropped`` accounting:
    ``recorded`` (the SDF entries the pipeline removed before the run) under
    ``scanned`` (the diagnostic lines the transcript scan classified as
    benign), as the gate merged them before issue #10257 -- except that
    ``timingcheck`` is the SDF's own section count.

    ``sdf`` is the resolved option dict, in which the pipeline stashed the
    files ``$sdf_annotate`` read as ``annotate_paths`` (issue #5769). Each
    ``TIMINGCHECK`` section in them is one the simulator drops, and Icarus
    warns exactly once per section, so :func:`_count_sdf_timingchecks` over
    those files is what an intact transcript shows. A cocotb transcript
    often is not intact (:func:`_count_sdf_timingchecks`), and before this
    the gate reported the scan's count alone: a run of 300 sections read
    299 or 300 by the length of its directory.

    The class is therefore the SDF's count wherever the SDF carries a
    section, never below what the scan itself counted, and the scan's own
    count where it carries none, where ``annotate_paths`` is absent (a
    direct caller of the gate) or where a file cannot be read. The scan's
    classification is untouched: an intact ``TIMINGCHECK`` warning is still
    benign, and a spliced line still counts in neither bucket.
    """
    merged = {**recorded, **scanned}
    sections = _count_sdf_timingchecks(sdf.get("annotate_paths") or [])
    if sections:
        merged["timingcheck"] = max(sections, scanned.get("timingcheck", 0))
    return merged
