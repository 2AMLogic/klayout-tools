"""The item-level summary of a ``met`` item's unverified ``pex`` and ``sim``
inputs (issue #12416).

``klt signoff --manifest`` re-hashes what a cited report recorded: the input
it names (issue #2196), a ``klt pex`` report's schematic-side inputs (issue
#2875) and a ``klt sim`` report's ``.include`` closure (issue #7860). None of
those results changes a grade -- ``input_verified`` is disclosure only -- and
each is written on the citation it belongs to. An item read by its verdict
therefore said nothing: ``met`` with ``reason: null`` beside a second ``pex``
report whose testbench could not be read, or a simulation whose include had
been moved away, and a text report that printed the primary citation's
"matches" alone.

:func:`with_unverified_inputs` puts the same results where the verdict is. A
``met`` item whose ``pex`` or ``sim`` citations record an input that did not
verify gains ``unverified_inputs``::

    {"stale": 1, "unverifiable": 2, "inputs": [
        {"member": 2, "citation": "b/pex.json", "kind": "pex",
         "role": "layout", "path": null, "status": "stale", "reason": null},
        ...]}

One row per input, two statuses, never merged:

* ``stale`` -- the file was read and its bytes differ from the recorded
  digest.
* ``unverifiable`` -- nothing was compared: no readable, tracked file from
  this grading context, or a path recorded as external. A missing file is
  never ``stale``.

``member`` is the citation's 1-based position in ``citations[]`` (``1`` for
an item with one ``citation``), so a list's primary -- which is both
``citation`` and ``citations[0]`` -- is read once. ``role`` is ``layout`` or
``netlist`` for the input the report itself names, a ``pex_inputs[].role``,
or ``include``. The summary uses the citation's ``path`` and ``reason`` strings
and reports ``null`` for missing or non-string values.

**What is not listed.** An input with no recorded digest (``content_hash:
null``): nothing was recorded to compare. A ``sim_closure`` that is
``not_recorded``: the report lists no includes. And the top deck of a ``sim``
citation with a ``stale`` include: that include alone makes
``input_verified`` ``false``, so the deck's own result is not on the
citation and is not guessed here.

Disclosure only, and a pure function of fields the item already carries:
no grade, ``reason``, count or exit status reads it, and an item with
nothing to report carries no key. ``--check`` therefore leaves it out of the
comparison (:data:`UNVERIFIED_INPUTS_REPORT_PATHS`) and keeps comparing the
citation fields it restates.

A leaf: the grader, the text renderer and the ``--check`` diff import it.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from ._report_verify import LIST_ITEM
from .signoff_pex_inputs import PEX_LAYOUT_VERIFIED

UNVERIFIED_INPUTS = "unverified_inputs"

#: The summary's path in a tier report, which ``--check`` leaves out of its
#: diff. It restates ``status`` and citation fields (``input_verified``,
#: ``pex_layout_verified``, ``pex_inputs``, ``sim_closure``) that are compared
#: where they are written, so comparing it too would report one changed input
#: twice -- and report an upgrade alone as drift against every report
#: committed before the key existed (as for ``unmet_reason_counts``, issue
#: #5903). Named by where it is, so the same name anywhere else is compared.
UNVERIFIED_INPUTS_REPORT_PATHS: frozenset[tuple[str, ...]] = frozenset(
    {("items", LIST_ITEM, UNVERIFIED_INPUTS)}
)

_STALE = "stale"
_UNVERIFIABLE = "unverifiable"

#: The role of the one input a citation's report names, per kind: the layout
#: a ``klt pex`` run extracted, the top deck a ``klt sim`` run simulated. Also
#: the kinds this summary reads at all.
_NAMED_INPUT_ROLES = {"pex": "layout", "sim": "netlist"}

#: How each status reads in ``--format text``, and what is said when the
#: citation records no ``reason`` of its own.
_STATEMENTS = {
    _STALE: ("CHANGED", "recorded hash no longer matches"),
    _UNVERIFIABLE: ("NOT COMPARED", "not readable from this grading context"),
}


def _row(role: str, path: object, status: str, reason: object = None) -> dict[str, Any]:
    return {
        "role": role,
        "path": path if isinstance(path, str) else None,
        "status": status,
        "reason": reason if isinstance(reason, str) else None,
    }


def _named_input_status(citation: Mapping[str, Any]) -> str | None:
    """``stale``/``unverifiable`` for the input the cited report names, or
    ``None`` when it verified, recorded no digest, or its own result is
    hidden behind a stale include (see the module docstring)."""
    closure = citation.get("sim_closure")
    if isinstance(closure, Mapping) and closure.get("status") == _STALE:
        return None
    # A `pex` citation with schematic-side digests folds them into
    # `input_verified`; the layout's own result is `pex_layout_verified`.
    verdict = (
        citation[PEX_LAYOUT_VERIFIED]
        if PEX_LAYOUT_VERIFIED in citation
        else citation.get("input_verified")
    )
    if verdict is False:
        return _STALE
    if verdict is None and citation.get("content_hash") is not None:
        return _UNVERIFIABLE
    return None


def _rows_of(entries: Any) -> Iterator[Mapping[str, Any]]:
    for entry in entries if isinstance(entries, list) else ():
        if isinstance(entry, Mapping):
            yield entry


def _citation_rows(citation: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    """One row per recorded input of ``citation`` that did not verify."""
    kind = citation.get("kind")
    named_role = _NAMED_INPUT_ROLES.get(kind) if isinstance(kind, str) else None
    if named_role is None:
        return
    status = _named_input_status(citation)
    if status is not None:
        yield _row(named_role, None, status)
    for entry in _rows_of(citation.get("pex_inputs")):
        if entry.get("status") in _STATEMENTS:
            yield _row(str(entry.get("role")), entry.get("path"), entry["status"])
    closure = citation.get("sim_closure")
    if isinstance(closure, Mapping):
        for entry in _rows_of(closure.get(_STALE)):
            yield _row("include", entry.get("path"), _STALE)
        for entry in _rows_of(closure.get(_UNVERIFIABLE)):
            yield _row("include", entry.get("path"), _UNVERIFIABLE, entry.get("reason"))


def _label(citation: Mapping[str, Any]) -> Any:
    """What the ``cite:`` line calls this citation: its file, else its command."""
    file = citation.get("file")
    return file if file is not None else citation.get("command")


def _members(item: Mapping[str, Any]) -> list[Any]:
    """The item's citations, each once: ``citations[]`` when it has the
    list (whose first entry is ``citation``), else the one ``citation``."""
    listed = item.get("citations")
    return listed if isinstance(listed, list) and listed else [item.get("citation")]


def unverified_inputs(item: Mapping[str, Any]) -> dict[str, Any]:
    """``{"unverified_inputs": {...}}`` for a ``met`` item with a recorded
    ``pex``/``sim`` input that did not verify; ``{}`` for every other item,
    so one with nothing to report renders as before."""
    if item.get("status") != "met":
        return {}
    rows = [
        {"member": position, "citation": _label(member), "kind": member["kind"], **row}
        for position, member in enumerate(_members(item), start=1)
        if isinstance(member, Mapping)
        for row in _citation_rows(member)
    ]
    if not rows:
        return {}
    return {
        UNVERIFIED_INPUTS: {
            _STALE: sum(row["status"] == _STALE for row in rows),
            _UNVERIFIABLE: sum(row["status"] == _UNVERIFIABLE for row in rows),
            "inputs": rows,
        }
    }


def with_unverified_inputs(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``items`` with the summary added to each row that owes one. Applied
    to the finished rows, so one demoted after grading (item 2's
    ``layout_stream_mismatch``, a composed row) carries none."""
    return [{**item, **unverified_inputs(item)} for item in items]


