"""Post-``read_spef`` driver evidence for ``klt sta`` (issues #3662, #11618).

``report_parasitic_annotation`` counts every driver OpenSTA holds no
parasitics for. Two kinds of driver can never carry parasitics and are split
out of the count that gates ``annotation_complete``: a **floating** output pin
on no net at all or on a driver-only dangling net, and a **loadless input**
-- a single top-level input port on a net with no instance terminal and no
other port, whose only driver is the port itself. The raw count is always
reported unchanged; only the gating value excludes them.

This module holds the evidence blocks' marker constants, the loadless-input
Tcl, the block parsers and the split. ``post_route_sta`` imports it to emit
and read the blocks, so the markers live here rather than there (that module
is under the per-file size ratchet, issue #2766).
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from ._sta_request_diag import extract_block

#: Brackets the leaf output pins that sit on no net at all (issue #3662) --
#: the "floating, untimed" drivers (CTS dummy-load cells' outputs) that
#: ``report_parasitic_annotation`` counts as unannotated but that can never
#: carry parasitics. See :func:`parse_floating_drivers`.
SPEF_FLOATING_DRIVERS_BEGIN = "===KLT_STA_FLOATING_DRIVERS_BEGIN==="
SPEF_FLOATING_DRIVERS_END = "===KLT_STA_FLOATING_DRIVERS_END==="
SPEF_FLOATING_DRIVER_PREFIX = "KLT_FLOATING_DRIVER"

# OpenSTA's report identifies drivers by name. Inventory every potential
# driver before emitting evidence, since ports and instance pins can print
# the same name (also within either group). Use the parser's normalization.
SPEF_FLOATING_DRIVER_LINES = (
    f'puts "{SPEF_FLOATING_DRIVERS_BEGIN}"',
    "proc klt_driver_key {obj} {",
    r'  return [string map [list \\ ""] [get_full_name $obj]]',
    "}",
    "proc klt_unique_driver {drivers obj} {",
    "  set key [klt_driver_key $obj]",
    "  return [expr {[dict exists $drivers $key]"
    " && [dict get $drivers $key] eq [list $obj]}]",
    "}",
    "set klt_drivers {}",
    "set klt_output_pins {}",
    "if {[catch {",
    "  foreach klt_port [get_ports -quiet *] {",
    "    if {![catch {get_property $klt_port direction} klt_dir]",
    '        && $klt_dir eq "output"} {continue}',
    "    dict lappend klt_drivers [klt_driver_key $klt_port] $klt_port",
    "  }",
    "  foreach klt_pin [get_pins -hierarchical *] {",
    "    if {[catch {get_property $klt_pin direction} klt_dir]} {set klt_dir unknown}",
    '    if {$klt_dir eq "input"} {continue}',
    "    dict lappend klt_drivers [klt_driver_key $klt_pin] $klt_pin",
    '    if {$klt_dir eq "output"} {lappend klt_output_pins $klt_pin}',
    "  }",
    "}]} {set klt_drivers {}}",
    "foreach klt_pin $klt_output_pins {",
    "  catch {",
    "    if {![klt_unique_driver $klt_drivers $klt_pin]} {continue}",
    "    set klt_nets [get_nets -quiet -of_objects $klt_pin]",
    "    set klt_floating [expr {[llength $klt_nets] == 0}]",
    "    if {!$klt_floating} {",
    "      set klt_net [lindex $klt_nets 0]",
    "      set klt_floating [expr {"
    "[llength [get_pins -quiet -of_objects $klt_net]] <= 1 "
    "&& [llength [get_ports -quiet -of_objects $klt_net]] == 0}]",
    "    }",
    "    if {$klt_floating} {",
    f'      puts "{SPEF_FLOATING_DRIVER_PREFIX} [get_full_name $klt_pin]"',
    "    }",
    "  }",
    "}",
    f'puts "{SPEF_FLOATING_DRIVERS_END}"',
)

#: Measured instance-pin counts on output drivers' nets (issue #3668).
SPEF_DRIVER_NETS_BEGIN = "===KLT_STA_DRIVER_NETS_BEGIN==="
SPEF_DRIVER_NETS_END = "===KLT_STA_DRIVER_NETS_END==="
SPEF_DRIVER_NET_PREFIX = "KLT_DRIVER_NET"

SPEF_DRIVER_NET_LINES = (
    f'puts "{SPEF_DRIVER_NETS_BEGIN}"',
    "foreach klt_pin $klt_output_pins {",
    # OpenSTA can return a one-element list holding a NULL net. Catch failed
    # lookups per pin so a failure leaves later drivers' evidence available.
    "  catch {",
    "    if {![klt_unique_driver $klt_drivers $klt_pin]} {continue}",
    "    set klt_nets [get_nets -quiet -of_objects $klt_pin]",
    "    if {[llength $klt_nets] == 1} {",
    "      set klt_net [lindex $klt_nets 0]",
    "      set klt_n [llength [get_pins -quiet -of_objects $klt_net]]",
    "      if {$klt_n > 0} {",
    f'        puts "{SPEF_DRIVER_NET_PREFIX} [get_full_name $klt_pin] $klt_n '
    '[get_full_name $klt_net]"',
    "      }",
    "    }",
    "  }",
    "}",
    f'puts "{SPEF_DRIVER_NETS_END}"',
)

#: Brackets the loadless input ports (issue #11618). OpenSTA counts the port
#: as an unannotated driver, but the net has no load for a SPEF to describe.
SPEF_LOADLESS_INPUTS_BEGIN = "===KLT_STA_LOADLESS_INPUTS_BEGIN==="
SPEF_LOADLESS_INPUTS_END = "===KLT_STA_LOADLESS_INPUTS_END==="
SPEF_LOADLESS_INPUT_PREFIX = "KLT_LOADLESS_INPUT"

#: The loadless-input evidence block (issue #11618), appended after
#: ``report_parasitic_annotation``'s own driver diagnostics. It applies the
#: design-side ``SPEF_SKIP_EXEMPT_NET`` predicate, measured net-first because
#: OpenSTA has no port-to-net query. ``get_ports -of_objects`` yields a
#: literal NULL for a supply pin OpenSTA does not model, and ``get_property``
#: on it logs an error even when caught -- ``sta::is_object`` filters it
#: first. ``getTermCount`` would count the port's own terminal, hence the
#: instance-only ``getITermCount``.
SPEF_LOADLESS_INPUT_LINES = (
    f'puts "{SPEF_LOADLESS_INPUTS_BEGIN}"',
    "foreach klt_net [get_nets -quiet *] {",
    "  catch {",
    "    set klt_ports [get_ports -quiet -of_objects $klt_net]",
    "    if {[llength $klt_ports] == 1} {",
    "      set klt_port [lindex $klt_ports 0]",
    "      if {[sta::is_object $klt_port]",
    "          && [klt_unique_driver $klt_drivers $klt_port]",
    '          && [get_property $klt_port direction] eq "input"',
    "          && [llength [get_pins -quiet -of_objects $klt_net]] == 0",
    "          && [[sta::sta_to_db_net $klt_net] getITermCount] == 0} {",
    f'        puts "{SPEF_LOADLESS_INPUT_PREFIX} [get_full_name $klt_port]"',
    "      }",
    "    }",
    "  } klt_loadless_inputs_msg",
    "}",
    f'puts "{SPEF_LOADLESS_INPUTS_END}"',
)

#: Upper bound on how many driver pins each ``*_driver_sample`` field echoes
#: -- a diagnostic sample, same style as ``design_nets_missing_sample``.
DRIVER_SAMPLE_LIMIT = 20


def _prefixed_block_lines(
    stdout: str, begin: str, end: str, prefix: str
) -> list[str] | None:
    """The text after ``prefix`` on every line of the ``begin``/``end`` block,
    or ``None`` when the block is absent (an older script / a run that never
    reached it)."""
    block = extract_block(stdout, begin, end)
    if block is None:
        return None
    marker = prefix + " "
    return [
        line.strip()[len(marker) :]
        for line in block.splitlines()
        if line.strip().startswith(marker)
    ]


def parse_floating_drivers(stdout: str) -> list[str] | None:
    """Output pins that sit on no net (issue #3662), from the
    :data:`SPEF_FLOATING_DRIVERS_BEGIN` block."""
    return _prefixed_block_lines(
        stdout,
        SPEF_FLOATING_DRIVERS_BEGIN,
        SPEF_FLOATING_DRIVERS_END,
        SPEF_FLOATING_DRIVER_PREFIX,
    )


def parse_loadless_inputs(stdout: str) -> list[str] | None:
    """Loadless input ports (issue #11618), each a top-level input port on a
    net with no instance terminal and no other port, or ``None`` when the
    block is absent -- in which case no unannotated driver is exempted on its
    account and the raw count keeps gating."""
    return _prefixed_block_lines(
        stdout,
        SPEF_LOADLESS_INPUTS_BEGIN,
        SPEF_LOADLESS_INPUTS_END,
        SPEF_LOADLESS_INPUT_PREFIX,
    )


def pin_key(pin: str) -> str:
    """Match engine spellings that differ only in backslash escaping."""
    return pin.replace("\\", "")


def driver_detail(
    stdout: str, sample: list[str] | None, gating_pins: list[str] | None
) -> list[dict[str, Any]] | None:
    """Describe a sampled driver's net only when its instance-pin count was
    observed and the name maps to a single driver."""
    if sample is None:
        return None
    driver_nets = _parse_driver_nets(stdout, sample, gating_pins or [])
    detail: list[dict[str, Any]] = []
    for pin in sample:
        count, name = driver_nets.get(pin_key(pin), (0, None))
        status = None
        if count == 1:
            status = "single_pin_net"
        elif count > 1:
            status = "net_with_other_pins"
        detail.append(
            {"pin": pin, "net_status": status, "net": name if count == 1 else None}
        )
    return detail


def _parse_driver_nets(
    stdout: str, sample: list[str], gating_pins: list[str]
) -> dict[str, tuple[int, str]]:
    if not sample:
        return {}
    listed_counts = Counter(map(pin_key, gating_pins))
    wanted = {key for key in map(pin_key, sample) if listed_counts[key] == 1}
    rows: dict[str, tuple[int, str]] = {}
    for line in (
        _prefixed_block_lines(
            stdout, SPEF_DRIVER_NETS_BEGIN, SPEF_DRIVER_NETS_END, SPEF_DRIVER_NET_PREFIX
        )
        or ()
    ):
        parts = line.split(" ", 2)
        key = pin_key(parts[0])
        if len(parts) == 3 and key in wanted and parts[1].isdigit():
            if key in rows:
                del rows[key]
                wanted.remove(key)
            else:
                rows[key] = (int(parts[1]), parts[2])
    return rows


def classify_unannotated_drivers(
    stdout: str,
    unannotated_drivers: int | None,
    unannotated_pins: list[str] | None,
) -> tuple[list[str] | None, list[str] | None, list[str] | None, int | None]:
    """Return floating, loadless, and gating rows in report order, plus the
    gating count. Exempt only a unique row with unique connectivity evidence.
    A short or missing listing leaves the raw count gating, and a missing
    evidence block disables just its own exemption."""
    if unannotated_pins is None or len(unannotated_pins) != unannotated_drivers:
        return (None, None, unannotated_pins, unannotated_drivers)

    floating = parse_floating_drivers(stdout)
    loadless = parse_loadless_inputs(stdout)
    floating_counts = Counter(map(pin_key, floating or ()))
    loadless_counts = Counter(map(pin_key, loadless or ()))
    listed_counts = Counter(map(pin_key, unannotated_pins))
    floating_pins: list[str] = []
    loadless_pins: list[str] = []
    gating_pins: list[str] = []
    for pin in unannotated_pins:
        key = pin_key(pin)
        if listed_counts[key] != 1 or floating_counts[key] + loadless_counts[key] != 1:
            gating_pins.append(pin)
        elif floating_counts[key]:
            floating_pins.append(pin)
        else:
            loadless_pins.append(pin)
    return (
        floating_pins if floating is not None else None,
        loadless_pins if loadless is not None else None,
        gating_pins,
        len(gating_pins),
    )
