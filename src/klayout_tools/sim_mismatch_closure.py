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

The flattened copy lives in a scratch directory. The closure walk records
the original target of each include and library reference in ngspice read
order. The gate pins retained references and relocates dependencies that
would otherwise load different files. Control-block ``source`` commands
keep their carrying-file pin. A file below the netlist that includes
``$NAME/...`` is followed as ngspice follows it (issue #10629), so what that
file includes is pinned to what the netlist loads; only the spliced files
count against the stager's caps.

A pin is a path on this host. A ``remote``/``batch`` job gets the gated copy,
and the stager ships only a pinned ``.include``/``.inc`` with nothing after its
target, so :func:`flatten` refuses every other pin in a copy that is going to be
uploaded, and every include of a spliced file named through a variable other
than ``$PDK_ROOT``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

from . import sim_staging
from ._spice_text import strip_spice_inline_comment
from .sim_include_env import engine_env
from .sim_include_reader import ClosureReader, closure_files
from .sim_mismatch_gate import GateError
from .sim_netlist_includes import (
    _NETLIST_INCLUDE_RE,
    _PDK_ROOT_VAR,
    _ClosureWalk,
    _Reference,
    _split_include_target,
)
from .sim_pdk_include_search import check_pdk_include_search

_MIB = 1024 * 1024

#: A ``+`` continuation of the previous card.
_CONTINUATION_RE = re.compile(r"^\s*\+")

#: Control commands that change where a later ``source`` searches.
_MOVES_RE = re.compile(r"(?:cd|chdir)(?:\s|$)|set\s+sourcepath\b")

#: An ngspice ``source <file>`` control command with one bare argument.
_SOURCE_RE = re.compile(r"^(?P<lead>\s*source\s+)(?P<target>[^\s\"']+)\s*$", re.I)


class _Budget:
    """The files and bytes spliced so far, against the stager's own caps: the
    gate scans the spliced text, so a gate that spliced part of a closure
    would report rows for that part alone. A file the walk only reads, to
    follow a reference a copy must pin, is not counted: ngspice reads it too,
    and an off-host stager bounds what it ships. ``offhost``: the flattened
    text is going to be uploaded."""

    files = 0
    bytes = 0

    def __init__(self, offhost: bool) -> None:
        self.offhost = offhost


def flatten(
    netlist_path: str,
    *,
    roots: Sequence[str] = (),
    offhost: bool = False,
    destination: str | None = None,
    pdk_root: str | None = None,
    deck_files: tuple[str | None, Sequence[Sequence[tuple[str, str]]]] = (None, ()),
) -> tuple[str, list[str]]:
    """``(text, files)``: ``netlist_path`` as the gate reads it, and the
    files that text came from -- the netlist first, then each spliced file
    in first-visit order.

    ``roots`` are the executing host's own directories
    (:func:`klayout_tools.sim_staging.host_resolved_roots`). ``offhost``
    says the text is going to be uploaded. ``pdk_root`` is the corner's
    ``$PDK_ROOT``: a file below the netlist that includes ``$NAME/...``
    is followed as ngspice follows it, with the corner's environment, so a
    reference that file carries is pinned to the file the netlist loads.
    Raises :class:`~klayout_tools.sim_mismatch_gate.GateError` for a closure
    past the stager's file or byte cap, counted over the spliced files, and,
    with ``offhost``, for a pinned reference the stager cannot ship and for
    an include of a spliced file named through a variable other than
    ``$PDK_ROOT``, each naming its file and line.

    ``deck_files`` is ``(models.param_file, each corner deck's (library,
    section) cards)``: what the deck reads besides the netlist, which a
    control-block ``source`` also searches.
    """
    files: list[str] = []
    budget = _Budget(offhost)
    client_root = sim_staging.client_pdk_root()
    owned_roots = (*roots, client_root)
    if destination is not None:
        check_pdk_include_search(netlist_path, roots, client_root)

    def worker_owned(path: str) -> bool:
        return any(root and sim_staging._is_under(path, root) for root in owned_roots)

    # The runner's environment is not this host's: an off-host copy names no
    # file through a variable of this host (_refuse_host_variable).
    walk = _ClosureWalk(
        netlist_path, skip=worker_owned, env=None if offhost else engine_env(pdk_root)
    )
    libs = walk.read(netlist_path, _read(netlist_path), strict=destination is not None)
    walk.resolve_libs(libs, strict=destination is not None)
    placed = walk.write_dependencies(*os.path.split(destination)) if destination else {}
    # A control block runs once ngspice has read the whole netlist, so its
    # `source` cards are searched from every directory the walk visited.
    walk.search.error = GateError
    text = _flatten_file(
        netlist_path,
        walk,
        placed,
        frozenset(),
        budget,
        files,
        _SourceReader(walk, deck_files),
    )
    return text, files


class _SourceReader(ClosureReader):
    """The search a control-block ``source`` runs with, and what could make
    ngspice load another file than the netlist's own reads find."""

    def __init__(
        self,
        walk: _ClosureWalk,
        deck_files: tuple[str | None, Sequence[Sequence[tuple[str, str]]]],
    ) -> None:
        super().__init__(GateError, strict=True, search=walk.search)
        self.moved = False  # a command may have changed the execution context
        self._netlist = walk.netlist_path
        self._deck_files = deck_files
        self._searches: list[ClosureReader] | None = None

    def check_source(self, target: str, directory: str, candidate: str | None) -> None:
        """Refuse to pin the relative ``source <target>`` to ``candidate``
        unless that is the file ngspice loads when the command runs."""
        if os.path.isabs(target):
            return
        if self.moved:
            raise GateError(
                f"control-block `source {target}` follows a command that may "
                "change where ngspice searches (`cd`, `sourcepath` or an earlier "
                "`source`), so monte_carlo.instances cannot tell which file the "
                "gated copy should load: name it by an absolute path"
            )
        if candidate is None:
            return  # left as written
        for reader in self._deck_searches(target):
            other = reader.include(target, directory)
            if (
                other is None
                or not os.path.isfile(other)
                or not os.path.samefile(other, candidate)
            ):
                raise GateError(
                    f"control-block `source {target}` may load '{other}', found "
                    "through what models.param_file or models.lib reads, rather "
                    f"than '{candidate}': name it by an absolute path"
                )

    def _deck_searches(self, target: str) -> list[ClosureReader]:
        """The search each whole generated deck ends with."""
        if self._searches is None:
            param_file, decks = self._deck_files
            found: list[ClosureReader] = []
            named = [deck for deck in decks if deck]
            for sections in named or ([()] if param_file else []):
                closure = closure_files(
                    self._netlist,
                    leading=[param_file] if param_file else [],
                    sections=sections,
                    whole_deck=True,
                )
                if not closure.complete or closure.search is None:
                    raise GateError(
                        f"control-block `source {target}`: cannot read every "
                        "file the deck reads through models.param_file, "
                        "models.lib and the netlist, so its search is unknown: "
                        "name it by an absolute path"
                    )
                closure.search.library = None
                found.append(
                    ClosureReader(GateError, strict=True, search=closure.search)
                )
            self._searches = found
        return self._searches


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="surrogateescape") as handle:
        return handle.read()


