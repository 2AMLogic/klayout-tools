"""Lossless transmission lines (``T``) under ``measurements[].search`` (#12136).

ngspice-47 corrupts its heap on every ``tran`` after the first of one circuit
that holds a ``T`` element. Each analysis reallocates the line's delay table at
its initial size (``TRAsetup``) but keeps the previous transient's entry count
(``TRAsizeDelay``), and ``DCtran`` calls ``TRAaccept`` at time 0, before
``TRAload`` resets that count. ``TRAaccept`` then reads -- and, depending on
what it reads, writes -- past the table. Whether the process dies (``SIGSEGV``
or ``SIGABRT``, often only at ``quit``) depends on the heap layout, so it
follows the netlist and the Monte Carlo draw. A search is many transients in
one process; a grid sweep runs one per process and never meets the fault.

The remedy is a new circuit for each ``tran`` probe: ``reset`` re-parses the
deck, so every line starts with a zero count. ``reset`` also drops ``alter``s
and the saved set, so the corner's control prefix is re-applied, as a ``param``
probe already does. A seeded random draw is the same after ``reset``; an
unseeded one is drawn again, hence :data:`FALLBACK_SEED_CARD`.
"""

from __future__ import annotations

import re
from typing import Any

from . import sim_search_param, sim_transient_noise
from ._spice_text import circuit_lines, logical_lines
from .sim_xspice_bridge import netlist_closure

#: Written at file scope after every other ``.options seed=`` card. ngspice
#: takes the first such card, so this one seeds only a deck that has none, and
#: each ``reset`` then draws the same random values again.
FALLBACK_SEED_CARD = ".options seed=1"

#: A ``T`` element card: a ``t`` name and, further on, the ``z0=`` (or ``zo=``)
#: that ngspice requires of it.
_LINE_CARD_RE = re.compile(r"^t\S*\s.*(?<![\w.])z[0o]\s*=", re.IGNORECASE)


def has_lossless_line(netlist_path: str) -> bool:
    """Whether the netlist, or a file its ``.include``/``.lib`` cards reach,
    holds a ``T`` element outside a ``.control`` block. A target this host
    cannot read (``$VAR``, a PDK root) is not scanned, nor are the request's
    model libraries."""
    return any(
        _LINE_CARD_RE.match(card)
        for _, text in netlist_closure(netlist_path)
        for card in circuit_lines(logical_lines(text))
    )


def _is_alter_tran_search(body: dict[str, Any]) -> bool:
    """Whether a search runs transients on one circuit: ``tran`` probes of a
    ``source`` target (a ``param`` probe runs ``reset`` itself)."""
    return (
        not sim_search_param.is_param(body)
        and body["analysis"]["kind"].lower() == "tran"
    )


def plan(
    deck_lines: list[str],
    netlist_path: str,
    measurements_spec: list[dict[str, Any]],
    transient_noise_seed: int | None,
) -> list[str] | None:
    """Whether a corner's ``tran`` probes must rebuild the circuit: ``None``
    when they need not. Otherwise appends the fallback seed card to
    ``deck_lines`` and returns the lines to run after the corner prefix
    (``setseed`` again, as ``reset`` re-seeds from the deck's card)."""
    searches = (spec.get("search") for spec in measurements_spec)
    if not any(body and _is_alter_tran_search(body) for body in searches):
        return None
    if not has_lossless_line(netlist_path):
        return None
    deck_lines.append(FALLBACK_SEED_CARD)
    return sim_transient_noise.seed_lines(transient_noise_seed)


def rebuilt_probe(
    probe: list[str],
    body: dict[str, Any],
    reset_prefix: list[str],
    rebuild: list[str] | None,
) -> list[str]:
    """``probe`` with the circuit rebuilt ahead of its ``alter`` when
    :func:`plan` asked for it (``rebuild``); otherwise ``probe`` unchanged."""
    if rebuild is None or not _is_alter_tran_search(body):
        return probe
    # probe[0] is `setplot const`; the `alter` of the probe value follows it.
    return [probe[0], *reset_prefix, *rebuild, *probe[1:]]
