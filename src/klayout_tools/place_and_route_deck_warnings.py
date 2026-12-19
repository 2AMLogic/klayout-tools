"""Deck-known configuration warnings for ``klt place-and-route`` (issue #7311).

Every other ``warnings[]`` producer reports what the run's DEF was *measured*
to contain (:mod:`klayout_tools.place_and_route_power_audit`) or what the
request left out (antenna repair, the clock constraint, the layer map). None
of them could say "this accepted request shape is known to trip the bundled
deck" -- which two gf180mcu shapes are:

- an explicit ``power.connects[].split_cuts``: the ORFS
  ``-split_cuts {Metal3 0.128}`` tuning left 2,624
  ``metal2/3/4.ongrid.1``, ``via2/via3.ongrid.1`` and ``via2/via3.width.1``
  hits under ``klt drc --deck gf180mcu`` on a routed ``gcd`` (#4301), which
  is why the ``gf180mcu_*_6M`` presets omit it;
- the ``tapcell -distance`` pitch against the deck's 15 um 5 V/6 V
  ``comp.tap_distance.{nwell,psub}.mv.1`` tap reach (#3793). This trigger
  fires when the effective pitch exceeds the reach. The pitch comes from
  ``power.tapcell.distance_um`` when set, then ``library.tapcell.distance_um``,
  then the built-in library pitch (15 um for both libraries since #9238).

:func:`deck_warnings` derives the static entries from the validated request
and its ``power`` echo alone -- no refusal, no default change -- so
``status``, exit code and ``route_drc_violation_count`` keep their meanings,
and the CLI mirrors the entries to stderr like every other ``warnings[]``
string. Issue #9239 adds the measured counterpart of the first shape: when a
run applied ``split_cuts`` on a gf180mcu library and reached the ``"route"``
stage, :mod:`klayout_tools.place_and_route_split_cuts` runs the deck's seven
split-cut rules on the merged GDS (``power.split_cuts_drc``) and
:func:`split_cuts_deck_warning` carries the result in place of the static
entry, which stays only while the deck evidence is unavailable. The module
lives outside ``place_and_route.py`` to keep that file under its size ceiling
(the ``place_and_route_unconstrained.py`` precedent).
"""

from __future__ import annotations

from typing import Any

from .decks import TapDistanceSpec, get_deck

#: The gf180mcu 5 V standard-cell libraries both triggers are stated for.
#: Every other supported library is out of scope: the measured ``-split_cuts``
#: evidence and the MV tap-distance rules are both gf180mcu facts.
GF180MCU_MV_LIBRARIES = ("gf180mcu_fd_sc_mcu9t5v0", "gf180mcu_fd_sc_mcu7t5v0")

#: The deck both triggers are measured against.
GF180MCU_DECK = "gf180mcu"

#: The one ``-split_cuts`` value measured against that deck (#4301, on a
#: routed ``gcd``). Any other value is *unverified*, not clean.
MEASURED_DIRTY_SPLIT_CUTS = ("Metal3", 0.128)

#: ``klt drc --deck gf180mcu`` rule ids the measured ``-split_cuts`` run
#: tripped on the PDN via stacks (``VIA_via2_3_*`` cells and their landing
#: pads).
SPLIT_CUTS_DRC_RULES = (
    "metal2.ongrid.1",
    "metal3.ongrid.1",
    "metal4.ongrid.1",
    "via2.ongrid.1",
    "via3.ongrid.1",
    "via2.width.1",
    "via3.width.1",
)

#: ``power.split_cuts_drc`` statuses that are a *measured* deck verdict
#: (issue #9239): ``deck_warnings` then leaves out the static ``-split_cuts``
#: entry, whose "other split_cuts values are unverified" claim the measured
#: result answers, and the measured entry (``place_and_route_split_cuts.
#: deck_warning``) takes its place. ``not_checked`` -- a deck error, a split
#: outside the selected rules' scope, a rule that did not run -- keeps the
#: static entry as the fallback.
SPLIT_CUTS_MEASURED_STATUSES = frozenset({"violations", "clean_partial"})

_SPLIT_CUTS_DECK_WARNING = "split_cuts deck warning (issue #9239): "


#: The deck's 5 V/6 V tap-reach rules (DRM ``DF.13_MV``/``DF.14_MV``, added by
#: #3793) that apply to the 5 V cells both libraries above are made of.
TAP_DISTANCE_MV_RULES = (
    "comp.tap_distance.nwell.mv.1",
    "comp.tap_distance.psub.mv.1",
)


def _um(value: float) -> str:
    """``15.0``/``100``/``12.5`` -> ``15``/``100``/``12.5``."""
    return f"{value:g}"


def gf180mcu_mv_tap_distance_um() -> float | None:
    """The deck's own 5 V/6 V tap reach in um, read from its rule table
    rather than restated as a second literal, so the warning and ``klt drc``
    cannot drift apart. ``None`` when the deck no longer declares those
    rules -- the warning then stays silent instead of citing rules that do
    not exist."""
    limits = [
        rule.region_spec.max_distance_um
        for rule in get_deck(GF180MCU_DECK)
        if rule.id in TAP_DISTANCE_MV_RULES
        and isinstance(rule.region_spec, TapDistanceSpec)
    ]
    return min(limits) if limits else None