def _splice_target(line: str, ref: _Reference | None, walk: _ClosureWalk) -> str | None:
    if ref is None or "$" in ref.spelling or not _NETLIST_INCLUDE_RE.match(line):
        return None
    return ref.hit if os.path.realpath(ref.hit) in walk.sources else None


def _flatten_file(
    path: str,
    walk: _ClosureWalk,
    placed: dict[str, str],
    active: frozenset[str],
    budget: _Budget,
    files: list[str],
    reader: _SourceReader,
) -> str:
    if path not in files:
        files.append(path)
    real = os.path.realpath(path)
    directory = os.path.dirname(path)
    out: list[str] = []
    in_subckt = 0
    in_control = False
    source = walk.sources[real]
    refs = {ref.card_index: ref for ref in source.refs}
    lines = source.lines
    index = 0
    while index < len(lines):
        line = lines[index]
        low = line.strip().lower()
        if low.startswith(".control"):
            in_control = True
        elif low.startswith(".endc"):
            in_control = False
        elif in_control and _MOVES_RE.match(low):
            reader.moved = True
        elif low.startswith(".subckt"):
            in_subckt += 1
        elif low.startswith(".ends"):
            in_subckt = max(0, in_subckt - 1)
        ref = refs.get(index)
        target = None if in_control or in_subckt else _splice_target(line, ref, walk)
        if target is None or os.path.realpath(target) in active | {real}:
            end = _card_end(lines, index)
            out.extend(
                _kept_card(
                    lines[index:end],
                    walk,
                    placed,
                    path,
                    directory,
                    index + 1,
                    in_control,
                    ref,
                    reader,
                    budget,
                )
            )
            index = end
            continue
        index += 1
        _charge(target, budget)
        out.extend(
            _flatten_file(
                target, walk, placed, active | {real}, budget, files, reader
            ).split("\n")
        )
    return "\n".join(out)


def _kept_card(
    card: list[str],
    walk: _ClosureWalk,
    placed: dict[str, str],
    path: str,
    directory: str,
    number: int,
    in_control: bool,
    ref: _Reference | None,
    reader: _SourceReader,
    budget: _Budget,
) -> list[str]:
    """A card kept as written in the gated copy (it starts at line ``number``
    of ``path``), its references pinned."""
    pinned = pin_file_references(
        card, directory, in_control=in_control, ref=ref, placed=placed, reader=reader
    )
    if budget.offhost and path != walk.netlist_path:
        _refuse_host_variable(path, number, card[0])
    if budget.offhost and pinned != card and not _stager_ships(pinned):
        raise GateError(_unshippable(path, number, card))
    return pinned


