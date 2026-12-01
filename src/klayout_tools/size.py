"""``klt size``: solve a device's operating point from a gm/Id target and a
current budget, with ``ngspice`` on the real PDK models as the evaluator --
never a closed-form surrogate as the final word.

Entry points
------------
- :func:`load_request`: read and validate a request JSON file.
- :func:`run_size`: solve one device, a corner set, or a coupled topology and
  return the JSON response (the contract is in ``docs/json-contract.md``).

What it solves
--------------
Given a PDK subcircuit (called as an ``X`` element, per the
``sky130_fd_pr__*`` convention), a fixed channel length, a target current and
a target gm/Id, find the channel width that hits the target. One coarse
log-spaced width sweep runs in a single ``ngspice`` invocation (the model
library parse dominates wall-clock time, so it is paid once), the
interpolated answer is confirmed by a fresh single-point run, and ``gm/Id``
is assumed monotonically increasing in ``W`` at fixed current. Optional
modes, each specified in ``docs/cli/size.md``:

- fixed-``Vds`` bias (``target.vds_v``) with a feedback-regulated gate bias;
- corner sets and the ``worst_case_margin`` objective
  (:func:`_run_worst_case_margin`);
- ``design_centering`` growth of ``mult`` for the dominant mismatch
  contributor (:func:`_apply_design_centering`);
- a coupled ``diff_pair_mirror_tail`` topology solved jointly
  (:func:`_run_joint_solve`).

Caveat kept here: the op-point vector is read as
``@m.<instance>.<inner-name>[<param>]``, with ``<inner-name>`` defaulting to
``m`` + the subcircuit name (:func:`_default_op_point_element`);
``device.op_point_element`` overrides it for a PDK that breaks the
convention. Corner-set sections may not name their own ``lib`` (this command
resolves one ``models_lib`` per request).

Module layout: this module owns the request/response envelope and the
single-device solver (:func:`_run_single_device_size`, which dispatches to
:func:`_solve_sizing_corner` or :func:`_run_worst_case_margin`); the acyclic
ngspice sweep leaf -- deck generation, the runner, the log parser,
operating-point normalization and the curve math -- lives in
:mod:`klayout_tools.size_sweep` (issue #8283), shared with the coupled
topology solver in :mod:`klayout_tools.size_topology`, which this module
imports lazily at its few call sites.

Behaviour, request/response shape and worked examples:
``docs/cli/size.md``.
"""

from __future__ import annotations

import contextlib
import copy
import math
import os
import tempfile
from collections.abc import Iterator
from typing import Any

from . import design_centering, env_provenance
from ._jsonnum import is_int, is_number
from ._paths import _load_request_json, validate_request_shape
from ._provenance import build_provenance
from .pdk import PdkNotFoundError, find_pdk
from .sim import CornerPoint, SimError, expand_corners, resolve_models_lib
from .size_sweep import (
    _find_bracket,
    _interp_gm_id_at_width,
    _log_interp,
    _log_space,
    _op_point_from_confirmed,
    _point_unusable,
    _run_sweep,
    _valid_curve_points,
)

#: Bumped only on a non-additive (breaking) change to this command's own
#: JSON shape -- see docs/json-contract.md.
#:
#: Bumped 1 -> 2 (issue #1274): `environment.models_lib` changed from the
#: resolved *absolute* model-library path to the `{path, scope}` shape
#: `env_provenance.repo_relative_path` defines, the same normalization
#: `klt sim`/`klt pex` already apply to their own path fields (issue #1261).
#: On a normal install the PDK lives under the user's home directory, so
#: that field leaked a home path into every committed report. Nothing is
#: lost: the library is still pinned by identity via `provenance.deck`.
SCHEMA_VERSION = 2

#: ``ngspice`` is the only implemented engine, mirroring ``sim.py``.
SUPPORTED_ENGINES = ("ngspice",)

#: ``response.design_centering``'s own schema version (issue #1326) --
#: independently versioned from `SCHEMA_VERSION` per docs/json-contract.md's
#: "per command, not globally" convention, mirroring how `design_centering.py`
#: versions its own payload independently of every other `klt` command's.
DESIGN_CENTERING_SCHEMA_VERSION = 1

#: A request names which terminal the target current flows through and
#: which node ties to the supply -- see this module's docstring's "Method"
#: section for the diode-connected bias each kind implies.
SUPPORTED_DEVICE_KINDS = ("nmos", "pmos")

#: ``request.corners.objective`` -- ``"sizing_corner"`` (default, unchanged
#: since issue #729) solves the width at exactly one declared corner and
#: verifies elsewhere; ``"worst_case_margin"`` (issue #769) instead searches
#: for the width that maximizes the worst per-corner gm/Id margin across
#: every declared corner -- see this module's docstring's "Worst-corner
#: margin objective" section.
SUPPORTED_OBJECTIVES = ("sizing_corner", "worst_case_margin")
DEFAULT_OBJECTIVE = "sizing_corner"

#: Bisection iterations for the worst-case-margin width search. Each step
#: only interpolates against already-swept per-corner curves (no additional
#: ngspice invocation), so this is cheap to make tight -- 60 steps gives
#: ~2^-60 relative precision on the search interval, far finer than any
#: physically meaningful width resolution.
_WORST_CASE_BISECTION_ITERS = 60

#: Coupled multi-device topologies ``request.topology`` accepts (issue
#: #768, Phase 1a of epic #705) -- an alternative to the single-``device``
#: request shape. See this module's "Coupled multi-device topology sizing"
#: docstring section below.
SUPPORTED_TOPOLOGIES = ("diff_pair_mirror_tail",)

#: The three coupled sizing roles a ``diff_pair_mirror_tail`` topology
#: declares under ``request.devices``/``request.target`` -- fixed order
#: used everywhere a role is iterated, so response field order (and the
#: joint deck's instance order) is deterministic. Six device *instances*
#: share these three widths -- see :data:`TOPOLOGY_INSTANCES`.
TOPOLOGY_ROLES = ("tail", "input_pair", "mirror")

#: Required ``device.kind`` per role for the shipped ``diff_pair_mirror_tail``
#: orientation: an NMOS input pair, a PMOS current-mirror load, and an NMOS
#: tail current source -- the same orientation as this repo's own hand-sized
#: 5T OTA canary (``examples/design-pipeline/ota_5t.spice``). The
#: complementary PMOS-input orientation is documented future work -- see
#: ``docs/cli/size.md``'s "Known limitations".
_TOPOLOGY_ROLE_KIND = {
    "input_pair": "nmos",
    "mirror": "pmos",
    "tail": "nmos",
}

#: Default number of log-spaced width samples for ``request.options.sweep_points``.
DEFAULT_SWEEP_POINTS = 25

#: Minimum samples needed for a useful monotonic bracket search.
MIN_SWEEP_POINTS = 5

#: Joint-solve iteration cap for a coupled topology request (issue #768),
#: overridable via ``request.options.max_joint_iterations``. Each iteration
#: costs one full ngspice invocation of the assembled circuit (the model
#: library is re-parsed every time, since the next candidate point depends
#: on the previous one's result and cannot be batched into one deck the way
#: the single-device width sweep is). The curve-shift correction converges
#: like a Newton step -- 2-3 iterations is typical against the real sky130A
#: models, measured while building this module -- so 6 is a generous
#: ceiling, not an expected cost.
DEFAULT_MAX_JOINT_ITERATIONS = 6

#: A joint solve must run at least one candidate evaluation to have
#: measured anything at all.
MIN_JOINT_ITERATIONS = 1

#: Stop the joint iteration when every role's next width would move by less
#: than this in ``ln(W)`` (~0.1%) -- the correction has stopped moving (each
#: role is pinned at a bound, or its curve simply cannot reach the shifted
#: target), so another ngspice invocation would only repeat the same run.
_JOINT_WIDTH_STEP_EPS = 1e-3

#: Per-invocation ngspice wall-clock budget. Generous by default because
#: the sweep invocation pays a real PDK's full model-library parse cost
#: once (tens of seconds) plus one cheap ``op`` per sweep point -- see this
#: module's docstring.
DEFAULT_TIMEOUT_S = 180

#: Default ``request.tolerance.gm_id_rel`` on achieved versus target gm/Id.
DEFAULT_GM_ID_TOLERANCE = 0.03


class SizeError(Exception):
    """Raised when a sizing request cannot even be attempted: a missing/
    malformed request file, an unresolvable model library, an unsupported
    engine/device kind, or a request whose device bounds are nonsensical.

    Distinct from a request that ran but could not meet its target (reported
    as ``status: "fail"``) or whose evaluator itself errored/timed out
    (``status: "error"``) -- both of those are documented outcomes, not
    exceptions, mirroring ``sim.py``'s ``SimError`` split.
    """


