"""``monte_carlo.mismatch_scale`` resolution (issues #3942, #5486).

Two shapes of PDK mismatch magnitude, one request field:

- **A global multiplicative switch** -- sky130's ``mc_mm_switch``, gf180mcu's
  ``sw_stat_mismatch`` (:data:`sim_mismatch_gate.MISMATCH_SWITCH`). One
  ``.param <switch>=<scale>`` card replaces the switch, whose active value is
  ``1``, so the deck's own ``AGAUSS``/``delvto`` terms scale linearly.
- **Per-sigma library ``.param``s** -- ihp-sg13g2 (issue #5486), which has no
  global switch at all. Its MOS mismatch magnitudes are plain ``.param``s
  defined by the libraries a ``mos_<corner>_mismatch`` section pulls in (e.g.
  ``sg13g2_lv_nmos_delvto_mm = 0.0039``), consumed as
  ``agauss(0, <name>/sqrt(m*l*w*1e12), ...)``. Scaling them means emitting one
  ``.param <name>=<nominal * scale>`` card per sigma, after the ``.lib`` cards
  so ngspice's last-definition-wins rule makes the request's value stick.

The names and nominals are **read from the resolved libraries at request
time**, never hardcoded here, so a PDK pin bump cannot leave a stale name or
a stale nominal behind: it either reads the new values or refuses.

Split out of ``sim.py`` so that file stays under its size ratchet.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from . import sim_mismatch_gate
from ._jsonnum import is_finite_number, is_int
from .pdk_families import pdk_variant_family
from .sim_errors import SimError
from .sim_include_reader import deck_search
from .sim_mismatch_scan import SIGMA_SUFFIX, _section_sigma_params

#: ``diagnostics[].code`` for a selected ``*_mismatch`` section whose device
#: family the scale does not reach (issue #5486).
UNREACHED_FAMILY_CODE = "mismatch_scale_unreached_family"

#: PDK families whose mismatch magnitudes are scanned out of the model
#: libraries rather than applied through a single switch. Only the
#: ``<prefix>_*_mismatch`` section names listed here are scanned; every other
#: selected section belongs to another device family and is reported by
#: :func:`unreached_families` instead of silently scaled.
SCANNED_SECTION_PREFIX: dict[str, str] = {"sg13g2": "mos"}

#: Section-name prefix -> the device family :func:`unreached_families` names
#: it by, for the families ``klt`` already classifies (``_MISMATCH_ACTIVITY``
#: in ``sim.py``). A prefix absent here is reported by its section name.
_SECTION_FAMILY: dict[str, str] = {
    "mos": "mosfet",
    "res": "resistor",
    "cap": "capacitor",
    "hbt": "bipolar",
    "dio": "diode",
}

_MISMATCH_SECTION_RE = re.compile(r"^([a-z0-9]+)_.*_mismatch$")


@dataclass(frozen=True)
class MismatchScale:
    """A resolved ``monte_carlo.mismatch_scale``: the factor plus the deck
    ``.param`` cards that apply it.

    ``param`` is the single multiplicative switch for a switch family and
    ``None`` for a scanned family; ``cards`` is the ``(name, value)`` pairs
    actually written, one entry for a switch family.
    """

    scale: float
    param: str | None
    cards: tuple[tuple[str, float], ...]

    def seed_fields(self) -> dict[str, Any]:
        """The ``mc_seed``/``environment.monte_carlo`` keys this scale adds.

        A switch family emits exactly the pre-#5486 ``mismatch_scale`` +
        ``mismatch_param`` pair, in that insertion order, so sky130/gf180mcu
        responses stay byte-for-byte unchanged. A scanned family emits
        ``mismatch_scale`` + ``mismatch_params`` (name -> value written).
        """
        fields: dict[str, Any] = {"mismatch_scale": self.scale}
        if self.param is not None:
            fields["mismatch_param"] = self.param
        else:
            fields["mismatch_params"] = dict(self.cards)
        return fields


def seed_cards(mc_seed: dict[str, Any] | None) -> list[tuple[str, float]]:
    """The ``(param, value)`` cards one sample's ``mc_seed`` declares, in deck
    order (``[]`` when the request declared no scale)."""
    if not mc_seed or "mismatch_scale" not in mc_seed:
        return []
    if "mismatch_param" in mc_seed:
        return [(mc_seed["mismatch_param"], mc_seed["mismatch_scale"])]
    return sorted(mc_seed.get("mismatch_params", {}).items())


def deck_lines(
    mc_seed: dict[str, Any] | None, format_value: Callable[[Any], str]
) -> list[str]:
    """The ``.param`` cards this sample's deck carries for its scale."""
    return [
        f".param {name}={format_value(value)}" for name, value in seed_cards(mc_seed)
    ]


