"""``klt pex --tie-net``: merging reported unbiased body nets into schematic
nets (issue #4245), split out of :mod:`klayout_tools.pex` for its
file-size ratchet when ``--digital-in-place`` (#10244) was added -- the
``signoff_yield_disclosure`` precedent: moved verbatim, depending on nothing
in the module they were split out of, re-imported there by name so
``pex.<name>`` keeps resolving.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .pex_errors import PexError


def _validate_tie_nets(
    ties: Sequence[tuple[str, str]], extract_report: Mapping[str, Any]
) -> None:
    """Reject a ``--tie-net`` whose extracted half is not one of the
    extraction's own unbiased nets (issue #4245), naming the valid ones.

    Confining the flag to reported floating bodies stops it rewriting
    arbitrary nets of the extracted netlist.
    """
    valid = sorted(
        {e["net"] for e in extract_report.get("unbiased_pmos_body_nets") or []}
    )
    for extracted, _schematic in ties:
        if extracted not in valid:
            listing = (
                ", ".join(repr(net) for net in valid)
                if valid
                else "none -- this extraction reported no unbiased net"
            )
            raise PexError(
                f"--tie-net: {extracted!r} is not an unbiased well/body net of "
                f"this extraction (valid: {listing}). Anonymous net names are "
                "synthesized per extraction; read them from "
                "`body_bias.unbiased_nets` of an untied run.",
                code="invalid_tie_net",
            )


def _apply_tie_nets(netlist_path: str, ties: Sequence[tuple[str, str]]) -> None:
    """Merge each tied extracted net into its schematic net, in place, in
    ``netlist_path`` (issue #4245).

    Only whole whitespace-delimited tokens on device/instance cards are
    rewritten (never comments, directives or ``name=value`` parameters), and
    all ties are applied in one pass so a chain such as ``a=b`` / ``b=c``
    cannot cascade.
    """
    mapping = dict(ties)
    pattern = re.compile(
        r"(?<!\S)(" + "|".join(re.escape(n) for n in mapping) + r")(?!\S)"
    )
    with open(netlist_path, encoding="utf-8", newline="") as handle:
        lines = handle.read().splitlines(keepends=True)
    seen: set[str] = set()

    def swap(match: re.Match[str]) -> str:
        seen.add(match.group(1))
        return mapping[match.group(1)]

    out = [
        line if line.lstrip().startswith(("*", ".")) else pattern.sub(swap, line)
        for line in lines
    ]
    missing = [net for net in mapping if net not in seen]
    if missing:
        raise PexError(
            f"--tie-net: {missing[0]!r} does not appear on any device card of "
            f"the extracted netlist {netlist_path}",
            code="invalid_tie_net",
        )
    with open(netlist_path, "w", encoding="utf-8", newline="") as handle:
        handle.write("".join(out))


def _tie_nets_in_legs(
    ties: Sequence[tuple[str, str]] | None,
    extract_report: Mapping[str, Any],
    extracted_netlist_path: str,
    device_only_netlist_path: str | None,
) -> None:
    """Validate ``ties`` against the extraction, then apply them to every
    netlist a simulated leg reads (issue #4245). A no-op when ``ties`` is empty.
    """
    if not ties:
        return
    _validate_tie_nets(ties, extract_report)
    _apply_tie_nets(extracted_netlist_path, ties)
    if device_only_netlist_path is not None:
        _apply_tie_nets(device_only_netlist_path, ties)
