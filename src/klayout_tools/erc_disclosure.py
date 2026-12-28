"""Disclosure helpers for ``klt erc`` ``erc_coverage`` (issue #4820).

Two spec-declared disclosures that change *how work is reported* rather than
any finding computation, split out of ``klayout_tools.erc`` (which imports
these names back):

- the top-level ``ties_disclosure`` readers (issues #2234/#2541), and
- the top-level ``floating_gate_allowed`` carve-out (issue #4820): a floating
  gate wholly inside a declared micrometre box raises no
  ``erc.floating_gate`` finding, but is *disclosed, not passed* -- its
  per-gate id moves from ``checked`` to ``inapplicable`` with reason
  :data:`REASON_FLOATING_GATE_DISCLOSED`, and the measured effect of every
  box is echoed under ``provenance.floating_gate_allowed``. An entry may pin
  itself to the layout its ``reason`` was derived on with
  ``input_content_hash`` (issue #10829); a pin that differs from the run's
  ``provenance.input.content_hash`` is kept out of the matching and echoed
  with ``status: "layout_mismatch"``.
"""

from __future__ import annotations

import re
from typing import Any

from ._digest import content_hash
from ._paths import reject_unknown_keys
from .coverage import work_id
from .erc_spec import (
    _TIES_DISCLOSURE_COVERAGE_REASON,
    DISCLOSURE_KIND_UNEXPRESSIBLE,
    REASON_NO_TIES_DECLARED,
    ErcError,
    _parse_um_boxes,
)

REASON_FLOATING_GATE_DISCLOSED = "floating_gate_disclosed"
FLOATING_GATE_ALLOWED_KEY = "floating_gate_allowed"
FLOATING_GATE_INPUT_HASH_KEY = "input_content_hash"
STATUS_LAYOUT_MISMATCH = "layout_mismatch"
_FLOATING_GATE_ALLOWED_KEYS = ("box", "reason", FLOATING_GATE_INPUT_HASH_KEY)
_CONTENT_HASH_RE = re.compile(r"sha256:[0-9a-f]{64}")


def _ties_disclosure_reason(ties_disclosure: dict[str, Any] | None) -> str:
    """The ``erc_coverage.inapplicable`` reason for undeclared
    ``erc.missing_tie`` work, given the spec's ``ties_disclosure`` (or its
    absence) -- see :func:`_connectivity_coverage`."""
    if not ties_disclosure:
        return REASON_NO_TIES_DECLARED
    return _TIES_DISCLOSURE_COVERAGE_REASON[
        ties_disclosure.get("kind", DISCLOSURE_KIND_UNEXPRESSIBLE)
    ]


def _disclosed_undeclared_classes(
    ties_disclosure: dict[str, Any] | None,
) -> list[str]:
    """The tie classes a top-level ``ties_disclosure`` names as undeclared
    (``undeclared_classes``, issue #2541) -- ``[]`` when the spec declared
    no disclosure, or a disclosure that names none.

    Already validated by :func:`_validate_ties_disclosure` (non-empty
    strings, no duplicates, none of them a declared ``ties[]`` name), so
    this is a plain read: the list exists precisely so the undeclared work
    has an identity :func:`_connectivity_coverage` can record a reason
    against."""
    if not ties_disclosure:
        return []
    return list(ties_disclosure.get("undeclared_classes") or [])


def _input_content_hash_pin(
    item: dict[str, Any], spec_path: str, where: str
) -> str | None:
    """``floating_gate_allowed[i].input_content_hash`` (issue #10829): the
    layout-file digest an entry is pinned to, in the form
    ``provenance.input.content_hash`` reports; ``None`` for an unpinned
    entry. Strictly validated -- ``null``, a non-string, an empty or
    malformed digest is a spec error naming the entry."""
    if FLOATING_GATE_INPUT_HASH_KEY not in item:
        return None
    value = item[FLOATING_GATE_INPUT_HASH_KEY]
    if not isinstance(value, str) or not _CONTENT_HASH_RE.fullmatch(value):
        raise ErcError(
            f"spec '{spec_path}': {where}.{FLOATING_GATE_INPUT_HASH_KEY} must be a "
            '"sha256:<64 hex>" content hash of the layout file, as '
            "`provenance.input.content_hash` reports it"
        )
    return value


def validate_floating_gate_allowed(
    spec: dict[str, Any], spec_path: str
) -> list[dict[str, Any]]:
    """The optional top-level ``floating_gate_allowed`` spec key:
    ``[{"box": [left, bottom, right, top], "reason": "<text>"}]`` (micrometre
    boxes, the shape ``nets[].unlabelled_allowed_boxes`` takes), each entry
    optionally pinned with ``input_content_hash`` (issue #10829). Strictly
    validated: a malformed/inverted box, an empty reason, a malformed pin or
    an unknown key is a spec error. Omitted/``null``/``[]`` -> ``[]`` (report
    byte-identical to a spec without the key)."""
    raw = spec.get(FLOATING_GATE_ALLOWED_KEY)
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ErcError(
            f"spec '{spec_path}': '{FLOATING_GATE_ALLOWED_KEY}' must be an array "
            'of {"box": [left, bottom, right, top], "reason": "..."} objects'
        )
    entries: list[dict[str, Any]] = []
    for i, item in enumerate(raw):
        where = f"{FLOATING_GATE_ALLOWED_KEY}[{i}]"
        if not isinstance(item, dict):
            raise ErcError(f"spec '{spec_path}': {where} must be a JSON object")
        reject_unknown_keys(
            item, _FLOATING_GATE_ALLOWED_KEYS, spec_path, where, ErcError
        )
        reason = item.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ErcError(
                f"spec '{spec_path}': {where}.reason must be a non-empty string"
            )
        if "box" not in item:
            raise ErcError(f"spec '{spec_path}': {where}.box is required")
        # One-element wrapper so the shared box validator's message points at
        # ``floating_gate_allowed[i].box[0]``.
        (box,) = _parse_um_boxes(
            {"box": [item["box"]]},
            "box",
            spec_path,
            i,
            section=FLOATING_GATE_ALLOWED_KEY,
        )
        entry: dict[str, Any] = {"box": box, "reason": reason.strip()}
        pin = _input_content_hash_pin(item, spec_path, where)
        if pin is not None:
            entry[FLOATING_GATE_INPUT_HASH_KEY] = pin
        entries.append(entry)
    return entries


