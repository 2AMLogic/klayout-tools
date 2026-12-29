"""The seed, start-state and deck-option entries of the ``klt sim`` resume
fingerprint.

Split out of :mod:`klayout_tools.sim_checkpoint` (size ratchet, #2766). Each
``_key_in_*`` helper adds to the fingerprint payload only when a corner point
carries the input it covers. ``sim_checkpoint`` re-exports the two Monte Carlo
seed defaults.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Any

from . import sim_mismatch_scale
from ._provenance import sha256_file
from .sim_corner_point import CornerPoint

DEFAULT_MC_SEED_SCOPE = "per_corner"
DEFAULT_MC_SEED_MODE = "derived"
DEFAULT_SAVE_MODE = "all"


def _key_in_initial_conditions(
    payload: dict[str, Any], corner_points: Sequence[CornerPoint]
) -> None:
    """Issue #3881: a start state changes the transient result, so a changed
    map must not reuse a stored one. Keyed in only when present, leaving every
    legacy fingerprint untouched."""
    ics = {
        point.corner_id: point.initial_conditions
        for point in corner_points
        if point.initial_conditions
    }
    if ics:
        payload["initial_conditions"] = ics


def _key_in_deck_options(
    payload: dict[str, Any],
    osdi_preload: Sequence[str],
    save_mode: str,
    ngspice_options: dict[str, Any] | None,
) -> None:
    """The deck options keyed in only when declared, so a request without them
    keeps its earlier fingerprint: a rebuilt ``.osdi`` (#2513), the saved set
    (#2732) and solver options (#3111), each of which changes a corner's
    result."""
    if osdi_preload:
        payload["osdi_preload_sha256"] = [sha256_file(p) for p in osdi_preload]
    if save_mode != DEFAULT_SAVE_MODE:
        payload["save_mode"] = save_mode
    if ngspice_options:
        payload["ngspice_options"] = ngspice_options


def _key_in_mc_mismatch_scale(
    payload: dict[str, Any], corner_points: Sequence[CornerPoint]
) -> None:
    """Issues #3942/#5486: corner IDs carry neither seeds nor the sigma scale,
    so a resume under another ``monte_carlo.mismatch_scale`` would reuse
    samples drawn at the old scale. Keyed in only when declared, as the
    ``(param, value)`` cards actually written -- one for a switch family, one
    per scanned sigma otherwise, so two sg13g2 runs differing only in the
    scale key differently."""
    mc_scales = sorted(
        {
            card
            for point in corner_points
            for card in sim_mismatch_scale.seed_cards(point.mc_seed)
        }
    )
    if mc_scales:
        payload["mc_mismatch_scale"] = mc_scales


def _key_in_mc_seed_options(
    payload: dict[str, Any], corner_points: Sequence[CornerPoint]
) -> None:
    """Issues #2899/#4173: corner IDs carry no seeds, so a resume under another
    ``monte_carlo.seed_scope`` / ``seed_mode`` would reuse samples drawn from
    other seeds. Each is keyed in off its default only, so an existing
    checkpoint stays valid for a request that omits the field."""
    for field, default, key in (
        ("seed_scope", DEFAULT_MC_SEED_SCOPE, "mc_seed_scope"),
        ("seed_mode", DEFAULT_MC_SEED_MODE, "mc_seed_mode"),
    ):
        values = {
            point.mc_seed[field]
            for point in corner_points
            if point.mc_seed and field in point.mc_seed
        } - {default}
        if values:
            payload[key] = sorted(values)


def _key_in_mc_seeds(
    payload: dict[str, Any], corner_points: Sequence[CornerPoint]
) -> None:
    """Issue #8390: corner IDs carry no seeds, so a resume under another
    ``monte_carlo.seed`` (or ``seed_mode``/``seed_scope``/``vary``) would
    reuse samples drawn from the old seed. Keys one digest over each sample's
    drawn ``process_seed``/``mismatch_seed``/``rndseed``, in corner order.
    Only when some point is a Monte Carlo sample, so a non-MC fingerprint is
    unchanged; an existing MC checkpoint or shard map stops matching once."""
    rows = [
        [
            point.corner_id,
            point.mc_seed.get("process_seed"),
            point.mc_seed.get("mismatch_seed"),
            point.mc_seed.get("rndseed"),
        ]
        for point in corner_points
        if point.mc_seed
    ]
    if rows:
        blob = json.dumps(rows, separators=(",", ":")).encode("utf-8")
        payload["mc_seeds"] = hashlib.sha256(blob).hexdigest()