def load_request(request_path: str) -> dict[str, Any]:
    """Read and minimally validate a ``klt size`` request JSON file.

    Raises :class:`SizeError` if the file is missing/unreadable, not valid
    JSON, or missing a required top-level field (``models``, ``target``,
    plus exactly one of ``device`` (single-device mode) or ``topology``
    (coupled multi-device mode, issue #768) -- the two modes are mutually
    exclusive, mirroring ``corner``/``corners``' own XOR rule).
    """
    request = _load_request_json(request_path, SizeError)
    request = validate_request_shape(
        request,
        "request file",
        error_cls=SizeError,
        required_fields=("models", "target"),
    )
    has_device = "device" in request
    has_topology = "topology" in request
    if has_device and has_topology:
        raise SizeError(
            "request must declare either 'device' (single-device mode) or "
            "'topology' (coupled multi-device mode), not both"
        )
    if not has_device and not has_topology:
        raise SizeError(
            "request is missing required field: 'device' (single-device "
            "mode) or 'topology' (coupled multi-device mode)"
        )
    return request


def _require_positive_number(value: Any, field: str) -> float:
    if not is_number(value):
        raise SizeError(f"{field} must be a number")
    if value <= 0:
        raise SizeError(f"{field} must be positive")
    return float(value)


def _default_op_point_element(model: str) -> str:
    """The sky130-convention internal instance path suffix for a PDK
    subcircuit's own wrapped MOSFET -- ``m`` prefixed onto the subcircuit
    name (e.g. ``sky130_fd_pr__nfet_01v8`` -> ``msky130_fd_pr__nfet_01v8``),
    verified against the installed sky130A PDK's ``__nfet_01v8``/
    ``__pfet_01v8`` subcircuits while building this module. Override via
    ``device.op_point_element`` for a PDK that does not follow it.
    """
    return f"m{model}"


