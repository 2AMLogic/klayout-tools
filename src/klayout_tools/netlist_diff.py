"""``klt netlist --check``: compare a committed netlist against the regenerated one.

The staleness gate ``klt netlist`` exists for (issue #55's fourth sharp edge):
:func:`_check_result` is ``check=True``'s verdict -- ``"match"`` or
``"drifted"`` -- and :func:`unified_diff` the capped head of the difference it
reports. The comparison is insensitive to the checkout path a netlist was
generated in (issue #3010), to ``+`` continuation layout (issue #3324), and
optionally to every comment line (issue #4525), and it names a changed
``.subckt`` port order as such (issue #4524).

Split out of :mod:`klayout_tools.netlist` (issue #5743 for ``unified_diff``,
completed by issue #8678) so that module stays under its file-size ratchet;
the behaviour is unchanged.

``--subckt NAME`` (issue #10851) narrows all of it to one top-level
``.subckt NAME`` definition, for a deck that concatenates several
independently exported ``--block`` cells: :mod:`klayout_tools.netlist_subckt`
locates the definition on each side, and the same normalization and verdict
(:func:`_compare_bodies`) apply to that definition alone
(:func:`_check_selected`). Nothing outside it is compared -- other blocks,
deck-level cards and comments are the caller's to keep complete, one
``--subckt`` invocation per cell.
"""

from __future__ import annotations

import difflib
import os
import re
from typing import Any

from ._provenance import content_hash_bytes
from .netlist_inputs import inputs_drift, split_inputs_record
from .netlist_paths import _PATH_COMMENT_RE, fold_continuations
from .netlist_port_order import port_order_drift_reason
from .netlist_subckt import (
    _named_definitions,
    _preceding_record,
    _selected_span,
    _selection_block,
    _selection_reason,
    _span_bytes,
)

#: Cap on the number of unified-diff lines carried in a ``--check`` payload.
#: A drifted netlist can differ by thousands of lines; the payload's job is
#: to say *that* it drifted and show the head of the difference, not to be a
#: transport for the whole file (both copies are on disk already).
MAX_DIFF_LINES = 200

#: ``status`` values of a ``--check`` run, reusing the same vocabulary (and
#: the same 0/3 exit split) as ``klt drc --check`` and friends.
STATUS_MATCH = "match"
STATUS_DRIFTED = "drifted"


def unified_diff(committed: bytes, fresh: bytes, output: str) -> tuple[list[str], bool]:
    """Unified diff of the committed netlist against the regenerated one,
    capped at :data:`MAX_DIFF_LINES` lines (second element says whether it
    was truncated)."""
    lines = list(
        difflib.unified_diff(
            committed.decode("utf-8", errors="replace").splitlines(),
            fresh.decode("utf-8", errors="replace").splitlines(),
            fromfile=f"{output} (committed)",
            tofile=f"{output} (regenerated)",
            lineterm="",
        )
    )
    if len(lines) > MAX_DIFF_LINES:
        return lines[:MAX_DIFF_LINES], True
    return lines, False


def _normalize_path_comments(data: bytes) -> bytes:
    """``data`` with every xschem ``** sch_path:`` / ``** sym_path:`` comment
    reduced to the file's basename (issue #3010).

    This is the comparison form ``--check`` uses, so a committed netlist
    generated in one checkout still matches the same schematic regenerated
    in another. The basename is kept, rather than the whole line being
    dropped, so the comparison stays sensitive to *which* file a subcircuit
    came from; only the directory part, which is host-specific, is ignored.
    The lines are comments, so ignoring their directories cannot hide an
    electrical change.
    """

    def _basename(match: re.Match[bytes]) -> bytes:
        path = match.group(2).rstrip(b"/\\")
        base = re.split(rb"[/\\]", path)[-1] if path else path
        return match.group(1) + base

    return _PATH_COMMENT_RE.sub(_basename, data)


def _sort_subckt_comment_ports(line: bytes) -> bytes:
    """``line`` with the port tokens of a ``**.subckt <name> <ports...>``
    comment sorted; any other comment is returned unchanged. The comment is
    informational (the electrical ``.subckt`` card is compared strictly), and
    different xschem versions list its ports in different orders."""
    tokens = line.split()
    if len(tokens) > 2 and tokens[0] == b"**.subckt":
        return b" ".join(tokens[:2] + sorted(tokens[2:]))
    return line


