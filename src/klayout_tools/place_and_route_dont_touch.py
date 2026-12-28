"""``request.dont_touch``: keep named instances and nets as they are through
the resizer and clock-tree synthesis (issue #11745).

The generated stage scripts gain three things, and only when the request lists
a name (:meth:`DontTouch.stage_lines`):

* Right after ``link_design``, every name is resolved against the linked design
  with OpenDB's exact lookups, never a pattern. OpenROAD's own
  ``set_dont_touch`` is not used: it glob-matches, and an unknown name is only
  a warning. A name that resolves to nothing, or to several objects, stops the
  session with a marker block :func:`dont_touch_link_error` reads.
* At the end of the ``floorplan`` stage the resolved objects get OpenDB's
  do-not-touch flag, which ``write_db``/``read_db`` carry into later stages.
  Not earlier: ``global_connect`` skips a do-not-touch instance (``ODB-0383``),
  which would leave its supply pins unconnected. Nothing before that point
  resizes, buffers or removes a cell.
* For the same reason the ``route`` stage holds the instance flags off for its
  own ``global_connect`` calls (the row-rail fallback connects supplies there
  for the first time).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ._sta_request_diag import extract_block
from ._tcl import tcl_literal
from .place_and_route_base import PlaceAndRouteError

_KINDS = ("instances", "nets")
_CHECK_BEGIN = "===KLT_PNR_DONT_TOUCH_CHECK_BEGIN==="
_CHECK_END = "===KLT_PNR_DONT_TOUCH_CHECK_END==="
#: Exit status of the session that check stops, before any stage work.
_CHECK_EXIT_CODE = 3

# OpenDB keeps some names escaped (an escaped identifier `\reg[3] ` links as
# `reg\[3\]`), so a name absent as spelled is retried against the unescaped
# spellings.
_RESOLVE_TCL = r"""
proc klt_dont_touch_resolve {kind find all names} {
    set block [ord::get_db_block]
    set plain [dict create]
    foreach object [$block $all] {
        set raw [$object getName]
        regsub -all {\\(.)} $raw {\1} name
        if {$name ne $raw} { dict lappend plain $name $object }
    }
    set found {}
    foreach name $names {
        set object [$block $find $name]
        if {$object ne "NULL"} {
            lappend found $object
        } elseif {![dict exists $plain $name]} {
            lappend ::klt_dont_touch_bad "$kind\tmissing\t$name"
        } elseif {[llength [dict get $plain $name]] != 1} {
            lappend ::klt_dont_touch_bad "$kind\tambiguous\t$name"
        } else {
            lappend found [lindex [dict get $plain $name] 0]
        }
    }
    return $found
}
""".strip()

_APPLY_TCL = (
    "foreach klt_object $klt_dont_touch_instances { $klt_object setDoNotTouch 1 }",
    "foreach klt_object $klt_dont_touch_nets { $klt_object setDoNotTouch 1 }",
)

_HELD_CONNECT = "klt_dont_touch_global_connect"
_HELD_CONNECT_TCL = f"""
proc {_HELD_CONNECT} {{}} {{
    set held {{}}
    foreach inst [[ord::get_db_block] getInsts] {{
        if {{[$inst isDoNotTouch]}} {{ $inst setDoNotTouch 0; lappend held $inst }}
    }}
    global_connect
    foreach inst $held {{ $inst setDoNotTouch 1 }}
}}
""".strip()

#: An engine diagnostic that names a do-not-touch object, e.g. ``ODB-0370``
#: (disconnect) or ``ODB-1211`` ahead of ``RSZ-3006``.
_BLOCKED_RE = re.compile(r"\[(?:ERROR|WARNING) [A-Z]+-\d+\][^\n]*dont_touch")


@dataclass(frozen=True)
class DontTouch:
    """A validated ``request.dont_touch``; ``requested`` is false without one."""

    requested: bool = False
    instances: tuple[str, ...] = ()
    nets: tuple[str, ...] = ()

    def applied_fields(self) -> dict[str, Any]:
        """The response's ``applied.dont_touch``; nothing when not requested."""
        if not self.requested:
            return {}
        lists = {"instances": list(self.instances), "nets": list(self.nets)}
        return {"dont_touch": lists}

    def stage_lines(self, stage: str, lines: list[str]) -> list[str]:
        """``stage``'s script with the protection spliced in; ``lines`` itself
        when no name is listed."""
        if not (self.instances or self.nets):
            return lines
        if stage == "floorplan":
            return self._floorplan_lines(lines)
        if stage == "route" and self.instances and "global_connect" in lines:
            held = [_HELD_CONNECT if x == "global_connect" else x for x in lines]
            return [*_HELD_CONNECT_TCL.splitlines(), *held]
        return lines

    def _floorplan_lines(self, lines: list[str]) -> list[str]:
        linked = 1 + next(
            i for i, line in enumerate(lines) if line.startswith("link_design ")
        )
        saved = next(i for i, line in enumerate(lines) if line.startswith("write_db "))
        return [
            *lines[:linked],
            *self._check_lines(),
            *lines[linked:saved],
            *_APPLY_TCL,
            *lines[saved:],
        ]

    def _check_lines(self) -> list[str]:
        def resolve(kind: str, find: str, every: str, names: tuple[str, ...]) -> str:
            words = " ".join(["list", *map(tcl_literal, names)])
            return (
                f"set klt_dont_touch_{kind}s "
                f"[klt_dont_touch_resolve {kind} {find} {every} [{words}]]"
            )

        return [
            *_RESOLVE_TCL.splitlines(),
            "set klt_dont_touch_bad {}",
            resolve("instance", "findInst", "getInsts", self.instances),
            resolve("net", "findNet", "getNets", self.nets),
            "if {[llength $klt_dont_touch_bad]} {",
            f'    puts "{_CHECK_BEGIN}"',
            '    puts [join $klt_dont_touch_bad "\\n"]',
            f'    puts "{_CHECK_END}"',
            f"    exit {_CHECK_EXIT_CODE}",
            "}",
        ]