def unverified_input_lines(item: Mapping[str, Any]) -> list[str]:
    """The text rendering of an item's summary -- a count line, then one
    indented line per input -- or ``[]`` when it has none. ``CHANGED`` is
    printed only for a ``stale`` row. A row of a list item names its member;
    the single citation of any other item is the ``cite:`` line beneath.

    Unescaped: labels and paths are the manifest's and the cited report's
    own text, and the caller prints each line through
    :func:`~.signoff_text_line.print_report_line`, which escapes it.
    """
    summary = item.get(UNVERIFIED_INPUTS)
    if not isinstance(summary, Mapping):
        return []
    total = len(_members(item))
    lines = [
        f"unverified inputs: {summary[_STALE]} changed, "
        f"{summary[_UNVERIFIABLE]} not compared"
    ]
    for row in summary["inputs"]:
        said, why = _STATEMENTS[row["status"]]
        if row["path"] is not None:
            subject = f" {row['path']}"
        elif row["role"] == _NAMED_INPUT_ROLES.get(row["kind"]):
            subject = ""  # the report's own layout or deck: the citation has no path
        else:
            subject = " (unnamed)"
        member = (
            f" (member {row['member']} of {total}: {row['citation']})"
            if total > 1
            else ""
        )
        lines.append(
            f"  {said} {row['role']}{subject} -- {row['reason'] or why}{member}"
        )
    return lines
