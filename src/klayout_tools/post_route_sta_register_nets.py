"""``startpoint_register_net`` / ``endpoint_register_net`` on every ``klt sta``
path record (issue #10689): the name of the net on the output of the register
a path starts or ends at, so a caller can tell which register a generated
instance name such as ``_16_`` stands for.

Own module for the same reason :mod:`klayout_tools.post_route_sta_stages`
was: ``post_route_sta.py`` sits at its file-size ceiling. It imports no other
STA record module, so all of them can import it.

The path rows keep their columns. Each query that prints a path row also calls
the Tcl proc :func:`path_pin_note_setup_lines` defines, which remembers the
path's two pins. After the last query :func:`register_net_lines` resolves each
remembered pin once and prints the nets in a marker block of their own, keyed
by pin name. :func:`fill_register_nets` then completes the finished records.

The value is a **net** name, not a recovered RTL name. OpenROAD names a net
that leaves its module after the parent's net, and an inserted output buffer
or a flattened output port renames it too, so ``acc[3]`` can read ``sum[3]``.

Engine facts, measured on OpenROAD 26Q3-1510 (sky130A):

- ``all_registers -cells`` lists flip-flops and latches, but neither an
  integrated clock gate nor a gating AND.
- ``get_cells -of_objects`` on a *port* returns the cells on the net of that
  name, so ``din[0]`` would resolve to the flop it feeds.
  ``is_top_level_port`` is therefore asked first.
- ``get_nets -of_objects`` on an unconnected pin returns the string ``NULL``.
  ``get_full_name`` on it raises ``STA-2204`` and logs an engine error.
"""

from __future__ import annotations

from typing import Any

from ._sta_request_diag import extract_block

#: Brackets the resolved nets: one ``NET\t<pin>\t<net>`` row per path pin that
#: has one. A pin without a row has no net to report (:func:`parse_register_nets`).
REGISTER_NETS_BEGIN = "===KLT_STA_REGISTER_NETS_BEGIN==="
REGISTER_NETS_END = "===KLT_STA_REGISTER_NETS_END==="

#: The two fields as a record is first built: declared, and ``null`` until
#: :func:`fill_register_nets` finds a net for the pin.
REGISTER_NET_FIELDS: dict[str, None] = {
    "startpoint_register_net": None,
    "endpoint_register_net": None,
}


def note_path_pins(path_end_variable: str) -> str:
    """The Tcl command that remembers one path end's two pins. It belongs
    right after the ``puts`` of that path's row; it prints nothing and never
    raises, so it cannot change or drop the row."""
    return f"klt_note_path_pins ${path_end_variable}"


def path_pin_note_setup_lines() -> list[str]:
    """Defines the :func:`note_path_pins` proc. Must precede every path
    query of the session."""
    return [
        "set klt_path_pins [dict create]",
        "proc klt_note_path_pins {path_end} {",
        "    foreach side {startpoint endpoint} {",
        "        catch {",
        "            set pin [get_property $path_end $side]",
        "            dict set ::klt_path_pins [get_full_name $pin] $pin",
        "        }",
        "    }",
        "}",
    ]


def register_net_lines() -> list[str]:
    """Resolves every remembered pin and prints the marker block. Must follow
    every path query of the session.

    ``klt_register_net`` returns ``""`` for a port, for a cell that is not a
    register, and unless exactly one output net applies. If several outputs
    have a net, a net with no other pin and no port is ignored, so a dangling
    ``Q_N`` does not hide ``Q``. Each pin has its own ``catch``: a failed
    lookup leaves out that pin's row and nothing else."""
    return [
        "proc klt_register_net {pin registers} {",
        '    if {[$pin is_top_level_port]} { return "" }',
        "    set cell [get_cells -of_objects $pin]",
        '    if {![dict exists $registers [get_full_name $cell]]} { return "" }',
        "    set nets {}",
        "    set used {}",
        "    foreach out [get_pins -of_objects $cell] {",
        '        if {[get_property $out direction] ne "output"} { continue }',
        "        set net [lindex [get_nets -quiet -of_objects $out] 0]",
        '        if {$net eq "" || $net eq "NULL"} { continue }',
        "        lappend nets $net",
        "        if {[llength [get_pins -quiet -of_objects $net]] > 1 "
        "|| [llength [get_ports -quiet -of_objects $net]] > 0} {",
        "            lappend used $net",
        "        }",
        "    }",
        "    if {[llength $nets] > 1} { set nets $used }",
        '    if {[llength $nets] != 1} { return "" }',
        "    return [get_full_name [lindex $nets 0]]",
        "}",
        f'puts "{REGISTER_NETS_BEGIN}"',
        "catch {",
        "    set klt_registers [dict create]",
        "    if {[dict size $klt_path_pins] > 0} {",
        "        foreach klt_register [all_registers -cells] {",
        "            dict set klt_registers [get_full_name $klt_register] 1",
        "        }",
        "    }",
        "    dict for {klt_pin_name klt_pin} $klt_path_pins {",
        "        if {![catch {klt_register_net $klt_pin $klt_registers} klt_net] "
        '&& $klt_net ne ""} {',
        '            puts "NET\\t$klt_pin_name\\t$klt_net"',
        "        }",
        "    }",
        "}",
        f'puts "{REGISTER_NETS_END}"',
    ]


def parse_register_nets(stdout: str) -> dict[str, str]:
    """``{pin: net}`` from :func:`register_net_lines`' block. An absent block
    and a malformed row both name no net: the fields they would have filled
    stay ``null``."""
    nets: dict[str, str] = {}
    block = extract_block(stdout, REGISTER_NETS_BEGIN, REGISTER_NETS_END)
    for line in (block or "").splitlines():
        kind, *names = line.split("\t")
        if kind == "NET" and len(names) == 2 and all(names):
            nets[names[0]] = names[1]
    return nets


def fill_register_nets(fields: dict[str, Any], stdout: str) -> None:
    """Fill the two fields, in place, on every path record inside one
    session's response ``fields``. A path record is any object that declares
    :data:`REGISTER_NET_FIELDS`, so a new record list needs no entry here."""
    nets = parse_register_nets(stdout)
    pending: list[Any] = [fields]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            if REGISTER_NET_FIELDS.keys() <= value.keys():
                value["startpoint_register_net"] = nets.get(value["startpoint"])
                value["endpoint_register_net"] = nets.get(value["endpoint"])
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
