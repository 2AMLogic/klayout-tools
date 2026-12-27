"""The ``warnings`` block of a ``klt synthesize`` response (issue #1588).

A bounded, deterministic summary of every engine ``Warning: `` line in the
captured Yosys run log plus one entry per disclosed-but-skipped capability,
grouped into a small, sorted category taxonomy -- never the raw log itself.
Extracted from ``synthesize.py`` when that module reached its per-file size
ratchet (issue #11416), which is also what lets the one engine diagnostic
the ``Warning: `` scan could not see be classified here properly.

A tri-state drive that loses its output enable (issue #11416): Yosys's
Verilog frontend prints its "only limited support for tri-state logic"
warning **source-prefixed** (``tri.v:2: Warning: ...``), so a line that does
not start with ``Warning: `` was never counted, and ``klt synthesize``
returned a clean-looking success after ``assign bus = oe ? data : 8'bz;``
had become ``assign bus = data;`` -- ``oe`` unused, the bus driven
unconditionally. The primitive forms (``bufif1`` and siblings) print nothing
at all. Both are visible at exactly one point, the elaborated design right
after ``proc``, where either is a ``$mux``/``$pmux`` with a ``z``-valued
data input; the side evidence invocation dumps those cells there
(:func:`klayout_tools.synthesize_memory.memory_evidence_script_text`) and
:func:`z_input_mux_count` counts them. Every drive is then reported once
under ``tri_state_drive`` with one actionable representative:
:func:`_summarize_warnings` counts each tri-state engine line itself,
prefixed or bare, and :func:`tri_state_drive_evidence` adds only the drives
the log does not already account for.
"""

from __future__ import annotations

import re
from typing import Any

#: The fixed phrase of Yosys's tri-state warning -- the only tri-state
#: warning text the pinned Yosys build carries (verified live on 0.67+post).
_TRI_STATE_PHRASE = r"Yosys has only limited support for tri-state logic"

#: The whole diagnostic line, wherever Yosys prints it: bare
#: (``Warning: Yosys has only ...``) or, as its Verilog frontend does,
#: source-prefixed (``tri.v:2: Warning: Yosys has only ...``).
_TRI_STATE_LINE_RE = re.compile(r"Warning:\s*" + _TRI_STATE_PHRASE, re.IGNORECASE)

#: The ``warnings`` category of a tri-state drive whose output enable may
#: have been discarded.
TRI_STATE_DRIVE_CATEGORY = "tri_state_drive"

#: What a ``tri_state_drive`` entry means for the mapped netlist, and the
#: workaround. It is the category's one representative whatever evidence
#: produced it, so the caller never has to read Yosys's wording to act.
TRI_STATE_DRIVE_ADVICE = (
    "Yosys has only limited support for tri-state logic and may discard the "
    "high-impedance behaviour or output enable of a tri-state drive (a "
    "`z`-valued conditional such as `assign bus = oe ? data : 8'bz;`, or a "
    "`bufif`/`notif` primitive), so the mapped netlist can drive the net "
    "unconditionally (`assign bus = data;` with no `oe` control). A "
    "successful synthesis does not mean the enable survived, and the written "
    "netlist may contain no `z` literal at all; standard-cell mapping does "
    "not restore it. Synthesize the logic below the tri-state wrapper and "
    "keep the external tri-state driver in the wrapper, outside this "
    "synthesis run."
)

#: ``(category, pattern)`` taxonomy :func:`_summarize_warnings` groups every
#: engine warning line in the captured Yosys run log into -- a small,
#: hand-picked set of the messages ``synthesize.py``'s own docstring already
#: names as structurally meaningful, plus a catch-all ``"other"`` bucket for
#: everything else. Patterns are matched against the warning text with the
#: leading ``"Warning: "`` prefix already stripped.
_WARNING_CATEGORY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("latch_inferred", re.compile(r"^Latch inferred\b", re.IGNORECASE)),
    ("logic_loop", re.compile(r"^found logic loop\b", re.IGNORECASE)),
    ("multiple_drivers", re.compile(r"^multiple conflicting drivers\b", re.IGNORECASE)),
    ("undriven_wire", re.compile(r"\bis used but has no driver\b", re.IGNORECASE)),
    ("tri_state_drive", re.compile(r"^" + _TRI_STATE_PHRASE, re.IGNORECASE)),
)

#: Bound on ``warnings.representatives`` -- one entry per category, capped
#: so a design with a large, varied warning taxonomy never turns this field
#: into an unbounded list (issue #1588's "bounded ... never the raw log"
#: requirement).
_MAX_WARNING_REPRESENTATIVES = 10

#: Categories whose single representative is the actionable explanation of
#: what the finding means for the netlist rather than the first raw engine
#: message (issue #11416).
_REPRESENTATIVE_TEXT = {TRI_STATE_DRIVE_CATEGORY: TRI_STATE_DRIVE_ADVICE}

#: An RTLIL constant carrying at least one ``z`` bit, as ``dump`` prints it
#: on a ``connect`` line: ``1'z``, ``8'zzzzzzzz``, ``8'0000zzzz``.
_Z_CONSTANT_RE = re.compile(r"\d*'[01xz]*z[01xz]*")


def _engine_warning_message(line: str) -> str | None:
    """The warning text of one captured log ``line``, or ``None`` when the
    line is not an engine warning.

    A bare ``Warning: `` line yields its message. The tri-state diagnostic is
    the one exception to that shape (issue #11416): Yosys's Verilog frontend
    prints it source-prefixed, so the same text is recognised wherever the
    ``Warning: `` token starts. Every other prefixed line is left alone --
    broadening the scan to all of them would change every existing count.
    """
    if line.startswith("Warning: "):
        return line[len("Warning: ") :].strip()
    match = _TRI_STATE_LINE_RE.search(line)
    if match is None:
        return None
    return line[match.start() + len("Warning: ") :].strip()