def floating_gate_input_hash(
    allowed: list[dict[str, Any]], layout_file: str
) -> str | None:
    """The layout file's ``provenance.input.content_hash`` for
    :func:`excuse_floating_gates`: the same :func:`content_hash` of the same
    bytes the report's ``provenance.input`` carries, so a pin is compared
    with what the report shows. ``None`` when no entry is pinned -- a spec
    that declares none does not hash the file for the matcher."""
    if any(FLOATING_GATE_INPUT_HASH_KEY in decl for decl in allowed):
        return content_hash(layout_file)
    return None


def _floating_gate_echo(
    allowed: list[dict[str, Any]], input_content_hash: str | None
) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], dict[str, Any]]]]:
    """``(echo, matching)`` for :func:`excuse_floating_gates`: the
    ``provenance.floating_gate_allowed`` entry for every declaration, and
    the ``(declaration, entry)`` pairs still allowed to match. An entry
    pinned to a digest other than ``input_content_hash`` (``None`` = the run
    has none) is left out of ``matching`` and marked
    :data:`STATUS_LAYOUT_MISMATCH`: its ``reason`` describes a layout this
    run did not read."""
    echo: list[dict[str, Any]] = []
    matching: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for decl in allowed:
        out: dict[str, Any] = {
            "box": list(decl["box"]),
            "reason": decl["reason"],
            "gates": [],
        }
        pin = decl.get(FLOATING_GATE_INPUT_HASH_KEY)
        if pin is not None:
            out[FLOATING_GATE_INPUT_HASH_KEY] = pin
        if pin is None or pin == input_content_hash:
            matching.append((decl, out))
        else:
            out["status"] = STATUS_LAYOUT_MISMATCH
        echo.append(out)
    return echo, matching


def excuse_floating_gates(
    floating_gates: list[tuple[dict[str, Any], Any, bool]],
    allowed: list[dict[str, Any]],
    dbu: float,
    bbox_dict: Any,
    layout_file: str,
) -> tuple[set[str], list[dict[str, Any]]]:
    """Match would-be ``erc.floating_gate`` gates against ``allowed``.

    A floating gate is excused when its whole merged gate-role bbox lies
    inside one declared box (first declared box wins). An entry pinned with
    ``input_content_hash`` takes part only when the pin equals the run's
    ``provenance.input.content_hash`` of ``layout_file`` (issue #10829; see
    :func:`floating_gate_input_hash`): a stale pin excuses nothing, so the
    gate stays an ordinary finding and a later entry whose box contains it
    may still match it. Returns ``({gate_id, ...}, provenance_entries)``;
    every entry carries its ``matched_gates`` count, 0 included, so a stale
    box is visible. Only floating gates are matched, so full and
    ``findings_only`` runs agree."""
    entries, matching = _floating_gate_echo(
        allowed, floating_gate_input_hash(allowed, layout_file)
    )
    excused: set[str] = set()
    for gate_entry, gate_region, is_floating in floating_gates:
        if not is_floating:
            continue
        bbox = gate_region.bbox()
        for decl, out in matching:
            left, bottom, right, top = (round(v / dbu) for v in decl["box"])
            if (
                bbox.left >= left
                and bbox.bottom >= bottom
                and bbox.right <= right
                and bbox.top <= top
            ):
                gate_id = gate_entry["gate_id"]
                excused.add(gate_id)
                out["gates"].append(
                    {
                        "gate_id": gate_id,
                        "bbox": bbox_dict(bbox),
                        "reason": decl["reason"],
                    }
                )
                break
    for out in entries:
        out["matched_gates"] = len(out["gates"])
    return excused, entries


def floating_gate_work(
    gates: list[dict[str, Any]], excused: frozenset[str] | set[str], compact: bool
) -> tuple[list[str], list[dict[str, str]]]:
    """``(checked, inapplicable)`` for the per-gate ``erc.floating_gate``
    work. Excused gates are disclosed, never checked; ``compact`` (issue
    #2965) keeps one aggregate id, only while some gate was really evaluated."""
    live = [g["gate_id"] for g in gates if g["gate_id"] not in excused]
    if compact:
        checked = [work_id("erc.floating_gate")] if live else []
    else:
        checked = [work_id("erc.floating_gate", gate_id) for gate_id in live]
    inapplicable = [
        {
            "id": work_id("erc.floating_gate", g["gate_id"]),
            "reason": REASON_FLOATING_GATE_DISCLOSED,
        }
        for g in gates
        if g["gate_id"] in excused
    ]
    return checked, inapplicable


def floating_gate_provenance(
    allowed: list[dict[str, Any]], echo: list[dict[str, Any]]
) -> dict[str, Any]:
    """The ``provenance`` fragment for ``floating_gate_allowed`` (issue
    #4820); empty when the spec declared none, so output stays byte-identical."""
    return {"floating_gate_allowed": echo} if allowed else {}
