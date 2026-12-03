"""``klt size``'s ngspice sweep leaf (issue #8283): the device sweep deck,
its runner, the sweep-log parser, operating-point normalization, and the
curve math the gm/Id search interpolates with.

Split out of :mod:`klayout_tools.size` as an acyclic leaf -- it imports
nothing from ``size.py`` or ``size_topology.py``, only the stdlib plus
``_text.line_containing`` and ``ngspice_build.engine_version`` -- so the
single-device solver (:mod:`klayout_tools.size`) and the coupled-topology
solver (:mod:`klayout_tools.size_topology`) share one implementation of
the marker/print protocol. Pure move of the extracted code: no behavior or
JSON change. :func:`_point_unusable`/:func:`_valid_curve_points` name the
usable-point filter and ``gm_id`` annotation both solvers previously
inlined. Method overview and request/response shape: ``docs/cli/size.md``.
"""

from __future__ import annotations

import math
import os
import re
import subprocess
from typing import Any

from ._text import line_containing as _line_containing
from .ngspice_build import engine_version as _ngspice_engine_version

#: Loop-gain constant for the fixed-``Vds`` mode's feedback-regulated gate
#: bias (issue #1015, see ``docs/cli/size.md``'s "Fixed-Vds bias mode"
#: section) -- normalized by the target current, not an absolute
#: volts-per-amp gain, so the confirmed current's *relative* precision is
#: roughly constant (~1e-4) regardless of the target current's absolute
#: scale. Chosen empirically 100x below the value (``3e6``) at which
#: ngspice's DC operating-point solver stops converging the normalized loop
#: against ``examples/size/``'s synthetic square-law device library, swept
#: from sub-nanoamp to milliamp targets and from ``w_min_um`` to
#: ``w_max_um``.
_FIXED_VDS_FEEDBACK_GAIN = 1e4

_MARKER_RE = re.compile(r"^KLT_SIZE_POINT\s+(\d+)\s+(\S+)\s*$")
_OP_VALUE_RE = re.compile(r"^@\S+\[(\w+)\]\s*=\s*([-+0-9.eEgGnN]+)\s*$")
_FATAL_LOG_RE = re.compile(
    r"fatal error|could not find a valid modelname|no simulations run|"
    r"simulation\(s\)\s+aborted",
    re.IGNORECASE,
)

#: Op-point vectors requested from ngspice for every point -- ``vth``/
#: ``vdsat`` are not exposed by every compact model (e.g. a bare SPICE
#: level=1 device omits them, verified while building ``tests/test_size.py``'s
#: fixtures), so parsing tolerates their absence; ``gm``/``id`` are required
#: for the point to be usable at all (see :func:`_point_unusable`).
_OP_PARAMS = ("gm", "id", "vgs", "vth", "vdsat")

#: Response-field name each ``_OP_PARAMS`` entry parses into on a point dict.
_OP_PARAM_KEYS = {
    "gm": "gm_s",
    "id": "id_a",
    "vgs": "vgs_v",
    "vth": "vth_v",
    "vdsat": "vdsat_v",
}


def _point_unusable(point: dict[str, Any] | None) -> bool:
    """True when a sweep-log point carries no ``gm`` or no non-zero ``id``
    -- either because ngspice never printed that point, or because its
    ``op`` failed. Such a point can neither be interpolated nor confirmed."""
    return point is None or point["gm_s"] is None or not point["id_a"]


