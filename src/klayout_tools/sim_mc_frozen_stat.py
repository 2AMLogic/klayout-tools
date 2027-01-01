"""Static check for statistical parameters a model library draws at a constant
(issue #9655).

ngspice accepts a two-argument ``gauss(nom, a)`` and ``agauss(nom, a)`` and
returns the nominal value from them in every sample; only the three-argument
``gauss(nom, rel, n)`` / ``agauss(nom, abs, n)`` randomises (measured on
ngspice-47, and pinned on the installed engine by
``tests/test_sim_mc_frozen_stat_param.py``). A PDK ``*_stat`` card that drops
the comma before its third argument -- ``'gauss(p_norm, 0.0235
num_sigmas)'``, a shape one released open PDK ships -- therefore parses as the
two-argument form, and a ``monte_carlo`` sweep over it completes, grades
``pass`` and reports a sigma that leaves the parameter's contribution out,
with nothing in the report saying which parameters varied.

This module is a static check for that, run once per request before any corner
is dispatched. It walks the model-library closure the decks' ``.lib <file>
<section>`` cards pull in -- the same walk ``monte_carlo.instances`` makes for
its declarations (:mod:`klayout_tools.sim_mismatch_declarations`) -- and
reports every ``gauss``/``agauss`` call with fewer than three top-level,
comma-separated arguments as one report-level :data:`FROZEN_STAT_CODE` warning
naming the file, line and parameter. A warning only: it never changes a status
or an exit code, and it names the cards rather than fixing them. It reads
arguments, not sampled values -- a three-argument call whose deviation is a
switch left at ``0`` is ``mc_no_spread``'s to report
(:mod:`klayout_tools.sim_mismatch_scale`).
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from . import sim_mismatch_declarations
from .env_provenance import repo_relative_path
from .pdk_root_token import tokenise_pdk_path
from .sim_mismatch_declarations import split_eol_comment
from .sim_model_paths import resolve_lib_ref

#: ``diagnostics[].code`` for a ``monte_carlo`` run whose model libraries draw
#: a statistical parameter at a constant (issue #9655).
FROZEN_STAT_CODE = "mc_frozen_stat_param"

#: Arguments the least-argument form ngspice randomises takes. A call with
#: fewer is evaluated to its nominal value in every sample.
RANDOMISED_ARGS = 3

#: Calls the ``message`` names before it defers the rest to ``calls``.
_MESSAGE_NAMED = 5

_STAT_CALL_RE = re.compile(r"\b(agauss|gauss)\s*\(", re.IGNORECASE)
#: The ``name =`` a call is the value of: the last assignment before it with
#: no other ``=`` in between, so a later assignment on the same ``.param``
#: card wins and a ``!=`` inside a preceding argument never does.
_OWNER_RE = re.compile(r"([A-Za-z_][\w.]*)\s*=\s*[^=]*$")


@dataclass(frozen=True)
class ShortCall:
    """One ``gauss``/``agauss`` call of a logical line with fewer than
    :data:`RANDOMISED_ARGS` top-level, comma-separated arguments."""

    #: Index among *every* statistical call of the line, well-formed or not:
    #: what places the call on its physical line once the line is folded.
    ordinal: int
    function: str
    args: int
    #: The ``name`` of the nearest ``name =`` the call is the value of -- a
    #: ``.param`` card's own name, or the model/instance parameter a
    #: continuation line sets -- or ``None`` when no assignment holds it.
    owner: str | None


@dataclass(frozen=True)
class StatCall:
    """One short call as read from a library file: where it sits, and the
    parameter it leaves at its nominal value."""

    #: Absolute, as the library walk resolved it; never reported as such.
    path: str
    #: 1-based physical line holding the call.
    line: int
    param: str | None
    function: str
    args: int


def argument_count(code: str, open_index: int) -> int:
    """Top-level, comma-separated arguments of the call whose ``(`` sits at
    ``open_index`` of ``code``. Nesting-aware, so a comma inside ``sqrt(a,
    b)`` or ``(x ? y : z)`` is not an argument; a call the line leaves open
    counts the arguments it has."""
    args = 1
    depth = 0
    for char in code[open_index:]:
        if char in "({[":
            depth += 1
        elif char in ")}]":
            depth -= 1
            if depth == 0:
                break
        elif char == "," and depth == 1:
            args += 1
    return args


def short_stat_calls(code: str) -> list[ShortCall]:
    """The short ``gauss``/``agauss`` calls of one logical line, in order.

    ``code`` is a comment-free logical line (``+`` continuations folded).
    Only whole words count: ``ugauss``/``uagauss`` and a parameter merely
    named ``gauss_factor`` are not calls to either function.
    """
    short: list[ShortCall] = []
    for ordinal, match in enumerate(_STAT_CALL_RE.finditer(code)):
        args = argument_count(code, match.end() - 1)
        if args >= RANDOMISED_ARGS:
            continue
        owner = _OWNER_RE.search(code[: match.start()])
        short.append(
            ShortCall(
                ordinal,
                match.group(1).lower(),
                args,
                owner.group(1) if owner is not None else None,
            )
        )
    return short


def _physical_line(raw: list[str], first: int, last: int, ordinal: int) -> int:
    """1-based physical line holding the ``ordinal``-th statistical call of
    the logical line spanning ``raw[first : last + 1]``. The call order is
    the same line by line as on the folded line, since folding only joins
    the continuations; a comment or blank line dropped inside the run is not
    a continuation and carries none."""
    seen = 0
    for index in range(first, last + 1):
        if index > first and not raw[index].lstrip().startswith("+"):
            continue
        seen += len(_STAT_CALL_RE.findall(split_eol_comment(raw[index])[0]))
        if seen > ordinal:
            return index + 1
    return first + 1


class _Collector:
    """Gathers one library's short calls. Called once per card of a deck
    region with the card's file, that file's physical lines, the 0-based
    indexes of the card's first and last physical line, and its folded,
    comment-free code."""

    def __init__(self) -> None:
        self.calls: list[StatCall] = []

    def __call__(
        self, path: str, raw: list[str], first: int, last: int, code: str
    ) -> None:
        # The walk hands over every line of the closure, so the one test a
        # line usually fails is a single regex search; the rest is rare.
        if _STAT_CALL_RE.search(code) is None:
            return
        stripped = code.lstrip()
        if stripped.startswith("*"):
            return  # a `*` comment line ngspice never reads
        for call in short_stat_calls(code):
            self.calls.append(
                StatCall(
                    path,
                    _physical_line(raw, first, last, call.ordinal),
                    call.owner,
                    call.function,
                    call.args,
                )
            )


def scan(
    points: list[Any],
    models_lib_ref: str | None,
    resolve: Callable[[str | None], str | None],
    param_file_ref: str | None = None,
    netlist_path: str | None = None,
) -> tuple[StatCall, ...]:
    """Every short statistical call in the model libraries the decks of
    ``points`` pull in, each once, in the order the walk meets them. The
    libraries are searched after ``param_file_ref`` and ``netlist_path``, as
    each corner's deck reads them (issue #10657).

    ``models_lib_ref``, ``resolve`` and ``param_file_ref`` are the trailing three of
    :func:`klayout_tools.sim_mismatch_declarations.gate_context`: the
    request's ``models.lib`` as declared, and the resolver that answers
    ``None`` for a library this host cannot read -- which then contributes
    nothing, exactly as it does to the declaration scan. Only the sections
    the points select are read; a point with no process axis reads nothing.
    """
    calls: list[StatCall] = []
    seen: set[StatCall] = set()
    param_file = resolve(param_file_ref)
    inline = bool(param_file) + (netlist_path is not None)
    for sections in sim_mismatch_declarations.corner_sections(
        points, resolve(models_lib_ref), resolve
    ):
        regions = sim_mismatch_declarations.deck_regions(
            netlist_path, param_file, sections
        )
        for index, cards in enumerate(regions):
            if index < inline:
                continue
            collector = _Collector()
            for card in cards:
                if card.kind != "section" and card.raw:
                    collector(card.path, card.raw, card.first, card.last, card.code)
            for call in collector.calls:
                if call not in seen:
                    seen.add(call)
                    calls.append(call)
    return tuple(calls)


def reference(path: str, *, pdk_root: str | None, repo_root: Any) -> str:
    """``path`` as a string naming no host directory, so the diagnostic never
    puts one into a committed report (#2224): the ``$PDK_ROOT/<relative>``
    token inside ``pdk_root`` (#5812), else the path relative to the
    request's checkout when ``repo_root`` holds it (#1261), else the basename.
    """
    token = tokenise_pdk_path(path, pdk_root)
    if token != path:
        return str(token)
    if repo_root is not None:
        entry = repo_relative_path(path, repo_root=repo_root)
        if entry["scope"] == "repo":
            return str(entry["path"])
    return os.path.basename(path)


def _describe(row: dict[str, Any]) -> str:
    named = row["param"] if row["param"] else "an unassigned value"
    plural = "" if row["args"] == 1 else "s"
    return (
        f"{row['file']}:{row['line']} sets {named} with {row['function']} "
        f"({row['args']} argument{plural})"
    )


def _message(rows: list[dict[str, Any]]) -> str:
    count = len(rows)
    named = "; ".join(_describe(row) for row in rows[:_MESSAGE_NAMED])
    hidden = count - _MESSAGE_NAMED
    if hidden > 0:
        named += f"; and {hidden} more, all in `calls`"
    return (
        f"{count} statistical parameter call{'s' if count != 1 else ''} in the "
        "model libraries this run's `.lib` cards select "
        f"take{'s' if count == 1 else ''} fewer than three arguments, which "
        "ngspice evaluates to the nominal value in every sample: "
        f"{named}. Each parameter named is drawn constant, so its contribution "
        "is missing from the sampled spread and every sigma this run reports "
        "is narrower than the cards declare, while the status still reads "
        "pass. The three-argument forms gauss(nom, rel_dev, n) and "
        "agauss(nom, abs_dev, n) randomise; the cards are named, not fixed."
    )


def diagnostic(
    calls: Iterable[StatCall], *, pdk_root: str | None, repo_root: Any
) -> dict[str, Any] | None:
    """The :data:`FROZEN_STAT_CODE` warning over ``calls``, or ``None`` when
    there is none: one report-level entry whose ``calls`` name every short
    call's file (:func:`reference` spelling), line and parameter."""
    rows = [
        {
            "file": reference(call.path, pdk_root=pdk_root, repo_root=repo_root),
            "line": call.line,
            "param": call.param,
            "function": call.function,
            "args": call.args,
        }
        for call in calls
    ]
    if not rows:
        return None
    return {
        "code": FROZEN_STAT_CODE,
        "severity": "warning",
        "message": _message(rows),
        "calls": rows,
    }


def warnings_for(
    request: dict[str, Any],
    request_dir: str,
    corner_points: list[Any],
    pdk: dict[str, Any] | None,
    repo_root: Any,
    netlist_path: str | None = None,
) -> list[dict[str, Any]]:
    """The report-level warnings one ``klt sim`` request earns: empty, or the
    one :data:`FROZEN_STAT_CODE` entry. Without a ``monte_carlo`` block no
    library is read -- the check is a Monte Carlo concern, and a plain run's
    report must not change. ``pdk`` is the resolved PDK record (its ``root``
    tokenises PDK paths), ``None`` when the run has none.
    """
    if request.get("monte_carlo") is None:
        return []
    points, lib_ref, resolve, param_file = sim_mismatch_declarations.gate_context(
        request.get("models") or {}, request_dir, corner_points, resolve_lib_ref
    )
    found = diagnostic(
        scan(points, lib_ref, resolve, param_file, netlist_path),
        pdk_root=pdk["root"] if pdk else None,
        repo_root=repo_root,
    )
    return [found] if found else []
