"""The ``klt extract`` argv-value parsers that turn a repeatable flag's
string encoding into the ``run_extract`` parameter it names:
``--hierarchical-cells a,b``, ``--matched-group NAME=I1,I2`` and
``--resistance-path NET_ID FROM TO``. Also the usage rules for the flags
that need ``--parasitics`` and for the required ``--deck``.

Moved verbatim out of :mod:`klayout_tools.cli.extract_cmd` (file-size
ratchet, issue #11236). The request-document form normalizes its structured
fields into these same argv encodings (:mod:`klayout_tools.cli.
_extract_request`), so both forms run through these parsers unchanged.
"""

from __future__ import annotations

import argparse
from typing import Any

from ..extract import ExtractError
from ..extract_runset import RUNSET_ENGINE
from ..parasitics_file import layer_source_file
from ..parasitics_temperature import resistance_temperature_from_flags


def _require_deck(args: argparse.Namespace) -> None:
    """``--deck`` is required unless a module, a runset or a coefficient file
    with layers can supply the deck."""
    if args.engine != RUNSET_ENGINE and not any(
        (args.deck, args.deck_file, args.parasitics_file)
    ):
        raise ExtractError("argument --deck is required")


def _parse_hierarchical_cells(raw: str | None) -> tuple[str, ...]:
    """Parse the ``--hierarchical-cells`` flag's comma-separated value (issue
    #2722) into a tuple of cell names, ``()`` when the flag was omitted."""
    if raw is None:
        return ()
    names = tuple(name.strip() for name in raw.split(",") if name.strip())
    if not names:
        raise ExtractError(
            "--hierarchical-cells was given but contains no non-empty name "
            f"(got {raw!r}) -- pass a comma-separated list of cell names, "
            "e.g. --hierarchical-cells stage_a,stage_b"
        )
    return names


def _parse_matched_groups(raw: list[str] | None) -> dict[str, tuple[str, ...]] | None:
    """Parse the ``--matched-group`` flag's ``NAME=INST1,INST2[,...]``
    entries (issue #1018, repeatable) into a ``dict``, or ``None`` when the
    flag was never given.

    Raises :class:`ExtractError` for a malformed entry (no ``=``, a blank
    group name, or fewer than two non-empty instance names -- there is
    nothing to compare with just one), or for a group name repeated across
    two ``--matched-group`` flags -- a `dict` cannot represent that
    ambiguity, so it is caught here rather than silently keeping only the
    last occurrence (unlike ``--deck-option``'s intentional last-one-wins
    convention for a single scalar value).
    """
    if raw is None:
        return None
    groups: dict[str, tuple[str, ...]] = {}
    for entry in raw:
        name, sep, instances_raw = entry.partition("=")
        name = name.strip()
        if not sep or not name:
            raise ExtractError(
                f"--matched-group entry {entry!r} is not NAME=INST1,INST2 -- "
                "e.g. --matched-group mirror_leg=$1,$2"
            )
        if name in groups:
            raise ExtractError(
                f"--matched-group name {name!r} was given more than once -- "
                "declare every member of a group in a single "
                "--matched-group entry, e.g. "
                f"--matched-group {name}=$1,$2,$3"
            )
        instances = tuple(
            inst.strip() for inst in instances_raw.split(",") if inst.strip()
        )
        if len(instances) < 2:
            raise ExtractError(
                f"--matched-group {name!r} names {len(instances)} "
                "instance(s) -- a matched group needs at least two, e.g. "
                f"--matched-group {name}=$1,$2"
            )
        groups[name] = instances
    return groups


def _parse_resistance_paths(
    raw: list[list[str]] | None,
) -> list[tuple[int, str, str]] | None:
    """Parse the repeatable ``--resistance-path NET_ID FROM TO`` triples
    (issue #2765) into ``(net_id, from, to)`` tuples, or ``None`` when the
    flag was never given. ``NET_ID`` must be an integer
    ``parasitics.nets[].net_id``; ``FROM``/``TO`` are exact emitted node IDs
    (``terminals[].leg_net``), passed through verbatim.
    """
    if raw is None:
        return None
    queries: list[tuple[int, str, str]] = []
    for net_id_raw, source, target in raw:
        try:
            net_id = int(net_id_raw)
        except ValueError:
            raise ExtractError(
                f"--resistance-path NET_ID must be an integer "
                f"parasitics.nets[].net_id (got {net_id_raw!r})"
            ) from None
        queries.append((net_id, source, target))
    return queries


def _coefficient_args(args: argparse.Namespace) -> dict[str, Any]:
    """``run_extract``'s coefficient inputs: ``--parasitics-file`` (issue
    #11236) and the resistance-temperature pair (issue #12122)."""
    return {
        "parasitics_file": args.parasitics_file,
        "resistance_temperature": resistance_temperature_from_flags(
            args.resistance_temperature_c, args.resistance_tempco_file
        ),
    }


def _parasitics_usage_error(args: argparse.Namespace) -> str | None:
    """The requirement a parasitic-only flag breaks without ``--parasitics``
    (``--parasitic-variant``, and ``--parasitics-file`` -- issue #11236), or
    ``None``. The runset engine is left to refuse ``--parasitics-file`` by
    name itself, whichever other flags are given. Beside ``--deck`` a file
    declaring ``sub_metals`` changes connectivity, so it applies to a
    parasitic-free run too (issue #11529)."""
    if args.parasitics:
        return None
    if args.parasitic_variants:
        return "--parasitic-variant requires --parasitics"
    temperature = _coefficient_args(args)["resistance_temperature"]
    if temperature is not None and args.engine != RUNSET_ENGINE:
        return (
            "--resistance-temperature-c and --resistance-tempco-file require "
            "--parasitics"
        )
    if (
        args.parasitics_file
        and args.engine != RUNSET_ENGINE
        and (
            args.deck is None
            or layer_source_file(args.deck, args.parasitics_file) is None
        )
    ):
        return "--parasitics-file requires --parasitics"
    return None
