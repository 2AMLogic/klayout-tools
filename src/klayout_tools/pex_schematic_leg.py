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
from typing import Any

from . import env_provenance
from ._provenance import content_hash
from ._spice_text import strip_spice_inline_comment
from ._spice_tokens import spice_nodes, split_spice_tokens
from ._text import read_text
from .pex_asap7 import netlist_adaptation_for_deck
from .pex_errors import PexError
from .spice_flatten import SpiceFlattenError, flatten_spice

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


#: File name of the flattened schematic DUT ``--flatten-schematic`` writes
#: under the run's artifact root (issue #2889).
FLATTENED_SCHEMATIC_NAME = "schematic-dut.flat.spice"


def flatten_schematic_dut(
    reference_netlist_path: str,
    *,
    work_dir: str,
    top: str,
    repo_root: str | None,
    wrap_pins: Sequence[str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Flatten the schematic DUT ``reference_netlist_path`` to PDK leaf
    devices (issue #2889, ``klt pex --flatten-schematic``) and write it to
    ``<work_dir>/schematic-dut.flat.spice``.

    Returns ``(flattened path, schematic_flatten report block)``. Every
    locally defined subcircuit is inlined; ``top`` (the cell `klt extract`
    wrapped its output in) is always kept as a `.subckt` definition so the
    testbench's own `X...` line still binds. `X` targets with no local
    definition are PDK leaf devices -- SPICE text alone cannot tell them
    from a missing user subcircuit -- and are listed as
    ``external_subckts`` for the caller to audit. See
    :mod:`klayout_tools.spice_flatten` for the full rule set.

    A flattener failure (cycle, `X`-call pin-count mismatch, a card it
    cannot rename safely, unbalanced `.subckt`/`.ends`) is a
    :class:`PexError` with ``code="schematic_flatten_<reason>"`` -- never a
    partially flattened netlist.

    A *fragment* DUT (no ``.subckt <top>``) is wrapped in one whose pins are
    ``wrap_pins`` -- the extracted netlist's own header order (issue #4625);
    ``schematic_flatten["wrapper"]`` then lists those pins (else ``None``).
    """
    text = read_text(reference_netlist_path)
    if text is None:
        raise PexError(
            "--flatten-schematic: schematic DUT could not be read: "
            f"{reference_netlist_path}",
            code="schematic_flatten_malformed",
        )
    try:
        result = flatten_spice(
            text,
            top=top,
            wrap_pins=wrap_pins,
            banner=(
                "flattened by klt pex --flatten-schematic from "
                f"{os.path.basename(reference_netlist_path)} (issue #2889)"
            ),
        )
    except SpiceFlattenError as exc:
        raise PexError(
            "--flatten-schematic: cannot flatten schematic DUT "
            f"{reference_netlist_path}: {exc}",
            code=f"schematic_flatten_{exc.code}",
        ) from exc

    flat_path = os.path.join(work_dir, FLATTENED_SCHEMATIC_NAME)
    with open(flat_path, "w", encoding="utf-8") as handle:
        handle.write(
            absolutize_includes(
                result.text, os.path.dirname(os.path.abspath(reference_netlist_path))
            )
        )
    return flat_path, {
        "netlist": env_provenance.repo_relative_path(
            flat_path or None, repo_root=repo_root
        ),
        "netlist_sha256": content_hash(flat_path),
        "subckts": result.roots,
        "inlined_instances": result.inlined_instances,
        "inlined_subckts": result.inlined_subckts,
        "external_subckts": result.external_subckts,
        "already_flat": result.inlined_instances == 0,
        "wrapper": (
            {"synthesized": True, "pins": result.wrapper_pins}
            if result.wrapper_pins is not None
            else None
        ),
    }