def _parse_device(device: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(device, dict):
        raise SizeError("request.device must be a JSON object")

    kind = device.get("kind")
    if kind not in SUPPORTED_DEVICE_KINDS:
        raise SizeError(
            f"request.device.kind must be one of {SUPPORTED_DEVICE_KINDS} "
            f"(got {kind!r})"
        )

    model = device.get("model")
    if not isinstance(model, str) or not model:
        raise SizeError("request.device.model is required (subcircuit name)")

    l_um = _require_positive_number(device.get("l_um"), "request.device.l_um")
    w_min_um = _require_positive_number(
        device.get("w_min_um"), "request.device.w_min_um"
    )
    w_max_um = _require_positive_number(
        device.get("w_max_um"), "request.device.w_max_um"
    )
    if w_max_um <= w_min_um:
        raise SizeError("request.device.w_max_um must be greater than w_min_um")

    nf = device.get("nf", 1)
    mult = device.get("mult", 1)
    for value, field in ((nf, "request.device.nf"), (mult, "request.device.mult")):
        if not is_number(value) or value <= 0:
            raise SizeError(f"{field} must be a positive number")

    op_point_element = device.get("op_point_element") or _default_op_point_element(
        model
    )
    if not isinstance(op_point_element, str) or not op_point_element:
        raise SizeError("request.device.op_point_element must be a non-empty string")

    return {
        "kind": kind,
        "model": model,
        "l_um": l_um,
        "w_min_um": w_min_um,
        "w_max_um": w_max_um,
        "nf": nf,
        "mult": mult,
        "op_point_element": op_point_element,
    }


def _parse_corner(corner: dict[str, Any]) -> dict[str, Any]:
    corner = corner or {}
    if not isinstance(corner, dict):
        raise SizeError("request.corner must be a JSON object")
    process = corner.get("process", "tt")
    if not isinstance(process, str) or not process:
        raise SizeError("request.corner.process must be a non-empty string")
    vdd = corner.get("vdd_v")
    if vdd is None:
        raise SizeError("request.corner.vdd_v is required")
    vdd = _require_positive_number(vdd, "request.corner.vdd_v")
    if not is_number(temperature_c := corner.get("temperature_c", 27)):
        raise SizeError("request.corner.temperature_c must be a number")
    return {"process": process, "vdd_v": vdd, "temperature_c": float(temperature_c)}


def _corner_label(process: str, temperature_c: float) -> str:
    """Deterministic display label for one corner point, e.g. ``"tt/27C"``
    -- mirrors ``klt sim``'s own ``CornerPoint.corner_id`` (this module's
    docstring's "Corner set input" section), minus the supply-voltage
    segment (``vdd_v`` is a single scalar across the whole set here, never
    swept per corner)."""
    temp_label = f"{temperature_c:g}"
    return f"{process}/{temp_label}C"


def _parse_corner_set(request: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """Parse the request's corner declaration into a list of expanded
    corner-point dicts (each shaped like :func:`_parse_corner`'s output,
    plus a ``corner_id`` label and, for a process *bundle* entry, a
    ``process_sections`` list) and the index of the declared sizing corner
    within that list.

    Accepts either the original single-corner ``request.corner`` object
    (unchanged) or the new corner-*set* ``request.corners`` object -- never
    both. See this module's docstring's "Corner set input" section.

    A bundle section declaring its own model library
    (``{"lib": str, "section": str}``, issue #2522) is **refused** here: this
    command binds every section to the single ``models_lib`` it resolved for
    the request, so honouring the ref is not something it can do silently.
    See "Corner set input" in this module's docstring.
    """
    legacy_corner = request.get("corner")
    corner_set = request.get("corners")
    if legacy_corner is not None and corner_set is not None:
        raise SizeError(
            "request must declare either 'corner' (single) or 'corners' "
            "(a set), not both"
        )

    if corner_set is None:
        parsed = _parse_corner(legacy_corner or {})
        parsed["corner_id"] = _corner_label(parsed["process"], parsed["temperature_c"])
        return [parsed], 0

    if not isinstance(corner_set, dict):
        raise SizeError("request.corners must be a JSON object")

    vdd = corner_set.get("vdd_v")
    if vdd is None:
        raise SizeError("request.corners.vdd_v is required")
    vdd = _require_positive_number(vdd, "request.corners.vdd_v")

    exclude_spec = corner_set.get("exclude") or []
    if not isinstance(exclude_spec, list):
        raise SizeError("request.corners.exclude must be a list")

    axes_spec = {
        "process": corner_set.get("process"),
        "temperature_c": corner_set.get("temperature_c"),
    }
    try:
        points = expand_corners(axes_spec, exclude_spec)
    except SimError as exc:
        raise SizeError(str(exc)) from exc
    if not points:
        raise SizeError("request.corners produced no corner points (check 'exclude')")

    _reject_per_section_libs(points)

    parsed_points: list[dict[str, Any]] = []
    for point in points:
        process = point.process if point.process is not None else "tt"
        entry: dict[str, Any] = {
            "process": process,
            "vdd_v": vdd,
            "temperature_c": float(point.temperature_c),
        }
        if point.process_sections is not None:
            entry["process_sections"] = list(point.process_sections)
        entry["corner_id"] = _corner_label(process, entry["temperature_c"])
        parsed_points.append(entry)

    sizing_index = _resolve_sizing_index(parsed_points, corner_set.get("sizing"))
    return parsed_points, sizing_index


def _reject_per_section_libs(points: list[CornerPoint]) -> None:
    """Refuse a corner bundle whose sections name their own model libraries.

    Issue #2522 widened ``corners.process[].sections[]`` to accept
    ``{"lib": str, "section": str}`` -- a section read from its *own* model
    library rather than the request's ``models.lib``. ``klt sim`` honours
    those refs (resolving each and emitting one ``.lib`` card per library);
    this command resolves exactly one ``models_lib`` per request and binds
    every section to it, so accepting the shape here would emit
    ``.lib <models_lib> <section>`` and read the named section out of the
    wrong file -- failing loudly only in the lucky case where the section is
    absent from ``models_lib``, and silently mis-modelling the sizing run
    otherwise.

    Because ``expand_corners`` is shared with ``klt sim``, this refusal is
    what preserves the property the shape had *before* #2522 taught the shared
    parser to accept it at all: an unsupported request fails loudly.
    """
    for point in points:
        if point.process_section_libs is not None:
            raise SizeError(
                "request.corners.process per-section 'lib' overrides are not "
                "supported by klt size (issue #2522 added them for klt sim "
                "only); every section of a klt size corner bundle is read "
                "from the request's own models.lib"
            )


def _resolve_sizing_index(points: list[dict[str, Any]], sizing_spec: Any) -> int:
    """Resolve ``corners.sizing`` to an index into ``points``. Defaults to
    the first declared point on each axis (index 0 -- :func:`expand_corners`
    expands process (outer) x temperature (inner), in declaration order, so
    the first expanded point already *is* "first point on each axis")."""
    if sizing_spec is None:
        return 0
    if not isinstance(sizing_spec, dict):
        raise SizeError("request.corners.sizing must be a JSON object")

    candidates = list(range(len(points)))
    process = sizing_spec.get("process")
    if process is not None:
        candidates = [i for i in candidates if points[i]["process"] == process]
    temperature_c = sizing_spec.get("temperature_c")
    if temperature_c is not None:
        if not is_number(temperature_c):
            raise SizeError("request.corners.sizing.temperature_c must be a number")
        candidates = [
            i for i in candidates if points[i]["temperature_c"] == float(temperature_c)
        ]
    if not candidates:
        raise SizeError(
            "request.corners.sizing does not match any declared corner point"
        )
    return candidates[0]


def _corner_public(corner: dict[str, Any]) -> dict[str, Any]:
    """The response-facing shape for one corner-point dict: the original
    ``process``/``vdd_v``/``temperature_c`` fields (unchanged, so the
    top-level ``corner`` field stays backward compatible) plus the additive
    ``corner_id`` label and, for a process bundle, ``process_sections``."""
    out = {
        "corner_id": corner["corner_id"],
        "process": corner["process"],
        "vdd_v": corner["vdd_v"],
        "temperature_c": corner["temperature_c"],
    }
    if "process_sections" in corner:
        out["process_sections"] = corner["process_sections"]
    return out


def _corner_set_echo(
    corner_points: list[dict[str, Any]],
    sizing_index: int,
    hold_across_corners: bool,
    objective: str,
) -> dict[str, Any]:
    """The ``corners`` response block's input-echo portion (``declared``/
    ``sizing``/``objective``/``hold_across_corners``) -- present on every
    response, including an early evaluator-error one, per this module's "no
    stated method is rejected" precedent. ``results`` is filled in by the
    caller once (if) the per-corner verification pass actually runs;
    ``worst_case`` is filled in only by the ``"worst_case_margin"``
    objective's own search (see :func:`_run_worst_case_margin`) -- always
    ``None`` under the default ``"sizing_corner"`` objective."""
    return {
        "declared": [_corner_public(c) for c in corner_points],
        "sizing": _corner_public(corner_points[sizing_index]),
        "objective": objective,
        "hold_across_corners": hold_across_corners,
        "results": None,
        "worst_case": None,
    }


def _parse_hold_across_corners(request: dict[str, Any]) -> bool:
    """``request.targets.hold_across_corners`` -- opts a non-sizing declared
    corner's ``fail`` into the aggregate ``status`` (see this module's
    docstring's "Corner set input" section). Defaults to ``False``: a
    multi-corner request does not fail by construction just because
    ``gm/Id`` genuinely drifts with process/temperature away from the
    sizing corner."""
    targets_block = request.get("targets")
    if targets_block is None:
        return False
    if not isinstance(targets_block, dict):
        raise SizeError("request.targets must be a JSON object")
    value = targets_block.get("hold_across_corners", False)
    if not isinstance(value, bool):
        raise SizeError("request.targets.hold_across_corners must be a boolean")
    return value


def _parse_objective(request: dict[str, Any]) -> str:
    """``request.corners.objective`` -- selects the width-search strategy
    across a declared corner set (see this module's docstring's "Worst-
    corner margin objective" section). Only meaningful inside
    ``request.corners`` (a corner *set*) -- the legacy single-``corner``
    request shape has no equivalent field, so it always resolves to the
    default (issue #769's regression requirement: a single declared corner
    behaves exactly as it did before this field existed)."""
    corners_spec = request.get("corners")
    if not isinstance(corners_spec, dict):
        return DEFAULT_OBJECTIVE
    objective = corners_spec.get("objective", DEFAULT_OBJECTIVE)
    if objective not in SUPPORTED_OBJECTIVES:
        raise SizeError(
            f"request.corners.objective must be one of {SUPPORTED_OBJECTIVES} "
            f"(got {objective!r})"
        )
    return objective


def _parse_target(target: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(target, dict):
        raise SizeError("request.target must be a JSON object")
    id_a = _require_positive_number(target.get("id_a"), "request.target.id_a")
    gm_id = _require_positive_number(target.get("gm_id"), "request.target.gm_id")
    parsed = {"id_a": id_a, "gm_id": gm_id}
    vds_v = target.get("vds_v")
    if vds_v is not None:
        # Fixed-Vds sizing mode (issue #1015) -- see this module's
        # docstring's "Fixed-Vds bias mode" section. Absent (the default),
        # `_write_sweep_deck` keeps the original diode-connected bias
        # (Vds=Vgs) unchanged.
        parsed["vds_v"] = _require_positive_number(vds_v, "request.target.vds_v")
    return parsed


def _resolve_size_models(
    request: dict[str, Any], request_dir: str
) -> tuple[str, dict[str, Any] | None]:
    """Resolve the library and any available PDK provenance for either sizing mode."""
    models = request.get("models") or {}
    try:
        models_lib = resolve_models_lib(models, request_dir)
    except SimError as exc:
        raise SizeError(str(exc)) from exc

    pdk, root = models.get("pdk"), models.get("pdk_root")
    if pdk or root:
        with contextlib.suppress(PdkNotFoundError):
            return models_lib, find_pdk(variant=pdk, root=root)
    return models_lib, None


def _parse_sweep_settings(request: dict[str, Any]) -> tuple[float, int]:
    """Read the shared gm/Id tolerance and number of width samples."""
    tolerance = request.get("tolerance") or {}
    gm_id_rel = _require_positive_number(
        tolerance.get("gm_id_rel", DEFAULT_GM_ID_TOLERANCE),
        "request.tolerance.gm_id_rel",
    )
    options = request.get("options") or {}
    points = options.get("sweep_points", DEFAULT_SWEEP_POINTS)
    if not is_int(points) or points < MIN_SWEEP_POINTS:
        raise SizeError(
            f"request.options.sweep_points must be an integer >= {MIN_SWEEP_POINTS}"
        )
    return gm_id_rel, points


#: ``method.name``/``method.bias`` text for the two single-device bias
#: modes (issue #1015) -- shared by every response-building site
#: (:func:`run_size`'s own success/fail path, :func:`_error_payload`, and
#: :func:`_run_worst_case_margin`) so the reported method always matches
#: the deck :func:`_write_sweep_deck` actually generated.
def _bias_method_name(target: dict[str, Any]) -> str:
    if target.get("vds_v") is not None:
        return "gm/Id lookup via fixed-Vds bias sweep (feedback-regulated)"
    return "gm/Id lookup via diode-connected bias sweep"


def _bias_label(target: dict[str, Any]) -> str:
    vds_v = target.get("vds_v")
    if vds_v is not None:
        return (
            f"fixed-Vds (Vds regulated to {vds_v:.6g}V via a feedback-"
            "controlled gate bias; Vgs solved to hit the target current)"
        )
    return "diode-connected (gate tied to drain, Vds=Vgs)"


#: Every device-shaped entry in a ``klt size`` response (single-device
#: mode's top-level payload, or one instance in topology mode's
#: ``devices.<instance>`` map) must carry these three keys -- issue #770's
#: extension of the epic's "a result with no stated method is not accepted"
#: bar (issue #721) to gm/Id itself: a device result is not just method-
#: documented, its achieved gm/Id and inversion level must be present too,
#: never silently omitted. Values may be ``None`` (e.g. ``status: "error"``,
#: where no operating point was ever confirmed) -- what is refused is the
#: *key* being absent, not the value being unknown.
_DEVICE_RATIONALE_FIELDS = ("gm_id_target", "gm_id_achieved", "inversion_level")


def run_size(
    request_path: str,
    *,
    artifacts_dir: str | None = None,
    timeout_s: float | None = None,
) -> dict[str, Any]:
    """Solve ``request.device``'s width from ``request.target``'s gm/Id and
    current budget, at exactly one declared *sizing* corner, with ``ngspice``
    scoring every candidate against the real PDK models named by
    ``request.models`` -- then verify the solved width's operating point
    and per-target margins across every corner declared in
    ``request.corner``/``request.corners`` (see this module's docstring's
    "Corner set input" section).

    ``artifacts_dir`` overrides where the generated decks/logs are written
    when ``options.keep_artifacts`` is true; defaults to a ``.klt/size/``
    directory next to the request file, mirroring ``klt sim``'s ``.klt/sim/``
    convention. ``timeout_s`` overrides ``options.timeout_s`` (the ``--
    timeout-s`` CLI flag path), same precedence rule as ``klt sim``'s own
    CLI-overrides-request-field fields.

    Returns a dict matching the documented JSON schema (see
    ``docs/cli/size.md``). Raises :class:`SizeError` for anything that
    prevents the search from starting at all (bad request, unresolvable
    model library, unsupported engine/device kind) -- once the sweep starts,
    the response always carries a ``status`` and a populated ``method``
    (see this module's docstring and the "no stated method is rejected"
    acceptance criterion, issue #721). Before returning, every device-shaped
    entry in the response is checked for the gm/Id rationale fields issue
    #770 requires -- see :func:`_validate_device_rationale`.
    """
    payload = _run_size_impl(
        request_path, artifacts_dir=artifacts_dir, timeout_s=timeout_s
    )
    _validate_device_rationale(payload)
    return payload


def _validate_device_rationale(payload: dict[str, Any]) -> None:
    """Refuse to emit a response where a sized device's gm/Id rationale is
    missing (issue #770): every device-shaped entry must carry
    ``gm_id_target``/``gm_id_achieved``/``inversion_level`` -- the
    hoisted-to-top-level counterparts of ``target.gm_id``/
    ``operating_point.gm_id``/``operating_point.inversion_level`` that a
    caller would otherwise have to reconstruct by hand. This mirrors
    ``method``'s own "always populated, even on `status: 'error'`"
    precedent (this module's docstring): the *keys* are always present
    (values may be ``None`` when nothing was ever confirmed), so "missing"
    can only mean a response-building code path forgot to set them --
    a structural bug in this module, not a condition a caller's request can
    trigger, hence :class:`SizeError` rather than a silent gap.

    Topology mode's ``status: "error"`` is the one documented exception:
    ``devices`` itself is ``None`` there (the evaluator never produced any
    per-instance result to attach rationale to -- see
    :func:`_topology_error_payload`), so there is nothing to check.
    """
    if "devices" in payload:
        devices = payload["devices"]
        if devices is None:
            return
        for key, entry in devices.items():
            _require_device_rationale_fields(entry, f"devices.{key!r}")
        return
    _require_device_rationale_fields(payload, "response")


def _require_device_rationale_fields(entry: dict[str, Any], where: str) -> None:
    missing = [field for field in _DEVICE_RATIONALE_FIELDS if field not in entry]
    if missing:
        raise SizeError(
            f"internal error: {where} is missing required gm/Id rationale "
            f"field(s) {missing} -- refusing to emit an unexplained number "
            "(issue #770)"
        )


def _run_size_impl(
    request_path: str,
    *,
    artifacts_dir: str | None = None,
    timeout_s: float | None = None,
) -> dict[str, Any]:
    """The former body of :func:`run_size` -- split out so
    :func:`_validate_device_rationale` has exactly one call site to guard,
    regardless of which of this function's several return points fired.

    Dispatches to single-device or topology mode, then layers the
    additive, opt-in design-centering objective (issue #1326,
    :func:`_apply_design_centering`) on top of whichever payload that
    solve produced -- see this module's docstring's "Design-centering
    objective" section.
    """
    request = load_request(request_path)
    request_dir = os.path.dirname(os.path.abspath(request_path))
    # Issue #1274: `environment.models_lib` is normalised against this one
    # repo root, resolved once from the request file's own location -- the
    # same "walk up from the input" default `env_provenance.find_repo_root`
    # uses for its own caller, and the same convention `sim.py` follows.
    repo_root = env_provenance.find_repo_root(request_dir)

    engine = request.get("engine", "ngspice")
    if engine not in SUPPORTED_ENGINES:
        raise SizeError(
            f"unsupported engine '{engine}' (supported: {', '.join(SUPPORTED_ENGINES)})"
        )

    # Fail fast on a malformed `request.design_centering` block before
    # paying for any ngspice invocation -- see `_parse_design_centering`'s
    # own docstring. The result is discarded here; `_apply_design_centering`
    # (below) parses it again once it actually has a payload to act on.
    _parse_design_centering(request)

    if "topology" in request:
        from .size_topology import _run_topology_size

        payload = _run_topology_size(
            request,
            request_dir,
            repo_root=repo_root,
            artifacts_dir=artifacts_dir,
            timeout_s=timeout_s,
        )
    else:
        payload = _run_single_device_size(
            request,
            request_dir,
            repo_root=repo_root,
            artifacts_dir=artifacts_dir,
            timeout_s=timeout_s,
        )

    return _apply_design_centering(
        request,
        request_dir,
        payload,
        repo_root=repo_root,
        artifacts_dir=artifacts_dir,
        timeout_s=timeout_s,
    )


@contextlib.contextmanager
def _size_work_dir(keep_artifacts: bool, artifacts_dir: str) -> Iterator[str]:
    """Own a sizing run's scratch directory (issue #6886): the caller's
    artifact directory, or a disposable ``TemporaryDirectory``."""
    if keep_artifacts:
        os.makedirs(artifacts_dir, exist_ok=True)
        yield artifacts_dir
        return
    with tempfile.TemporaryDirectory(
        prefix="klt-size-", ignore_cleanup_errors=True
    ) as work_dir:
        yield work_dir


def _run_single_device_size(
    request: dict[str, Any],
    request_dir: str,
    *,
    repo_root: str | None,
    artifacts_dir: str | None,
    timeout_s: float | None,
) -> dict[str, Any]:
    """Single-device mode's own solve (the ``"sizing_corner"``/
    ``"worst_case_margin"`` objectives, issues #721/#729/#769) -- split out
    of :func:`_run_size_impl` so :func:`_apply_design_centering` (issue
    #1326) can re-invoke exactly this solve a second time, at a grown
    device geometry, without re-parsing the request from a file path a
    second time.

    Parses the request, owns the work directory, and dispatches to the
    declared objective -- :func:`_solve_sizing_corner` or
    :func:`_run_worst_case_margin` -- each of which returns the complete
    payload.
    """
    device = _parse_device(request["device"])
    corner_points, sizing_index = _parse_corner_set(request)
    target = _parse_target(request["target"])
    hold_across_corners = _parse_hold_across_corners(request)
    objective = _parse_objective(request)
    corners_echo = _corner_set_echo(
        corner_points, sizing_index, hold_across_corners, objective
    )

    models_lib, provenance_pdk = _resolve_size_models(request, request_dir)
    gm_id_rel_tol, sweep_points = _parse_sweep_settings(request)

    options = request.get("options") or {}
    timeout_s = timeout_s if timeout_s is not None else options.get("timeout_s")
    timeout_s = DEFAULT_TIMEOUT_S if timeout_s is None else timeout_s
    timeout_s = _require_positive_number(timeout_s, "request.options.timeout_s")

    keep_artifacts = bool(options.get("keep_artifacts", False))
    if artifacts_dir is None:
        artifacts_dir = os.path.join(request_dir, ".klt", "size")

    with _size_work_dir(keep_artifacts, artifacts_dir) as work_dir:
        w_grid = _log_space(device["w_min_um"], device["w_max_um"], sweep_points)

        provenance = build_provenance(
            deck_name=os.path.basename(models_lib),
            deck_path=models_lib,
            pdk=provenance_pdk,
        )

        if objective == "worst_case_margin":
            payload = _run_worst_case_margin(
                device=device,
                corner_points=corner_points,
                sizing_index=sizing_index,
                target=target,
                models_lib=models_lib,
                repo_root=repo_root,
                gm_id_rel_tol=gm_id_rel_tol,
                w_grid=w_grid,
                work_dir=work_dir,
                timeout_s=timeout_s,
                corners_echo=corners_echo,
                provenance=provenance,
            )
            if keep_artifacts:
                payload["environment"]["artifacts_dir"] = work_dir
            return payload

        return _solve_sizing_corner(
            device=device,
            corner_points=corner_points,
            sizing_index=sizing_index,
            target=target,
            hold_across_corners=hold_across_corners,
            corners_echo=corners_echo,
            models_lib=models_lib,
            repo_root=repo_root,
            gm_id_rel_tol=gm_id_rel_tol,
            w_grid=w_grid,
            work_dir=work_dir,
            timeout_s=timeout_s,
            provenance=provenance,
            keep_artifacts=keep_artifacts,
        )


def _environment_block(
    models_lib: str, repo_root: str | None, engine_version: str | None
) -> dict[str, Any]:
    """The response's ``environment`` block, shared by both single-device
    objectives."""
    return {
        "engine": "ngspice",
        "engine_version": engine_version,
        # Issue #1274: `{path, scope}`, never the resolved absolute path --
        # a PDK model library normally lives outside the repo (under the
        # user's home directory) and would leak that layout into every
        # committed report. `provenance.deck` still pins which library ran.
        "models_lib": env_provenance.repo_relative_path(
            models_lib, repo_root=repo_root
        ),
    }


def _unusable_data_reason(
    message: str,
    diagnostic: str | None,
    log_label: str,
    log_path: str,
    keep_artifacts: bool,
) -> str:
    """The ``method.rationale`` text of a "no usable operating-point data"
    error: ``message``, then the fatal log line if ngspice wrote one, then
    the log path -- the last only when the caller keeps artifacts, since
    otherwise the work directory is already gone."""
    return (
        message
        + (f": {diagnostic}" if diagnostic else "")
        + (f" (see {log_label}: {log_path})" if keep_artifacts else "")
    )


def _interpolate_sizing_width(
    valid_points: list[dict[str, Any]],
    bracket: tuple[dict[str, Any], dict[str, Any]] | None,
    target_gm_id: float,
) -> float:
    """The width to confirm: log-interpolated between the bracketing sweep
    points, or -- when the target is infeasible within ``[w_min, w_max]`` --
    the swept point closest to it, as the best achievable result (never
    silently "pass")."""
    if bracket is None:
        return min(valid_points, key=lambda p: abs(p["gm_id"] - target_gm_id))["w_um"]
    lo, hi = bracket
    return _log_interp(lo["w_um"], lo["gm_id"], hi["w_um"], hi["gm_id"], target_gm_id)


def _solve_sizing_corner(
    *,
    device: dict[str, Any],
    corner_points: list[dict[str, Any]],
    sizing_index: int,
    target: dict[str, Any],
    hold_across_corners: bool,
    corners_echo: dict[str, Any],
    models_lib: str,
    repo_root: str | None,
    gm_id_rel_tol: float,
    w_grid: list[float],
    work_dir: str,
    timeout_s: float,
    provenance: dict[str, Any],
    keep_artifacts: bool,
) -> dict[str, Any]:
    """The default ``"sizing_corner"`` objective (issues #721/#729): one
    coarse log-spaced width sweep at the declared sizing corner, a
    log-interpolated candidate width confirmed by a fresh single-point run,
    then a verification of that width at every other declared corner --
    the whole ``"sizing_corner"`` half of :func:`_run_single_device_size`,
    which owns the request parsing and the work directory around it."""
    sizing_corner = corner_points[sizing_index]
    sweep_points_result, sweep_engine_version, sweep_log, sweep_diagnostic = _run_sweep(
        device=device,
        corner=sizing_corner,
        target=target,
        models_lib=models_lib,
        w_values=w_grid,
        work_dir=work_dir,
        deck_name="sweep.cir",
        log_name="sweep.log",
        timeout_s=timeout_s,
    )
    valid_points = _valid_curve_points(sweep_points_result)

    environment = _environment_block(models_lib, repo_root, sweep_engine_version)

    if len(valid_points) < 2:
        return _error_payload(
            device=device,
            corner=sizing_corner,
            corners=corners_echo,
            target=target,
            environment=environment,
            provenance=provenance,
            reason=_unusable_data_reason(
                "ngspice did not return usable operating-point data for at "
                "least 2 of the swept widths",
                sweep_diagnostic,
                "sweep log",
                sweep_log,
                keep_artifacts,
            ),
        )

    bracket, feasibility_note = _find_bracket(valid_points, target["gm_id"])
    w_star = _interpolate_sizing_width(valid_points, bracket, target["gm_id"])

    confirm_points, confirm_engine_version, confirm_log, confirm_diagnostic = (
        _run_sweep(
            device=device,
            corner=sizing_corner,
            target=target,
            models_lib=models_lib,
            w_values=[w_star],
            work_dir=work_dir,
            deck_name="confirm.cir",
            log_name="confirm.log",
            timeout_s=timeout_s,
        )
    )
    if confirm_engine_version is not None:
        environment["engine_version"] = confirm_engine_version

    confirmed = confirm_points[0] if confirm_points else None
    if confirmed is None or _point_unusable(confirmed):
        return _error_payload(
            device=device,
            corner=sizing_corner,
            corners=corners_echo,
            target=target,
            environment=environment,
            provenance=provenance,
            reason=_unusable_data_reason(
                "ngspice confirmation run at the interpolated width did not "
                "return usable operating-point data",
                confirm_diagnostic,
                "confirm log",
                confirm_log,
                keep_artifacts,
            ),
        )

    operating_point, confirmed_gm_id, vov, vov_is_approx = _op_point_from_confirmed(
        confirmed, device, vds_v=target.get("vds_v")
    )
    gm_id_rel_error = (confirmed_gm_id - target["gm_id"]) / target["gm_id"]
    id_rel_error = (abs(confirmed["id_a"]) - target["id_a"]) / target["id_a"]
    inversion_level = operating_point["inversion_level"]

    feasible = bracket is not None
    within_tolerance = abs(gm_id_rel_error) <= gm_id_rel_tol
    sizing_status = "pass" if (feasible and within_tolerance) else "fail"

    method = {
        "name": _bias_method_name(target),
        "bias": _bias_label(target),
        "rationale": _build_sizing_rationale(
            device=device,
            target=target,
            sweep_point_count=len(sweep_points_result),
            feasible=feasible,
            feasibility_note=feasibility_note,
            inversion_level=inversion_level,
            vov=vov,
            vov_is_approx=vov_is_approx,
        ),
        "sweep_points": len(sweep_points_result),
        "valid_sweep_points": len(valid_points),
        "bracket_w_um": (
            [bracket[0]["w_um"], bracket[1]["w_um"]] if bracket is not None else None
        ),
        "interpolated_w_um": w_star,
        "feasible": feasible,
    }

    # Verify the solved width across every OTHER declared corner -- a fresh
    # single-point confirmation each, no further search (issue #729). The
    # sizing corner's own entry is already fully computed above.
    corner_results = _verify_other_corners(
        device=device,
        corner_points=corner_points,
        sizing_index=sizing_index,
        sizing_entry={
            "corner_id": sizing_corner["corner_id"],
            "process": sizing_corner["process"],
            "temperature_c": sizing_corner["temperature_c"],
            "is_sizing": True,
            "status": sizing_status,
            "operating_point": operating_point,
            "margins": {
                "gm_id_rel_error": gm_id_rel_error,
                "id_rel_error": id_rel_error,
            },
            "diagnostic": None,
        },
        target=target,
        models_lib=models_lib,
        w_star=w_star,
        work_dir=work_dir,
        timeout_s=timeout_s,
        gm_id_rel_tol=gm_id_rel_tol,
    )
    corners_echo["results"] = corner_results

    payload = {
        "schema_version": SCHEMA_VERSION,
        "status": _aggregate_corner_status(
            corner_results, sizing_status, hold_across_corners
        ),
        "device": device,
        "corner": _corner_public(sizing_corner),
        "corners": corners_echo,
        "target": target,
        # Issue #770: hoisted rationale fields, so a caller can read a
        # device's gm/Id target/achieved/inversion-level without
        # reconstructing them from `target`/`operating_point` by hand.
        "gm_id_target": target["gm_id"],
        "gm_id_achieved": confirmed_gm_id,
        "inversion_level": inversion_level,
        "tolerance": {"gm_id_rel": gm_id_rel_tol},
        "operating_point": operating_point,
        "margins": {
            "gm_id_rel_error": gm_id_rel_error,
            "id_rel_error": id_rel_error,
        },
        "method": method,
        "environment": environment,
        "provenance": provenance,
    }

    if keep_artifacts:
        payload["environment"]["artifacts_dir"] = work_dir
    return payload


def _build_sizing_rationale(
    *,
    device: dict[str, Any],
    target: dict[str, Any],
    sweep_point_count: int,
    feasible: bool,
    feasibility_note: str,
    inversion_level: str,
    vov: float | None,
    vov_is_approx: bool,
) -> str:
    """The ``"sizing_corner"`` payload's ``method.rationale``: the bias
    mode and sweep that bracketed the target, whether the target was
    reachable, and how the inversion level was classified."""
    if target.get("vds_v") is not None:
        rationale_parts = [
            f"gm/Id lookup via a fixed-Vds bias sweep: {device['kind']} "
            f"'{device['model']}' at L={device['l_um']}um, Vds held at "
            f"{target['vds_v']:.6g}V by an ideal bias source while a "
            "feedback-regulated gate bias servos Vgs to hit the target "
            f"current {target['id_a']:.6g}A (the confirmed current is "
            "measured, not assumed exact the way the diode-connected mode's "
            "ideal current source guarantees -- see margins.id_rel_error), "
            f"width swept from {device['w_min_um']}um to "
            f"{device['w_max_um']}um ({sweep_point_count} points) to "
            f"bracket the target gm/Id={target['gm_id']:.6g}, then "
            "confirmed by a fresh ngspice operating-point run at the "
            "interpolated width (never trusting the sweep grid or "
            "interpolation alone)."
        ]
    else:
        rationale_parts = [
            "gm/Id lookup via a diode-connected bias sweep (Vds=Vgs): "
            f"{device['kind']} '{device['model']}' at L={device['l_um']}um, "
            "current fixed at "
            f"{target['id_a']:.6g}A by an ideal bias source, width swept from "
            f"{device['w_min_um']}um to {device['w_max_um']}um "
            f"({sweep_point_count} points) to bracket the target gm/Id="
            f"{target['gm_id']:.6g}, then confirmed by a fresh ngspice operating-"
            f"point run at the interpolated width (never trusting the sweep grid "
            f"or interpolation alone)."
        ]
    if not feasible:
        rationale_parts.append(
            f"Target gm/Id={target['gm_id']:.6g} is not reachable within "
            f"[{device['w_min_um']}, {device['w_max_um']}]um at this "
            f"current -- {feasibility_note}; reporting the closest boundary "
            "point actually achieved instead of extrapolating."
        )
    if vov is not None and not vov_is_approx:
        rationale_parts.append(
            f"Inversion level '{inversion_level}' from Vov=Vgs-Vth="
            f"{vov:.4g}V (Vov<=0: weak; 0<Vov<0.1V: moderate; "
            "Vov>=0.1V: strong -- a standard rule-of-thumb threshold, not a "
            "precise inversion-coefficient computation)."
        )
    elif vov is not None and vov_is_approx:
        rationale_parts.append(
            f"Inversion level '{inversion_level}' from Vov~=Vdsat="
            f"{vov:.4g}V (Vth not exposed by this device model; Vdsat "
            "approximates Vov for a square-law device, same thresholds as "
            "above -- less accurate for a model where the two genuinely "
            "diverge)."
        )
    else:
        rationale_parts.append(
            "Inversion level could not be classified: the device model did "
            "not expose Vth or Vdsat at this operating point."
        )
    return " ".join(rationale_parts)


def _verify_other_corners(
    *,
    device: dict[str, Any],
    corner_points: list[dict[str, Any]],
    sizing_index: int,
    sizing_entry: dict[str, Any],
    target: dict[str, Any],
    models_lib: str,
    w_star: float,
    work_dir: str,
    timeout_s: float,
    gm_id_rel_tol: float,
) -> list[dict[str, Any]]:
    """``corners.results`` in declared order: ``sizing_entry`` at
    ``sizing_index``, and a fresh single-point verification of ``w_star``
    (:func:`_verify_corner`, no further search -- issue #729) at every
    other declared corner. One entry appended per corner, so the list is
    fully typed without ``None`` placeholders."""
    corner_results: list[dict[str, Any]] = []
    for index, other_corner in enumerate(corner_points):
        if index == sizing_index:
            corner_results.append(sizing_entry)
            continue
        corner_results.append(
            _verify_corner(
                device=device,
                corner=other_corner,
                target=target,
                models_lib=models_lib,
                w_star=w_star,
                work_dir=work_dir,
                deck_name=f"verify_{index}.cir",
                log_name=f"verify_{index}.log",
                timeout_s=timeout_s,
                gm_id_rel_tol=gm_id_rel_tol,
            )
        )
    return corner_results


def _aggregate_corner_status(
    corner_results: list[dict[str, Any]],
    sizing_status: str,
    hold_across_corners: bool,
) -> str:
    """The ``"sizing_corner"`` objective's aggregate ``status``."""
    # error > fail > pass, mirroring `klt sim`'s own aggregate precedence: an
    # evaluator error at *any* declared corner always wins. Otherwise the
    # sizing corner's own status sets the aggregate -- a non-sizing corner's
    # "fail" is reported spread, not aggregate-failing, unless the request
    # opts in via `targets.hold_across_corners`.
    if any(result["status"] == "error" for result in corner_results):
        return "error"
    if sizing_status == "fail":
        return "fail"
    if hold_across_corners and any(
        not result["is_sizing"] and result["status"] == "fail"
        for result in corner_results
    ):
        return "fail"
    return "pass"


def _parse_design_centering(request: dict[str, Any]) -> dict[str, Any] | None:
    """``request.design_centering`` (issue #1326) --
    ``{"ranking": [...], "parameter_map": {...}}``, the same
    ``ranking[].parameter``/``ranking[].contribution`` contract
    ``design_centering.py`` defines, consumed directly rather than
    reshaped -- see this module's docstring's "Design-centering objective"
    section. Additive to ``corners.objective``: an independent request
    field, not a new ``corners.objective`` value, so it composes with any
    objective (or none).

    Returns ``None`` when the request does not opt in (the overwhelmingly
    common case). Raises :class:`SizeError` for a malformed block -- called
    once, up front, from :func:`_run_size_impl` purely to fail fast before
    any ngspice invocation runs (a malformed block would otherwise only
    surface after the first full solve, in :func:`_apply_design_centering`,
    which parses it again to actually act on it). ``design_centering.py``
    itself validates the ranking array's own per-entry shape once this
    module hands it off.
    """
    from .size_topology import _INSTANCE_TO_ROLE

    spec = request.get("design_centering")
    if spec is None:
        return None
    if not isinstance(spec, dict):
        raise SizeError("request.design_centering must be a JSON object")

    ranking = spec.get("ranking")
    if not isinstance(ranking, list) or not ranking:
        raise SizeError(
            "request.design_centering.ranking must be a non-empty array of "
            "{parameter, contribution} entries -- the same 'ranking' shape "
            "klt yield-sensitivity/klt design-centering produce"
        )

    parameter_map = spec.get("parameter_map")
    if not isinstance(parameter_map, dict) or not parameter_map:
        raise SizeError(
            "request.design_centering.parameter_map must be a non-empty "
            "JSON object mapping ranked parameter names to sized-device "
            "instance names"
        )
    for key, value in parameter_map.items():
        if not isinstance(value, str) or not value:
            raise SizeError(
                f"request.design_centering.parameter_map['{key}'] must be "
                "a non-empty instance name string"
            )
        if "topology" in request and value not in _INSTANCE_TO_ROLE:
            raise SizeError(
                f"request.design_centering.parameter_map['{key}'] names "
                f"sized-device instance '{value}', which is not one of "
                "this topology's own instances (available: "
                f"{', '.join(sorted(_INSTANCE_TO_ROLE))})"
            )

    return {"ranking": ranking, "parameter_map": parameter_map}


def _grow_mult(current_mult: float, area_multiplier: float) -> float:
    """Grow a device's ``mult`` (parallel-instance count, an ``X``-element
    param -- see :func:`_write_sweep_deck`/:func:`_write_topology_deck`) by
    ``area_multiplier``, rounded **up** to the next whole device: ``mult``
    is a literal parallel-device count, so a fractional value is not
    physically realizable. Growing ``mult`` rather than ``w_um`` is what
    lets the design-centering objective (issue #1326) add area without
    perturbing the gm/Id operating point the search already solved for --
    see this module's docstring's "Design-centering objective" section.
    Never shrinks below ``current_mult`` (the caller only reaches this
    helper when ``area_multiplier > 1.0``, but this stays a hard floor
    regardless).
    """
    grown = current_mult * area_multiplier
    return float(max(current_mult, math.ceil(grown - 1e-9)))


def _apply_design_centering(
    request: dict[str, Any],
    request_dir: str,
    payload: dict[str, Any],
    *,
    repo_root: str | None,
    artifacts_dir: str | None,
    timeout_s: float | None,
) -> dict[str, Any]:
    """Wire ``design_centering.py``'s ranking/parameter_map contract into a
    sizing run's own objective (issue #1326, epic #705 Phase 2): grow
    whichever instance(s) ``request.design_centering`` flags as the
    dominant mismatch contributor(s), then re-solve at the grown geometry
    so the returned payload's device/operating-point/margins fields are
    already a re-verified, grown design -- see this module's docstring's
    "Design-centering objective" section for the full method and cost.

    A no-op (returns ``payload`` unchanged) when the request did not
    declare ``request.design_centering`` -- the common case, and why this
    wrapping happens *after* the normal solve rather than folding into it.

    This function never re-solves more than once, regardless of how many
    ranked parameters are mapped: every candidate whose suggested area
    multiplier exceeds ``1x`` is applied in a single follow-up solve (one
    ``mult`` bump per affected role/device), not one re-solve per
    candidate -- "the same pass" the issue calls for, not an iterative
    re-centering loop.
    """
    from .size_topology import _INSTANCE_TO_ROLE, _run_topology_size

    spec = _parse_design_centering(request)
    if spec is None:
        return payload

    is_topology = "topology" in request
    try:
        mapped, unmapped = design_centering.rank_mapped_parameters(
            spec["ranking"], spec["parameter_map"]
        )
    except design_centering.DesignCenteringError as exc:
        raise SizeError(f"request.design_centering: {exc}") from exc

    if payload.get("status") == "error":
        payload["design_centering"] = {
            "schema_version": DESIGN_CENTERING_SCHEMA_VERSION,
            "requested": True,
            "applied": False,
            "candidates": [],
            "unmapped_parameters": unmapped,
            "grown": {},
            "note": (
                "sizing itself errored before any device geometry was "
                "confirmed -- no design-centering growth attempted"
            ),
        }
        return payload

    # `mapped` preserves `ranking`'s own descending-|contribution| order
    # (design_centering.py's own contract), so `mapped[i+1]` is always the
    # next-lower mapped contributor -- exactly what
    # `suggested_area_multiplier` needs.
    candidates: list[dict[str, Any]] = []
    growth: dict[str, float] = {}  # role (topology) or "device" (single) -> multiplier
    for i, item in enumerate(mapped):
        instance = item["instance"]
        multiplier = design_centering.suggested_area_multiplier(mapped, i)
        applied = False
        if multiplier is not None and multiplier > 1.0:
            # `_parse_design_centering` already checked every mapped
            # instance name against `_INSTANCE_TO_ROLE` in topology mode
            # (fail-fast, before any ngspice invocation) -- this lookup
            # cannot miss here.
            key = _INSTANCE_TO_ROLE[instance] if is_topology else "device"
            growth[key] = max(growth.get(key, 1.0), multiplier)
            applied = True
        candidates.append(
            {
                "rank": item["rank"],
                "parameter": item["parameter"],
                "contribution": item["contribution"],
                "instance": instance,
                "suggested_area_multiplier": multiplier,
                "applied": applied,
            }
        )

    if not growth:
        payload["design_centering"] = {
            "schema_version": DESIGN_CENTERING_SCHEMA_VERSION,
            "requested": True,
            "applied": False,
            "candidates": candidates,
            "unmapped_parameters": unmapped,
            "grown": {},
            "note": (
                "no mapped candidate outranked its next-lower mapped "
                "contributor by a finite area multiplier > 1x -- nothing "
                "to grow"
            ),
        }
        return payload

    # Growing only ever changes `mult` (never `w_um`/`nf`), so the second
    # solve is a fresh, independent search -- not a continuation of the
    # first -- against the same request otherwise unchanged. Re-runs
    # against a distinct artifacts directory when the request keeps
    # artifacts, so the grown pass's decks/logs never silently overwrite
    # the first pass's own (both would otherwise share the same file
    # names).
    grown_request = copy.deepcopy(request)
    grown_request.pop("design_centering", None)
    grown_artifacts_dir = artifacts_dir
    keep_artifacts = bool((request.get("options") or {}).get("keep_artifacts", False))
    if keep_artifacts:
        base = (
            artifacts_dir
            if artifacts_dir is not None
            else os.path.join(request_dir, ".klt", "size")
        )
        grown_artifacts_dir = base + "-design-centering-grown"

    grown_summary: dict[str, Any] = {}
    if is_topology:
        for role, multiplier in growth.items():
            role_device = grown_request["devices"][role]
            before = role_device.get("mult", 1)
            after = _grow_mult(before, multiplier)
            role_device["mult"] = after
            grown_summary[role] = {
                "mult_before": before,
                "mult_after": after,
                "area_multiplier_applied": multiplier,
            }
        grown_payload = _run_topology_size(
            grown_request,
            request_dir,
            repo_root=repo_root,
            artifacts_dir=grown_artifacts_dir,
            timeout_s=timeout_s,
        )
    else:
        multiplier = growth["device"]
        device_spec = grown_request["device"]
        before = device_spec.get("mult", 1)
        after = _grow_mult(before, multiplier)
        device_spec["mult"] = after
        grown_summary["device"] = {
            "mult_before": before,
            "mult_after": after,
            "area_multiplier_applied": multiplier,
        }
        grown_payload = _run_single_device_size(
            grown_request,
            request_dir,
            repo_root=repo_root,
            artifacts_dir=grown_artifacts_dir,
            timeout_s=timeout_s,
        )

    grown_payload["design_centering"] = {
        "schema_version": DESIGN_CENTERING_SCHEMA_VERSION,
        "requested": True,
        "applied": True,
        "candidates": candidates,
        "unmapped_parameters": unmapped,
        "grown": grown_summary,
    }
    return grown_payload


def _verify_corner(
    *,
    device: dict[str, Any],
    corner: dict[str, Any],
    target: dict[str, Any],
    models_lib: str,
    w_star: float,
    work_dir: str,
    deck_name: str,
    log_name: str,
    timeout_s: float,
    gm_id_rel_tol: float,
    is_sizing: bool = False,
) -> dict[str, Any]:
    """Verify a solved width ``w_star`` at one declared ``corner``: a
    single-point confirmation, no further search (issue #729's "verify the
    solved width... across every declared corner"). Never raises -- an
    evaluator failure at this corner yields an ``"error"`` entry, exactly
    like the sizing corner's own confirmation failure does via
    :func:`_error_payload`.

    ``is_sizing`` defaults to ``False`` (the ``"sizing_corner"`` objective's
    own usage -- called once per *other* declared corner, the sizing
    corner's own entry is built by :func:`_solve_sizing_corner`). The
    ``"worst_case_margin"`` objective (:func:`_run_worst_case_margin`) calls
    this uniformly for *every* declared corner instead, passing
    ``is_sizing=True`` only for the one matching the request's declared
    ``corners.sizing`` -- a purely informational echo under that objective,
    since the width search itself no longer targets one corner specially.
    """
    points, _engine_version, _log_path, diagnostic = _run_sweep(
        device=device,
        corner=corner,
        target=target,
        models_lib=models_lib,
        w_values=[w_star],
        work_dir=work_dir,
        deck_name=deck_name,
        log_name=log_name,
        timeout_s=timeout_s,
    )
    confirmed = points[0] if points else None
    if confirmed is None or _point_unusable(confirmed):
        return {
            "corner_id": corner["corner_id"],
            "process": corner["process"],
            "temperature_c": corner["temperature_c"],
            "is_sizing": is_sizing,
            "status": "error",
            "operating_point": None,
            "margins": None,
            "diagnostic": (
                "ngspice verification run at the sizing width did not "
                "return usable operating-point data"
                + (f": {diagnostic}" if diagnostic else "")
            ),
        }

    operating_point, gm_id, _vov, _vov_is_approx = _op_point_from_confirmed(
        confirmed, device, vds_v=target.get("vds_v")
    )
    gm_id_rel_error = (gm_id - target["gm_id"]) / target["gm_id"]
    id_rel_error = (abs(confirmed["id_a"]) - target["id_a"]) / target["id_a"]
    status = "pass" if abs(gm_id_rel_error) <= gm_id_rel_tol else "fail"
    return {
        "corner_id": corner["corner_id"],
        "process": corner["process"],
        "temperature_c": corner["temperature_c"],
        "is_sizing": is_sizing,
        "status": status,
        "operating_point": operating_point,
        "margins": {
            "gm_id_rel_error": gm_id_rel_error,
            "id_rel_error": id_rel_error,
        },
        "diagnostic": None,
    }


def _run_worst_case_margin(
    *,
    device: dict[str, Any],
    corner_points: list[dict[str, Any]],
    sizing_index: int,
    target: dict[str, Any],
    models_lib: str,
    repo_root: str | None,
    gm_id_rel_tol: float,
    w_grid: list[float],
    work_dir: str,
    timeout_s: float,
    corners_echo: dict[str, Any],
    provenance: dict[str, Any],
) -> dict[str, Any]:
    """``request.corners.objective: "worst_case_margin"`` (issue #769): find
    the single width that maximizes the *worst* per-corner gm/Id margin
    across every declared corner -- see ``docs/cli/size.md``'s "Worst-corner
    margin objective" section for the minimax-bisection method and its cost
    relative to the default ``"sizing_corner"`` objective
    (:func:`_solve_sizing_corner`)."""
    corner_curves, corner_diagnostics, engine_version = _sweep_corners_for_margin(
        device=device,
        corner_points=corner_points,
        target=target,
        models_lib=models_lib,
        w_grid=w_grid,
        work_dir=work_dir,
        timeout_s=timeout_s,
    )

    environment = _environment_block(models_lib, repo_root, engine_version)

    if not corner_curves:
        first_index = next(iter(corner_diagnostics))
        log_path, diagnostic = corner_diagnostics[first_index]
        reason = (
            "ngspice did not return usable operating-point data for at "
            "least 2 of the swept widths at any declared corner (first "
            f"seen at {corner_points[first_index]['corner_id']}"
            + (f": {diagnostic}" if diagnostic else "")
            + f", see sweep log: {log_path})"
        )
        return _error_payload(
            device=device,
            corner=corner_points[sizing_index],
            corners=corners_echo,
            target=target,
            environment=environment,
            provenance=provenance,
            reason=reason,
        )

    w_star, feasible = _bisect_worst_case_width(
        corner_curves, target, device["w_min_um"], device["w_max_um"]
    )

    corner_results = _confirm_margin_corners(
        device=device,
        corner_points=corner_points,
        sizing_index=sizing_index,
        target=target,
        models_lib=models_lib,
        w_star=w_star,
        work_dir=work_dir,
        timeout_s=timeout_s,
        gm_id_rel_tol=gm_id_rel_tol,
        corner_curves=corner_curves,
        corner_diagnostics=corner_diagnostics,
    )
    corners_echo["results"] = corner_results

    usable = [
        i for i, result in enumerate(corner_results) if result["margins"] is not None
    ]
    if not usable:
        return _error_payload(
            device=device,
            corner=corner_points[sizing_index],
            corners=corners_echo,
            target=target,
            environment=environment,
            provenance=provenance,
            reason=(
                "ngspice confirmation at the worst-case-margin width did "
                "not return usable operating-point data at any declared "
                "corner -- see corners.results for the per-corner detail"
            ),
        )

    worst_index = max(
        usable, key=lambda i: abs(corner_results[i]["margins"]["gm_id_rel_error"])
    )
    worst = corner_results[worst_index]
    corners_echo["worst_case"] = worst["corner_id"]

    status = (
        "error"
        if any(result["status"] == "error" for result in corner_results)
        else worst["status"]
    )

    method = _margin_method(
        target=target,
        corner_points=corner_points,
        corner_curves=corner_curves,
        w_grid=w_grid,
        w_star=w_star,
        feasible=feasible,
        worst=worst,
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "device": device,
        "corner": _corner_public(corner_points[worst_index]),
        "corners": corners_echo,
        "target": target,
        # Issue #770: hoisted from the worst corner's own confirmed
        # operating point -- see the default-objective payload above.
        "gm_id_target": target["gm_id"],
        "gm_id_achieved": worst["operating_point"]["gm_id"],
        "inversion_level": worst["operating_point"]["inversion_level"],
        "tolerance": {"gm_id_rel": gm_id_rel_tol},
        "operating_point": worst["operating_point"],
        "margins": worst["margins"],
        "method": method,
        "environment": environment,
        "provenance": provenance,
    }


def _sweep_corners_for_margin(
    *,
    device: dict[str, Any],
    corner_points: list[dict[str, Any]],
    target: dict[str, Any],
    models_lib: str,
    w_grid: list[float],
    work_dir: str,
    timeout_s: float,
) -> tuple[
    dict[int, list[dict[str, Any]]], dict[int, tuple[str, str | None]], str | None
]:
    """One full width sweep per declared corner. Returns the per-corner
    ``gm_id`` curves (width-sorted, only for corners with at least two
    usable points), the ``(log_path, diagnostic)`` of every corner that had
    fewer, and the engine version ngspice reported, if any."""
    corner_curves: dict[int, list[dict[str, Any]]] = {}
    corner_diagnostics: dict[int, tuple[str, str | None]] = {}
    engine_version: str | None = None

    for index, corner in enumerate(corner_points):
        points, version, log_path, diagnostic = _run_sweep(
            device=device,
            corner=corner,
            target=target,
            models_lib=models_lib,
            w_values=w_grid,
            work_dir=work_dir,
            deck_name=f"sweep_corner{index}.cir",
            log_name=f"sweep_corner{index}.log",
            timeout_s=timeout_s,
        )
        if version is not None:
            engine_version = version
        valid = _valid_curve_points(points)
        if len(valid) < 2:
            corner_diagnostics[index] = (log_path, diagnostic)
        else:
            corner_curves[index] = sorted(valid, key=lambda p: p["w_um"])
    return corner_curves, corner_diagnostics, engine_version


def _bisect_worst_case_width(
    corner_curves: dict[int, list[dict[str, Any]]],
    target: dict[str, Any],
    w_min_um: float,
    w_max_um: float,
) -> tuple[float, bool]:
    """The minimax width: bisect ``ln(W)`` on the point where the worst
    over-target and worst under-target relative gm/Id errors across the
    swept corners sum to zero. Returns ``(w_star, feasible)`` --
    ``feasible`` is ``False`` when every corner sits on the same side of
    the target throughout ``[w_min_um, w_max_um]``, in which case
    ``w_star`` is the boundary width closest to equalizing the margin."""

    def _bounds_error(w_um: float) -> tuple[float, float]:
        errors = [
            (_interp_gm_id_at_width(corner_curves[i], w_um) - target["gm_id"])
            / target["gm_id"]
            for i in corner_curves
        ]
        return max(errors), min(errors)

    u_lo, l_lo = _bounds_error(w_min_um)
    u_hi, l_hi = _bounds_error(w_max_um)
    h_lo, h_hi = u_lo + l_lo, u_hi + l_hi

    if h_lo >= 0:
        # Every declared corner is already at or above target gm/Id even at
        # the narrowest allowed width -- widening only makes it worse, so
        # the least-bad achievable width is the lower bound.
        return w_min_um, False
    if h_hi <= 0:
        # The mirror image: every corner is still below target gm/Id even
        # at the widest allowed width.
        return w_max_um, False

    lo_ln, hi_ln = math.log(w_min_um), math.log(w_max_um)
    for _ in range(_WORST_CASE_BISECTION_ITERS):
        mid_ln = (lo_ln + hi_ln) / 2
        u_mid, l_mid = _bounds_error(math.exp(mid_ln))
        if u_mid + l_mid < 0:
            lo_ln = mid_ln
        else:
            hi_ln = mid_ln
    return math.exp((lo_ln + hi_ln) / 2), True


def _confirm_margin_corners(
    *,
    device: dict[str, Any],
    corner_points: list[dict[str, Any]],
    sizing_index: int,
    target: dict[str, Any],
    models_lib: str,
    w_star: float,
    work_dir: str,
    timeout_s: float,
    gm_id_rel_tol: float,
    corner_curves: dict[int, list[dict[str, Any]]],
    corner_diagnostics: dict[int, tuple[str, str | None]],
) -> list[dict[str, Any]]:
    """A fresh single-point confirmation of ``w_star`` at every declared
    corner, in declared order; a corner whose own sweep was unusable gets an
    ``"error"`` entry instead. One entry appended per corner, so the list is
    fully typed without ``None`` placeholders."""
    corner_results: list[dict[str, Any]] = []
    for index, corner in enumerate(corner_points):
        if index in corner_curves:
            corner_results.append(
                _verify_corner(
                    device=device,
                    corner=corner,
                    target=target,
                    models_lib=models_lib,
                    w_star=w_star,
                    work_dir=work_dir,
                    deck_name=f"confirm_corner{index}.cir",
                    log_name=f"confirm_corner{index}.log",
                    timeout_s=timeout_s,
                    gm_id_rel_tol=gm_id_rel_tol,
                    is_sizing=(index == sizing_index),
                )
            )
        else:
            log_path, diagnostic = corner_diagnostics[index]
            corner_results.append(
                {
                    "corner_id": corner["corner_id"],
                    "process": corner["process"],
                    "temperature_c": corner["temperature_c"],
                    "is_sizing": index == sizing_index,
                    "status": "error",
                    "operating_point": None,
                    "margins": None,
                    "diagnostic": (
                        "ngspice did not return usable operating-point data for "
                        "this corner's own width sweep"
                        + (f": {diagnostic}" if diagnostic else "")
                    ),
                }
            )
    return corner_results


def _margin_method(
    *,
    target: dict[str, Any],
    corner_points: list[dict[str, Any]],
    corner_curves: dict[int, list[dict[str, Any]]],
    w_grid: list[float],
    w_star: float,
    feasible: bool,
    worst: dict[str, Any],
) -> dict[str, Any]:
    """The ``"worst_case_margin"`` payload's ``method`` block: the minimax
    bisection's rationale (the corners swept, the converged width, and the
    corner whose margin is worst there) plus its sweep echo."""
    corners_used = [corner_points[i]["corner_id"] for i in sorted(corner_curves)]
    rationale = (
        "Width chosen to maximize the worst per-corner gm/Id margin across "
        f"{len(corners_used)} declared corner(s) ({', '.join(corners_used)}) via "
        "a bisection on ln(W), balancing each corner's own gm/Id(W) curve "
        "(swept once per corner, confirmed by a fresh ngspice operating-point "
        f"run at the converged width): W={w_star:.6g}um, worst margin at "
        f"'{worst['corner_id']}' (gm_id_rel_error="
        f"{worst['margins']['gm_id_rel_error']:+.4g})."
    )
    if not feasible:
        rationale += (
            " Every declared corner sits on the same side of the target "
            "throughout [w_min_um, w_max_um] -- reporting the boundary "
            "width closest to equalizing the margin instead of "
            "extrapolating."
        )
    return {
        "name": "worst-corner margin via minimax bisection across the declared PVT set",
        "bias": _bias_label(target),
        "rationale": rationale,
        "sweep_points": len(w_grid),
        "valid_sweep_points": min(len(corner_curves[i]) for i in corner_curves),
        "bracket_w_um": None,
        "interpolated_w_um": w_star,
        "feasible": feasible,
    }


def _error_payload(
    *,
    device: dict[str, Any],
    corner: dict[str, Any],
    corners: dict[str, Any],
    target: dict[str, Any],
    environment: dict[str, Any],
    provenance: dict[str, Any],
    reason: str,
) -> dict[str, Any]:
    """Build the ``status: "error"`` response shape -- the evaluator itself
    could not produce a trustworthy result at the sizing corner, so no other
    declared corner is verified either (there is no solved width to check).
    ``method`` is still populated (per this module's docstring, "no stated
    method is rejected" applies to every status, not just a successful
    one); ``corners.declared``/``corners.sizing`` are still echoed,
    ``corners.results`` stays ``None`` (never evaluated). ``gm_id_target``
    (issue #770) is still echoed from the request's own declared target --
    ``gm_id_achieved``/``inversion_level`` are ``None`` since no operating
    point was ever confirmed.
    """
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "error",
        "device": device,
        "corner": _corner_public(corner),
        "corners": corners,
        "target": target,
        "gm_id_target": target["gm_id"],
        "gm_id_achieved": None,
        "inversion_level": None,
        "tolerance": None,
        "operating_point": None,
        "margins": None,
        "method": {
            "name": _bias_method_name(target),
            "bias": _bias_label(target),
            "rationale": f"Evaluator error: {reason}",
            "sweep_points": None,
            "valid_sweep_points": None,
            "bracket_w_um": None,
            "interpolated_w_um": None,
            "feasible": None,
        },
        "environment": environment,
        "provenance": provenance,
    }