def _normalize_layout(data: bytes, ignore_comments: bool = False) -> bytes:
    """``data`` laid out the way ``--check`` compares it (issue #3324): ``+``
    continuations joined, whitespace runs collapsed -- via
    :func:`klayout_tools.netlist_paths.fold_continuations`, the helper the
    writer applies under ``--canonical-wrap`` (issue #5715), so canonical
    output is a fixed point of this comparison. The compare-only comment
    behaviours stay here: a ``+`` never joins onto a comment, comments keep
    their sorted ``**.subckt`` port order (:func:`_sort_subckt_comment_ports`)
    and lose trailing whitespace (and any CR), and ``ignore_comments=True``
    (issue #4525) drops comment and blank lines entirely, so a ``+`` folds
    across a dropped comment onto the card before it.
    """
    if ignore_comments:
        data = b"\n".join(
            line
            for line in data.split(b"\n")
            if line.strip() and not line.lstrip().startswith(b"*")
        )
    return b"\n".join(
        _sort_subckt_comment_ports(line.rstrip())
        if line.lstrip().startswith(b"*")
        else line
        for line in fold_continuations(data).split(b"\n")
    )


def _subckt_card(line: bytes) -> tuple[bytes, list[bytes], list[bytes]] | None:
    """``(name, ports, params)`` of a normalized ``.subckt`` card, else ``None``.
    ``name=value`` tokens are parameters, not ports; ``PARAMS:`` is neither (#8284)."""
    tokens = line.split()
    if len(tokens) < 2 or tokens[0].lower() != b".subckt":
        return None
    rest = tokens[2:]
    return (
        tokens[1],
        [t for t in rest if b"=" not in t and t.lower() != b"params:"],
        [t for t in rest if b"=" in t],
    )


def _subckt_port_order_drift(
    committed: bytes, fresh: bytes, ignore_comments: bool = False
) -> list[dict[str, Any]]:
    """The ``.subckt`` cards whose port set matches but whose port order
    differs, when that is the *only* difference between the two netlists
    (issue #4524); ``[]`` for any other kind of drift.

    Both sides are compared after :func:`_normalize_path_comments` and
    :func:`_normalize_layout` (with ``ignore_comments`` as in
    :func:`_check_result`, so comment lines never count as a difference
    beyond the port-order one). Port order is the positional contract of every
    ``subckt-call`` and LVS reference, so this only *diagnoses* the change --
    the status stays ``"drifted"``.
    """
    old = _normalize_layout(_normalize_path_comments(committed), ignore_comments).split(
        b"\n"
    )
    new = _normalize_layout(_normalize_path_comments(fresh), ignore_comments).split(
        b"\n"
    )
    if len(old) != len(new):
        return []
    entries: list[dict[str, Any]] = []
    for a, b in zip(old, new, strict=True):
        if a == b:
            continue
        card_a, card_b = _subckt_card(a), _subckt_card(b)
        if card_a is None or card_b is None:
            return []
        name_a, ports_a, params_a = card_a
        name_b, ports_b, params_b = card_b
        if (
            (name_a, params_a) != (name_b, params_b)
            or ports_a == ports_b
            or sorted(ports_a) != sorted(ports_b)
        ):
            return []
        entries.append(
            {
                "subckt": name_a.decode("utf-8", "replace"),
                "committed": [t.decode("utf-8", "replace") for t in ports_a],
                "regenerated": [t.decode("utf-8", "replace") for t in ports_b],
            }
        )
    return entries


def _match_drift_block(
    committed_raw: bytes,
    *,
    compared: bytes,
    inputs_block: dict[str, Any],
    path_comments_differ: bool = False,
    layout_differs: bool = False,
    comments_differ: bool = False,
) -> dict[str, Any]:
    """The ``drift`` payload of a ``"match"`` verdict.

    ``compared`` is the normalized body both sides reduced to, already
    computed by :func:`_check_result`; its hash is ``compared_content_hash``.
    The three ``*_differ`` flags say which normalizations the match needed.
    """
    return {
        "committed_present": True,
        "committed_bytes": len(committed_raw),
        "committed_content_hash": content_hash_bytes(committed_raw),
        "compared_content_hash": content_hash_bytes(compared),
        "path_comments_differ": path_comments_differ,
        "layout_differs": layout_differs,
        "comments_differ": comments_differ,
        "subckt_port_order": [],
        "diff": [],
        "diff_truncated": False,
        "reason": None,
        "inputs": inputs_block,
    }


