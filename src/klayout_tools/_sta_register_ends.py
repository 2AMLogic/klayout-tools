"""The ``*_registers`` ends of ``klt sta``'s ``constraints.report_paths``
(issue #11198): the pieces
:func:`klayout_tools._sta_path_selectors.resolution_lines` adds to a
resolution block when an entry names one.

``from_registers`` / ``to_registers`` are a third endpoint kind beside the
``from`` / ``to`` patterns and ``from_port`` / ``to_port``: no pattern, but
every clocked register of the linked design that is not a hard macro. The
loop carries the side as kind ``regs`` and stores the engine's register list
in the same ``<tcl>_<side>(<i>)`` slot a pattern would, so the queries need
no special case; only the Tcl that fills the slot differs. There is no
rejection for such a side: an unclocked register is skipped rather than
named, and a design with none resolves to an empty list, which the queries
report as ``no_paths``.

Engine facts, measured on OpenROAD 26Q3-1510 (sky130A and ihp sg13g2):

- ``all_registers -cells`` lists flip-flops and latches, a hard macro included
  when its Liberty has a clocked output arc; an instance's ``ref_name`` is
  its cell name.
- ``get_property`` ``is_clock`` / ``clocks`` on a *power* pin (a Liberty
  that declares ``VDD``/``VSS``, as sg13g2's does) crashes the session, so
  ``direction`` is asked first.
- A variable a proc reads must be named ``::``-qualified: the macro list is
  set at the top level.
"""

from __future__ import annotations

from typing import Any

#: The register-endpoint keys (issue #11198): per side, a third alternative to
#: ``from`` / ``from_port`` (resp. ``to`` / ``to_port``). Only
#: ``constraints.report_paths`` takes them (:func:`validate_selections`'s
#: ``register_endpoints``).
REGISTER_KEYS = ("from_registers", "to_registers")


def has_register_endpoint(entry: dict[str, Any]) -> bool:
    """Whether one validated entry names ``*_registers`` at either end: the
    loop carries that side as kind ``regs``, resolved from the engine's
    register list instead of a pattern."""
    return any(key in entry for key in REGISTER_KEYS)


def register_side_resolution(side: str, tcl: str) -> list[str]:
    """The in-loop resolution of one side in the register form (issue
    #11198): the ``<tcl>_regs`` list for kind ``regs``, the pattern
    resolution for any other kind."""
    return [
        f'        if {{$klt_{side[0]}kind eq "regs"}} {{',
        f"            set {tcl}_{side}($klt_i) [{tcl}_regs]",
        "        } else {",
        *["    " + line for line in _pattern_resolution(side, tcl)],
        "        }",
    ]


def _pattern_resolution(side: str, tcl: str) -> list[str]:
    """The qualified-form resolution of one endpoint (the per-side half of
    the shared block's loop body): the resolver call, the unclocked-register
    and matched-nothing rejections, and the ``<tcl>_<side>`` assignment."""
    kind, key = f" $klt_{side[0]}kind", f"$klt_{side[0]}key"
    return [
        f"        lassign [{tcl}_end_objs $klt_{side}{kind}] "
        "klt_regs klt_unclk klt_pins",
        "        if {[llength $klt_unclk] > 0} {",
        f'            error "{key} unclocked_register '
        '[get_full_name [lindex $klt_unclk 0]]"',
        "        }",
        "        if {[llength $klt_regs] == 0 && [llength $klt_pins] == 0} {",
        f'            error "{key} matched_nothing"',
        "        }",
        f"        set {tcl}_{side}($klt_i) [concat $klt_regs $klt_pins]",
    ]


def register_proc_lines(tcl: str) -> list[str]:
    """The proc a ``*_registers`` end resolves through (issue #11198): every
    instance in the engine's own ``all_registers`` that is clocked (its clock
    pin carries an applied clock) and not a hard macro (its ``ref_name`` is
    in ``::<tcl>_macros``, the ``request.macros`` cell names -- global, as a
    proc must address it). ``direction`` is asked before ``is_clock`` /
    ``clocks``: on a power pin those two crash the engine."""
    return [
        f"proc {tcl}_regs {{}} {{",
        "    set klt_regs {}",
        "    foreach klt_c [all_registers -cells] {",
        "        if {[lsearch -exact "
        f"$::{tcl}_macros [get_property $klt_c ref_name]] >= 0}} {{ continue }}",
        "        foreach klt_p [get_pins -of_objects $klt_c] {",
        '            if {[get_property $klt_p direction] ne "input"} { continue }',
        "            if {![get_property $klt_p is_clock]} { continue }",
        "            if {[llength [get_property $klt_p clocks]] > 0} {",
        "                lappend klt_regs $klt_c",
        "                break",
        "            }",
        "        }",
        "    }",
        "    return $klt_regs",
        "}",
    ]