def wire_uses_scanned_cards(request: dict[str, Any]) -> bool:
    """Whether a pushed request's ``_explicit_points`` carry scanned cards
    (issue #5486) -- the batch/remote runner-feature detector. A runner that
    predates the field would drop the cards and run the sweep *unscaled*, so
    the feature is mandatory rather than warn-and-run."""
    points = request.get("_explicit_points")
    if not isinstance(points, list):
        return False
    return any(
        isinstance(point, dict)
        and isinstance(point.get("mc_seed"), dict)
        and "mismatch_params" in point["mc_seed"]
        for point in points
    )


def _validate_scale(mc_spec: dict[str, Any], field: str) -> float:
    value = mc_spec["mismatch_scale"]
    if not is_finite_number(value) or value < 0:
        raise SimError(f"{field} must be a finite non-negative number (got {value!r})")
    return float(value)


def resolve(
    mc_spec: dict[str, Any],
    pdk: Any,
    *,
    corner_points: Iterable[Any] = (),
    models: dict[str, Any] | None = None,
    request_dir: str = "",
    resolve_lib_ref: Callable[[str, dict[str, Any], str], str] | None = None,
    netlist_path: str | None = None,
) -> MismatchScale | None:
    """Validate ``request.monte_carlo.mismatch_scale`` and resolve the deck
    cards that apply it, or ``None`` when the request omits the field.

    A family with a verified multiplicative switch resolves without touching
    the filesystem (its answer does not depend on the corners). A scanned
    family (:data:`SCANNED_SECTION_PREFIX`) reads the names and nominals out
    of the libraries its selected sections pull in -- so the keyword
    arguments are required for it, and anything that leaves the magnitudes
    undeterminable (no mismatch section selected, an unreadable library, no
    sigma ``.param`` found) is a :class:`SimError` here, before any corner is
    dispatched, never a silently unscaled run.

    ``netlist_path`` is the netlist whose deck reads the libraries: ngspice
    searches each library card from the directories the deck read first
    (issue #10657), so the scan does too. Without it the search starts at the
    library, which is right only when no file it names sits in a directory
    the netlist reached.
    """
    if "mismatch_scale" not in mc_spec:
        return None
    field = "request.monte_carlo.mismatch_scale"
    scale = _validate_scale(mc_spec, field)
    family = pdk_variant_family(pdk) if pdk else None
    param = sim_mismatch_gate.MISMATCH_SWITCH.get(family or "")
    if param is not None:
        return MismatchScale(scale, param, ((param, scale),))
    prefix = SCANNED_SECTION_PREFIX.get(family or "")
    if prefix is None:
        known = ", ".join(
            sorted({*sim_mismatch_gate.MISMATCH_SWITCH, *SCANNED_SECTION_PREFIX})
        )
        raise SimError(
            f"{field} is only supported for PDK families whose mismatch "
            f"magnitudes klt can resolve ({known}); models.pdk {pdk!r} "
            f"resolves to family {family!r}"
        )
    nominals = _scan_nominals(
        prefix,
        family or "",
        field,
        selected_sections(corner_points, models or {}),
        models or {},
        request_dir,
        resolve_lib_ref,
        netlist_path,
    )
    cards = tuple((name, nominal * scale) for name, nominal in sorted(nominals.items()))
    return MismatchScale(scale, None, cards)


