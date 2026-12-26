"""The parts of a ``klt pex --dry-run`` report that are pure functions of
the invocation (issues #5464, #5511): the ``legs[]`` it would run and the
``not_checked[]`` codes it must name.

Moved out of :mod:`klayout_tools.pex_dry_run` when issue #11236's
``--parasitics-file`` preflight needed room under the file-size ratchet.
Nothing here reads a file or an extraction; the dry run owns every check.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from .parasitics_file import recorded_deck_options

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


def not_checked(
    *,
    tie_nets: Sequence[tuple[str, str]] | None,
    command: Sequence[str] | None,
    flatten_schematic: bool,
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
    return codes


def legs(device_only_leg: bool) -> list[str]:
    """The measurement legs this invocation would run. Every leg expands to
    the same unit list -- the extracted and device-only requests are deep
    copies of the testbench request with only the DUT netlist swapped (see
    ``pex._prepare_dut_swapped_request``)."""
    return ["schematic", "extracted"] + (["device-only"] if device_only_leg else [])


def resolved_deck_options(
    deck_name: str | None,
    deck_options: Mapping[str, str] | None,
    parasitics_file: str | None,
) -> dict[str, str]:
    """The fully-resolved deck-option mapping this invocation would extract
    with -- the same one ``provenance.deck.options`` records."""
    from .decks import resolve_deck_option_values

    if deck_name is None:  # the file is the deck: only what the caller passed
        return dict(deck_options or {})
    if parasitics_file is not None:
        return recorded_deck_options(deck_name, deck_options)
    try:
        return dict(
            resolve_deck_option_values(deck_name, deck_options, parasitics=True)
        )
    except Exception:  # pragma: no cover -- the deck resolved moments ago
        return dict(deck_options or {})
