"""Bin-card parser and per-instance bin-range lookup (issue #5138).

Binned SPICE model libraries (gf180mcu, sky130, ...) ship one ``.model
<name>.<n>`` card per geometry bin, each carrying ``lmin``/``lmax``/``wmin``/
``wmax`` in metres. ngspice aborts with ``could not find a valid modelname``
when an instance's ``w``/``l`` falls inside no bin. This module reads those
bins from the resolved model library so the preflight can name the instance
and the nearest bin instead of relying on a fixed width threshold.

Everything here is best-effort and advisory: unreadable files, unparseable
cards and unbinned models yield ``None``/empty results, never an exception.

It also owns the one reader of MOS *instance* cards (:func:`iter_mos_cards`)
and the one geometry-unit rule (:func:`parse_geometry`) that both advisory
width checks of ``klt sim`` share: :func:`find_miss` here and the width-ceiling
culprit search in :mod:`klayout_tools.sim` (issue #9229). Each used to carry a
byte-identical copy of the card regexes and its own line loop, and the copies
disagreed about inline comments, ``+`` continuations and bare ``X``-card
widths.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Iterator
from typing import Any, NamedTuple

from . import _spice_number as spice_number
from ._spice_text import fold_spice_continuations, logical_lines

#: Cap on library files followed through ``.include``/``.lib`` per run.
_MAX_FILES = 64

#: ``(lmin, lmax, wmin, wmax)`` in metres; ``None`` bounds are unconstrained.
Bin = tuple[float, float, float, float]

_MODEL_RE = re.compile(r"^\s*\.model\s+(\S+)\s+(.*)$", re.IGNORECASE)
_BIN_NAME_RE = re.compile(r"^(?P<base>.+)\.(?P<idx>\d+)$")
_KEY_RE = re.compile(r"\b(lmin|lmax|wmin|wmax)\s*=\s*([^\s)]+)", re.IGNORECASE)
_INCLUDE_RE = re.compile(r"^\s*\.(?:include|inc|lib)\s+(.+)$", re.IGNORECASE)
#: An ``M`` (plain-element) or ``X`` (subcircuit-call) MOS-shaped instance
#: line: ``<name> node node node node <model-or-subckt> [params...]``. Both
#: card kinds share this 4-terminal-then-model shape -- gf180mcu's own
#: netlists instantiate library cells like ``nfet_06v0`` via the ``X`` form
#: (see ``decks/gf180mcu.py``), while a normalized reference netlist uses
#: the plain ``M`` form (``netlist_normalize.py``). Best-effort: a 5+
#: terminal subckt call can still match (the trailing text is just parsed
#: as params, harmlessly), since the width diagnostics only ever *suggest* a
#: culprit, they never reject a netlist.
_INST_RE = re.compile(r"^\s*([MX]\S+)\s+(?:\S+\s+){4}(\S+)(.*)$", re.IGNORECASE)
_PARAM_RE = re.compile(r"(\w+)\s*=\s*(\S+)")


def _num(raw: str) -> float | None:
    match = spice_number.NUMBER_RE.match(raw.strip().strip("'\"{}"))
    if match is None:
        return None
    return float(match.group(1)) * spice_number.suffix_scale(match.group(2))


def _logical_lines(text: str) -> list[str]:
    """``text``'s lines with ``+`` continuations folded onto the card they
    continue, via the shared :func:`fold_spice_continuations`.

    Unlike the other netlist readers in the package this one deliberately
    does **not** strip comments, and the fold is the only pre-processing
    shared with them (issue #5417). Full-line ``*`` comments are kept --
    none of this module's patterns match one, so they cost nothing -- and
    inline ``$``/``;`` tails are kept because ``_INCLUDE_RE`` must still see
    a ``$``-bearing include target in order to skip it (:func:`_include_targets`
    refuses any reference containing ``$``). Stripping comments here would
    only narrow what this best-effort, advisory parser can see.
    """
    return fold_spice_continuations(text.splitlines())


def _include_targets(line: str, base_dir: str) -> list[str]:
    match = _INCLUDE_RE.match(line)
    if match is None:
        return []
    first = match.group(1).split()[0].strip("'\"")
    if not first or "$" in first:
        return []
    return [first if os.path.isabs(first) else os.path.join(base_dir, first)]


def parse_bins(library_path: str | None) -> dict[str, list[Bin]]:
    """``{lowercased model base name: [bin, ...]}`` for ``library_path`` and
    the files it ``.include``s/``.lib``s (bounded; never raises)."""
    bins: dict[str, list[Bin]] = {}
    if not library_path:
        return bins
    seen: set[str] = set()
    queue = [library_path]
    while queue and len(seen) < _MAX_FILES:
        path = os.path.normpath(queue.pop(0))
        if path in seen:
            continue
        seen.add(path)
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        base_dir = os.path.dirname(path)
        for line in _logical_lines(text):
            queue.extend(_include_targets(line, base_dir))
            model = _MODEL_RE.match(line)
            if model is None:
                continue
            name = _BIN_NAME_RE.match(model.group(1).strip("`'\""))
            if name is None:
                continue
            keys = {k.lower(): _num(v) for k, v in _KEY_RE.findall(model.group(2))}
            if not keys or any(v is None for v in keys.values()):
                continue
            inf = math.inf
            bins.setdefault(name.group("base").lower(), []).append(
                (
                    keys.get("lmin") if keys.get("lmin") is not None else 0.0,  # type: ignore[arg-type]
                    keys.get("lmax") if keys.get("lmax") is not None else inf,
                    keys.get("wmin") if keys.get("wmin") is not None else 0.0,
                    keys.get("wmax") if keys.get("wmax") is not None else inf,
                )
            )
    return bins


def _distance(bin_: Bin, w: float, length: float) -> float:
    lmin, lmax, wmin, wmax = bin_
    dl = max(lmin - length, 0.0, length - lmax)
    dw = max(wmin - w, 0.0, w - wmax)
    return math.hypot(dl, dw)


class Geometry(NamedTuple):
    """A ``W``/``L`` literal in both units, each scaled from the parsed
    literal in one step. Neither is converted back from the other unit's
    already-scaled value: a metres -> micrometres -> metres round trip moves
    roughly a quarter of ordinary literals (measured over ``0.01``..``1000``
    with ``u``/``n`` suffixes) by one ulp, enough to flip a width that sits
    exactly on a bin edge."""

    m: float
    um: float


def parse_geometry(raw: str, bare_is_um: bool = False) -> Geometry | None:
    """Parse a SPICE ``W``/``L``-style geometry literal (``50u``, ``5e-5``,
    ``100n``) to metres and micrometres (``None`` for non-numerics, including
    a braced ``{...}`` expression); ``bare_is_um`` reads a bare literal as
    micrometres (#5802 X-card PDK wrappers) -- the one place that unit rule
    lives, for both consumers of :func:`iter_mos_cards`."""
    match = spice_number.NUMBER_RE.match(raw.strip().strip("'\""))
    if match is None:
        return None
    value = float(match.group(1)) * spice_number.suffix_scale(match.group(2))
    if match.group(2) == "" and bare_is_um:
        return Geometry(m=value * 1e-6, um=value)
    return Geometry(m=value, um=value * 1e6)


class MosCard(NamedTuple):
    """One ``M``/``X`` MOS-shaped instance card: its name, its model as
    written, and its ``key=value`` params (keys lowercased, last wins)."""

    instance: str
    model: str
    params: dict[str, str]

    def geometry(self, key: str) -> Geometry | None:
        """``params[key]`` (``"w"``/``"l"``) as a :class:`Geometry`, with the
        bare-literal unit following the card kind: micrometres on an ``X``
        subckt call (#5802), metres on an ``M`` card."""
        raw = self.params.get(key)
        if raw is None:
            return None
        return parse_geometry(raw, bare_is_um=self.instance[:1].upper() == "X")


def iter_mos_cards(netlist_text: str) -> Iterator[MosCard]:
    """Every ``M``/``X`` instance card in ``netlist_text``, one rule for all
    readers of them (#9229).

    Cards come from :func:`_spice_text.logical_lines`, so an inline ``;``/``$``
    comment is dropped from each physical line *before* ``+`` continuations
    are folded: a ``w=`` inside a comment is not the device's width, and a
    comment on a card's first line does not swallow its continuation."""
    for line in logical_lines(netlist_text):
        match = _INST_RE.match(line)
        if match is None:
            continue
        params = {k.lower(): v for k, v in _PARAM_RE.findall(match.group(3))}
        yield MosCard(match.group(1), match.group(2), params)


def find_miss(netlist_text: str, bins: dict[str, list[Bin]]) -> dict[str, Any] | None:
    """The first MOS instance whose ``w``/``l`` lies inside no bin of its
    binned model, as ``{instance, model, w_um, l_um, nearest_bin}``; else
    ``None``. Cards are read by :func:`iter_mos_cards`; a bare ``w``/``l`` on
    an ``X`` card is micrometres (#5802). Expression-valued or missing
    ``w``/``l`` are skipped; ``nf`` is ignored (keyed on ``w`` as written,
    #4976); ``m=`` does not exempt."""
    if not bins:
        return None
    for card in iter_mos_cards(netlist_text):
        cards = bins.get(card.model.strip("`'\"").lower())
        if not cards:
            continue
        w = card.geometry("w")
        length = card.geometry("l")
        if w is None or length is None:
            continue
        if any(b[0] <= length.m <= b[1] and b[2] <= w.m <= b[3] for b in cards):
            continue
        nearest = min(cards, key=lambda b: _distance(b, w.m, length.m))
        return {
            "instance": card.instance,
            "model": card.model,
            "w_um": w.um,
            "l_um": length.um,
            "nearest_bin": {
                "lmin_um": nearest[0] * 1e6,
                "lmax_um": None if math.isinf(nearest[1]) else nearest[1] * 1e6,
                "wmin_um": nearest[2] * 1e6,
                "wmax_um": None if math.isinf(nearest[3]) else nearest[3] * 1e6,
            },
        }
    return None
