"""Route-stage routing completeness: which multi-terminal signal nets carry
no routed wire, and which of those are joined by abutting pins instead of a
wire (issues #2994, #10154)."""

from __future__ import annotations

import re
from typing import Any

#: Marker pair isolating :func:`routing_completeness_lines`' one summary line
#: from the rest of the route stage's stdout, same convention as the module
#: constants ``place_and_route.py`` uses for its own scraped blocks.
ROUTING_COMPLETENESS_BEGIN = "===KLT_ROUTING_COMPLETENESS_BEGIN==="
ROUTING_COMPLETENESS_END = "===KLT_ROUTING_COMPLETENESS_END==="
_COMPLETENESS_RE = re.compile(
    r"KLT_ROUTING_COMPLETENESS signal_nets=(\d+) unrouted=(\d+)"
)

#: One multi-terminal signal net without a routed wire (issue #10154): its
#: OpenDB id, then its name as the rest of the line -- a DEF name may hold
#: any non-blank character.
_WIRELESS_NET_RE = re.compile(r"KLT_WIRELESS_NET (\d+) ([^\n]*)")
#: One terminal of such a net -- ``I<id>`` on a placed instance, ``B<id>`` a
#: top-level pin -- followed by its placed routing-layer shapes, five tokens
#: each: layer name, then ``x1 y1 x2 y2`` in database units.
_WIRELESS_TERMINAL_RE = re.compile(r"KLT_WIRELESS_TERMINAL (\d+) ([IB]\d+)([^\n]*)")
_PIN_SHAPES_UNAVAILABLE_RE = re.compile(r"KLT_PIN_SHAPES_UNAVAILABLE ([^\n]*)")
#: ``abutted_nets`` names at most this many nets, in the engine's net order.
ABUTTED_NETS_TOP_N = 20

#: One placed routing-layer shape of a terminal: ``(layer, x1, y1, x2, y2)``
#: in database units.
PinShape = tuple[str, int, int, int, int]

_NO_PIN_SHAPES = (
    "the engine did not report the placed pin shapes of its nets without a routed wire"
)

# Helpers the completeness Tcl declares (issue #10154). Each corner of an
# instance pin box is transformed, read and deleted in turn: in OpenROAD
# 26Q3-1510-g6cb3f2b704 a second ``odb::Point new`` corrupts the first. The
# delete is wrapped in ``catch`` because 26Q3-2056-g41a28926b9 refuses it
# ("no ownership operations on handle"), which would otherwise abandon the
# measurement on the first instance pin.
_PIN_SHAPES_TCL = r"""
proc klt_placed_rect {xf x1 y1 x2 y2} {
  set p [odb::Point new $x1 $y1]
  $xf apply $p
  set ax [$p getX]
  set ay [$p getY]
  catch {$p -delete}
  set p [odb::Point new $x2 $y2]
  $xf apply $p
  set bx [$p getX]
  set by [$p getY]
  catch {$p -delete}
  return [list [expr {min($ax, $bx)}] [expr {min($ay, $by)}] \
    [expr {max($ax, $bx)}] [expr {max($ay, $by)}]]
}
proc klt_routing_shapes {boxes xf} {
  set shapes {}
  foreach box $boxes {
    set layer [$box getTechLayer]
    if {$layer eq "NULL" || [$layer getType] ne "ROUTING"} continue
    if {$xf eq {}} {
      set rect [list [$box xMin] [$box yMin] [$box xMax] [$box yMax]]
    } else {
      set rect [klt_placed_rect $xf [$box xMin] [$box yMin] [$box xMax] [$box yMax]]
    }
    lappend shapes [$layer getName] {*}$rect
  }
  return $shapes
}
proc klt_wireless_shapes {net} {
  puts "KLT_WIRELESS_NET [$net getId] [$net getName]"
  foreach iterm [$net getITerms] {
    set boxes {}
    foreach mpin [[$iterm getMTerm] getMPins] { lappend boxes {*}[$mpin getGeometry] }
    set shapes [klt_routing_shapes $boxes [[$iterm getInst] getTransform]]
    puts "KLT_WIRELESS_TERMINAL [$net getId] I[$iterm getId] $shapes"
  }
  foreach bterm [$net getBTerms] {
    set boxes {}
    foreach bpin [$bterm getBPins] { lappend boxes {*}[$bpin getBoxes] }
    set shapes [klt_routing_shapes $boxes {}]
    puts "KLT_WIRELESS_TERMINAL [$net getId] B[$bterm getId] $shapes"
  }
}
"""