def selected_sections(
    corner_points: Iterable[Any], models: dict[str, Any]
) -> list[tuple[str, str | None]]:
    """``(section_name, library_ref_as_declared)`` for every process section
    the run's points select, de-duplicated in first-appearance order.

    The ref is the point's own per-section library (issue #2522) when it
    declared one, else ``models.lib`` -- the same precedence
    ``corner_lib_lines`` writes into the deck, so the scan reads exactly the
    file the deck's ``.lib`` card will name.
    """
    pairs: list[tuple[str, str | None]] = []
    default = models.get("lib")
    for point in corner_points:
        sections = getattr(point, "process_sections", None)
        if sections is None:
            process = getattr(point, "process", None)
            if process:
                pairs.append((process, default))
            continue
        libs = getattr(point, "process_section_libs", None) or [None] * len(sections)
        for index, section in enumerate(sections):
            ref = libs[index] if index < len(libs) else None
            pairs.append((section, ref or default))
    return list(dict.fromkeys(pairs))


def _scan_nominals(
    prefix: str,
    family: str,
    field: str,
    sections: list[tuple[str, str | None]],
    models: dict[str, Any],
    request_dir: str,
    resolve_lib_ref: Callable[[str, dict[str, Any], str], str] | None,
    netlist_path: str | None,
) -> dict[str, float]:
    """The sigma ``.param`` name -> nominal map of every selected
    ``<prefix>_*_mismatch`` section, or a :class:`SimError` naming what was
    missing."""
    wanted = [(name, ref) for name, ref in sections if _is_scanned(name, prefix)]
    if not wanted:
        selected = ", ".join(name for name, _ in sections) or "(none)"
        raise SimError(
            f"{field} on PDK family {family!r} scales the mismatch-sigma "
            f".params of a {prefix}_*_mismatch process section, and none is "
            f"selected (selected: {selected}); select one via corners.process "
            "(e.g. mos_tt_mismatch) or drop the field"
        )
    # The deck reads the parameter file, then the netlist, before its `.lib`
    # cards expand; the selected sections expand in deck order, so one search
    # carries what each read to the next.
    search = deck_search(
        netlist_path,
        leading=_param_file(models, request_dir, resolve_lib_ref),
        error=SimError,
    )
    nominals: dict[str, float] = {}
    for name, ref in wanted:
        path = _resolve_section_lib(
            field, name, ref, models, request_dir, resolve_lib_ref
        )
        nominals.update(_section_sigma_params(field, path, name, search))
    if not nominals:
        read = ", ".join(sorted({name for name, _ in wanted}))
        raise SimError(
            f"{field} found no '.param <name>{SIGMA_SUFFIX} = <number>' "
            f"mismatch-sigma parameter in the libraries the selected section(s) "
            f"{read} pull in -- refusing rather than running an unscaled sweep"
        )
    return nominals


def _param_file(
    models: dict[str, Any],
    request_dir: str,
    resolve_lib_ref: Callable[[str, dict[str, Any], str], str] | None,
) -> list[str]:
    """``models.param_file`` as the deck includes it, or nothing when the
    request declares none (its own errors are reported where it is read)."""
    ref = models.get("param_file")
    if not ref or resolve_lib_ref is None:
        return []
    try:
        return [resolve_lib_ref(ref, models, request_dir)]
    except SimError:
        return []


def _is_scanned(section: str, prefix: str) -> bool:
    low = section.lower()
    return low.startswith(f"{prefix}_") and low.endswith("_mismatch")


def _resolve_section_lib(
    field: str,
    section: str,
    ref: str | None,
    models: dict[str, Any],
    request_dir: str,
    resolve_lib_ref: Callable[[str, dict[str, Any], str], str] | None,
) -> str:
    if ref is None or resolve_lib_ref is None:
        raise SimError(
            f"{field} needs the model library that defines process section "
            f"{section!r} to read its mismatch-sigma parameters, and the "
            "request resolves none (set models.lib, or the section's own lib)"
        )
    path = resolve_lib_ref(ref, models, request_dir)
    if not os.path.isfile(path):
        raise SimError(
            f"{field} cannot read the model library for process section "
            f"{section!r}: {path} is not a readable file on this host"
        )
    return path


