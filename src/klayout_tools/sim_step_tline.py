"""Pre-flight refusal of a repeated ``tran`` step over a lossless line (#12201).

On ngspice-47, a second ``tran`` on one parsed circuit that holds a lossless
transmission line (a ``T`` element) can die with ``SIGSEGV``, so an
``analysis_steps[]`` corner reports only ``engine_killed``. Steps share one
parsed circuit unless one declares ``reset: true``, so ``klt sim`` refuses the
combination at request validation -- before any engine launch, SSH push or S3
upload.

``reset`` avoids the crash but is not inserted automatically: it also reverts
every earlier step's ``alter``, which an ordinary step carries forward. Which
repeats survive depends on the run lengths and the allocation layout, so every
repeat is refused rather than a subset guessed to fail.

The netlist scan is lexical, not a SPICE parser: the netlist and
``models.param_file`` plus the files their ``.include``/``.lib`` cards reach,
as far as this host can read them.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from contextvars import copy_context
from functools import partial
from typing import Any

from . import sim_steps
from ._spice_text import circuit_lines
from .sim_errors import SimError
from .sim_pdk_option_netlist import element_lines
from .sim_xspice_bridge import netlist_closure

#: ``SimError.code`` (the JSON envelope's ``error.code``) of the refusal.
TLINE_REPEATED_TRAN_CODE = "tline_repeated_tran"

#: Offending steps and lines listed by name before the message counts the rest.
_MAX_LISTED = 10

#: What ngspice splits a card's parameters on, ``z0 50`` and ``z0=50`` alike.
_TOKEN_SPLIT_RE = re.compile(r"[\s,=()]+")

#: ngspice's two spellings of the impedance every ``T`` card must give. A card
#: without one is not a line (a stray prose title, say) and ngspice rejects it.
_IMPEDANCE_PARAMS = frozenset({"z0", "zo"})


def repeated_tran_steps(steps: Iterable[dict[str, Any]]) -> list[tuple[str, str]]:
    """``(earlier, later)`` step names for each ``tran`` step that would run on
    a parsed circuit an ``earlier`` ``tran`` step already ran on. A ``reset``
    on any step, of any kind, starts a fresh circuit."""
    repeats: list[tuple[str, str]] = []
    earlier: str | None = None
    for step in steps:
        if step.get("reset"):
            earlier = None
        if step["kind"] != "tran":
            continue
        if earlier is None:
            earlier = step["name"]
        else:
            repeats.append((earlier, step["name"]))
    return repeats


def lossless_lines(texts: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """``(label, instance name)`` of every ``T`` card across ``(label, text)``
    sources, ``.subckt`` bodies included whether or not they are instantiated."""
    return [
        (label, card.split()[0])
        for label, text in texts
        for card in circuit_lines(
            code for _, code in element_lines(text.removeprefix("\ufeff"))
        )
        if card[0] in "tT"
        and _IMPEDANCE_PARAMS.intersection(_TOKEN_SPLIT_RE.split(card.lower()))
    ]


def preflight(
    analysis: dict[str, Any],
    netlist_path: str,
    param_file: str | None,
    decks: Sequence[Sequence[tuple[str, str]]],
    *,
    attaching: bool,
) -> Callable[[], None] | None:
    """On attach, defer the check until a submitted shard needs a launch."""
    if attaching:
        # Recovery runs on a shard thread. Preserve the request's PDK root for
        # include resolution when the shared preflight calls this once.
        return partial(
            copy_context().run,
            validate_netlist,
            analysis,
            netlist_path,
            param_file,
            decks,
        )
    validate_netlist(analysis, netlist_path, param_file, decks)
    return None


def validate_netlist(
    analysis: dict[str, Any],
    netlist_path: str,
    param_file: str | None = None,
    decks: Sequence[Sequence[tuple[str, str]]] = (),
) -> None:
    """Refuse a step sequence that repeats ``tran`` over a lossless line. The
    netlist is read only when the steps repeat one."""
    if not sim_steps.is_steps_analysis(analysis):
        return
    repeats = repeated_tran_steps(analysis["steps"])
    if not repeats:
        return
    # The bridge scan's file budget could hide a line in a later include.
    lines = lossless_lines(
        netlist_closure(netlist_path, param_file, decks, max_files=None)
    )
    if lines:
        raise SimError(_message(repeats, lines), code=TLINE_REPEATED_TRAN_CODE)


def _listed(entries: list[str]) -> list[str]:
    shown = [f"  {entry}" for entry in entries[:_MAX_LISTED]]
    if len(entries) > _MAX_LISTED:
        shown.append(f"  ... and {len(entries) - _MAX_LISTED} more")
    return shown


def _message(repeats: list[tuple[str, str]], lines: list[tuple[str, str]]) -> str:
    return "\n".join(
        [
            "analysis_steps[] repeats a 'tran' analysis on a netlist with a "
            "lossless transmission line -- refused before dispatch:",
            *_listed(
                [
                    f"step {later!r} runs 'tran' after step {earlier!r} on the "
                    "same parsed circuit"
                    for earlier, later in repeats
                ]
            ),
            *_listed([f"{label}: lossless T line {name!r}" for label, name in lines]),
            "ngspice-47 can crash on a second transient of such a circuit, "
            "reported only as `engine_killed`. For independent transients, "
            'declare "reset": true on each later step named above (reset '
            "reverts every earlier `alter`, so restate the ones that step "
            "needs), or run each transient as its own request",
        ]
    )
