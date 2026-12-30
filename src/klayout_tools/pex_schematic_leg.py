"""The schematic leg's simulator-facing copy of the DUT (issue #11157).

``klt pex --deck asap7`` rewrites the extracted legs' FinFET ``M`` cards as
OSDI BSIM-CMG ``N`` cards (:mod:`.pex_asap7`). This module gives the
caller-authored schematic DUT the same treatment, in a copy under the run's
work directory.

It does not reuse :func:`~.asap7_bsimcmg.adapt_extracted_netlist`, which is
written for KLayout's own output: that rewrites ``$`` and ``\\`` on every
non-comment line (which would damage a hand-written netlist's inline comments
and ``$VAR`` include paths) and keeps only ``L``/``NFIN`` (which would drop a
hand-written ``m=`` without a word). Here only ``M`` cards change, and every
token on one but ``W=`` is carried over.

It also holds the `.include` text helpers ``pex.py`` shares with it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Sequence

from ._spice_text import strip_spice_inline_comment
from ._spice_tokens import spice_nodes, split_spice_tokens
from ._text import read_text
from .pex_asap7 import netlist_adaptation_for_deck
from .pex_errors import PexError

#: A `.include`/`.inc` directive line, ngspice's two spellings, either
#: quoted or bare -- matches `pex._find_dut_include`'s "thin testbench" swap
#: point. Case-insensitive: ngspice itself accepts either case.
INCLUDE_RE = re.compile(
    r"^(?P<prefix>\s*\.(?:include|inc)\s+)(?P<target>.+?)\s*$", re.IGNORECASE
)


def require_single_dut(dut_paths: Sequence[str]) -> None:
    """Every testbench in one run must ``.include`` the same schematic DUT."""
    if len(set(dut_paths)) > 1:
        raise PexError(
            "testbenches reference different schematic DUT netlists "
            f"({sorted(set(dut_paths))!r}) -- klt pex expects every "
            "testbench in one run to `.include` the same block's schematic "
            "netlist, so a single reference_netlist can be reported"
        )


#: A file-level ``.lib <path> <section>`` card (the path form, not a
#: ``.lib <section>`` section header inside a library file).
_LIB_PATH_RE = re.compile(
    r"^(?P<prefix>\s*\.lib\s+)(?P<target>\S+)(?P<rest>\s+\S+\s*)$", re.IGNORECASE
)

#: Instance parameters an ASAP7 FinFET card must not carry: BSIM-CMG would
#: scale by them (the same list the extracted-leg adapter refuses).
_FORBIDDEN_PARAMS = ("NF", "FINGERS", "AS", "AD", "PS", "PD")


def strip_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
        return token[1:-1]
    return token


def absolutize_includes(text: str, source_dir: str) -> str:
    """``text`` with every relative ``.include``/``.inc``/``.lib <path>``
    target joined onto ``source_dir`` (issue #2889; absolute, ``$``- and
    ``~``-prefixed targets are left exactly as written): a copy written under
    the artifact root is not next to the original DUT, so a relative path
    would otherwise resolve against the wrong directory (the #2891 shape).
    A rewritten line loses its inline comment."""
    lines = []
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\n")
        code = strip_spice_inline_comment(body)
        match = INCLUDE_RE.match(code) or _LIB_PATH_RE.match(code)
        target = strip_quotes(match.group("target").strip()) if match else ""
        if match and target and not target.startswith(("/", "$", "~")):
            rest = match.groupdict().get("rest") or ""
            resolved = os.path.join(source_dir, target)
            line = f'{match.group("prefix")}"{resolved}"{rest}{line[len(body) :]}'
        lines.append(line)
    return "".join(lines)


def _logical_cards(lines: Sequence[str]) -> Iterator[tuple[list[int], str]]:
    """``(physical line indexes, folded text)`` for every card in ``lines``,
    inline comments removed. Comment lines, blank lines and ``.control``
    blocks belong to no card."""
    cards: list[tuple[list[int], str]] = []
    for index, line in enumerate(lines):
        code = strip_spice_inline_comment(line).strip()
        if not code or code.startswith("*"):
            continue
        if code.startswith("+") and cards:
            indexes, text = cards[-1]
            cards[-1] = ([*indexes, index], f"{text} {code[1:].strip()}")
        else:
            cards.append(([index], code))
    control = False
    for indexes, text in cards:
        head = text.split()[0].lower()
        if head == ".control":
            control = True
        if not control:
            yield indexes, text
        if head == ".endc":
            control = False


def _n_card(card: str) -> str:
    """One ``M<name> d g s b <model> ...`` card as an OSDI ``N`` instance.

    ``W`` is dropped (BSIM-CMG has no ``W``), as is a ``PARAMS:`` separator
    (ngspice refuses it on an ``N`` card). Every other token after the model
    is kept as written, so ``m=`` still multiplies and a parameter the module
    does not know is refused by ngspice rather than ignored here."""
    tokens = split_spice_tokens(card)
    tail = next(
        (
            index
            for index, token in enumerate(tokens)
            if "=" in token or token.lower() == "params:"
        ),
        len(tokens),
    )
    nodes = spice_nodes(tokens[1:tail])
    if len(nodes) != 5:
        raise ValueError(f"unexpected FinFET card shape: {card!r}")
    params = [token for token in tokens[tail:] if token.lower() != "params:"]
    names = {token.partition("=")[0].upper() for token in params}
    if "NFIN" not in names:
        raise ValueError(f"FinFET card has no NFIN: {card!r}")
    for forbidden in _FORBIDDEN_PARAMS:
        if forbidden in names:
            raise ValueError(
                f"FinFET card carries {forbidden}= which would be "
                f"mis-scaled by BSIM-CMG: {card!r}"
            )
    kept = [t for t in params if t.partition("=")[0].upper() != "W"]
    return f"N{tokens[0][1:]} {' '.join([*nodes, *kept])}"


def adapt_schematic_cards(text: str) -> str | None:
    """``text`` with every ``M`` card rewritten as an OSDI ``N`` card, or
    ``None`` when it has no ``M`` card. No other line changes. Raises
    :class:`ValueError`, naming the line, for a card that cannot be adapted."""
    lines = text.splitlines(keepends=True)
    adapted = False
    for indexes, card in _logical_cards(lines):
        if card[0] not in "Mm":
            continue
        first, *continuations = indexes
        try:
            n_card = _n_card(card)
        except ValueError as exc:
            raise ValueError(f"line {first + 1}: {exc}") from exc
        original = lines[first]
        indent = original[: len(original) - len(original.lstrip())]
        newline = "\n" if original.endswith("\n") else ""
        lines[first] = f"{indent}{n_card}{newline}"
        for index in continuations:
            lines[index] = ""
        adapted = True
    return "".join(lines) if adapted else None


def _refuse_included_finfet_cards(text: str, path: str, seen: set[str]) -> None:
    """Only the DUT file itself is rewritten, so an ``M`` card carrying
    ``NFIN=`` in a file it ``.include``s (at any depth) would reach ngspice
    unadapted: refuse it here, naming the file."""
    for _, card in _logical_cards(text.splitlines()):
        match = INCLUDE_RE.match(card)
        if match is None:
            continue
        target = strip_quotes(match.group("target").strip())
        target = os.path.expanduser(os.path.expandvars(target))
        included = os.path.normpath(os.path.join(os.path.dirname(path), target))
        content = None if included in seen else read_text(included)
        if content is None:
            continue
        seen.add(included)
        for _, inner in _logical_cards(content.splitlines()):
            if inner[0] in "Mm" and any(
                token.lower().startswith("nfin=") for token in split_spice_tokens(inner)
            ):
                raise PexError(
                    f"cannot adapt the schematic netlist for ngspice's BSIM-CMG "
                    f"(OSDI) flow: {included} (`.include`d by {path}) holds an "
                    f"`M` card, and only the DUT file itself is rewritten: "
                    f"{inner!r}. Move the card into the DUT file, write it as "
                    "an `N` card, or use --flatten-schematic when the "
                    "definition is in the DUT file"
                )
        _refuse_included_finfet_cards(content, included, seen)


def schematic_adaptation(deck_name: str | None, netlist_path: str) -> str | None:
    """The adapted text of the schematic DUT at ``netlist_path``, or ``None``
    when the deck needs no adaptation or the file has no ``M`` card. Writes
    nothing (``klt pex --dry-run`` uses it for its refusals)."""
    if netlist_adaptation_for_deck(deck_name) is None:
        return None
    text = read_text(netlist_path)
    if text is None:
        return None
    path = os.path.abspath(netlist_path)
    _refuse_included_finfet_cards(text, path, {path})
    try:
        return adapt_schematic_cards(text)
    except ValueError as exc:
        raise PexError(
            f"cannot adapt the schematic netlist {netlist_path} for ngspice's "
            f"BSIM-CMG (OSDI) flow: {exc}"
        ) from exc


def adapted_schematic_netlist(
    deck_name: str | None, netlist_path: str, *, work_dir: str, skip: bool = False
) -> str:
    """The netlist the schematic leg's DUT `.include` should name:
    ``netlist_path`` itself, or an adapted copy under ``work_dir``. The
    caller's file is never modified. ``skip`` is for the modes that run no
    testbench leg."""
    adapted = None if skip else schematic_adaptation(deck_name, netlist_path)
    if adapted is None:
        return netlist_path
    adapted_path = os.path.join(work_dir, "dut.schematic-dut.asap7-osdi.spice")
    with open(adapted_path, "w", encoding="utf-8") as handle:
        handle.write(
            absolutize_includes(adapted, os.path.dirname(os.path.abspath(netlist_path)))
        )
    return adapted_path