def validate_dont_touch(raw: Any) -> DontTouch:
    """Shape-validate ``request.dont_touch``: ``{"instances": [...], "nets":
    [...]}``, either list optional. Whether a name exists is checked by the
    ``floorplan`` session, against the linked design."""
    if raw is None:
        return DontTouch()
    if not isinstance(raw, dict):
        raise PlaceAndRouteError("request.dont_touch must be a JSON object")
    if unknown := sorted(set(raw) - set(_KINDS)):
        raise PlaceAndRouteError(
            f"request.dont_touch has unknown key(s): {', '.join(unknown)}"
        )
    lists: dict[str, tuple[str, ...]] = {}
    for kind in _KINDS:
        names = raw.get(kind, [])
        if not isinstance(names, list) or not all(
            isinstance(name, str) and name.strip() for name in names
        ):
            raise PlaceAndRouteError(
                f"request.dont_touch.{kind} must be an array of non-empty strings"
            )
        lists[kind] = tuple(dict.fromkeys(names))
    return DontTouch(requested=True, **lists)


def dont_touch_link_error(stdout: str) -> str | None:
    """The request error for a session the name check stopped, naming every
    unresolved name, or ``None`` when its block is absent or empty."""
    block = extract_block(stdout, _CHECK_BEGIN, _CHECK_END)
    if block is None:
        return None
    problems = []
    for line in block.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        kind, problem, name = parts
        why = (
            "is not in the linked design"
            if problem == "missing"
            else f"matches more than one {kind} once escapes are removed"
        )
        problems.append(f"request.dont_touch.{kind}s: {kind} '{name}' {why}")
    return "; ".join(problems) or None


def dont_touch_hint(streams: str) -> str | None:
    """The ``--`` clause for a stage failure the engine's own output lays on a
    do-not-touch object, else ``None``."""
    if not _BLOCKED_RE.search(streams):
        return None
    return (
        "a do-not-touch object is in the way: the stage needed to rewire, "
        "buffer or add a diode to it; if request.dont_touch names it, see "
        "'Protecting instances and nets' in docs/cli/place-and-route.md"
    )
