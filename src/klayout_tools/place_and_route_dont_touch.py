"""``request.dont_touch``: keep named instances and nets as they are through
the resizer and clock-tree synthesis (issue #11745).

Resolve and flag the exact OpenDB objects immediately after ``link_design``,
before operations such as tap-cell cleanup can delete an instance. Stage
checkpoints carry the flags forward. Where the flow runs ``global_connect``,
it temporarily lifts the instance flags to connect their supply pins. A
protected target net conflicts with that wiring and fails the stage explicitly.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ._sta_request_diag import extract_block
from ._tcl import tcl_literal
from .place_and_route_base import PlaceAndRouteError

_KINDS = ("instances", "nets")
_CHECK_BEGIN = "===KLT_PNR_DONT_TOUCH_CHECK_BEGIN==="
_CHECK_END = "===KLT_PNR_DONT_TOUCH_CHECK_END==="
#: Exit status when a stage detects a request conflict.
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
            lappend ::klt_dont_touch_bad [list $kind missing $name]
        } elseif {[llength [dict get $plain $name]] != 1} {
            lappend ::klt_dont_touch_bad [list $kind ambiguous $name]
        } else {
            lappend found [lindex [dict get $plain $name] 0]
        }
    }
    return $found
}
""".strip()

# Encode names so delimiters and line breaks in a name stay inside its record.
_REJECT_TCL = f"""
proc klt_dont_touch_reject {{problems}} {{
    puts "{_CHECK_BEGIN}"
    foreach problem $problems {{
        lassign $problem kind reason name
        set encoded [binary encode hex [encoding convertto utf-8 $name]]
        puts "$kind\\t$reason\\t$encoded"
    }}
    puts "{_CHECK_END}"
    exit {_CHECK_EXIT_CODE}
}}
""".strip()

_APPLY_TCL = (
    "foreach klt_object $klt_dont_touch_instances { $klt_object setDoNotTouch 1 }",
    "foreach klt_object $klt_dont_touch_nets { $klt_object setDoNotTouch 1 }",
)

_HELD_CONNECT = "klt_dont_touch_global_connect"
_HELD_CONNECT_TCL = f"""
proc {_HELD_CONNECT} {{}} {{
    set block [ord::get_db_block]
    set blocked {{}}
    foreach rule [$block getGlobalConnects] {{
        set net [$rule getNet]
        if {{[$net isDoNotTouch]}} {{
            lappend blocked [list net supply [$net getName]]
        }}
    }}
    if {{[llength $blocked]}} {{ klt_dont_touch_reject [lsort -unique $blocked] }}
    set held {{}}
    foreach inst [$block getInsts] {{
        if {{[$inst isDoNotTouch]}} {{ $inst setDoNotTouch 0; lappend held $inst }}
    }}
    try {{
        global_connect
    }} finally {{
        foreach inst $held {{ $inst setDoNotTouch 1 }}
    }}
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
        when no change is needed."""
        if not (self.instances or self.nets):
            return lines
        if stage == "floorplan":
            linked = 1 + next(
                i for i, line in enumerate(lines) if line.startswith("link_design ")
            )
            lines = [
                *lines[:linked],
                *self._check_lines(),
                *_APPLY_TCL,
                *lines[linked:],
            ]
        elif stage != "route" or "global_connect" not in lines:
            return lines
        if "global_connect" in lines:
            held = [_HELD_CONNECT if x == "global_connect" else x for x in lines]
            lines = [*_HELD_CONNECT_TCL.splitlines(), *held]
        return [*_REJECT_TCL.splitlines(), *lines]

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
            "    klt_dont_touch_reject $klt_dont_touch_bad",
            "}",
        ]


def validate_dont_touch(request: Mapping[str, Any]) -> DontTouch:
    """Shape-validate ``request.dont_touch``: ``{"instances": [...], "nets":
    [...]}``, either list optional. Whether a name exists is checked by the
    ``floorplan`` session, against the linked design."""
    if "dont_touch" not in request:
        return DontTouch()
    raw = request["dont_touch"]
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


def dont_touch_request_error(stdout: str) -> str | None:
    """Decode a rejected lookup or supply-rail conflict from the engine."""
    block = extract_block(f"\n{stdout}\n", f"\n{_CHECK_BEGIN}\n", f"\n{_CHECK_END}\n")
    if block is None:
        return None
    problems = []
    for line in block.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        kind, problem, encoded = parts
        try:
            name = bytes.fromhex(encoded).decode("utf-8")
        except ValueError:
            continue
        reasons = {
            "missing": "is not in the linked design",
            "ambiguous": f"matches more than one {kind} once escapes are removed",
            "supply": (
                "is a supply rail targeted by global_connect. Remove it from dont_touch"
            ),
        }
        if problem in reasons:
            problems.append(
                f"request.dont_touch.{kind}s: {kind} {name!r} {reasons[problem]}"
            )
    return "; ".join(problems) or None


def dont_touch_hint(streams: str) -> str | None:
    """The ``--`` clause for a stage failure the engine's own output lays on a
    do-not-touch object, else ``None``."""
    if not _BLOCKED_RE.search(streams):
        return None
    return (
        "the stage needed to modify or remove a do-not-touch object; "
        "if request.dont_touch names it, see "
        "'Protecting instances and nets' in docs/cli/place-and-route.md"
    )