def routing_completeness_lines() -> list[str]:
    """Tcl run after the final ``detailed_route``: count signal nets with two
    or more terminals and how many of them carry no routed wire at all.

    Each wireless net is then listed with its terminals' placed routing-layer
    pin shapes (issue #10154), so :func:`parse_routing_completeness` can tell
    a net whose terminals meet by pin contact from a genuinely open one.
    OpenDB is read directly: an instance pin's ``dbMPin`` boxes through the
    instance transform, a top-level pin's ``dbBPin`` boxes as placed. A
    failure to read the shapes is reported inside the block instead of
    failing the route stage."""
    return [
        f'puts "{ROUTING_COMPLETENESS_BEGIN}"',
        "set klt_block [ord::get_db_block]",
        "set klt_total 0",
        "set klt_unrouted 0",
        "set klt_error {}",
        *_PIN_SHAPES_TCL.strip("\n").splitlines(),
        "foreach klt_net [$klt_block getNets] {",
        '  if {[$klt_net getSigType] ne "SIGNAL"} continue',
        "  set klt_pins [expr {[llength [$klt_net getITerms]]"
        " + [llength [$klt_net getBTerms]]}]",
        "  if {$klt_pins < 2} continue",
        "  incr klt_total",
        '  if {[$klt_net getWire] ne "NULL"} continue',
        "  incr klt_unrouted",
        "  if {$klt_error ne {}} continue",
        "  if {[catch {klt_wireless_shapes $klt_net} klt_msg]} {",
        "    set klt_error $klt_msg",
        '    set klt_msg [string range [string map [list "\\n" " " "\\r" ""]'
        " $klt_msg] 0 299]",
        '    puts "KLT_PIN_SHAPES_UNAVAILABLE $klt_msg"',
        "  }",
        "}",
        'puts "KLT_ROUTING_COMPLETENESS signal_nets=$klt_total unrouted=$klt_unrouted"',
        f'puts "{ROUTING_COMPLETENESS_END}"',
    ]


def _pin_contact(first: PinShape, second: PinShape) -> bool:
    """Same routing layer with overlapping area or a shared edge. Shapes
    meeting at a corner alone are not connected, and a shape without area
    (zero width or height) holds no metal, so it never makes contact."""
    if first[0] != second[0]:
        return False
    if any(shape[3] <= shape[1] or shape[4] <= shape[2] for shape in (first, second)):
        return False
    width = min(first[3], second[3]) - max(first[1], second[1])
    height = min(first[4], second[4]) - max(first[2], second[2])
    return width >= 0 and height >= 0 and (width > 0 or height > 0)


def pin_contact_groups(terminals: dict[str, list[PinShape]]) -> int:
    """Number of groups a net's terminals split into when two terminals
    belong together as soon as any of their shapes make pin contact. Every
    shape of one terminal is that terminal, whatever its layer."""
    parent = {term: term for term in terminals}

    def root(term: str) -> str:
        while parent[term] != term:
            term = parent[term]
        return term

    names = list(terminals)
    for index, first in enumerate(names):
        for second in names[index + 1 :]:
            if any(
                _pin_contact(mine, theirs)
                for mine in terminals[first]
                for theirs in terminals[second]
            ):
                parent[root(second)] = root(first)
    return len({root(term) for term in names})


def _wireless_terminals(block: str) -> dict[int, dict[str, list[PinShape]]] | None:
    """Every terminal shape record in ``block``, keyed by net then terminal;
    ``None`` when one is malformed."""
    nets: dict[int, dict[str, list[PinShape]]] = {}
    for match in _WIRELESS_TERMINAL_RE.finditer(block):
        tokens = match[3].split()
        if len(tokens) % 5:
            return None
        shapes: list[PinShape] = []
        try:
            for i in range(0, len(tokens), 5):
                x1, y1, x2, y2 = (int(v) for v in tokens[i + 1 : i + 5])
                shapes.append((tokens[i], x1, y1, x2, y2))
        except ValueError:
            return None
        nets.setdefault(int(match[1]), {}).setdefault(match[2], []).extend(shapes)
    return nets


def parse_routing_completeness(stdout: str) -> dict[str, Any] | None:
    """``{"signal_net_count", "unrouted_net_count", "abutted_net_count",
    "abutted_nets", "abutment_reason"}`` from the marker-delimited block, or
    ``None`` when it is missing (never a defensive ``0``).

    ``unrouted_net_count`` leaves out the nets whose terminals form one
    group through same-layer pin contact, which ``abutted_net_count`` and
    the capped ``abutted_nets`` name instead: a router adds no wire where
    abutting pins already connect (issue #10154). A net still counts
    towards ``signal_net_count`` either way. Without a readable pin-shape
    record the measurement is unavailable -- both fields ``None`` and
    ``abutment_reason`` saying why -- and every wireless net stays unrouted."""
    try:
        start = stdout.index(ROUTING_COMPLETENESS_BEGIN)
        stop = stdout.index(ROUTING_COMPLETENESS_END, start)
    except ValueError:
        return None
    block = stdout[start:stop]
    match = _COMPLETENESS_RE.search(block)
    if match is None:
        return None
    total, wireless = int(match.group(1)), int(match.group(2))
    names = {int(m[1]): m[2].strip() for m in _WIRELESS_NET_RE.finditer(block)}
    terminals = _wireless_terminals(block)
    failure = _PIN_SHAPES_UNAVAILABLE_RE.search(block)
    reason = None
    if failure is not None:
        reason = (
            f"OpenROAD could not read placed pin shapes: {failure.group(1).strip()}"
        )
    elif terminals is None:
        reason = "the engine's placed pin shape records are malformed"
    elif wireless and len(names) != wireless:
        reason = _NO_PIN_SHAPES
    abutted: list[str] | None = None
    if reason is None:
        assert terminals is not None
        abutted = [
            name
            for net_id, name in names.items()
            if pin_contact_groups(terminals.get(net_id, {})) == 1
        ]
    return {
        "signal_net_count": total,
        "unrouted_net_count": wireless - len(abutted)
        if abutted is not None
        else wireless,
        "abutted_net_count": None if abutted is None else len(abutted),
        "abutted_nets": None if abutted is None else abutted[:ABUTTED_NETS_TOP_N],
        "abutment_reason": reason,
    }