def split_cuts_warning(layer: str, width_um: float, lower: str, upper: str) -> str:
    """The ``-split_cuts`` entry for the ``add_pdn_connect`` between
    ``lower`` and ``upper``. The measured-dirty claim names only the ORFS
    value it was measured on; the applied value is named separately."""
    measured_layer, measured_width = MEASURED_DIRTY_SPLIT_CUTS
    return (
        "gf180mcu deck warning (issue #7311): request.power.connects applied "
        f"add_pdn_connect -split_cuts {{{layer} {width_um}}} between {lower} "
        f"and {upper}; klt drc --deck {GF180MCU_DECK} is measured DRC-dirty "
        f"for -split_cuts {{{measured_layer} {measured_width}}} (issue #4301: "
        + ", ".join(SPLIT_CUTS_DRC_RULES)
        + " on the PDN via stacks) and other split_cuts values are unverified; "
        "the gf180mcu_9t_6M and gf180mcu_7t_6M presets deliberately omit "
        "split_cuts; route_drc_violation_count 0 is OpenROAD's own check only, "
        f"so run klt drc --deck {GF180MCU_DECK} on gds_path"
    )


def tap_distance_warning(
    distance_um: float, limit_um: float, override_um: float | None
) -> str:
    """The tap-pitch entry for an effective ``distance_um`` above the deck's
    ``limit_um``. ``override_um`` is the validated power-level override.
    With no override, “the per-library default” covers both a pitch declared
    in ``library.tapcell`` and the built-in library pitch. OpenROAD uses this
    pitch for placement. The deck measures the resulting cell-to-tap distance."""
    source = (
        "a request.power.tapcell.distance_um override"
        if override_um is not None
        else "the per-library default"
    )
    nwell_rule, psub_rule = TAP_DISTANCE_MV_RULES
    return (
        "gf180mcu deck warning (issue #7311): effective tapcell pitch "
        f"{_um(distance_um)} um ({source}) exceeds the {_um(limit_um)} um reach "
        f"of klt drc --deck {GF180MCU_DECK}'s {nwell_rule} and {psub_rule} "
        "rules (5V/6V cells), so the placed design may fail them; the pitch "
        "is a placement input, not a measured diffusion-to-tap distance -- "
        f"run klt drc --deck {GF180MCU_DECK} on gds_path, or lower "
        "request.power.tapcell.distance_um"
    )


def _tap_distance_warning(
    power: dict[str, Any], power_info: dict[str, Any]
) -> str | None:
    distance_um = power_info["tapcell_distance_um"]
    limit_um = gf180mcu_mv_tap_distance_um()
    if distance_um is None or limit_um is None or distance_um <= limit_um:
        return None
    return tap_distance_warning(distance_um, limit_um, power["tapcell_distance_um"])


def split_cuts_deck_warning(result: dict[str, Any] | None) -> str | None:
    """The ``warnings[]`` entry for a ``power.split_cuts_drc`` block (issue
    #9239, built by :mod:`klayout_tools.place_and_route_split_cuts`): the
    measured per-rule counts for ``"violations"``, the reason for
    ``"not_checked"``, and nothing for ``"clean_partial"`` or ``None``."""
    if result is None or result["status"] == "clean_partial":
        return None
    if result["status"] == "not_checked":
        return (
            f"{_SPLIT_CUTS_DECK_WARNING}power.split_cuts_drc is not_checked: "
            f"{result['reason']}"
        )
    counts = ", ".join(
        f"{rule} {count}" for rule, count in result["rule_counts"].items() if count
    )
    return (
        f"{_SPLIT_CUTS_DECK_WARNING}power.split_cuts_drc measured "
        f"{result['violation_count']} hits on the routed gds_path with klt drc "
        f"--deck {GF180MCU_DECK} --rules {' '.join(SPLIT_CUTS_DRC_RULES)} "
        f"({counts}); route_drc_violation_count covers signal routing only, so it "
        "does not include the PDN -- omit power.connects[].split_cuts to restore "
        "ordinary via arrays"
    )


def _split_cuts_measured(power_info: dict[str, Any]) -> bool:
    """``True`` when ``power.split_cuts_drc`` (issue #9239) carries a
    measured verdict for this run's ``-split_cuts`` -- absent (``None``:
    pre-route stage or non-gf180mcu library) and ``not_checked`` are not."""
    result = power_info.get("split_cuts_drc") or {}
    return result.get("status") in SPLIT_CUTS_MEASURED_STATUSES


def deck_warnings(
    cell_library: str,
    power: dict[str, Any] | None,
    power_info: dict[str, Any],
) -> list[str]:
    """The gf180mcu ``warnings[]`` entries for one run: for every
    ``power.connects[]`` echo entry that carries ``split_cuts``, the static
    #7311 entry -- unless ``power.split_cuts_drc`` measured the deck (issue
    #9239), in which case that block's own entry
    (:func:`split_cuts_deck_warning`) takes its place -- then the tap-pitch
    entry when the effective pitch exceeds the deck's MV reach. ``[]`` unless
    ``cell_library`` is a :data:`GF180MCU_MV_LIBRARIES` entry and
    ``request.power`` was supplied.

    ``power`` is the validated ``request.power`` block (``None`` when the
    request omitted it) and ``power_info`` the response's ``power`` echo, so
    the strings name exactly what ``power.connects``/``power.
    tapcell_distance_um`` report for the same run."""
    if power is None or cell_library not in GF180MCU_MV_LIBRARIES:
        return []
    measured = _split_cuts_measured(power_info)
    warnings = [
        split_cuts_warning(
            connect["split_cuts"]["layer"],
            connect["split_cuts"]["width_um"],
            *connect["layers"],
        )
        for connect in power_info["connects"]
        if connect.get("split_cuts") is not None and not measured
    ]
    deck_warning = split_cuts_deck_warning(power_info.get("split_cuts_drc"))
    if deck_warning is not None:
        warnings.append(deck_warning)
    tap_warning = _tap_distance_warning(power, power_info)
    if tap_warning is not None:
        warnings.append(tap_warning)
    return warnings