def _stager_ships(card: Sequence[str]) -> bool:
    """The off-host gate accepts a simple pinned include directive."""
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


def _refuse_host_variable(path: str, number: int, line: str) -> None:
    """Refuse, in a copy that is going to be uploaded, an include of a file
    below the netlist whose target names a variable other than ``$PDK_ROOT``.
    In the netlist as written the stager refuses such a card and the runner
    would expand it (``_DirectiveRewriter._include_spelling``). Spliced into
    the gated copy it sits in the top-level file, where the stager would
    expand it with this host's variable and ship whatever it names."""
    match = _NETLIST_INCLUDE_RE.match(line)
    if match is None:
        return
    _, target = _split_include_target(match)
    if "$" not in target or _PDK_ROOT_VAR.search(target):
        return
    raise GateError(
        f"netlist '{path}' line {number}: `{line.strip()}` names a file "
        "through an environment variable that the executing host expands. "
        "monte_carlo.instances splices this file into the gated copy, where "
        "the submitting host would resolve it instead and the job could load "
        "another file. Name the file by its path, or run with --backend local"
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


def pin_file_references(
    card: list[str],
    directory: str,
    *,
    in_control: bool,
    ref: _Reference | None,
    placed: dict[str, str],
    reader: _SourceReader,
) -> list[str]:
    """``card`` (one line, or a ``.lib`` line with its ``+`` continuations)
    with its resolved target pinned for a gate running outside the source tree.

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
      an include (issue #10657): from the directories it read first, in order,
      then beside the carrying file. Only a single bare argument whose
      pinned path has no whitespace is rewritten: ngspice-46 does not read a
      quoted ``source`` path, so a path with whitespace cannot be written.
    - ``osdi``/``pre_osdi <file>`` and ``load <rawfile>`` inside ``.control``,
      and the ``file=``/``input_file=`` parameters of XSPICE models
      (``filesource``, ``d_source``, ``table2D``/``table3D``): left as written.
      ngspice looks these up in the working directory (``osdi``, ``pre_osdi``
      and the XSPICE models also in the deck's directory), never beside the
      carrying file, so moving the text does not change what they name.
    - ``PWL file=...``: ngspice-46 has no such form (a parse error either way).

    A target that names an environment variable, starts with ``~`` or names
    no file ngspice finds is left as written: the executing host resolves it,
    or the engine reports it as it would have without a gate. A ``source``
    search this host cannot reproduce is a :class:`GateError`. A target under
    ``models.pdk_root`` or this host's ``$PDK_ROOT`` is absolute already, or,
    written relative, is pinned like any other (off-host, such a ``.lib`` or
    ``source`` is refused with the rest: write the absolute path).
    """
    if ref is not None and (
        _NETLIST_INCLUDE_RE.match(card[0]) or not any(c.isspace() for c in ref.hit)
    ):
        pinned = card.copy()
        pinned[ref.index - ref.card_index] = ref.relocated(placed)
        return pinned
    if in_control:
        return [_pin_source(card[0], directory, reader), *card[1:]]
    return card


def _pin_source(line: str, directory: str, reader: _SourceReader) -> str:
    match = _SOURCE_RE.match(strip_spice_inline_comment(line))
    if match is None:
        return line
    pinned = _pinned(match.group("target"), directory, reader)
    reader.moved = True  # the script it runs may move the search
    if pinned is None:
        return line
    start = match.start("target")
    return line[:start] + pinned + line[match.end("target") :]


def _pinned(raw: str, directory: str, reader: _SourceReader) -> str | None:
    """``raw`` (a target as written, maybe quoted) as the absolute path of the
    file ngspice loads for it, quoted the same way; ``None`` to leave it. A
    path with whitespace is left: ngspice-46 reads neither a ``.lib`` nor a
    ``source`` path containing whitespace, quoted or not, so no pin of one
    would be read (a ``.lib`` in such a directory fails ungated too)."""
    quote = raw[0] if raw[0] in "\"'" else ""
    target = raw[1:-1] if quote else raw
    if not target or "$" in target or target.startswith("~"):
        return None
    candidate = reader.include(target, directory)
    if candidate is not None and not os.path.isfile(candidate):
        candidate = None
    reader.check_source(target, directory, candidate)
    if candidate is None:
        return None
    if any(ch.isspace() for ch in candidate):
        return None
    return f"{quote}{candidate}{quote}"


def _charge(path: str, budget: _Budget) -> None:
    size = os.path.getsize(path)
    limit = sim_staging.MAX_STAGED_INCLUDES
    if budget.files >= limit:
        raise GateError(
            f"netlist include closure exceeds {limit} files (at '{path}') -- "
            "monte_carlo.instances splices every top-level design-owned "
            "include into the gated copy; reference a library tree that "
            "already exists on the executing host under the PDK root or "
            "through an environment variable (e.g. `$PDK_ROOT/...`) so it "
            "is not spliced"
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
