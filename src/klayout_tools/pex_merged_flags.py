"""The merged ``klt pex`` leg's own option, ``--unmapped-net-resistance``
(issue #12071): where it is refused, and the warning its default form raises
about the nets whose capacitors the R screens.

A leaf beside :mod:`klayout_tools.pex_runset` (whose
``refuse_unsupported`` calls the refusal), the ``klt pex`` command (which
refuses a ``--dry-run`` and checks a bare ``--attach`` against the submitted
form), :mod:`klayout_tools.pex_merged_leg` (which raises the warning after
the merge) and :mod:`klayout_tools.pex_asap7` (which carries it into
``klt pex``'s own ``warnings``).

A **private implementation module, not part of the public
API**.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from .extract_runset_flags import RUNSET_ENGINE
from .pex_async import FINGERPRINT_MISMATCH_CODE, MANIFEST_INVALID_CODE
from .pex_errors import PexError
from .pex_merged_terminals import SHIELDING, UNWRITTEN

#: The key a merged leg's report carries its warning about the nets whose
#: series R screens their capacitance under (issue #12071): the one string
#: ``klt pex`` copies into its own ``warnings``, like ``CRITICAL_NET_WARNINGS``.
SHIELDING_RESISTANCE_WARNINGS = "shielding_resistance_warnings"


def shielding_resistance_warnings(extract_report: Mapping[str, Any]) -> list[str]:
    """The ``shielding``-form warning of a merged leg's report (issue
    #12071), ``[]`` for every other report and for a merged leg that kept
    no net in that form."""
    return list(extract_report.get(SHIELDING_RESISTANCE_WARNINGS) or ())


def screening_nets(
    nodes: Mapping[int, str], hubs: Mapping[int, str], cards: Sequence[str]
) -> list[str]:
    """The written nodes of the nets whose series R screens a capacitor
    (issue #12071): those with a hub apart from the net's own node -- the
    ``shielding`` form -- that a positive ground or coupling capacitor among
    ``cards`` (each ``name node node value``) was written to. No current
    crosses the R to a hub with no capacitor, so it screens nothing."""
    loaded: set[str] = set()
    for card in cards:
        name, *ends, value = card.split()
        if name.startswith("C") and float(value) > 0.0:
            loaded.update(ends)
    return [nodes[c] for c, hub in hubs.items() if hub != nodes[c] and hub in loaded]


def carry_shielding_resistance_warning(report: dict[str, Any]) -> None:
    """Warn, on the merged report, about every net whose capacitance the
    ``shielding`` form of series R screens (:func:`screening_nets`, issue
    #12071), or put nothing on the report when there is none.

    ``extraction.net_correspondence.shielding_resistance_nets`` names the
    nets; the warning repeats them in prose and says what the form does to
    an AC or transient result. The R sits between the net's node and the hub
    holding its ground and coupling capacitors: no signal crosses it at DC,
    but the capacitors' current does. For a capacitance to AC ground, above
    1 / (2 pi R C) the net loads its driver as R rather than as C; what a
    coupling capacitance presents depends on its other end too. Either can be
    optimistic for stability and delay.
    Like the selector warnings it is appended to the report's own
    ``warnings`` and stashed under :data:`SHIELDING_RESISTANCE_WARNINGS` for
    ``klt pex``, whose ``warnings`` carry no other extraction warning."""
    nodes = list(
        (report.get("net_correspondence") or {}).get("shielding_resistance_nets") or ()
    )
    if not nodes:
        return
    warning = (
        f"merged leg: series R written in the shielding form on {', '.join(nodes)} "
        "-- one lumped R between each net's node and the hub holding its ground "
        "and coupling capacitors. No signal crosses it at DC, but in AC and "
        "transient analysis the capacitors' current does. For a capacitance "
        "to AC ground, above 1/(2 pi R C) the R screens the net's own "
        "capacitance and the net loads its driver as R rather than C; what a "
        "coupling capacitance presents also depends on the net at its other "
        "end, whose own R, if it has one, is in series. This can be optimistic "
        "for stability and delay. --unmapped-net-resistance unwritten leaves "
        "the capacitors on the net's node and reports the R as not written "
        "(issue #12071)"
    )
    report["warnings"].append(warning)
    report[SHIELDING_RESISTANCE_WARNINGS] = [warning]


def refuse_unmapped_net_resistance(value: str | None, *, merged: bool) -> None:
    """Refuse ``--unmapped-net-resistance`` (issue #12071) when ``value``
    names neither form, or unless ``merged`` says this is the merged runset
    route, the only one that honours it -- the route selector, which ``run_pex``
    consults before reading any input, and a ``--dry-run`` call it. ``None``,
    and nothing else, is the flag not given."""
    if value is None:
        return
    if value not in (SHIELDING, UNWRITTEN):
        raise PexError(
            f"--unmapped-net-resistance must be '{SHIELDING}' or "
            f"'{UNWRITTEN}', not {value!r}"
        )
    if merged:
        return
    raise PexError(
        "--unmapped-net-resistance is only used by the merged runset route "
        f"({RUNSET_ENGINE} with --deck or --parasitics-file), the only route "
        "that writes a matched net's series R between its node and its "
        "capacitor hub; see docs/cli/pex.md, 'Runset engine'"
    )


def check_attached_form(
    value: str | None, request: Mapping[str, Any], manifest: str
) -> None:
    """Refuse a recorded or typed ``--unmapped-net-resistance`` that a bare
    ``--attach`` of ``manifest`` could not honour (issue #12071). The attach
    restores the recorded ``request`` over the typed flags, so another form
    would be silently replaced by the submitted one. A request recording none
    (not given, or written before the option existed) was submitted as
    ``shielding``; any other recorded value than the two forms is an invalid
    manifest; a request off the merged route takes no typed form at all."""
    recorded = request.get("unmapped_net_resistance")
    if recorded not in (None, SHIELDING, UNWRITTEN):
        raise PexError(
            f"--attach: manifest '{manifest}' records unmapped_net_resistance "
            f"{json.dumps(recorded)}, which is neither '{SHIELDING}' nor "
            f"'{UNWRITTEN}', so the submitted run cannot be rebuilt; submit "
            "the run again",
            code=MANIFEST_INVALID_CODE,
            carried=(manifest,),
        )
    if value is None:
        return
    sources = request.get("deck") or request.get("parasitics_file")
    merged = request.get("engine") == RUNSET_ENGINE and bool(sources)
    refuse_unmapped_net_resistance(value, merged=merged)
    submitted = recorded or SHIELDING
    if value != submitted:
        raise PexError(
            f"--attach: '--unmapped-net-resistance {value}' is not the submitted "
            f"'--unmapped-net-resistance {submitted}' of manifest '{manifest}'; "
            "drop the flag to collect the submitted run, or submit a new run "
            "for the other form",
            code=FINGERPRINT_MISMATCH_CODE,
            carried=(manifest,),
        )