def _categorize_warning(message: str) -> str:
    """The :data:`_WARNING_CATEGORY_PATTERNS` category name matching
    ``message`` (the warning text with the leading ``"Warning: "`` prefix
    already stripped), or ``"other"`` when none match."""
    for category, pattern in _WARNING_CATEGORY_PATTERNS:
        if pattern.search(message):
            return category
    return "other"


def _summarize_warnings(
    log_text: str,
    *,
    capability_warnings: dict[str, str] | None = None,
    repeated: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Build the response's ``warnings`` field (issue #1588): a bounded,
    deterministic summary of every engine ``Warning: `` line in ``log_text``
    -- never the raw log itself, plus one warning per supplied capability
    category.

    ``total`` counts capability warnings plus raw engine warning lines
    (deliberately **not** deduplicated the way
    ``synthesize_structural._compute_structural``'s own
    ``comb_loops``/``multi_driven`` counts are -- ``synth``'s internal
    ``check`` calls can reprint an unresolved problem's identical text more
    than once, so this answers "how noisy was this run", not "how many
    distinct problems"). ``by_category``/``representatives`` are sorted by
    category name for determinism; ``representatives`` is capped at
    :data:`_MAX_WARNING_REPRESENTATIVES` entries, one per category, each the
    first message text seen for that category (bounded, per issue #1588) --
    except the categories in :data:`_REPRESENTATIVE_TEXT`, whose single
    representative is the actionable explanation instead.

    ``repeated`` (issue #11416) gives the number of findings a capability
    warning in ``capability_warnings`` stands for, defaulting to ``1``: the
    tri-state drives found in the elaborated design but not already counted
    as an engine line above, so every drive is counted exactly once.
    """
    first_seen = dict(capability_warnings or {})
    by_category = {
        category: (repeated or {}).get(category, 1) for category in first_seen
    }
    total = sum(by_category.values())
    for line in log_text.splitlines():
        message = _engine_warning_message(line)
        if not message:
            continue
        total += 1
        category = _categorize_warning(message)
        by_category[category] = by_category.get(category, 0) + 1
        first_seen.setdefault(category, _REPRESENTATIVE_TEXT.get(category, message))

    sorted_categories = sorted(by_category)
    representatives = [
        {
            "category": category,
            "count": by_category[category],
            "text": first_seen[category],
        }
        for category in sorted_categories[:_MAX_WARNING_REPRESENTATIVES]
    ]
    return {
        "total": total,
        "by_category": {
            category: by_category[category] for category in sorted_categories
        },
        "representatives": representatives,
    }


def z_input_mux_count(dump_text: str) -> int:
    """Number of ``$mux``/``$pmux`` cells in ``dump_text`` -- ``dump``'s RTLIL
    rendering of the elaborated design right after ``proc`` -- whose ``A`` or
    ``B`` data input is a constant with ``z`` bits: the shape every tri-state
    drive has at that point, whether it came from a ``z``-valued
    conditional, a ``case`` default or a ``bufif``/``notif`` primitive
    (verified live on Yosys 0.67+post). By the time the netlist is written
    ``opt`` has collapsed each into a plain driver, so this is the only
    evidence that covers the primitive forms, which print no warning.
    """
    count = 0
    in_mux = False
    has_z = False
    for line in dump_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("cell "):
            in_mux = stripped.startswith(("cell $mux ", "cell $pmux "))
            has_z = False
        elif in_mux and stripped == "end":
            if has_z:
                count += 1
            in_mux = False
        elif in_mux and stripped.startswith(("connect \\A ", "connect \\B ")):
            has_z = has_z or _Z_CONSTANT_RE.search(stripped) is not None
    return count


def read_z_input_mux_count(dump_path: str | None) -> int | None:
    """:func:`z_input_mux_count` over ``dump_path``, or ``None`` when the file
    is missing or unreadable (the side evidence invocation did not run or
    failed). Never raises -- missing evidence is not a finding."""
    if dump_path is None:
        return None
    try:
        with open(dump_path, encoding="utf-8") as handle:
            return z_input_mux_count(handle.read())
    except (OSError, UnicodeDecodeError):
        return None


def tri_state_drive_evidence(
    yosys_log: str, z_muxes: int | None
) -> tuple[dict[str, str], dict[str, int]]:
    """The ``(capability_warnings, repeated)`` contribution
    ``run_synthesize`` splats into :func:`_summarize_warnings` for tri-state
    drives (issue #11416), as ``({}, {})`` when there is nothing to add.

    The summary already counts every tri-state engine line, so this adds only
    what the log does not account for: the drives visible in the elaborated
    design beyond the lines printed (``bufif``/``notif`` primitives and any
    ``case``-formed drive Yosys stayed silent about). ``z_muxes`` is
    :func:`read_z_input_mux_count`'s result -- ``None`` leaves the log lines
    as the only evidence.
    """
    logged = sum(
        1 for line in yosys_log.splitlines() if _TRI_STATE_LINE_RE.search(line)
    )
    extra = 0 if z_muxes is None else max(0, z_muxes - logged)
    if extra == 0:
        return {}, {}
    return {TRI_STATE_DRIVE_CATEGORY: TRI_STATE_DRIVE_ADVICE}, {
        TRI_STATE_DRIVE_CATEGORY: extra
    }
