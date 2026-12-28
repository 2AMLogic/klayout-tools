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

from typing import Any

from ._sta_request_diag import extract_block, pin_key, timed_pins

#: Brackets the leaf output pins that sit on no net at all (issue #3662) --
#: the "floating, untimed" drivers (CTS dummy-load cells' outputs) that
#: ``report_parasitic_annotation`` counts as unannotated but that can never
#: carry parasitics. See :func:`parse_floating_drivers`.
SPEF_FLOATING_DRIVERS_BEGIN = "===KLT_STA_FLOATING_DRIVERS_BEGIN==="
SPEF_FLOATING_DRIVERS_END = "===KLT_STA_FLOATING_DRIVERS_END==="
SPEF_FLOATING_DRIVER_PREFIX = "KLT_FLOATING_DRIVER"

# OpenSTA's report identifies drivers by name. A literal port name can
# equal an instance pin's full name (e.g. both can print as ff/Q). Index
# ports that might drive and record collisions during the existing floating-pin
# walk. Match the escape normalization used by pin_key() in the parser.
SPEF_FLOATING_DRIVER_LINES = (
    f'puts "{SPEF_FLOATING_DRIVERS_BEGIN}"',
    "proc klt_driver_key {obj} {",
    r'  return [string map [list \\ ""] [get_full_name $obj]]',
    "}",
    "set klt_driver_names_known [expr {![catch {",
    "  set klt_port_keys {}",
    "  set klt_driver_clashes {}",
    "  foreach klt_port [get_ports -quiet *] {",
    "    if {![catch {get_property $klt_port direction} klt_dir]",
    '        && $klt_dir eq "output"} {continue}',
    "    dict set klt_port_keys [klt_driver_key $klt_port] 1",
    "  }",
    "  foreach klt_pin [get_pins -hierarchical *] {",
    "    if {[catch {get_property $klt_pin direction} klt_dir]} {set klt_dir unknown}",
    '    if {$klt_dir eq "input"} {continue}',
    "    set klt_key [klt_driver_key $klt_pin]",
    "    if {[dict exists $klt_port_keys $klt_key]} {",
    "      dict set klt_driver_clashes $klt_key 1",
    "      continue",
    "    }",
    '    if {$klt_dir ne "output"} {continue}',
    # An unavailable net lookup for one pin must not truncate the name inventory.
    "    catch {",
    "      set klt_nets [get_nets -quiet -of_objects $klt_pin]",
    "      set klt_floating [expr {[llength $klt_nets] == 0}]",
    "      if {!$klt_floating} {",
    "        set klt_net [lindex $klt_nets 0]",
    "        set klt_floating [expr {"
    "[llength [get_pins -quiet -of_objects $klt_net]] <= 1 "
    "&& [llength [get_ports -quiet -of_objects $klt_net]] == 0}]",
    "      }",
    "      if {$klt_floating} {",
    f'        puts "{SPEF_FLOATING_DRIVER_PREFIX} [get_full_name $klt_pin]"',
    "      }",
    "    }",
    "  }",
    "}]}]",
    f'puts "{SPEF_FLOATING_DRIVERS_END}"',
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
    "          && $klt_driver_names_known",
    "          && ![dict exists $klt_driver_clashes [klt_driver_key $klt_port]]",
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


def _prefixed_block_lines(stdout: str, begin: str, end: str, prefix: str):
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


def timed_sample(
    unannotated_pins: list[str] | None,
    floating: list[str] | None,
    loadless_inputs: list[str] | None = None,
) -> list[str] | None:
    """Capped sample of the unannotated drivers that gate -- the ones that
    are neither floating nor loadless input ports. ``None`` when the pin
    listing is unavailable."""
    pins = timed_pins(unannotated_pins, floating, loadless_inputs)
    return None if pins is None else pins[:DRIVER_SAMPLE_LIMIT]


def driver_detail(
    sample: list[str] | None, driver_nets: dict[str, tuple[int, str]]
) -> list[dict[str, Any]] | None:
    """Describe a sampled driver's net only when its instance-pin count was
    observed. An unmeasured pin can be a port or a failed output-pin lookup."""
    if sample is None:
        return None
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


def exempt_driver_splits(
    stdout: str,
    unannotated_drivers: int | None,
    unannotated_pins: list[str] | None,
) -> tuple[list[str] | None, list[str] | None, int | None]:
    """``(floating_unannotated, loadless_unannotated, gating)`` over OpenSTA's
    unannotated-driver listing.

    Issue #3662: a driver pin on no net can never carry parasitics and is on
    no timed path, so it is split out of the gating count. Issue #11618: a
    loadless input port is split out the same way -- the port is its net's
    only driver and the net has no load to annotate. Each split rests on its
    own evidence block plus a trustworthy pin listing (one that accounts for
    every reported driver); a missing block disables only that exemption, and
    without a trustworthy listing the raw count keeps gating, as before. The
    raw count is never rewritten -- only the gating value excludes them."""
    if unannotated_drivers is None or unannotated_pins is None:
        return (None, None, unannotated_drivers)
    if len(unannotated_pins) != unannotated_drivers:
        return (None, None, unannotated_drivers)
    floating_unannotated = _listed_exempt(
        unannotated_pins, parse_floating_drivers(stdout)
    )
    loadless_unannotated = _listed_exempt(
        unannotated_pins, parse_loadless_inputs(stdout)
    )
    exempt_keys = {pin_key(p) for p in floating_unannotated or []}
    exempt_keys.update(pin_key(p) for p in loadless_unannotated or [])
    return (
        floating_unannotated,
        loadless_unannotated,
        unannotated_drivers - len(exempt_keys),
    )


def _listed_exempt(
    unannotated_pins: list[str] | None, exempt: list[str] | None
) -> list[str] | None:
    """The unannotated drivers that fall in ``exempt`` (a floating-pin or
    loadless-input listing), in engine order; ``None`` when either listing is
    unknown, which leaves that exemption out of the gating split."""
    if unannotated_pins is None or exempt is None:
        return None
    exempt_keys = {pin_key(p) for p in exempt}
    return [p for p in unannotated_pins if pin_key(p) in exempt_keys]
