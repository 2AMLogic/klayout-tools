"""Deterministic per-instance mismatch slopes for ``klt sim`` (issue #10179).

``request.mismatch_sensitivity`` names one scalar transient measurement and a
list of ``{instance, parameter}`` probes. For every PVT point of the request
klt then runs the nominal circuit plus one ``+step`` and one ``-step`` unit per
probe -- no Monte Carlo samples, random variation off -- and reports, per
point, the nominal reading, each probe's signed central-difference slope, the
model's one-device sigma at the instance's geometry, the resulting one-sigma
contribution and their quadrature sum. It is the first-order budget a seeded
campaign can be compared against, without a hand-made copy of the circuit.

How a probe reaches a primitive input without touching the caller's files:

1. the probed top-level ``X`` instances are found in the netlist or a flat
   ``.include`` of it (the same closure the off-host stager resolves);
2. a copy of that closure runs instead, in which each probed instance points
   at a generated copy of its PDK device wrapper
   (:mod:`klayout_tools.sim_mismatch_sensitivity_model`) whose primitive reads
   ``delvto``/``mulu0`` from two new formals, wired to one top-level
   ``.param`` per probe (default ``0`` = the nominal device);
3. the family's statistical switches are pinned to ``0`` as the last
   ``.param`` definitions of the copy, so neither global nor local random
   variation runs whatever the netlist or the model deck set; and
4. every unit is an ordinary corner whose ``params`` row carries the offsets
   (``alterparam`` + ``reset``, issue #3035) -- one row all zeros, then one
   input moved at a time -- so the deck path, corner identity and ``params``
   echo are the existing ones.

Scope (first increment, refused up front otherwise): gf180mcu device
wrappers, ngspice, a plain ``tran`` analysis, local backends.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from . import sim_mismatch_sensitivity_budget, sim_staging, sim_subckt_override
from . import sim_mismatch_sensitivity_model as model
from . import sim_mismatch_sensitivity_rewrite as rewrite
from ._jsonnum import is_finite_number
from .pdk_families import pdk_variant_family
from .sim_corner_point import CornerPoint
from .sim_echo_checks import OFFHOST_BACKENDS
from .sim_errors import SimError
from .sim_mismatch_declarations import corner_sections

REQUEST_KEY = "mismatch_sensitivity"

#: Prefix of the generated top-level ``.param`` that carries one probe's offset.
PARAM_PREFIX = "klt_msens_"

#: ``pdk_variant_family`` -> the ``.param`` switches pinned to ``0`` so no
#: random variation runs (gf180mcu's ``design.ngspice`` documents both).
VARIATION_SWITCHES = {"gf180mcu": ("sw_stat_global", "sw_stat_mismatch")}

_WHERE = f"request.{REQUEST_KEY}"


@dataclass(frozen=True)
class Plan:
    """What :func:`prepare` set up, for :func:`attach` to reduce afterwards."""

    measurement: str
    unit: str | None
    family: str
    probes: list[dict[str, Any]]
    cards: list[str]
    bases: list[dict[str, Any]]


def _refuse_unsupported(
    request: dict[str, Any],
    *,
    analysis: dict[str, Any],
    engine: str,
    backend: str,
    explicit_points: bool,
) -> str:
    """The PDK family, or a :class:`SimError` naming the unsupported piece."""
    if backend in OFFHOST_BACKENDS or explicit_points:
        raise SimError(
            f"{_WHERE} is only supported on local backends (got backend "
            f"{backend!r}); the rewritten include closure is not forwarded to "
            "remote/batch workers -- pass --backend local"
        )
    if engine != "ngspice":
        raise SimError(f"{_WHERE} requires engine 'ngspice' (got {engine!r})")
    if analysis.get("kind") != "tran":
        raise SimError(
            f"{_WHERE} supports a plain 'tran' analysis (got analysis.kind "
            f"{analysis.get('kind')!r})"
        )
    for key, why in (
        ("monte_carlo", "the request is deterministic and draws no samples"),
        (
            "_regrade",
            "a --corner selection or a regrade re-runs a subset of units, "
            "not whole points",
        ),
    ):
        if request.get(key) is not None:
            raise SimError(f"{_WHERE} cannot be combined with {key}: {why}")
    pdk = (request.get("models") or {}).get("pdk")
    family = pdk_variant_family(pdk) if isinstance(pdk, str) and pdk else None
    if family not in VARIATION_SWITCHES:
        raise SimError(
            f"{_WHERE} needs models.pdk naming a supported PDK family "
            f"({', '.join(sorted(VARIATION_SWITCHES))}); got {pdk!r}"
        )
    return family


def _validate_probe(raw: Any, at: str) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - {"instance", "parameter", "step"}:
        raise SimError(
            f"{at} must be an object with 'instance', 'parameter' and an "
            "optional 'step'"
        )
    instance = raw.get("instance")
    if not isinstance(instance, str) or not re.fullmatch(
        r"[xX][^\s./]*", instance.strip()
    ):
        raise SimError(
            f"{at}.instance must name a top-level X (subcircuit) instance of "
            f"the netlist or a flat include of it, without hierarchy (got "
            f"{instance!r})"
        )
    parameter = raw.get("parameter")
    if parameter not in model.PARAMETERS:
        raise SimError(
            f"{at}.parameter must be one of {', '.join(sorted(model.PARAMETERS))} "
            f"(got {parameter!r})"
        )
    units, nominal, default_step = model.PARAMETERS[parameter]
    step = raw.get("step", default_step)
    if not is_finite_number(step) or step <= 0:
        raise SimError(f"{at}.step must be a positive finite number (got {step!r})")
    key = instance.strip().lower()
    return {
        "instance": key,
        "parameter": parameter,
        "units": units,
        "nominal": nominal,
        "step": float(step),
        "param": f"{PARAM_PREFIX}{re.sub(r'[^a-z0-9]+', '_', key)}_{parameter}",
    }


def _validate(
    spec: Any, measurements_spec: list[dict[str, Any]]
) -> tuple[str, str | None, list[dict[str, Any]]]:
    """``(measurement, unit, probe rows)`` of a well-formed request block."""
    if not isinstance(spec, dict):
        raise SimError(f"{_WHERE} must be an object")
    unknown = sorted(set(spec) - {"measurement", "probes"})
    if unknown:
        raise SimError(
            f"{_WHERE} has unknown key(s) {', '.join(unknown)} "
            "(supported: measurement, probes)"
        )
    name = spec.get("measurement")
    target = next((m for m in measurements_spec if m.get("name") == name), None)
    if not isinstance(name, str) or target is None:
        raise SimError(
            f"{_WHERE}.measurement must name an entry of request.measurements "
            f"(got {name!r})"
        )
    if not (target.get("spice") or target.get("expr")):
        raise SimError(
            f"{_WHERE}.measurement {name!r} must be a scalar measurement "
            "declared with 'spice' or 'expr'"
        )
    probes = spec.get("probes")
    if not isinstance(probes, list) or not probes:
        raise SimError(f"{_WHERE}.probes must be a non-empty array")
    rows = [
        _validate_probe(raw, f"{_WHERE}.probes[{index}]")
        for index, raw in enumerate(probes)
    ]
    keys = [(row["instance"], row["parameter"]) for row in rows]
    if len(set(keys)) != len(keys) or len({row["param"] for row in rows}) != len(rows):
        raise SimError(
            f"{_WHERE}.probes names the same instance/parameter twice (instance "
            "names are compared case-insensitively, with punctuation folded)"
        )
    unit = target.get("unit")
    return name, unit if isinstance(unit, str) else None, rows


def _expand(
    points: list[CornerPoint], rows: list[dict[str, Any]], switches: tuple[str, ...]
) -> tuple[list[CornerPoint], list[dict[str, Any]]]:
    """Each point becomes its nominal unit plus a ``+step``/``-step`` pair per
    probe; ``bases`` records which unit is which, by ``corner_id``. A
    ``corners.params`` row may not move a name this request owns: an
    ``alterparam`` would override the probe offset or switch variation on."""
    names = [row["param"] for row in rows]
    expanded: list[CornerPoint] = []
    bases: list[dict[str, Any]] = []
    for base in points:
        clash = sorted({name.lower() for name in base.params} & {*names, *switches})
        if clash:
            raise SimError(
                f"{_WHERE}: corners.params sweeps {', '.join(clash)}, which this "
                "request owns (its probe offsets, and the random-variation "
                "switches it holds at 0)"
            )
        units: dict[tuple[int | None, int], str] = {}
        moves: list[tuple[int | None, int]] = [(None, 0)]
        moves += [(k, sign) for k in range(len(rows)) for sign in (1, -1)]
        for probe, sign in moves:
            offsets: dict[str, int | float] = dict.fromkeys(names, 0)
            if probe is not None:
                offsets[names[probe]] = sign * rows[probe]["step"]
            point = CornerPoint(
                base.process,
                base.supply_v,
                base.temperature_c,
                process_sections=base.process_sections,
                process_section_libs=base.process_section_libs,
                params={**base.params, **offsets},
                variant=base.variant,
                nodeset=base.nodeset,
                initial_conditions=base.initial_conditions,
                analysis_args=base.analysis_args,
                options=base.options,
                supply_waveforms=base.supply_waveforms,
            )
            expanded.append(point)
            units[(probe, sign)] = point.corner_id
        bases.append(
            {
                "corner_id": base.corner_id,
                "process": base.process,
                "supply_v": dict(base.supply_v),
                "temperature_c": base.temperature_c,
                **({"params": dict(base.params)} if base.params else {}),
                "units": units,
            }
        )
    return expanded, bases


def prepare(
    request: dict[str, Any],
    netlist_path: str,
    corner_points: list[CornerPoint],
    *,
    analysis: dict[str, Any],
    engine: str,
    backend: str,
    explicit_points: bool,
    measurements_spec: list[dict[str, Any]],
    library_context: tuple[Any, ...],
    repo_root: str | None,
    pdk_root: str | None = None,
) -> tuple[str, list[CornerPoint], Plan | None]:
    """Apply ``request.mismatch_sensitivity``: returns ``(netlist_to_dispatch,
    corner_points, plan)`` -- all three unchanged/``None`` when the block is
    absent. Raises :class:`SimError` before any corner is dispatched.

    ``library_context`` is :func:`sim_mismatch_declarations.gate_context`'s
    ``(points, models.lib ref, resolve)``, so a wrapper is read from exactly
    the ``.lib`` sections this run's decks select. ``pdk_root`` is what the
    corners expand a body ``$PDK_ROOT`` include with."""
    from . import env_provenance

    spec = request.get(REQUEST_KEY)
    if spec is None:
        return netlist_path, corner_points, None
    family = _refuse_unsupported(
        request,
        analysis=analysis,
        engine=engine,
        backend=backend,
        explicit_points=explicit_points,
    )
    measurement, unit, rows = _validate(spec, measurements_spec)
    points, models_lib_ref, resolve, param_file_ref = library_context
    roots = sim_staging.host_resolved_roots(request)
    try:
        closure = sim_subckt_override.read_closure(netlist_path, roots)
        located = rewrite.locate(*closure, rows)
        devices = {
            name: rewrite.split_instance(hit[3])[1].lower()
            for name, hit in located.items()
        }
        decks = corner_sections(points, resolve(models_lib_ref), resolve)
        definitions = model.read_wrappers(
            netlist_path, resolve(param_file_ref), decks, set(devices.values())
        )
        for name, device in devices.items():
            if device not in definitions:
                raise SimError(
                    f"{_WHERE}: instance {name!r} uses {device!r}, which is "
                    "not a subcircuit of the model sections this request's "
                    "corners select (corners.process / models.lib) or of the "
                    "netlist closure; a probe perturbs the primitive inside "
                    "a PDK device wrapper"
                )
        wrappers = {
            device: model.parse_wrapper(device, definitions[device])
            for device in dict.fromkeys(devices.values())
        }
        switches = VARIATION_SWITCHES[family]
        edits, cards, rewritten = rewrite.rewrite(
            closure, rows, located, wrappers, switches
        )
        copies = sim_subckt_override.write_closure_copies(
            netlist_path,
            edits,
            work_dir=sim_subckt_override.scratch_dir(),
            top_name="netlist.mismatch-sensitivity.cir",
            pdk_root=pdk_root or sim_staging.client_pdk_root(),
        )
    except (sim_subckt_override.OverrideError, model.ModelError) as exc:
        raise SimError(f"{_WHERE}: {exc}") from exc
    probes = []
    for row in rows:
        path, first, _last, tokens, _comment, _folded = located[row["instance"]]
        device = devices[row["instance"]]
        probes.append(
            {
                **row,
                "instance": tokens[0],
                "model": device,
                "source": env_provenance.repo_relative_path(path, repo_root=repo_root),
                "source_line": first + 1,
                "instance_line": rewritten[row["instance"]],
                **model.resolve_sigma(wrappers[device], row["parameter"], tokens),
            }
        )
    expanded, bases = _expand(corner_points, rows, switches)
    plan = Plan(
        measurement=measurement,
        unit=unit,
        family=family,
        probes=probes,
        cards=cards,
        bases=bases,
    )
    return copies[netlist_path], expanded, plan


def attach(
    report: dict[str, Any], plan: Plan | None, corners: list[dict[str, Any]]
) -> None:
    """Add the additive top-level ``mismatch_sensitivity`` block to ``report``
    (absent for a request without the field)."""
    if plan is None:
        return
    report[REQUEST_KEY] = {
        "measurement": plan.measurement,
        "unit": plan.unit,
        "method": "central_difference",
        "pdk_family": plan.family,
        "random_variation": dict.fromkeys(VARIATION_SWITCHES[plan.family], 0),
        "probes": plan.probes,
        "generated_cards": plan.cards,
        **sim_mismatch_sensitivity_budget.reduce(plan, corners),
    }
