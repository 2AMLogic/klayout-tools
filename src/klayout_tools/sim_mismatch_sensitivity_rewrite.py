"""Netlist-closure rewriting for ``klt sim``'s ``mismatch_sensitivity`` (#10179).

Finds each probed top-level ``X`` instance in the netlist or a flat
``.include`` of it, and produces the edited texts of the copy that runs: the
instance re-pointed at the generated copy of its device wrapper with its
offset formals wired to one top-level ``.param`` per probe, and the cards the
top-level netlist gains (those ``.param`` declarations, the wrapper copies,
and the statistical switches pinned to ``0`` as the last definitions). The
caller's files are only read.

Lexical, like the rest of the mismatch tooling: logical lines with comments
separated before ``+`` continuations are folded
(:mod:`klayout_tools.sim_mismatch_declarations`), so a rewritten instance
keeps its end-of-line comment after the element instead of inside it.
"""

from __future__ import annotations

import os
import re
from typing import Any

from . import sim_mismatch_sensitivity_model as model
from ._spice_tokens import split_spice_tokens
from .sim_errors import SimError
from .sim_mismatch_declarations import logical_lines_with_comments, merge_equals

_WHERE = "request.mismatch_sensitivity"
_END_RE = re.compile(r"^\s*\.end\s*$", re.IGNORECASE)
#: A ``.lib <file> <section>`` *reference* (a two-token ``.lib <name>`` opens
#: a section definition and is left alone).
_LIB_REF_RE = re.compile(
    r"^(?P<lead>\s*\.lib\s+)(?P<target>\"[^\"]*\"|'[^']*'|\S+)(?P<tail>\s+\S.*)$",
    re.IGNORECASE,
)

#: One located instance: ``(file, first line, last line, tokens, comment,
#: lines folded out of its continuation run)``.
Hit = tuple[str, int, int, list[str], str, list[str]]


def _top_level_instances(path: str, text: str) -> dict[str, list[Hit]]:
    """Lower-cased name -> the top-level ``X`` instances of ``text`` (outside
    ``.subckt`` and ``.control`` blocks), comments separated from the code."""
    found: dict[str, list[Hit]] = {}
    depth = 0
    control = False
    for first, last, code, comment, folded in logical_lines_with_comments(text):
        stripped = code.strip()
        low = stripped.lower()
        if low.startswith(".control"):
            control = True
        elif low.startswith(".endc"):
            control = False
        elif low.startswith(".subckt"):
            depth += 1
        elif low.startswith(".ends"):
            depth = max(0, depth - 1)
        if control or depth or not stripped or stripped[0] not in "xX":
            continue
        tokens = merge_equals(split_spice_tokens(stripped))
        found.setdefault(tokens[0].lower(), []).append(
            (path, first, last, tokens, comment, folded)
        )
    return found


def locate(
    files: list[str], texts: dict[str, str], rows: list[dict[str, Any]]
) -> dict[str, Hit]:
    """The one top-level instance each probed name refers to."""
    index: dict[str, list[Hit]] = {}
    for path in files:
        for name, hits in _top_level_instances(path, texts[path]).items():
            index.setdefault(name, []).extend(hits)
    located: dict[str, Hit] = {}
    for name in dict.fromkeys(row["instance"] for row in rows):
        hits = index.get(name, [])
        if len(hits) != 1:
            raise SimError(
                f"{_WHERE}: instance {name!r} "
                + (
                    f"is defined {len(hits)} times at the top level of the "
                    "netlist closure"
                    if hits
                    else "is not a top-level X instance of the netlist or of a "
                    "flat .include it resolves on this host (instances inside "
                    ".subckt bodies, and includes left to $VAR or the PDK "
                    "root, are not probed)"
                )
            )
        located[name] = hits[0]
    return located


def split_instance(tokens: list[str]) -> tuple[list[str], str, list[str]]:
    """``(name + nodes, model, parameters)`` of an ``X`` instance."""
    at = next(
        (k for k, t in enumerate(tokens) if "=" in t or t.lower() == "params:"),
        len(tokens),
    )
    if at < 3:
        raise SimError(
            f"{_WHERE}: cannot parse instance {tokens[0]!r} (expected nodes "
            "followed by a subcircuit name)"
        )
    return tokens[: at - 1], tokens[at - 1], tokens[at:]


def _append_cards(text: str, cards: list[str]) -> str:
    """``text`` with ``cards`` as its last lines (before a final ``.end``)."""
    lines = text.split("\n")
    at = next(
        (k for k in range(len(lines) - 1, -1, -1) if _END_RE.match(lines[k])),
        len(lines),
    )
    return "\n".join([*lines[:at], *cards, *lines[at:]])


def absolutize_lib_refs(path: str, origin: str) -> None:
    """Make each relative ``.lib <file> <section>`` reference of the copy at
    ``path`` absolute. ngspice resolves it against the directory of the file
    that carries it (measured on ngspice-47), which for a copy is no longer
    the directory of ``origin``, the caller's file."""
    base = os.path.dirname(origin)
    with open(path, encoding="utf-8") as handle:
        lines = handle.read().split("\n")
    changed = False
    for index, line in enumerate(lines):
        match = _LIB_REF_RE.match(line)
        if match is None:
            continue
        target = match.group("target").strip("\"'")
        candidate = os.path.join(base, os.path.expanduser(target))
        if os.path.isabs(os.path.expanduser(target)) or not os.path.isfile(candidate):
            continue
        lines[index] = f'{match.group("lead")}"{candidate}"{match.group("tail")}'
        changed = True
    if changed:
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write("\n".join(lines))


def rewrite(
    closure: tuple[list[str], dict[str, str]],
    rows: list[dict[str, Any]],
    located: dict[str, Hit],
    wrappers: dict[str, model.Wrapper],
    switches: tuple[str, ...],
) -> tuple[dict[str, str], list[str], dict[str, str]]:
    """``(path -> edited text, generated cards, instance -> rewritten line)``:
    each probed instance re-pointed at its wrapper copy with its offsets
    wired, and the cards the top-level netlist gains."""
    files, texts = closure
    rewritten: dict[str, str] = {}
    lines = {
        path: texts[path].split("\n") for path in {hit[0] for hit in located.values()}
    }
    # Bottom-up per file, so an earlier replacement cannot shift a later one.
    for name, hit in sorted(located.items(), key=lambda item: -item[1][1]):
        path, first, last, tokens, comment, folded = hit
        head, device, params = split_instance(tokens)
        wiring = [
            f"{model.OFFSET_FORMAL[row['parameter']]}={{{row['param']}}}"
            for row in rows
            if row["instance"] == name
        ]
        wrapper = model.generated_name(wrappers[device.lower()])
        rewritten[name] = " ".join([*head, wrapper, *params, *wiring])
        lines[path][first : last + 1] = [
            f"{rewritten[name]} {comment}".rstrip(),
            *folded,
        ]
    cards = [
        "* klt sim mismatch_sensitivity (#10179): probe offsets, device-wrapper "
        "copies, random variation off",
        *(f".param {row['param']}=0" for row in rows),
    ]
    for wrapper_def in wrappers.values():
        cards += model.generated_lines(wrapper_def)
    cards += [f".param {switch}=0" for switch in switches]
    edits = {path: "\n".join(body) for path, body in lines.items()}
    edits[files[0]] = _append_cards(edits.get(files[0], texts[files[0]]), cards)
    return edits, cards, rewritten