def attach_unreached_families(
    report: dict[str, Any],
    monte_carlo_info: dict[str, Any] | None,
    corner_points: Iterable[Any],
) -> None:
    """Append :func:`unreached_families`' warning to ``report["diagnostics"]``
    when there is one (the ``attach_process_leg_check`` pattern)."""
    diagnostic = unreached_families(monte_carlo_info, corner_points)
    if diagnostic:
        report.setdefault("diagnostics", []).append(diagnostic)


def unreached_families(
    monte_carlo_info: dict[str, Any] | None, corner_points: Iterable[Any]
) -> dict[str, Any] | None:
    """The ``mismatch_scale_unreached_family`` warning, or ``None``.

    Fires when a scanned-family run selected a ``*_mismatch`` section for a
    device family the scale does **not** reach (sg13g2's resistor, capacitor
    and HBT corner files are separate from its MOS ones), and the netlist
    actually instantiates that family -- so "the scale covered everything
    that varies" is never assumed by a caller reading a clean report.
    """
    if not monte_carlo_info or "mismatch_params" not in monte_carlo_info:
        return None
    present = {
        entry.get("family")
        for entry in monte_carlo_info.get("family_mismatch") or []
        if isinstance(entry, dict)
    }
    if not present:
        return None
    unreached: dict[str, str] = {}
    for section, _ in selected_sections(corner_points, {}):
        match = _MISMATCH_SECTION_RE.match(section.lower())
        if match is None:
            continue
        family = _SECTION_FAMILY.get(match.group(1), section.lower())
        # `mosfet` is what the scanned sections cover by construction. A
        # non-MOS sigma that happens to live in a scanned library (sg13g2
        # puts the `svaricap` geometry sigmas in `sg13g2_moshv_mismatch.lib`)
        # IS scaled, and its section is a `mos_*` one, so it never lands here.
        if family != "mosfet" and family in present:
            unreached.setdefault(family, section)
    if not unreached:
        return None
    named = ", ".join(f"{f} ({s})" for f, s in sorted(unreached.items()))
    return {
        "code": UNREACHED_FAMILY_CODE,
        "severity": "warning",
        "message": (
            "monte_carlo.mismatch_scale scaled only the mismatch-sigma "
            ".params of the selected MOS mismatch section(s); these selected "
            f"sections vary a family the scale did not reach: {named}. Their "
            "magnitudes are unscaled, so this run is not a clean control for "
            "them -- select that family's plain (non-_mismatch) section via "
            "corners.process to switch it off instead."
        ),
        "families": sorted(unreached),
        "sections": sorted(unreached.values()),
    }


#: ``diagnostics[].code`` for a mismatch sweep whose samples show no spread
#: at all (issue #9441).
NO_SPREAD_CODE = "mc_no_spread"

#: Trusted samples a population needs before its ``stddev`` says anything:
#: below this it is ``null`` (undefined, never faked as ``0``), so it is
#: neither evidence of spread nor of its absence.
NO_SPREAD_MIN_SAMPLES = 2


def _population_spread(block: Any) -> bool | None:
    """Whether one statistics block (the pooled one or a ``by_corner[]``
    row) spreads: ``True``/``False`` once its ``stddev`` is defined over at
    least :data:`NO_SPREAD_MIN_SAMPLES` trusted samples, else ``None``."""
    if not isinstance(block, dict):
        return None
    n = block.get("n")
    if not is_int(n) or n < NO_SPREAD_MIN_SAMPLES:
        return None
    stddev = block.get("stddev")
    if not is_finite_number(stddev):
        return None
    return stddev != 0


