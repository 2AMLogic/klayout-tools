"""The per-instance mismatch gate's view of a netlist's include closure
(issue #10175).

``monte_carlo.instances`` (issue #2995) selects top-level ``X`` instances, so
that a Monte Carlo spread can be attributed to one device group. A circuit
body that follows ``docs/cli/sim.md``'s "a circuit body, not a full deck"
convention keeps its DUT in a separate file and ``.include``s it, and ngspice
reads that include as plain textual inclusion: the DUT's devices *are*
top-level instances of the circuit. Reading the body file alone, the gate
saw none of them -- a request naming the DUT's devices was refused with a
glob that "matches no top-level X instance".

:func:`flatten` gives the gate the text ngspice reads. Every ``.include``/
``.inc`` that sits outside ``.subckt`` and ``.control`` blocks and names a
file this host can read is replaced, in place, by the target's own flattened
text, recursively. What stays a directive:

- an include inside a ``.subckt`` body or a ``.control`` block -- its content
  belongs to that scope, and no instance in it is top-level;
- an include the *executing host* resolves for itself (an environment
  variable, a path under the forwarded ``models.pdk_root``, or an absolute
  path under this host's ``$PDK_ROOT``) -- the same classification
  :mod:`klayout_tools.sim_staging` makes, so a PDK model library is never
  spliced into the design's netlist;
- a target that resolves to no readable file -- the engine reports it, as it
  would have without a gate;
- a file already being flattened (an include cycle).

The instance scan that follows (:func:`klayout_tools.sim_mismatch_gate.gate_netlist`)
then needs no knowledge of files: it walks one text, and its ``.subckt``
tracking spans the spliced content exactly as ngspice's does.

A file reference that is kept cannot stay relative. The flattened text is
written to a gated copy in a temporary directory, and ngspice looks a relative
reference up in the working directory, then the deck's directory, then the
directories of the files that include the carrying file, and only then beside
the carrying file itself (measured on ngspice 46 and 47). Left relative in the
copy, a spliced fragment's reference would name nothing (``Could not find
library file``) or a same-named file elsewhere. Each kept reference whose file
exists beside the file that carries it is therefore pinned to that file's
absolute path. ``klt sim`` runs ngspice in the corner directory, which holds
only files klt generates, so the pin names the file ngspice would have found
for that line before the splice (in an ungated run, a same-named file elsewhere
in the lookup order can win: issue #10229). Which file-naming forms are pinned,
and which are left as written, is enumerated at :func:`pin_file_references`.

A pin is a path on this host. A ``remote``/``batch`` job gets the gated copy,
and the stager ships only a pinned ``.include``/``.inc`` with nothing after its
target, so :func:`flatten` refuses every other pin in a copy that is going to be
uploaded.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

from . import sim_staging
from ._spice_text import strip_spice_inline_comment
from .sim_mismatch_gate import GateError
from .sim_netlist_includes import (
    _NETLIST_INCLUDE_RE,
    _split_include_target,
    absolutize_relative_include,
)

_MIB = 1024 * 1024

#: One argument of a directive: quoted with either quote, or bare.
_TOKEN_RE = re.compile(r"\"[^\"]*\"|'[^']*'|[^\s\"']+")

#: A ``+`` continuation of the previous card.
_CONTINUATION_RE = re.compile(r"^\s*\+")

#: An ngspice ``source <file>`` control command with one bare argument.
_SOURCE_RE = re.compile(r"^(?P<lead>\s*source\s+)(?P<target>[^\s\"']+)\s*$", re.I)


class _Budget:
    """The files and bytes flattened so far, against the stager's own caps:
    what the gate reads is bounded by what an off-host job may ship.
    ``offhost``: the flattened text is going to be uploaded."""

    files = 0
    bytes = 0

    def __init__(self, offhost: bool) -> None:
        self.offhost = offhost


def flatten(
    netlist_path: str, *, roots: Sequence[str] = (), offhost: bool = False
) -> tuple[str, list[str]]:
    """``(text, files)``: ``netlist_path`` as the gate reads it, and the
    files that text came from -- the netlist first, then each spliced file
    in first-visit order.

    ``roots`` are the executing host's own directories
    (:func:`klayout_tools.sim_staging.host_resolved_roots`). ``offhost``
    says the text is going to be uploaded. Raises
    :class:`~klayout_tools.sim_mismatch_gate.GateError` for a closure past
    the stager's file or byte cap (a gate that read part of a closure would
    report rows for that part while the rest of the design stayed
    randomised), and, with ``offhost``, for a pinned reference the stager
    cannot ship, naming its file and line.
    """
    files: list[str] = []
    budget = _Budget(offhost)
    text = _flatten_file(netlist_path, tuple(roots), frozenset(), budget, files)
    return text, files


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="surrogateescape") as handle:
        return handle.read()


def _splice_target(line: str, *, origin: str, roots: Sequence[str]) -> str | None:
    """The absolute path an ``.include``/``.inc`` line on ``origin`` names and
    this host may read, or ``None`` for any other line, a directive the
    executing host resolves, or a target that is not a readable file."""
    match = _NETLIST_INCLUDE_RE.match(line)
    if match is None:
        return None
    _quote, target = _split_include_target(match)
    resolved = sim_staging.resolve_include_target(target, origin=origin, roots=roots)
    if resolved is None or not os.path.isfile(resolved):
        return None
    pdk_root = sim_staging.client_pdk_root()
    if pdk_root is not None and sim_staging._is_under(resolved, pdk_root):
        return None
    return resolved


def _flatten_file(
    path: str,
    roots: Sequence[str],
    active: frozenset[str],
    budget: _Budget,
    files: list[str],
) -> str:
    if path not in files:
        files.append(path)
    real = os.path.realpath(path)
    # Where this file's own relative includes resolve (the stager's rule).
    base = os.path.dirname(os.path.abspath(path))
    out: list[str] = []
    in_subckt = 0
    in_control = False
    lines = _read(path).split("\n")
    index = 0
    while index < len(lines):
        line = lines[index]
        low = line.strip().lower()
        if low.startswith(".control"):
            in_control = True
        elif low.startswith(".endc"):
            in_control = False
        elif low.startswith(".subckt"):
            in_subckt += 1
        elif low.startswith(".ends"):
            in_subckt = max(0, in_subckt - 1)
        target = (
            None
            if in_control or in_subckt
            else _splice_target(line, origin=path, roots=roots)
        )
        if target is None or os.path.realpath(target) in active:
            end = _card_end(lines, index)
            card = lines[index:end]
            pinned = pin_file_references(card, base, in_control=in_control)
            if budget.offhost and pinned != card and not _stager_ships(pinned):
                raise GateError(_unshippable(path, index + 1, card))
            out.extend(pinned)
            index = end
            continue
        index += 1
        _charge(target, budget)
        out.extend(
            _flatten_file(target, roots, active | {real}, budget, files).split("\n")
        )
    return "\n".join(out)


def _stager_ships(card: Sequence[str]) -> bool:
    """Whether the off-host stager uploads the target of this pinned card: an
    ``.include``/``.inc`` with nothing after the target. It reads a trailing
    ``$`` comment as part of an environment-variable target and passes the line
    through. Its ``.lib`` handling ships no file, and it does not read
    ``source`` at all."""
    match = _NETLIST_INCLUDE_RE.match(card[0])
    return match is not None and not match.group("tail").strip()


def _unshippable(path: str, number: int, card: Sequence[str]) -> str:
    written = " ".join(line.strip() for line in card)
    return (
        f"netlist '{path}' line {number}: `{written}` names a file on this host "
        "that an off-host job would not receive -- monte_carlo.instances uploads "
        "a gated copy of the netlist, which can only name that file by this "
        "host's absolute path. `.include` the cards with nothing after the "
        "target (klt splices or ships it), name a PDK library by its absolute "
        "path under `$PDK_ROOT` on a one-line `.lib` with no comment, or run "
        "with --backend local"
    )


def _card_end(lines: Sequence[str], index: int) -> int:
    """One past the last line of the card starting at ``index``: a ``.lib``
    card takes its ``+`` continuation lines with it (ngspice joins them before
    it reads ``.lib``, measured on ngspice-46), any other line stands alone."""
    end = index + 1
    if sim_staging._LIB_RE.match(lines[index]) is None:
        return end
    while end < len(lines) and _CONTINUATION_RE.match(lines[end]):
        end += 1
    return end


def pin_file_references(card: list[str], base: str, *, in_control: bool) -> list[str]:
    """``card`` (one line, or a ``.lib`` line with its ``+`` continuations)
    with each relative file reference that names a file beside its carrying
    file (``base``) pinned to that file's absolute path.

    Every netlist form that names a file, and what the gated copy does with it
    (resolution measured on ngspice 46 with the reference in an included
    fragment, then with the fragment's text moved into a file elsewhere):

    - ``.include``/``.inc <file>``: pinned. A ``+`` continuation of either is
      not a form ngspice reads (``.include filename missing``).
    - ``.lib <file> <section>``: pinned, with the file on the ``.lib`` line or
      on a ``+`` continuation, quoted or bare, in any case, with or without a
      trailing ``;``/``$`` comment. The two-argument shape is the stager's own
      test (``sim_staging._Stager._parse_lib``, ``sim_deck_expand``). A path
      containing whitespace is left as written: ngspice-46 cannot read one,
      before or after the splice.
    - ``.lib <section>`` and ``.endl``: a section definition names no file, so
      it is left as written.
    - ``source <file>`` inside ``.control``: pinned. ngspice resolves it like
      an include, beside the carrying file. Only a single bare argument whose
      pinned path has no whitespace is rewritten: ngspice-46 does not read a
      quoted ``source`` path, so a path with whitespace cannot be written.
    - ``osdi``/``pre_osdi <file>`` and ``load <rawfile>`` inside ``.control``,
      and the ``file=``/``input_file=`` parameters of XSPICE models
      (``filesource``, ``d_source``, ``table2D``/``table3D``): left as written.
      ngspice looks these up in the working directory (``osdi``, ``pre_osdi``
      and the XSPICE models also in the deck's directory), never beside the
      carrying file, so moving the text does not change what they name.
    - ``PWL file=...``: ngspice-46 has no such form (a parse error either way).

    A target that is absolute, names an environment variable, starts with
    ``~`` or has no file beside the carrying file is left as written: the
    executing host resolves it, or the engine reports it as it would have
    without a gate. A target under ``models.pdk_root`` or this host's
    ``$PDK_ROOT`` is absolute already, or, written relative, is pinned like
    any other (off-host, such a ``.lib`` or ``source`` is refused with the
    rest: write the absolute path).
    """
    head = absolutize_relative_include(card[0], base)
    if in_control:
        head = _pin_source(head, base)
    if sim_staging._LIB_RE.match(head) is not None:
        return _pin_lib([head, *card[1:]], base)
    return [head, *card[1:]]


def _pin_lib(card: list[str], base: str) -> list[str]:
    """The ``.lib`` card with a two-argument form's file pinned; a section
    definition, or any other argument count, unchanged."""
    spans: list[tuple[int, int, int]] = []
    for row, line in enumerate(card):
        code = strip_spice_inline_comment(line)
        if row == 0:
            start = len(code) - len(code.lstrip()) + len(".lib")
        else:
            start = code.index("+") + 1
        spans.extend((row, m.start(), m.end()) for m in _TOKEN_RE.finditer(code, start))
    if len(spans) != 2:
        return card
    row, start, end = spans[0]
    pinned = _pinned(card[row][start:end], base)
    if pinned is None:
        return card
    out = list(card)
    out[row] = card[row][:start] + pinned + card[row][end:]
    return out


def _pin_source(line: str, base: str) -> str:
    match = _SOURCE_RE.match(strip_spice_inline_comment(line))
    if match is None:
        return line
    pinned = _pinned(match.group("target"), base)
    if pinned is None:
        return line
    start = match.start("target")
    return line[:start] + pinned + line[match.end("target") :]


def _pinned(raw: str, base: str) -> str | None:
    """``raw`` (a target as written, maybe quoted) as the absolute path of the
    file beside ``base``, quoted the same way; ``None`` to leave it. A path
    with whitespace is left: ngspice-46 reads neither a ``.lib`` nor a
    ``source`` path containing whitespace, quoted or not, so no pin of one
    would be read (a ``.lib`` in such a directory fails ungated too)."""
    quote = raw[0] if raw[0] in "\"'" else ""
    target = raw[1:-1] if quote else raw
    if not target or "$" in target or target.startswith("~"):
        return None
    if os.path.isabs(target):
        return None
    candidate = os.path.join(base, target)
    if not os.path.isfile(candidate) or any(ch.isspace() for ch in candidate):
        return None
    return f"{quote}{candidate}{quote}"


def _charge(path: str, budget: _Budget) -> None:
    size = os.path.getsize(path)
    limit = sim_staging.MAX_STAGED_INCLUDES
    if budget.files >= limit:
        raise GateError(
            f"netlist include closure exceeds {limit} files (at '{path}') -- "
            "monte_carlo.instances reads every top-level design-owned "
            "include; reference a library tree that already exists on the "
            "executing host under the PDK root or through an environment "
            "variable (e.g. `$PDK_ROOT/...`) so it is not read"
        )
    limit = sim_staging.MAX_STAGED_BYTES
    if budget.bytes + size > limit:
        raise GateError(
            f"netlist include closure exceeds {limit // _MIB} MiB (at '{path}') "
            "-- same remedy as the file-count cap: keep a host-resident "
            "library tree under the PDK root or behind an environment "
            "variable instead of including it per design"
        )
    budget.files += 1
    budget.bytes += size
