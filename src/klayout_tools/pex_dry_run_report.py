"""The parts of a ``klt pex --dry-run`` report that are pure functions of
the invocation (issues #5464, #5511): the ``legs[]`` it would run and the
deck options it would extract with.

Moved out of :mod:`klayout_tools.pex_dry_run` when issue #11236's
``--parasitics-file`` preflight needed room under the file-size ratchet.
Nothing here reads a file or an extraction; the dry run owns every check.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .parasitics_file import recorded_deck_options
from .parasitics_temperature import REPORT_KEY, temperature_warnings


def legs(device_only_leg: bool) -> list[str]:
    """The measurement legs this invocation would run. Every leg expands to
    the same unit list -- the extracted and device-only requests are deep
    copies of the testbench request with only the DUT netlist swapped (see
    ``pex._prepare_dut_swapped_request``)."""
    return ["schematic", "extracted"] + (["device-only"] if device_only_leg else [])


def coefficient_fields(
    file_out: Mapping[str, Any], repo_root: str | None
) -> dict[str, Any]:
    """The additive coefficient fields the preflight collected in ``file_out``:
    ``parasitics_file`` (issue #11236) and ``resistance_temperature`` (issue
    #12122), each present only when its flags were given."""
    fields: dict[str, Any] = {}
    if "coefficient_file" in file_out:
        loaded = file_out["coefficient_file"]
        fields["parasitics_file"] = loaded.report_block(repo_root=repo_root)
    if REPORT_KEY in file_out:
        fields[REPORT_KEY] = file_out[REPORT_KEY].report_block(repo_root)
        if warnings := temperature_warnings(fields[REPORT_KEY]):
            fields["warnings"] = warnings
    return fields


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
