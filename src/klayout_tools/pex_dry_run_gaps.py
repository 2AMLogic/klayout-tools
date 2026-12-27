"""What ``klt pex --dry-run`` reports that it did not verify.

Lives outside ``pex_dry_run.py`` so that file stays under its size ceiling.
"""

from __future__ import annotations

from collections.abc import Sequence

#: Codes a dry run always reports in ``not_checked[]`` -- what no amount of
#: request validation can see without the extracted netlist. Documented in
#: ``docs/cli/pex.md``.
ALWAYS_NOT_CHECKED = (
    # Anything needing the extracted netlist: net-name selectors
    # (--critical-net, --mom-rlc-net) resolving to real nets, and whether the
    # label roles a deck reads are actually present in the layout.
    "extraction",
    # pin_count_mismatch / pin_order_mismatch / flat_dut_mismatch /
    # model_mismatch / instance_params_not_carried / device_delta -- all
    # compare the extracted netlist's own text.
    "netlist_diagnostics",
    # The extracted-side `klt sim` staging, which runs against a DUT-swapped
    # request pointing at a netlist that does not exist yet.
    "extracted_leg_preflight",
)


def _not_checked(
    *,
    tie_nets: Sequence[tuple[str, str]] | None,
    command: Sequence[str] | None,
    flatten_schematic: bool,
    bind_pins_by_name: bool,
) -> list[str]:
    """``not_checked[]``: the always-on codes plus one per flag whose effect
    only exists downstream of the extraction this run did not do."""
    codes = list(ALWAYS_NOT_CHECKED)
    if tie_nets:
        # --tie-net names a net of *this extraction's* body-bias report.
        codes.append("tie_nets")
    if command is not None:
        # --measure-command is deliberately not executed by a dry run.
        codes.append("measure_command")
    if flatten_schematic:
        # The flattener runs against the resolved schematic DUT at run time.
        codes.append("flatten_schematic")
    if bind_pins_by_name:
        # The port sets can only be compared with the extracted header.
        codes.append("bind_pins_by_name")
    return codes