def _valid_curve_points(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The usable subset of one corner's sweep ``points``, each annotated
    with ``gm_id = |gm|/|id|`` -- the curve :func:`_find_bracket` and
    :func:`_interp_gm_id_at_width` read. Mutates the retained point dicts
    in place, exactly as every caller did inline before issue #8283."""
    valid = [p for p in points if not _point_unusable(p)]
    for p in valid:
        p["gm_id"] = abs(p["gm_s"]) / abs(p["id_a"])
    return valid


def _op_point_from_confirmed(
    confirmed: dict[str, Any], device: dict[str, Any], *, vds_v: float | None = None
) -> tuple[dict[str, Any], float, float | None, bool]:
    """Build the ``operating_point`` response shape from one confirmed
    sweep-log point -- shared by the sizing corner's own confirmation and
    every other declared corner's verification run (``size._verify_corner``).

    ``vds_v`` (issue #1015) echoes ``target.vds_v`` into
    ``operating_point.vds_v`` for the fixed-Vds bias mode, where it is
    enforced *exactly* by an ideal voltage source (see ``docs/cli/size.md``'s
    "Fixed-Vds bias mode" section) -- not a measured quantity,
    so no op-point vector read is needed. Left ``None`` (the default) for
    diode-connected single-device mode and for every coupled-topology
    instance (issue #768), neither of which sits at a request-declared
    fixed Vds -- the topology's own non-diode-connected instances measure
    their real in-circuit Vds implicitly via their own Vgs/Vds node
    voltages, which this shared helper does not have a uniform way to
    surface without guessing.

    Returns ``(operating_point, gm_id, vov, vov_is_approx)`` -- the latter
    two are exposed separately because the sizing corner's rationale text
    (built by its caller) needs them past what ``operating_point`` itself
    carries.
    """
    gm_id = abs(confirmed["gm_s"]) / abs(confirmed["id_a"])
    vgs = confirmed["vgs_v"]
    vth = confirmed["vth_v"]
    vdsat = confirmed["vdsat_v"]
    # Overdrive is normalized to NMOS-style "how far above threshold", so
    # `_classify_inversion`'s thresholds are written once for both device
    # kinds. The polarity has to come from the *reported* Vth rather than
    # from `device["kind"]`, because the two model conventions this module
    # meets disagree: a bare SPICE `level=1` PMOS reports negative Vgs/Vth
    # (so its overdrive is Vth-Vgs), while sky130's `__pfet_01v8` subcircuit
    # reports both as positive magnitudes (so its overdrive is Vgs-Vth) --
    # both verified against the installed sky130A PDK and ``tests/test_size.py``'s
    # own synthetic test library while building the coupled-topology solver.
    # Keying off sign(Vth) is correct under either convention. Without this,
    # a PMOS on the negative-reporting convention reads back a negative Vov
    # and is misreported as weakly inverted regardless of its actual bias
    # (issue #768: the coupled topology's mirror load is a PMOS, and its
    # inversion-level rationale is part of that issue's acceptance criteria).
    vov_is_approx = False
    if vgs is not None and vth is not None and vth != 0:
        vov = math.copysign(1.0, vth) * (vgs - vth)
    elif vdsat is not None:
        # Fallback for a compact model that does not expose Vth via its
        # internal op-point vectors (e.g. a bare SPICE level=1 device, see
        # ``tests/test_size.py``'s fixtures): Vdsat approximates Vov for a simple
        # square-law model in saturation. Flagged as approximate in the
        # rationale below -- not accurate for a model where Vdsat and Vov
        # genuinely diverge (e.g. velocity-saturated short-channel BSIM).
        # Magnitude only, same polarity normalization as above.
        vov = abs(vdsat)
        vov_is_approx = True
    else:
        vov = None
    operating_point = {
        "w_um": confirmed["w_um"],
        "l_um": device["l_um"],
        "nf": device["nf"],
        "mult": device["mult"],
        "id_a": abs(confirmed["id_a"]),
        "gm_s": abs(confirmed["gm_s"]),
        "gm_id": gm_id,
        "vgs_v": vgs,
        "vds_v": vds_v,
        "vth_v": vth,
        "vov_v": vov,
        "vdsat_v": vdsat,
        "inversion_level": _classify_inversion(vov),
    }
    return operating_point, gm_id, vov, vov_is_approx


def _interp_gm_id_at_width(points: list[dict[str, Any]], w_um: float) -> float:
    """Log-linear interpolate (or clamp at a boundary) the ``gm_id`` value
    at an arbitrary width from one corner's own valid sweep points -- the
    forward counterpart of :func:`_log_interp` (which solves the inverse:
    the width at which a target ``gm_id`` is hit). ``points`` must be
    sorted by ``w_um`` ascending and non-empty.
    """
    if w_um <= points[0]["w_um"]:
        return points[0]["gm_id"]
    if w_um >= points[-1]["w_um"]:
        return points[-1]["gm_id"]
    for lo, hi in zip(points, points[1:], strict=False):
        if lo["w_um"] <= w_um <= hi["w_um"]:
            if hi["w_um"] == lo["w_um"]:
                return lo["gm_id"]
            frac = (math.log(w_um) - math.log(lo["w_um"])) / (
                math.log(hi["w_um"]) - math.log(lo["w_um"])
            )
            return lo["gm_id"] + frac * (hi["gm_id"] - lo["gm_id"])
    return points[-1][
        "gm_id"
    ]  # pragma: no cover -- unreachable given the bounds checks above


def _classify_inversion(vov: float | None) -> str:
    if vov is None:
        return "unknown"
    if vov <= 0:
        return "weak"
    if vov < 0.1:
        return "moderate"
    return "strong"


def _log_space(lo: float, hi: float, n: int) -> list[float]:
    """``n`` log-spaced points from ``lo`` to ``hi`` inclusive."""
    if n == 1:
        return [lo]
    log_lo, log_hi = math.log(lo), math.log(hi)
    step = (log_hi - log_lo) / (n - 1)
    return [math.exp(log_lo + i * step) for i in range(n)]


def _log_interp(
    w_lo: float, g_lo: float, w_hi: float, g_hi: float, target: float
) -> float:
    """Interpolate the width at which ``gm/Id`` crosses ``target``, linear in
    ``ln(w)`` between the two bracketing sweep points."""
    if g_hi == g_lo:
        return w_lo
    frac = (target - g_lo) / (g_hi - g_lo)
    log_w = math.log(w_lo) + frac * (math.log(w_hi) - math.log(w_lo))
    return math.exp(log_w)


def _find_bracket(
    points: list[dict[str, Any]], target_gm_id: float
) -> tuple[tuple[dict[str, Any], dict[str, Any]] | None, str]:
    """Find the adjacent pair of (width-sorted) points whose ``gm_id``
    brackets ``target_gm_id``. ``gm/Id`` is monotonically increasing in
    width at fixed current (see ``docs/cli/size.md``'s "Method" section) --
    returns ``(None, note)`` when the target falls outside the swept range
    instead of extrapolating.
    """
    ordered = sorted(points, key=lambda p: p["w_um"])
    if target_gm_id < ordered[0]["gm_id"]:
        return None, (
            f"target is below the lowest achievable gm/Id in the swept range "
            f"({ordered[0]['gm_id']:.4g} at w_min={ordered[0]['w_um']:.4g}um) -- "
            "gm/Id only increases with width at fixed current, so no width "
            "in bounds reaches a lower value; lower w_min_um or accept a "
            "larger gm/Id target"
        )
    if target_gm_id > ordered[-1]["gm_id"]:
        return None, (
            f"target exceeds the highest achievable gm/Id in the swept range "
            f"({ordered[-1]['gm_id']:.4g} at w_max={ordered[-1]['w_um']:.4g}um) "
            "-- gm/Id only increases with width at fixed current, so no "
            "width in bounds reaches a higher value; raise w_max_um or "
            "accept a smaller gm/Id target"
        )
    for lo, hi in zip(ordered, ordered[1:], strict=False):
        if lo["gm_id"] <= target_gm_id <= hi["gm_id"]:
            return (lo, hi), ""
    # Non-monotonic sweep data (a real but non-ideal model can wobble at the
    # edges of validity) -- fall back to "not bracketed" rather than
    # picking an arbitrary pair.
    return None, "sweep data was not monotonic across the requested range"


def _write_sweep_deck(
    *,
    deck_path: str,
    device: dict[str, Any],
    corner: dict[str, Any],
    target: dict[str, Any],
    models_lib: str,
    w_values: list[float],
) -> None:
    """Generate a single ngspice deck: one ``.lib`` parse, then one
    ``op``-analysis point per ``w_values`` entry, using ``alterparam``/
    ``reset`` between points (cheap re-elaboration, no re-parse of the model
    library -- see ``docs/cli/size.md``'s "Performance" section).

    ``target.vds_v`` (issue #1015) switches the bias topology from the
    default diode-connected tie (``Vds=Vgs``) to a fixed-``Vds`` feedback
    bias -- see ``docs/cli/size.md``'s "Fixed-Vds bias mode" section.
    Everything else (the ``alterparam``/``reset`` width sweep, the marker/
    print protocol :func:`_parse_sweep_log` reads back) is identical between
    the two modes.
    """
    kind = device["kind"]
    model = device["model"]
    op = device["op_point_element"]
    id_a = target["id_a"]
    vdd = corner["vdd_v"]
    l_um = device["l_um"]
    nf = device["nf"]
    mult = device["mult"]
    vds_v = target.get("vds_v")

    lines = ["* klt size -- generated device sweep deck, do not edit"]
    lines.append(f".param w_sweep={w_values[0]!r}")
    process_sections = corner.get("process_sections")
    if process_sections:
        # Multi-section corner bundle (e.g. gf180mcu's per-device-family
        # `.lib` cards) -- one line per declared section, in order, matching
        # `sim.py`'s own `_write_corner_deck` handling of the same shape.
        for section in process_sections:
            lines.append(f".lib {models_lib} {section}")
    else:
        lines.append(f".lib {models_lib} {corner['process']}")
    lines.append(f"Vdd vdd 0 DC {vdd!r}")
    x_params = f"l={l_um!r} w={{w_sweep}} nf={nf!r} mult={mult!r}"
    if vds_v is None:
        if kind == "nmos":
            lines.append(f"Idc vdd drain DC {id_a!r}")
            lines.append(f"X1 drain drain 0 0 {model} {x_params}")
        else:
            lines.append(f"Idc drain 0 DC {id_a!r}")
            lines.append(f"X1 drain drain vdd vdd {model} {x_params}")
    else:
        # Fixed-Vds bias (issue #1015): an ideal voltage source holds the
        # drain (nmos: referenced to the grounded source; pmos: referenced
        # to the vdd-tied source, so the drain sits vds_v *below* vdd) at
        # exactly the requested Vds. `Bgate` is a behavioral source
        # expressing the gate voltage as a clamped, high-loop-gain function
        # of the current error normalized by the target current (see
        # `_FIXED_VDS_FEEDBACK_GAIN` for why normalized, not absolute, gain)
        # -- ngspice's own DC Newton-Raphson solver resolves this closed loop
        # directly at each `op` point, exactly like any other feedback
        # network (e.g. an op-amp macro-model) at DC. `i(Vds)` (the current
        # ngspice reports flowing through the `Vds` source) is the negative
        # of the device's drawn current for an nmos (the source *delivers*
        # current into the drain) and the positive for a pmos (the source
        # *sinks* the current the device pulls from vdd) -- both signs
        # verified empirically against ``examples/size/``'s synthetic device
        # library while building this feature.
        gain = _FIXED_VDS_FEEDBACK_GAIN
        if kind == "nmos":
            lines.append(f"Vds drain 0 DC {vds_v!r}")
            gate_error = f"(1+i(Vds)/{id_a!r})"
            lines.append(f"X1 drain gate 0 0 {model} {x_params}")
        else:
            lines.append(f"Vds drain 0 DC {(vdd - vds_v)!r}")
            gate_error = f"(i(Vds)/{id_a!r}-1)"
            lines.append(f"X1 drain gate vdd vdd {model} {x_params}")
        lines.append(
            f"Bgate gate 0 V=min(max({vdd / 2!r}+{gain!r}*{gate_error},0),{vdd!r})"
        )
    # A top-level dot-card, like `sim.py`'s own corner deck -- `.temp` is not
    # a `.control`-block command. `reset` (used between sweep points below)
    # re-elaborates the circuit from this same parsed source, so the
    # temperature carries through every point without repeating the card.
    lines.append(f".temp {corner['temperature_c']!r}")

    lines.append(".control")
    for index, w_value in enumerate(w_values):
        if index > 0:
            lines.append(f"alterparam w_sweep={w_value!r}")
            lines.append("reset")
        lines.append("op")
        lines.append(f"echo KLT_SIZE_POINT {index} {w_value!r}")
        for param in _OP_PARAMS:
            lines.append(f"print @m.x1.{op}[{param}]")
    lines.append("quit")
    lines.append(".endc")
    lines.append(".end")

    with open(deck_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _run_sweep(
    *,
    device: dict[str, Any],
    corner: dict[str, Any],
    target: dict[str, Any],
    models_lib: str,
    w_values: list[float],
    work_dir: str,
    deck_name: str,
    log_name: str,
    timeout_s: float,
) -> tuple[list[dict[str, Any]], str | None, str, str | None]:
    """Run one ngspice invocation sweeping ``w_values``, returning
    ``(points, engine_version, log_path, diagnostic)``. ``points`` always has
    exactly ``len(w_values)`` entries, in order; a value ngspice did not
    print for a given point is ``None`` in that point's dict rather than the
    point being dropped, so callers can tell "ran but incomplete" from
    "never ran". ``diagnostic`` is the first fatal-error line found in the
    log (see :data:`_FATAL_LOG_RE`), or ``None`` if none was found -- folded
    into the error payload's ``method.rationale`` when the run is otherwise
    unusable. Never raises -- a launch failure or timeout yields ``gm_s:
    None`` for every point and a synthetic ``diagnostic`` instead.
    """
    deck_path = os.path.join(work_dir, deck_name)
    log_path = os.path.join(work_dir, log_name)
    _write_sweep_deck(
        deck_path=deck_path,
        device=device,
        corner=corner,
        target=target,
        models_lib=models_lib,
        w_values=w_values,
    )

    log_text, engine_version, diagnostic = _invoke_ngspice(
        deck_path, log_path, timeout_s
    )
    points = _parse_sweep_log(log_text, len(w_values), w_values)
    return points, engine_version, log_path, diagnostic


def _invoke_ngspice(
    deck_path: str, log_path: str, timeout_s: float
) -> tuple[str, str | None, str | None]:
    """Launch ``ngspice -b <deck_path> -o <log_path>``, returning
    ``(log_text, engine_version, diagnostic)``. Shared by every ``klt size``
    ngspice invocation -- the single-device sweep/confirm decks
    (:func:`_run_sweep`) and the coupled-topology joint solve's per-candidate
    deck (``size_topology._run_joint_solve``) alike -- so the
    subprocess-launch, timeout, and fatal-error-detection handling
    (:data:`_FATAL_LOG_RE`) is written once. Never raises -- a launch
    failure or timeout yields an empty/partial ``log_text`` and a synthetic
    ``diagnostic`` instead.
    """
    engine_version: str | None = None
    launch_diagnostic: str | None = None
    try:
        completed = subprocess.run(
            ["ngspice", "-b", deck_path, "-o", log_path],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        engine_version = _ngspice_engine_version(completed.stdout)
    except subprocess.TimeoutExpired:
        launch_diagnostic = f"ngspice did not complete within {timeout_s}s, killed"
    except FileNotFoundError as exc:
        launch_diagnostic = f"could not launch ngspice: {exc}"

    log_text = ""
    if os.path.isfile(log_path):
        try:
            with open(log_path, encoding="utf-8", errors="replace") as handle:
                log_text = handle.read()
        except OSError:
            log_text = ""

    diagnostic = launch_diagnostic
    if diagnostic is None:
        fatal_match = _FATAL_LOG_RE.search(log_text)
        if fatal_match:
            diagnostic = _line_containing(log_text, fatal_match.start())

    return log_text, engine_version, diagnostic


def _parse_sweep_log(
    log_text: str, expected_count: int, w_values: list[float]
) -> list[dict[str, Any]]:
    points: list[dict[str, Any] | None] = [None] * expected_count
    current_index: int | None = None
    current_values: dict[str, float] = {}

    def _flush() -> None:
        if current_index is None:
            return
        entry: dict[str, Any] = {"w_um": w_values[current_index]}
        for param in _OP_PARAMS:
            key = _OP_PARAM_KEYS[param]
            entry[key] = current_values.get(param)
        points[current_index] = entry

    for raw_line in log_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        marker = _MARKER_RE.match(line)
        if marker:
            _flush()
            current_index = int(marker.group(1))
            current_values = {}
            continue
        value_match = _OP_VALUE_RE.match(line)
        if value_match and current_index is not None:
            key, raw_value = value_match.groups()
            try:
                current_values[key] = float(raw_value)
            except ValueError:
                continue
    _flush()

    return [
        p
        if p is not None
        else {
            "w_um": w_values[i],
            "gm_s": None,
            "id_a": None,
            "vgs_v": None,
            "vth_v": None,
            "vdsat_v": None,
        }
        for i, p in enumerate(points)
    ]
