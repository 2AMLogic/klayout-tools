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
import tempfile
from dataclasses import dataclass
from typing import Any

from ._digest import content_hash_bytes
from .equiv_errors import EquivError
from .equiv_paths import option_file_name
from .request_paths import RequestPaths

#: The request field, and the key the report echoes the resolved path under.
FSM_ENCODING_FIELD = "fsm_encoding"

#: The one engine that reads the field.
FSM_ENCODING_ENGINE = "yosys-sequential"

_rpath = RequestPaths(EquivError)

#: ``<module> <signal>`` are RTLIL names, optionally escaped.
_FSM_LINE_RE = re.compile(r"^\.fsm\s+(\S+)\s+(\S+)$")
_MAP_LINE_RE = re.compile(r"^\.map\s+([01-]+)\s+([01-]+)$")


def yosys_signal_name(name: str) -> str:
    """Use the same RTLIL unescaping as Yosys's logs and JSON backend."""
    if len(name) > 1 and name.startswith("\\") and name[1] not in "$\\0123456789":
        return name[1:]
    return name


@dataclass(frozen=True)
class FsmEncoding:
    """One parsed map: an entry per ``.fsm`` line, each with its
    ``(gold pattern, gate pattern)`` recoding in file order."""

    entries: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...]
    """``((module, signal, ((gold, gate), ...)), ...)``."""

    @property
    def signals(self) -> tuple[str, ...]:
        return tuple(signal for _, signal, _ in self.entries)


@dataclass(frozen=True)
class FsmEncodingInput:
    """The original path and the bytes captured and parsed for this run."""

    path: str
    data: bytes
    encoding: FsmEncoding

    @property
    def digest(self) -> str:
        return content_hash_bytes(self.data)

    def stage(self, output_dir: str) -> str:
        """Keep a fresh snapshot beside the scripts that read it."""
        try:
            with tempfile.NamedTemporaryFile(
                dir=output_dir,
                prefix="equiv_seq_fsm_encoding-",
                suffix=".enc",
                delete=False,
            ) as snapshot:
                snapshot.write(self.data)
            return snapshot.name
        except OSError as exc:
            raise EquivError(
                f"could not stage request.{FSM_ENCODING_FIELD} '{self.path}': {exc}"
            ) from exc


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
    signals: set[str] = set()
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        where = f"request.{FSM_ENCODING_FIELD} line {number}"
        fsm, maps = _FSM_LINE_RE.match(line), _MAP_LINE_RE.match(line)
        if fsm:
            # equiv_make indexes its map by signal alone, even across modules.
            signal = yosys_signal_name(fsm.group(2))
            if signal in signals:
                raise EquivError(f"{where}: redefinition of signal {signal!r}")
            signals.add(signal)
            entries.append((fsm.group(1), signal, []))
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


def load_fsm_encoding(path: str) -> FsmEncodingInput:
    """Read the encoding file once and validate those exact bytes."""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
        text = data.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise EquivError(
            f"could not read request.{FSM_ENCODING_FIELD} '{path}': {exc}"
        ) from exc
    return FsmEncodingInput(path, data, parse_fsm_encoding(text))


def _equiv_make_options(
    blacklist_path: str | None = None,
    encfile: str | None = None,
) -> str:
    """The ``equiv_make`` options the ``"yosys-sequential"`` engine's script
    writers share: ``-blacklist`` (stage 1's cut-point refinement, issue
    #1353) and ``-encfile`` (the FSM encoding map, issue #10176). Empty for
    the request that has neither, so that script is unchanged. ``encfile``
    is the staged snapshot, ready for the Yosys script.

    Each file is spelled by :func:`~klayout_tools.equiv_paths.option_file_name`
    for a run started by ``engine_run_kwargs``: ``equiv_make`` opens its
    option files as written, quotes included (issue #10258)."""

    options = ""
    if blacklist_path:
        options += f" -blacklist {option_file_name(blacklist_path)}"
    if encfile:
        options += f" -encfile {option_file_name(encfile)}"
    return options


def resolve_fsm_encoding(
    request_doc: dict[str, Any], request_dir: str, engine: str
) -> FsmEncodingInput | None:
    """Capture ``request.fsm_encoding`` once, or return ``None`` when omitted.
    The path resolves like a side's ``liberty`` (relative to the request's own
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
    return load_fsm_encoding(path)
