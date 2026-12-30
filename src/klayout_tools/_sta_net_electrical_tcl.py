"""The Tcl of ``constraints.report_nets`` and the markers of what it prints.

:mod:`klayout_tools.post_route_sta_net_electrical` validates the selections
and reads the records back (issue #11998).
"""

from __future__ import annotations

from ._tcl import tcl_literal as _tcl_literal

_BEGIN = "===KLT_STA_NET_ELECTRICAL_BEGIN==="
_END = "===KLT_STA_NET_ELECTRICAL_END==="
#: First column of every record: ``KLT_NET <index> <kind> <values...>``,
#: tab-separated. The index of the check tables, shared by every selection, is
#: :data:`_SHARED`.
_RECORD = "KLT_NET"
_SHARED = "*"
#: ``(response key, record class, unit, report_check_types flag)``.
_CLASSES = (
    ("max_capacitance", "cap", "pF", "-max_capacitance"),
    ("max_transition", "slew", "ns", "-max_slew"),
)


def _check_table_lines(record: str, flag: str) -> list[str]:
    """Print the engine's table of every ``flag`` check in the design, without
    blank lines or the rows of pins no selection reached, so a large design adds
    no bulk to stdout. Every other line passes through for the reader to check;
    a ``table`` record says the query completed."""
    return [
        "if {![catch {",
        "    sta::redirect_string_begin",
        f"    report_check_types {flag} "
        "-max_count 2147483647 -no_line_splits -digits 5",
        "    set klt_report [sta::redirect_string_end]",
        "}]} {",
        # One `puts` per line, never one of the whole table (issue #9589).
        '    foreach klt_line [split $klt_report "\\n"] {',
        "        set klt_fields "
        "[lsearch -all -inline -not -exact [split $klt_line] {}]",
        # Blank lines go too: the engine prints one after each row.
        "        if {$klt_fields eq {}",
        "            || [llength $klt_fields] == 5",
        "            && [lindex $klt_fields end] in {(MET) (VIOLATED)}",
        "            && ![dict exists $klt_net_wanted [lindex $klt_fields 0]]} {",
        "            continue",
        "        }",
        f'        puts "{_RECORD}\\t{_SHARED}\\trow\\t{record}\\t$klt_line"',
        "    }",
        f'    puts "{_RECORD}\\t{_SHARED}\\ttable\\t{record}"',
        "} else {",
        "    catch {sta::redirect_string_end}",
        "}",
    ]


def net_electrical_lines(report_nets: list[dict[str, str]] | None) -> list[str]:
    """One marker-delimited record block for the requested selections; no
    lines without them. Each selection is ``catch``-wrapped on its own and
    closed by a ``done`` record, so a partial answer never reads as whole."""
    if not report_nets:
        return []
    words = " ".join(
        f"{index} {kind} {_tcl_literal(name)}"
        for index, selection in enumerate(report_nets)
        for kind, name in selection.items()
    )
    lines = [
        "set_cmd_units -time ns -capacitance pF",
        "set klt_net_pins [dict create]",
        "foreach klt_pin [concat [get_pins -hierarchical *] "
        "[::sta::get_ports_or_pins *]] {",
        "    dict set klt_net_pins [get_full_name $klt_pin] $klt_pin",
        "}",
        "set klt_net_wanted [dict create]",
        "set klt_net_nets [dict create]",
        "foreach klt_net [get_nets -hierarchical *] {",
        "    dict set klt_net_nets [get_full_name $klt_net] $klt_net",
        "}",
        "proc klt_net_measure {klt_i klt_kind klt_name} {",
        "    global klt_net_pins klt_net_nets klt_net_wanted",
        '    if {$klt_kind eq "pin"} {',
        "        if {![dict exists $klt_net_pins $klt_name]} {",
        f'            puts "{_RECORD}\\t$klt_i\\tstatus\\tnot_found"',
        "            return",
        "        }",
        "        set klt_pin [dict get $klt_net_pins $klt_name]",
        "        if {![$klt_pin is_driver]} {",
        f'            puts "{_RECORD}\\t$klt_i\\tstatus\\tnot_a_driver"',
        "            return",
        "        }",
        # A top-level port's net hangs off its terminal. `get_nets
        # -of_objects` answers a one-element `NULL` list for a port and for an
        # unconnected pin, so neither is detectable by its length.
        "        set klt_net NULL",
        "        if {![$klt_pin is_top_level_port]} {",
        "            set klt_net [$klt_pin net]",
        "        } elseif {[$klt_pin term] ne {NULL}} {",
        "            set klt_net [[$klt_pin term] net]",
        "        }",
        "        if {$klt_net eq {NULL}} {",
        f'            puts "{_RECORD}\\t$klt_i\\tstatus\\tunconnected"',
        "            return",
        "        }",
        "    } elseif {[dict exists $klt_net_nets $klt_name]} {",
        "        set klt_net [dict get $klt_net_nets $klt_name]",
        "    } else {",
        f'        puts "{_RECORD}\\t$klt_i\\tstatus\\tnot_found"',
        "        return",
        "    }",
        f'    puts "{_RECORD}\\t$klt_i\\tnet\\t[get_full_name $klt_net]"',
        "    set klt_cap [$klt_net capacitance [sta::cmd_scene] max]",
        f'    puts "{_RECORD}\\t$klt_i\\tcap\\t[sta::capacitance_sta_ui $klt_cap]"',
        "    set klt_iter [$klt_net connected_pin_iterator]",
        "    while {[$klt_iter has_next]} {",
        "        set klt_pin [$klt_iter next]",
        "        if {[$klt_pin is_hierarchical]} {",
        "            continue",
        "        }",
        "        dict set klt_net_wanted [get_full_name $klt_pin] 1",
        "        set klt_rise {}",
        "        set klt_fall {}",
        "        foreach klt_vertex [$klt_pin vertices] {",
        "            foreach {klt_edge klt_var} {rise klt_rise fall klt_fall} {",
        "                set klt_slew [sta::time_sta_ui "
        "[$klt_vertex slew $klt_edge max]]",
        "                if {[set $klt_var] eq {} || $klt_slew > [set $klt_var]} {",
        "                    set $klt_var $klt_slew",
        "                }",
        "            }",
        "        }",
        f'        puts "{_RECORD}\\t$klt_i\\tpin\\t[get_full_name $klt_pin]'
        "\\t[$klt_pin is_driver]\\t[$klt_pin is_load]"
        "\\t[::sta::is_ideal_clock $klt_pin]"
        "\\t[::sta::pin_sim_logic_value $klt_pin]"
        '\\t$klt_rise\\t$klt_fall"',
        "    }",
        "    $klt_iter finish",
        "}",
        f'puts "{_BEGIN}"',
        f"foreach {{klt_i klt_kind klt_name}} [list {words}] {{",
        "    if {[catch {klt_net_measure $klt_i $klt_kind $klt_name} klt_msg]} {",
        f'        puts "{_RECORD}\\t$klt_i\\terror\\t'
        '[string map [list \\n { } \\t { }] $klt_msg]"',
        "    } else {",
        f'        puts "{_RECORD}\\t$klt_i\\tdone"',
        "    }",
        "}",
    ]
    # After every selection has named its pins.
    for _key, record, _unit, flag in _CLASSES:
        lines += _check_table_lines(record, flag)
    lines.append(f'puts "{_END}"')
    return lines