def _uncompared_drift(
    committed_raw: bytes | None,
    *,
    reason: str,
    inputs_block: dict[str, Any],
    selection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The ``drift`` payload when nothing was compared: no committed file, or
    -- under ``--subckt`` -- no single closed definition on one of the sides."""
    drift: dict[str, Any] = {
        "committed_present": committed_raw is not None,
        "committed_bytes": len(committed_raw) if committed_raw is not None else None,
        "committed_content_hash": (
            content_hash_bytes(committed_raw) if committed_raw is not None else None
        ),
        "compared_content_hash": None,
        "path_comments_differ": False,
        "layout_differs": False,
        "comments_differ": False,
        "subckt_port_order": [],
        "diff": [],
        "diff_truncated": False,
        "reason": reason,
        "inputs": inputs_block,
    }
    if selection is not None:
        drift["selection"] = selection
    return drift


def _compare_bodies(
    output: str,
    committed_raw: bytes,
    committed: bytes,
    fresh: bytes,
    *,
    subject: str,
    ignore_comments: bool,
    inputs_block: dict[str, Any],
    inputs_reason: str,
    xschem_version: str | None = None,
    sibling_symbol: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """The verdict over two bodies compared whole: the committed ``committed``
    against the regenerated ``fresh``, both before any normalization.

    The same ladder serves the whole-file check (both files) and ``--subckt``
    (the two selected definitions). ``subject`` names what drifted in
    ``reason``: ``netlist``, or the selected ``'.subckt NAME' definition``.
    """
    committed_paths = _normalize_path_comments(committed)
    fresh_paths = _normalize_path_comments(fresh)
    compared = _normalize_layout(committed_paths)
    if compared == _normalize_layout(fresh_paths):
        return STATUS_MATCH, _match_drift_block(
            committed_raw,
            compared=compared,
            inputs_block=inputs_block,
            path_comments_differ=_normalize_layout(committed)
            != _normalize_layout(fresh),
            layout_differs=committed_paths != fresh_paths,
        )

    if ignore_comments:
        compared = _normalize_layout(committed, True)
        if compared == _normalize_layout(fresh, True):
            return STATUS_MATCH, _match_drift_block(
                committed_raw,
                compared=compared,
                inputs_block=inputs_block,
                comments_differ=True,
            )

    diff, truncated = unified_diff(committed, fresh, output)
    port_order = _subckt_port_order_drift(committed, fresh, ignore_comments)
    if port_order:
        reason = port_order_drift_reason(port_order, xschem_version, sibling_symbol)
    else:
        reason = (
            f"the committed {subject} differs from the one the schematics "
            "produce now -- re-run without --check to refresh it"
        )
    return STATUS_DRIFTED, {
        "committed_present": True,
        "committed_bytes": len(committed_raw),
        "committed_content_hash": content_hash_bytes(committed_raw),
        "compared_content_hash": None,
        "path_comments_differ": False,
        "layout_differs": False,
        "comments_differ": False,
        "subckt_port_order": port_order,
        "diff": diff,
        "diff_truncated": truncated,
        "reason": f"{reason}; {inputs_reason}",
        "inputs": inputs_block,
    }


def _check_selected(
    output: str,
    fresh_data: bytes,
    name: str,
    *,
    ignore_comments: bool,
    xschem_version: str | None,
    inputs: dict[str, str | None] | None,
    sibling_symbol: str | None,
) -> tuple[str, dict[str, Any]]:
    """``--subckt name``'s verdict (issue #10851): does the committed deck's
    top-level ``.subckt name`` definition still match the one the schematic
    produces?

    Only that definition is compared, through the same normalization as the
    whole-file check; every other block, deck-level card and comment is
    outside the comparison, whatever they say. Each side must hold exactly
    one closed definition, or the verdict is ``"drifted"`` naming the side
    and the reason in ``drift.selection``: a definition that cannot be
    located on both sides cannot be shown to match. The committed side is
    reported first when both fail.

    ``committed_bytes`` and ``committed_content_hash`` stay those of the
    whole ``-o`` file, as for a whole-file check; ``compared_content_hash``
    is the normalized *definition*, so two decks that agree on the selected
    cell report the same value whatever else they hold.
    """
    regenerated = _selected_span(_named_definitions(fresh_data, name))
    if not os.path.isfile(output):
        return STATUS_DRIFTED, _uncompared_drift(
            None,
            reason=_selection_reason("committed", "missing_file", name, []),
            inputs_block={"committed": None, "fresh": inputs, "changed": None},
            selection=_selection_block(name, "missing_file", regenerated),
        )
    with open(output, "rb") as handle:
        committed_raw = handle.read()
    committed_definitions = _named_definitions(committed_raw, name)
    committed = _selected_span(committed_definitions)
    selection = _selection_block(name, committed, regenerated)
    record = _preceding_record(committed_raw, committed_definitions)
    inputs_block, inputs_reason = inputs_drift(record, inputs or {})
    if isinstance(committed, str):
        return STATUS_DRIFTED, _uncompared_drift(
            committed_raw,
            reason=_selection_reason(
                "committed", committed, name, committed_definitions
            ),
            inputs_block=inputs_block,
            selection=selection,
        )
    if isinstance(regenerated, str):
        return STATUS_DRIFTED, _uncompared_drift(
            committed_raw,
            reason=_selection_reason("regenerated", regenerated, name, []),
            inputs_block=inputs_block,
            selection=selection,
        )
    status, drift = _compare_bodies(
        output,
        committed_raw,
        _span_bytes(committed_raw, committed),
        _span_bytes(fresh_data, regenerated),
        subject=f"'.subckt {name}' definition",
        ignore_comments=ignore_comments,
        inputs_block=inputs_block,
        inputs_reason=inputs_reason,
        xschem_version=xschem_version,
        sibling_symbol=sibling_symbol,
    )
    drift["selection"] = selection
    return status, drift


def _check_result(
    output: str,
    fresh_data: bytes,
    ignore_comments: bool = False,
    xschem_version: str | None = None,
    inputs: dict[str, str | None] | None = None,
    sibling_symbol: str | None = None,
    subckt: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """``check=True``'s verdict: does the committed netlist at ``output``
    still match what the schematics produce?

    A missing committed netlist is ``"drifted"``, not an error: "the committed
    artifact is not what the schematics produce" is exactly true of a netlist
    that was never committed, and a CI gate wants the same non-zero exit for
    both rather than having to distinguish them.

    The comparison ignores the directory part of xschem's ``** sch_path:`` /
    ``** sym_path:`` comment lines (:func:`_normalize_path_comments`, issue
    #3010): those name the checkout the netlist was generated in, so without
    this a committed netlist would report ``"drifted"`` from every checkout
    path but the one that produced it -- including a batch runner's.
    ``path_comments_differ`` says when the two files differ *only* there.

    It also ignores ``+`` continuation layout and whitespace runs
    (:func:`_normalize_layout`, issue #3324); ``layout_differs`` is true when
    the files match only after that normalization -- which includes a
    different port order in the ``**.subckt`` comment line only.

    ``ignore_comments=True`` (issue #4525) additionally ignores every SPICE
    comment line (and blank line) on both sides; ``comments_differ`` is true
    when the files match only because of that.

    When the only difference is the port order of one or more electrical
    ``.subckt`` cards, ``subckt_port_order`` names them and ``reason`` says so
    (issue #4524); the status stays ``"drifted"``. ``xschem_version`` is the
    local xschem's version and ``sibling_symbol`` the symbol governing a
    ``--block`` top sheet's port order, both quoted in that reason
    (:func:`port_order_drift_reason`, issue #5473).

    ``compared_content_hash`` (issue #5743) is the hash of the normalized body
    both sides reduced to -- ``None`` unless the verdict is ``"match"``; under
    ``ignore_comments`` it is the comment-stripped body. Unlike
    ``run_netlist``'s ``netlist.content_hash`` (the raw generator output) it is
    the same on every checkout that agrees.

    ``inputs`` (issue #4945) are the fresh generation inputs; the committed
    side's record is the ``** klt-netlist-inputs:`` line :func:`run_netlist`
    wrote, which is excluded from the comparison. ``drift.inputs`` compares
    the two and ``reason`` says whether they changed.

    ``subckt`` (issue #10851) narrows all of this to the top-level
    ``.subckt subckt`` definition of each side of a multi-cell deck, and adds
    ``drift.selection``: :func:`_check_selected`.
    """
    if subckt is not None:
        return _check_selected(
            output,
            fresh_data,
            subckt,
            ignore_comments=ignore_comments,
            xschem_version=xschem_version,
            inputs=inputs,
            sibling_symbol=sibling_symbol,
        )
    if not os.path.isfile(output):
        return STATUS_DRIFTED, _uncompared_drift(
            None,
            reason="no committed netlist at the output path",
            inputs_block={"committed": None, "fresh": inputs, "changed": None},
        )
    with open(output, "rb") as handle:
        committed_raw = handle.read()
    committed, record = split_inputs_record(committed_raw)
    inputs_block, inputs_reason = inputs_drift(record, inputs or {})
    return _compare_bodies(
        output,
        committed_raw,
        committed,
        fresh_data,
        subject="netlist",
        ignore_comments=ignore_comments,
        inputs_block=inputs_block,
        inputs_reason=inputs_reason,
        xschem_version=xschem_version,
        sibling_symbol=sibling_symbol,
    )
