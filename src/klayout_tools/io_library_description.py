"""The ``klt.io_library/1`` vocabulary (issue #11567).

This module owns what the rest of the ``klt chip`` loader shares: the
description's format identifier, the role and io_type vocabularies, the
``chip.*`` finding codes with their ``checks[]`` rows, and the
:class:`IoLibraryError` the loader raises. The hand validation that applies
them lives in :mod:`klayout_tools.io_library_description_rules`. Split out of
:mod:`klayout_tools.io_library` (which orchestrates the load) so the
siblings import a leaf and never each other.

Pure: no file is opened, no ``klayout.db``, no PDK.
"""

from __future__ import annotations

from typing import Any

#: Description format identifier (see ``docs/schemas/io-library.schema.json``).
IO_LIBRARY_SCHEMA = "klt.io_library/1"

#: ``schema_version`` of the ``io_library`` report block the loader returns --
#: versioned per command like every ``klt`` payload.
IO_LIBRARY_REPORT_VERSION = 1

PAD_ROLES = frozenset(
    {"signal_in", "signal_out", "signal_bidir", "analog", "power", "ground"}
)
ROLES = PAD_ROLES | {"filler", "breaker", "corner"}
SUPPLY_ROLES = frozenset({"power", "ground"})
SIGNAL_ROLES = PAD_ROLES - SUPPLY_ROLES
IO_TYPES = ("signal_in", "signal_out", "signal_bidir", "analog")

#: ``limit_kind`` of a limit read from Liberty ``drive_current`` (design note
#: section 12 row 2a) -- a drive strength, not the DRM's absolute maximum --
#: and of one a project curated from a cited document.
LIBERTY_LIMIT_KIND = "liberty_drive_current"
CURATED_LIMIT_KIND = "curated"


class IoLibraryError(Exception):
    """The I/O library description could not be loaded: an unreadable or
    structurally invalid description, a PDK that does not resolve, or a
    library view (LEF, Liberty, GDS, layer map) the install does not carry.

    The CLI turns this into a clean stderr message + exit code 1, never a
    traceback. A claim the views contradict is *not* this exception -- it is
    a finding (:func:`finding`).
    """


def finding(
    code: str,
    message: str,
    *subjects: tuple[str, str],
    location_um: list[float] | None = None,
) -> dict[str, Any]:
    """One ``chip.*`` finding in the result envelope's shape (design note
    section 4): ``subjects`` are ``(kind, name)`` pairs, ``kind`` one of
    ``cell``/``pin``."""
    return {
        "code": code,
        "severity": "error",
        "message": message,
        "location_um": location_um,
        "subjects": [{"kind": kind, "name": name} for kind, name in subjects],
    }


#: The ``checks[]`` rows of the library check, in report order, each with the
#: finding codes it owns: a row is ``fail`` when any of its codes fired.
CHECKS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "lef_macro",
        (
            "chip.cell_lef_missing",
            "chip.cell_gds_missing",
            "chip.cell_size_missing",
            "chip.pad_terminal_unknown",
        ),
    ),
    (
        "pad_access",
        (
            "chip.pad_access_ambiguous",
            "chip.bond_opening_missing",
            "chip.bond_opening_undersized",
            "chip.bond_pad_misplaced",
            "chip.bond_seam_open",
            "chip.core_terminal_not_signal",
            "chip.label_not_in_stream",
        ),
    ),
    ("modes", ("chip.mode_terminal_unknown",)),
    (
        "rails",
        (
            "chip.rail_unknown",
            "chip.rail_role_mismatch",
            "chip.feed_rail_invalid",
            "chip.feed_not_in_stream",
            "chip.joins_not_in_stream",
            "chip.breaker_rail_mismatch",
        ),
    ),
    ("liberty_pad_current", ("chip.pad_current_liberty_mismatch",)),
    ("esd_structures", ("chip.esd_structure_not_in_stream",)),
    (
        "library_policy",
        (
            "chip.unused_cell_invalid",
            "chip.filler_policy_invalid",
            "chip.input_hash_mismatch",
        ),
    ),
)


def checks_from_findings(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ``checks[]`` rows for ``findings``: one per :data:`CHECKS` entry,
    ``fail`` when any of its codes fired."""
    counts: dict[str, int] = {}
    for entry in findings:
        counts[entry["code"]] = counts.get(entry["code"], 0) + 1
    rows = []
    for name, codes in CHECKS:
        fired = sum(counts.get(code, 0) for code in codes)
        rows.append(
            {
                "name": name,
                "status": "fail" if fired else "pass",
                "finding_count": fired,
            }
        )
    return rows


__all__ = [
    "CHECKS",
    "CURATED_LIMIT_KIND",
    "IO_LIBRARY_REPORT_VERSION",
    "IO_LIBRARY_SCHEMA",
    "IO_TYPES",
    "LIBERTY_LIMIT_KIND",
    "PAD_ROLES",
    "ROLES",
    "SIGNAL_ROLES",
    "SUPPLY_ROLES",
    "IoLibraryError",
    "checks_from_findings",
    "finding",
]
