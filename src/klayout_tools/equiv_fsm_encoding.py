"""``request.fsm_encoding`` of ``klt equiv``'s ``"yosys-sequential"`` engine
(issue #10176): the FSM encoding map a synthesis step records when it
re-encodes a state machine.

``synth`` re-encodes every state machine Yosys detects (``fsm_recode``,
``auto`` to one-hot), so the netlist's state register has another width and
another code than the RTL's, and the engine's name-based register
correspondence cannot form. ``synth -encfile`` (``klt synthesize`` passes it
always) writes the recoding as Yosys's own ``.fsm``/``.map`` text::

    .fsm seqdet state
    .map 00 --1
    .map 10 -1-
    .map 01 1--

and ``equiv_make -encfile`` consumes the same file, decoding the gate's
state register back onto the gold's code. This module resolves and validates
the request field; :mod:`klayout_tools.equiv_fsm_reset` proves the reset
base case on top of it. The file format is Yosys's, not klt's: see
``yosys -h fsm_recode``.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from typing import Any

from .equiv_errors import EquivError
from .request_paths import RequestPaths

#: The request field, and the key the report echoes the resolved path under.
FSM_ENCODING_FIELD = "fsm_encoding"

#: The one engine that reads the field.
FSM_ENCODING_ENGINE = "yosys-sequential"

_rpath = RequestPaths(EquivError)

#: ``<module> <signal>`` are RTLIL names without their leading backslash: any
#: run of non-blanks (``g[0].state``, the escaped ``fsm-reg``).
_FSM_LINE_RE = re.compile(r"^\.fsm\s+(\S+)\s+(\S+)$")
_MAP_LINE_RE = re.compile(r"^\.map\s+([01-]+)\s+([01-]+)$")

#: Characters that make Yosys split or cut a script argument. It reads no
#: quoting for ``-encfile`` (the quotes become part of the file name).
_UNSAFE_PATH_RE = re.compile(r"[\s\"';#]")

#: The name an unsafe map path is staged under, beside the engine's scripts.
STAGED_ENCODING = "equiv_seq_fsm_encoding.enc"


@dataclass(frozen=True)
class FsmEncoding:
    """One parsed map: an entry per ``.fsm`` line, each with its
    ``(gold pattern, gate pattern)`` recoding in file order."""

    entries: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...]
    """``((module, signal, ((gold, gate), ...)), ...)``."""

    @property
    def signals(self) -> tuple[str, ...]:
        return tuple(signal for _, signal, _ in self.entries)


def _entry(
    module: str, signal: str, maps: list[tuple[str, str]]
) -> tuple[str, str, tuple[tuple[str, str], ...]]:
    """One validated ``.fsm`` entry: it has at least one ``.map`` line, and
    every gold pattern on it has one width, as has every gate pattern --
    Yosys aborts a proof on a pattern that does not fit the register."""

    if not maps:
        raise EquivError(
            f"request.{FSM_ENCODING_FIELD}: state machine '{signal}' has no .map line"
        )
    for side, label in ((0, "gold"), (1, "gate")):
        widths = {len(pattern[side]) for pattern in maps}
        if len(widths) != 1:
            raise EquivError(
                f"request.{FSM_ENCODING_FIELD}: state machine '{signal}' mixes "
                f"{label} pattern widths ({', '.join(str(w) for w in sorted(widths))})"
            )
    return module, signal, tuple(maps)


def parse_fsm_encoding(text: str) -> FsmEncoding:
    """Validate an encoding file's text (issue #10176), raising
    :class:`EquivError` naming the defect: Yosys itself aborts a proof on a
    malformed line or a pattern of the wrong width, and a file naming no
    state machine would prove nothing while appearing to.

    Blank lines and ``#`` comments are skipped, as Yosys does. A ``.map``
    line belongs to the ``.fsm`` line before it; within one entry every gold
    pattern has one width and every gate pattern another.
    """
    entries: list[tuple[str, str, list[tuple[str, str]]]] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        where = f"request.{FSM_ENCODING_FIELD} line {number}"
        fsm, maps = _FSM_LINE_RE.match(line), _MAP_LINE_RE.match(line)
        if fsm:
            entries.append((fsm.group(1), fsm.group(2), []))
        elif maps and entries:
            entries[-1][2].append((maps.group(1), maps.group(2)))
        elif maps:
            raise EquivError(f"{where}: a .map line before any .fsm line")
        else:
            raise EquivError(
                f"{where}: expected '.fsm <module> <signal>' or "
                f"'.map <gold bits> <gate bits>', got {line!r}"
            )
    if not entries:
        raise EquivError(f"request.{FSM_ENCODING_FIELD} names no state machine")
    return FsmEncoding(tuple(_entry(*entry) for entry in entries))


def load_fsm_encoding(path: str) -> FsmEncoding:
    """Read and validate the encoding file at ``path``."""
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise EquivError(
            f"could not read request.{FSM_ENCODING_FIELD} '{path}': {exc}"
        ) from exc
    return parse_fsm_encoding(text)


def script_safe_encoding(path: str, staging_dir: str | None) -> str:
    """``path`` as one Yosys script argument: itself when it already is one,
    else a copy of the map under :data:`STAGED_ENCODING` in ``staging_dir``."""

    if staging_dir is None or not _UNSAFE_PATH_RE.search(path):
        return path
    staged = os.path.join(staging_dir, STAGED_ENCODING)
    try:
        shutil.copyfile(path, staged)
    except OSError as exc:
        raise EquivError(
            f"could not stage request.{FSM_ENCODING_FIELD} '{path}': {exc}"
        ) from exc
    return staged


def _equiv_make_options(
    blacklist_path: str | None = None,
    encfile: str | None = None,
    staging_dir: str | None = None,
) -> str:
    """The ``equiv_make`` options the ``"yosys-sequential"`` engine's script
    writers share: ``-blacklist`` (stage 1's cut-point refinement, issue
    #1353) and ``-encfile`` (the FSM encoding map, issue #10176). Empty for
    the request that has neither, so that script is unchanged. A map whose
    path Yosys would split is staged under ``staging_dir`` first."""

    options = ""
    if blacklist_path:
        options += f" -blacklist {blacklist_path}"
    if encfile:
        options += f" -encfile {script_safe_encoding(encfile, staging_dir)}"
    return options


def resolve_fsm_encoding(
    request_doc: dict[str, Any], request_dir: str, engine: str
) -> str | None:
    """``request.fsm_encoding`` as an absolute path (issue #10176), or
    ``None`` when the request omits it -- the pre-#10176 request, byte for
    byte. Resolved like a side's ``liberty`` (relative to the request's own
    directory; ``~`` and ``$VAR`` expanded) and validated up front by
    :func:`load_fsm_encoding`, so a malformed map is a request error naming
    the line, not a Yosys abort inside stage 1.

    Like ``induction_depth``, the field is ignored (no effect) for the
    ``"yosys"`` engine: a combinational proof has no state register to decode.
    """
    value = request_doc.get(FSM_ENCODING_FIELD)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise EquivError(
            f"request.{FSM_ENCODING_FIELD} must be a non-empty string path when given"
        )
    if engine != FSM_ENCODING_ENGINE:
        return None
    path = os.path.abspath(_rpath(value, request_dir, f"request.{FSM_ENCODING_FIELD}"))
    if not os.path.isfile(path):
        raise EquivError(f"request.{FSM_ENCODING_FIELD} not found: {value}")
    load_fsm_encoding(path)
    return path
