"""The ``options`` block of a ``klt lvs`` report (issues #1205, #10076).

Split out of :mod:`klayout_tools.lvs_report` so one function builds the block
both where a report is written (:func:`klayout_tools.lvs_report.
assemble_lvs_report`) and where ``klt lvs --backend batch`` checks that a
collected report answers the request it staged
(:mod:`klayout_tools.lvs_batch_echo`). The block is a function of the parsed
request options alone (:func:`klayout_tools.lvs_run_options.
_parse_lvs_run_options`), never of a compare result.
"""

from __future__ import annotations

from typing import Any

from .lvs_device_class_pairs import device_class_pairs_option
from .lvs_reference_parameters import strict_option_echo
from .lvs_replay import _compare_timeout_replay_options
from .lvs_resistor_offset import apply_resistor_fixed_offset_option


def options_echo(opts: Any) -> dict[str, Any]:
    """The report's ``options`` block for the parsed request options ``opts``.

    Issue #1205: every request option that shapes *what was compared*,
    echoed as resolved, so a committed report round-trips back into the
    request it came from (`_reconstruct_lvs_request`) instead of being
    re-run as a differently-shaped compare whose difference is then
    reported as drift. Keys are always present with their effective
    values (never omitted), matching `parameter_tolerance`'s own
    always-present discipline -- `parameter_tolerance` is repeated here
    so this block is a complete request-side view, while the top-level
    field above stays exactly where it has always been.

    Deliberately *not* echoed here: `options.keep_extracted` (an
    output-side flag -- it only controls whether the intermediate
    netlist is also written to disk, and is already visible as
    `environment.extracted_netlist`) and `options.netgen_timeout_s` (a
    runtime guard, not a compare input). Neither can change a verdict.

    `combine_devices` echoes the *resolved* request value, so it is a
    boolean for the bool shape and the (normalised) list of device-class
    names for issue #1370's list shape -- the same round-trip discipline
    every other key here follows.
    """
    return {
        "combine_devices": opts.combine_devices,
        # Issue #1552: `null` when the option was omitted, else the
        # resolved `{<circuit-name-glob>: <bool>}` mapping -- the same
        # always-present-but-nullable convention `netgen_setup` already
        # follows, since (unlike `combine_devices`) there is no
        # meaningful default value to echo instead of the option being
        # absent.
        "combine_devices_per_circuit": opts.combine_devices_per_circuit,
        # Issue #2682: the resolved retry budget (the parser's default
        # when omitted), echoed even when combining is off -- it
        # describes the configured budget, not retries consumed.
        "combine_devices_max_attempts": opts.combine_devices_max_attempts,
        "flatten_layout": opts.flatten_layout,
        "flatten_reference": opts.flatten_reference,
        # Issue #4165: present only when the caller set it, so a request
        # without the option produces a byte-identical report.
        **_compare_timeout_replay_options(
            {"compare_timeout_s": opts.compare_timeout_s}
        ),
        "netgen_setup": opts.netgen_setup_echo,
        "parameter_tolerance": opts.parameter_tolerance,
        # Issue #1928: `null` when the option was omitted, else the
        # resolved `{<device-class>: [<parameter>, ...]}` mapping -- the
        # same always-present-but-nullable convention
        # `combine_devices_per_circuit`/`netgen_setup` already follow.
        "compare_parameters": opts.compare_parameters,
        # Issue #9361: present only when the caller declared a pair, so a
        # request without the option produces a byte-identical report.
        **device_class_pairs_option(opts.device_class_pairs),
        # Issue #1952: `null` when the option was omitted (the check
        # still runs -- omitting it is the default-on case), else the
        # caller's own `true`/`false`/`{"expected_nets": {...}}` value
        # verbatim. Same always-present-but-nullable convention
        # `combine_devices_per_circuit`/`netgen_setup` follow; echoed
        # unresolved so a committed report round-trips back into the
        # request document it came from.
        "power_connectivity": opts.power_connectivity_echo,
        # Issue #2692: `null` when the option was omitted (the
        # form-dependent default applies -- on for
        # `reference.form: "gate-level-verilog"`, off elsewhere), else the
        # caller's own boolean verbatim. Same always-present-but-nullable
        # convention `power_connectivity` above follows, echoed unresolved
        # so a committed report round-trips back into the request document
        # it came from; what this run actually *did* is reported as the
        # `top_level_pin_anchoring` block (issue #8197) and as the
        # `topology.top_level_pins_anchored` disclosure in `mismatches[]`.
        "anchor_top_level_pins": opts.anchor_top_level_pins_echo,
        # Issue #2845: the effective boolean (`false` when omitted).
        "strict_top_level_pin_count": opts.strict_top_level_pin_count,
        # Issue #3650: the effective boolean (`false` when omitted).
        "compare_mos_flavour": opts.compare_mos_flavour,
        "ignore_mos_bulk": opts.ignore_mos_bulk,
        "supply_nets": opts.supply_nets,
        # Issue #2813: `null` when omitted, else the resolved
        # `{"nmos": <net>, "pmos": <net>}` bulk-tie policy (opt-in; the
        # applied ties are disclosed in `mismatches[]`).
        "finfet_bulk": opts.finfet_bulk,
        # Issue #8191: the effective boolean (`false` when omitted). The
        # applied normalisations are disclosed in `mismatches[]`.
        "normalize_stacks": opts.normalize_stacks,
        **apply_resistor_fixed_offset_option(opts.apply_resistor_fixed_offset),
        **({"derive_net_anchors": True} if opts.derive_net_anchors else {}),
        # Issue #10538: present only when the caller turned it on.
        **strict_option_echo(opts.strict_reference_parameters),
    }


__all__ = ["options_echo"]
