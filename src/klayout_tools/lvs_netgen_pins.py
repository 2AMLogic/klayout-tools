"""Top-level pin-table checks for the ``netgen`` LVS engine (issue #9875).

Netgen 1.5.323 reports ``Final result: Top level cell failed pin matching.``
when the top-level subcircuit pin lists cannot be matched (e.g. an extra or
missing top-level pin), while older packaged builds (1.5.133) log
``Cell pin lists for <c1> and <c2> altered to match.`` inside the final
``Subcircuit pins:`` section and still emit ``Result: Circuits match uniquely.``.
Both builds also mark swapped top-level pin names with ``**Mismatch**`` in that
table while still reporting equivalent pin lists on an asymmetric circuit.
"""

from __future__ import annotations

from typing import Any

from .lvs_base import CATEGORY_PIN_UNMATCHED
from .lvs_mismatch import _mismatch

_PIN_TABLE_HEADER = "Subcircuit pins:"
_PIN_MISMATCH_TAG = "**Mismatch**"
_ALTERED_MARKER = "altered to match."
_NO_PIN_PREFIXES = ("(no matching pin)", "(no pin")


def _is_rule_line(line: str) -> bool:
    stripped = line.strip()
    return len(stripped) >= 10 and set(stripped) <= {"-", "|"}


def _parse_last_pin_table(log_text: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Return ``(rows, status_lines)`` from the final ``Subcircuit pins:`` table."""
    idx = log_text.rfind(_PIN_TABLE_HEADER)
    if idx == -1:
        return [], []
    lines = log_text[idx:].splitlines()[1:]
    rule_indices = [i for i, line in enumerate(lines) if _is_rule_line(line)]
    if len(rule_indices) < 2:
        return [], []
    start, end = rule_indices[0] + 1, rule_indices[1]
    rows: list[tuple[str, str]] = []
    for line in lines[start:end]:
        if "|" not in line:
            continue
        left, right = line.split("|", 1)
        left = left.strip()
        right = right.replace(_PIN_MISMATCH_TAG, "").strip()
        if left or right:
            rows.append((left, right))
    status_lines: list[str] = []
    for line in lines[end + 1 :]:
        stripped = line.strip()
        if not stripped or stripped.startswith(("Final result:", "Result:")):
            break
        status_lines.append(stripped)
    return rows, status_lines


def _is_missing_pin_token(token: str) -> bool:
    lowered = token.lower()
    return not lowered or any(lowered.startswith(p) for p in _NO_PIN_PREFIXES)


def top_level_pin_findings(log_text: str) -> list[dict[str, Any]]:
    """Return ``pin.unmatched`` entries for top-level pin alterations or swaps."""
    rows, status_lines = _parse_last_pin_table(log_text)
    if not rows:
        return []

    altered = any(_ALTERED_MARKER in line for line in status_lines)
    unmatched_rows = [
        (left, right)
        for left, right in rows
        if _is_missing_pin_token(left) or _is_missing_pin_token(right)
    ]
    if altered or unmatched_rows:
        return [
            _mismatch(
                CATEGORY_PIN_UNMATCHED,
                "error",
                "netgen: top-level cell failed pin matching",
                "both",
                details={
                    "unmatched_pins": [
                        {"layout": left, "reference": right}
                        for left, right in unmatched_rows
                    ]
                },
            )
        ]

    paired = [
        (left, right)
        for left, right in rows
        if not _is_missing_pin_token(left) and not _is_missing_pin_token(right)
    ]
    layout_names = {left.casefold() for left, _ in paired}
    reference_names = {right.casefold() for _, right in paired}
    swapped = [
        (left, right)
        for left, right in paired
        if left.casefold() != right.casefold()
        and (left.casefold() in reference_names or right.casefold() in layout_names)
    ]
    if swapped:
        summary = ", ".join(f"{left} vs {right}" for left, right in swapped[:8])
        return [
            _mismatch(
                CATEGORY_PIN_UNMATCHED,
                "error",
                f"netgen: top-level cell pin names swapped ({summary})",
                "both",
                details={
                    "swapped_pins": [
                        {"layout": left, "reference": right} for left, right in swapped
                    ]
                },
            )
        ]
    return []
