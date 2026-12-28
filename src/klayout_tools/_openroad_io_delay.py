"""Scalar ``set_input_delay``/``set_output_delay`` Tcl, shared by ``klt sta``
and ``klt place-and-route`` (issue #10055).

Each verb kept its own copy of this emission (issues #1865, #4913), so a
change to one had to be repeated in the other, and the copies had drifted:
only the ``clk`` spelling was ever compared. Both now call
:func:`io_delay_lines` and each supplies what stays its own -- the rendered
``get_ports`` argument of the primary clock (``klt sta`` passes the bare Tcl
literal, ``klt place-and-route`` a Tcl list for a name that needs one) and,
for ``klt place-and-route``, that of every secondary clock which must also
leave the input set. The port-less (virtual) clock, the per-port maps and the
request validation stay with their verbs.

Without these lines, a design whose only timing paths run *input port ->
register* and *register -> output port* (a pipeline stage, a registered
interface adapter, an IO/boundary block, the first slice of any design built
bottom-up) has no constrained startpoint or endpoint at all: every slack
field in the response degrades to OpenSTA's own unconstrained sentinel
(``1e+39``), which is a *positive* number and so reads to a naive pass/fail
gate as "timing closed with enormous margin" on a design that was never
timed. ``create_clock`` alone is enough only for a design whose paths are all
register-to-register.
"""

from __future__ import annotations

from collections.abc import Iterable

from ._tcl import tcl_literal


def io_delay_lines(
    clock_port: str,
    clock_lookup: str,
    input_delay_ns: float | None,
    output_delay_ns: float | None,
    other_clock_lookups: Iterable[str] = (),
) -> list[str]:
    """``set_input_delay``/``set_output_delay`` -- issue #1865's
    ``constraints.input_delay_ns``/``.output_delay_ns``, each emitted only
    when given, so with neither set nothing is emitted.

    A scalar applies to *every* port on that side of the design, which is the
    overwhelmingly common case for a boundary block. ``clock_lookup`` is the
    primary clock's rendered ``get_ports`` argument and
    ``other_clock_lookups`` those of the other clocks to subtract from the
    input set; both are rendered by the caller.

    The non-clock input set is computed with the same plain-Tcl ``lsearch``
    idiom OpenROAD-flow-scripts' own ``constraint.sdc`` templates use, rather
    than a ``remove_from_collection`` this repo has not verified against the
    OpenSTA builds it targets: ``all_inputs`` includes the clock port itself,
    and an arrival time on the clock port is not what a caller asking for
    "input delay" means.
    """
    lines: list[str] = []
    if input_delay_ns is not None:
        lines += [
            f"set klt_clock_port [get_ports {clock_lookup}]",
            "set klt_non_clock_inputs "
            "[lsearch -inline -all -not -exact [all_inputs] $klt_clock_port]",
            *(
                "set klt_non_clock_inputs [lsearch -inline -all -not -exact "
                f"$klt_non_clock_inputs [get_ports {lookup}]]"
                for lookup in other_clock_lookups
            ),
            f"set_input_delay {input_delay_ns} "
            f"-clock {tcl_literal(clock_port)} $klt_non_clock_inputs",
        ]
    if output_delay_ns is not None:
        lines.append(
            f"set_output_delay {output_delay_ns} "
            f"-clock {tcl_literal(clock_port)} [all_outputs]"
        )
    return lines