def flat_measurements(measurements: list[dict[str, Any]]) -> list[str]:
    """Names of the ``measurements[]`` entries whose every population with a
    defined ``stddev`` is exactly flat (and at least one is defined), in
    rollup order. Entries without a ``monte_carlo`` block are skipped.

    The populations are the ``by_corner[]`` rows, each its own draw; the
    pooled block is judged only when there are none. With a PVT matrix the
    pooled block is the union across corners, so corner-to-corner spread
    makes it nonzero even when every corner's own population is flat, and
    it must not overrule them (see ``sim_monte_carlo_rollup``)."""
    flat: list[str] = []
    for entry in measurements:
        stats = entry.get("monte_carlo")
        if not isinstance(stats, dict):
            continue
        populations = stats.get("by_corner") or [stats]
        spread = [_population_spread(block) for block in populations]
        if any(s is True for s in spread) or not any(s is False for s in spread):
            continue
        flat.append(str(entry.get("name")))
    return flat


def no_spread(
    monte_carlo_info: dict[str, Any] | None,
    measurements: list[dict[str, Any]],
    pdk: Any = None,
) -> dict[str, Any] | None:
    """The ``mc_no_spread`` warning, or ``None``.

    Fires when ``monte_carlo.vary`` includes mismatch and a measurement's
    samples are all identical -- the shape of a deck whose per-instance
    mismatch is gated by a model-level switch left at its off default
    (gf180mcu's ``sw_stat_mismatch=0``), where ``family_mismatch[].active``
    still reads ``true`` and the status ``pass``, yet a reported sigma of
    ``0`` means "nothing varied", not "the circuit is matched". A Monte
    Carlo floor of ``0`` passes every qualification check, so the report
    says so. Warning only: it never changes a status, and it judges the
    observed spread alone -- a ``mismatch_scale`` the request already
    declared is named as applied, not suggested as the remedy.
    """
    if not monte_carlo_info or monte_carlo_info.get("vary") not in ("mismatch", "both"):
        return None
    flat = flat_measurements(measurements)
    if not flat:
        return None
    family = pdk_variant_family(pdk) if pdk else None
    switch = sim_mismatch_gate.MISMATCH_SWITCH.get(family or "")
    scale = monte_carlo_info.get("mismatch_scale")
    lead = (
        f"monte_carlo.vary {monte_carlo_info['vary']!r} sampled identical values "
        f"for every trusted sample of: {', '.join(flat)}. Their stddev is 0 "
        "because nothing varied, not because the circuit is matched -- a "
        "Monte Carlo floor of 0 passes every check."
    )
    if switch is None:
        tail = (
            f"No model-level mismatch switch is known for models.pdk {pdk!r} "
            f"(family {family!r}), so klt cannot say whether the deck's "
            "per-instance mismatch was enabled; see docs/cli/sim.md's "
            "'Known-good mismatch mechanisms'."
        )
    elif scale is not None:
        tail = (
            f"monte_carlo.mismatch_scale={scale:g} was applied to the "
            f"model-level mismatch switch {switch}, so the netlist may "
            "instantiate no device whose per-instance mismatch it varies."
        )
    else:
        tail = (
            "This request did not set the model-level mismatch switch "
            f"{switch}; if the deck's own default leaves it off, no "
            "per-instance mismatch was sampled. Declare "
            "monte_carlo.mismatch_scale: 1 to set it (nominal sigma), or "
            "confirm the netlist instantiates a device family it varies."
        )
    return {
        "code": NO_SPREAD_CODE,
        "severity": "warning",
        "message": f"{lead} {tail}",
        "measurements": flat,
        "mismatch_switch": switch,
    }


def attach_no_spread(
    report: dict[str, Any],
    monte_carlo_info: dict[str, Any] | None,
    models: dict[str, Any] | None = None,
) -> None:
    """Append :func:`no_spread`' warning to ``report["diagnostics"]`` when
    there is one, judged over ``report["measurements"]``; ``models`` is the
    request's ``models`` block, whose ``pdk`` names the switch exactly as
    :func:`resolve` reads it (the ``attach_unreached_families`` pattern)."""
    diagnostic = no_spread(
        monte_carlo_info, report.get("measurements") or [], (models or {}).get("pdk")
    )
    if diagnostic:
        report.setdefault("diagnostics", []).append(diagnostic)
