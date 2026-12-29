"""The ngspice init settings two ``klt sim-replay`` reports drew under (#11959).

Equal seeds are equal draws only under equal ngspice init settings. A
compatibility mode changes the draws an unchanged seed produces: on ngspice
47, two seeded sky130 ``tt_mm`` devices read ``Id`` of 3.994e-05 and 4.092e-05
A with no init file and 4.030e-05 and 4.224e-05 A under ``set
ngbehavior=hsa``, while the nominal ``tt`` section agreed -- and the
per-sample seeds a report echoes are identical either way. So a replay pairs
samples by seed only when both reports drew under the same settings.

:func:`settings` reads a report's ``environment.ngspice_init`` -- the
``observed`` worker block of a corner-mode ``batch`` report when it has one
-- as one of four kinds, comparing the physical lines of the file ngspice
read. A leading ``set num_threads=N`` line may be klt's own pin
(:func:`~klayout_tools.sim_spiceinit.with_thread_pin`), which follows the
host's load, not the request, and the thread count does not change draws. It
is set aside only when nothing after it could read the value: an init that
branches on ``$num_threads`` can select a different compatibility mode. Every
other assignment is compared.

Equal records confirm equal settings only when nothing the report leaves out
can change them. An init that reads another file (``source``), the shell or
the environment is not confirmed, and neither is a report that records only a
digest (``source: "home"``, whose file may do the same) or nothing usable.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from .sim_staging_worker_libs import init_commands, init_lines, init_ngbehavior

#: What a report records about its effective init settings.
LINES = "lines"
NONE = "none"
DIGEST = "digest"
UNRECORDED = "unrecorded"

#: The init variable known to change seeded draws. The other lines are
#: compared verbatim: a difference refuses the replay as draws unknown.
NGBEHAVIOR = "ngbehavior"

#: klt's pin, exactly as ``with_thread_pin`` spells it.
_PIN = re.compile(r"set num_threads=\d+")
#: Commands that only set or load something. Without ``$`` or a backquote
#: none of them reads a variable; any other command might.
_DIRECT_VERBS = frozenset(
    {"set", "unset", "option", "options", "optran", "osdi", "pre_osdi"}
)
_SUBSTITUTION = re.compile(r"[$`]")
#: Commands that bring in no other file: the direct ones, and branches over
#: what the lines set. ``source``, ``.include`` or a script's name do.
_SELF_CONTAINED_VERBS = _DIRECT_VERBS | {"if", "else", "end"}
#: A backquote runs a shell, and ``$name`` falls back to the environment. The
#: thread count is exempt when a leading line, which is compared, sets it.
_OUTSIDE_INPUT = re.compile(r"`|\$(?!\??num_threads\b)")
#: The digest ``sim_spiceinit`` records.
_DIGEST_FORMAT = re.compile(r"sha256:[0-9a-f]{64}")


@dataclass(frozen=True)
class InitSettings:
    """One report's effective init settings.

    ``kind`` is one of the four above. ``identity`` is what two settings are
    compared on: the physical lines (``LINES``; empty for ``NONE``), the
    file's ``sha256:<hex>`` (``DIGEST``), or ``None`` when nothing is
    recorded. ``unpinned`` is ``identity`` without a leading line that may be
    klt's pin and that nothing can read. ``ngbehavior`` is the variable as
    those lines leave it (``""`` unset), ``None`` when that is not
    established: unreadable, or the lines branch or substitute.
    ``self_contained`` is whether the record alone fixes the settings ngspice
    ends up with.
    """

    kind: str
    identity: tuple[str, ...] | str | None
    unpinned: tuple[str, ...] | str | None
    ngbehavior: str | None
    self_contained: bool


_UNRECORDED_SETTINGS = InitSettings(UNRECORDED, None, None, None, False)


def _physical_lines(entries: list[str]) -> tuple[str, ...]:
    """The lines ngspice reads from the file ``entries`` serialize to (an
    entry may hold several), blank ones left out."""
    return tuple(
        line for entry in entries for line in entry.split("\n") if line.strip()
    )


def _only(
    lines: tuple[str, ...], verbs: frozenset[str], outside: re.Pattern[str]
) -> bool:
    """Whether every executed line uses only ``verbs`` and none has ``outside``."""
    if any(outside.search(line) for line in init_lines(lines)):
        return False
    return all(
        command.split()[0].lower() in verbs
        for command in init_commands(lines)
        if command.strip()
    )


def _is_direct(lines: tuple[str, ...]) -> bool:
    """Whether ``lines`` only set things: nothing branches or reads a variable."""
    return _only(lines, _DIRECT_VERBS, _SUBSTITUTION)


def _lines_settings(lines: tuple[str, ...]) -> InitSettings:
    unpinned = lines
    if lines and _PIN.fullmatch(lines[0]) and _is_direct(lines[1:]):
        unpinned = lines[1:]
    mode = None
    if _is_direct(unpinned):
        # ngspice reads names and values without regard to case.
        mode = init_ngbehavior(unpinned).strip("\"'").lower()
    counted = bool(lines and _PIN.fullmatch(lines[0]))
    outside = _OUTSIDE_INPUT if counted else _SUBSTITUTION
    closed = _only(lines, _SELF_CONTAINED_VERBS, outside)
    return InitSettings(LINES, lines, unpinned, mode, closed)


def settings(doc: Mapping[str, Any]) -> InitSettings:
    """The effective init settings ``doc`` records, or that it records none."""
    environment = doc.get("environment")
    environment = environment if isinstance(environment, Mapping) else {}
    block = environment.get("ngspice_init")
    if isinstance(block, Mapping) and block.get("source") == "runner":
        block = block.get("observed")
    if not isinstance(block, Mapping):
        return _UNRECORDED_SETTINGS
    source = block.get("source")
    if source in ("request", "thread_pin"):
        lines = block.get("lines")
        if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
            return _UNRECORDED_SETTINGS
        return _lines_settings(_physical_lines(lines))
    if source == "none":
        return InitSettings(NONE, (), (), "", True)
    digest = block.get("sha256")
    if (
        source == "home"
        and isinstance(digest, str)
        and _DIGEST_FORMAT.fullmatch(digest)
    ):
        return InitSettings(DIGEST, digest, digest, None, False)
    return _UNRECORDED_SETTINGS


def agree(a: InitSettings, b: InitSettings) -> bool:
    """Whether two recorded settings are the same, klt's pin aside.

    A leading ``set num_threads=N`` is spelled alike whether klt or the
    request wrote it, so each report is read both ways.
    """
    return bool({a.identity, a.unpinned} & {b.identity, b.unpinned})


def _mode(init: InitSettings) -> str:
    value = init.ngbehavior
    return f"{NGBEHAVIOR}={value}" if value else f"no {NGBEHAVIOR}"


def _line(lines: tuple[str, ...], index: int) -> str:
    return f"'{lines[index]}'" if index < len(lines) else "no such line"


def difference(a: InitSettings, b: InitSettings) -> str:
    """Why two settings known to differ refuse the comparison.

    Only called for two ``LINES``/``NONE`` settings or two ``DIGEST`` ones
    that do not :func:`agree`. Names the variable when both values are
    established and differ, since then the draws differ too; otherwise the
    first differing line.
    """
    if DIGEST in (a.kind, b.kind):
        return (
            "different ngspice init settings: report A and report B read "
            f"different init files from their home directories ({a.identity} "
            f"and {b.identity}); whether the same seed draws the same samples "
            "under them is not known. Declare the needed lines in "
            "options.ngspice_init to make each request self-contained"
        )
    modes = (a.ngbehavior, b.ngbehavior)
    if None not in modes and a.ngbehavior != b.ngbehavior:
        return (
            f"different draws: report A's ngspice init sets {_mode(a)} and "
            f"report B's sets {_mode(b)}; the same seed draws different "
            "samples under different compatibility settings"
        )
    lines_a = cast(tuple[str, ...], a.unpinned)
    lines_b = cast(tuple[str, ...], b.unpinned)
    index = next(
        i
        for i in range(max(len(lines_a), len(lines_b)))
        if lines_a[i : i + 1] != lines_b[i : i + 1]
    )
    return (
        "different ngspice init settings: report A's init reads "
        f"{_line(lines_a, index)} where report B's has {_line(lines_b, index)}; "
        "whether the same seed draws the same samples under them is not known"
    )
