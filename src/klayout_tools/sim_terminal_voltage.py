"""Peak MOS terminal voltages over a transient, graded against ratings.

``checks.terminal_voltage`` (issue #12146) is the opt-in, device-wide form of
``measurements[].stress`` (:mod:`klayout_tools.sim_stress`): the caller states
limits in volts by model and terminal pair, and each corner reports every MOS
device's ``max |V(first) - V(second)|`` for the six pairs in :data:`PAIRS`.

How one corner is checked
-------------------------
The generated ``.control`` block writes two files into the corner directory
right after the ``tran`` analysis (so before any ``linearize``): every saved
vector (``write ... all`` -- naming nodes would let one unknown name lose the
whole file) and ngspice's own flattened circuit (``listing expand``). With
``options.report_terminals`` the listing is already taken before the solve.

:mod:`klayout_tools.sim_terminal_voltage_data` reads them. Devices and their
*external* terminals come from the netlist parser behind the
operating-point lint (:func:`klayout_tools.op_sanity.parse_netlist`), which is
what knows a PDK wrapper by the name the caller wrote. The listing is the
cross-check: every MOS element ngspice actually simulated must belong to a
discovered device, and every discovered device must have been simulated.
Whatever does not match is reported under ``unresolved``. No behavioural
source, ``par()`` or ``.meas`` card is involved, so there is no probe limit.

A check is never ``pass`` unless every pair of every device was rated, had a
waveform, and came from a simulation klt itself trusts.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
from typing import Any

from . import sim_expanded_listing, sim_window
from . import sim_terminal_voltage_data as observed
from ._jsonnum import is_number
from .coverage import work_id
from .sim_errors import SimError
from .sim_measurement_kind import discard_rawfile

#: The top-level request object, and the one check it can hold. The report
#: carries each corner's result under the same :data:`CHECK_KEY`.
REQUEST_KEY = "checks"
CHECK_KEY = "terminal_voltage"

#: ``(pair, first terminal, second terminal)``.
PAIRS: tuple[tuple[str, str, str], ...] = (
    ("vgs", "gate", "source"),
    ("vgd", "gate", "drain"),
    ("vds", "drain", "source"),
    ("vgb", "gate", "bulk"),
    ("vdb", "drain", "bulk"),
    ("vsb", "source", "bulk"),
)
_PAIR_NAMES = tuple(name for name, _, _ in PAIRS)

#: A peak this far above its limit is floating-point noise: equality passes.
TOLERANCE_V = 1e-9

EXCEEDED_CODE = "terminal_voltage_exceeded"
INCOMPLETE_CODE = "terminal_voltage_incomplete"
DIAGNOSTIC_CODES = (EXCEEDED_CODE, INCOMPLETE_CODE)

#: Added to a block's ``reasons`` when the corner's own run is not trusted.
UNTRUSTED_REASON = "untrusted_simulation"

# Relative to the simulator's cwd (the corner directory), and lower-case:
# ngspice splits a path at spaces and lower-cases a `>` redirect target.
_RAW_NAME = "terminal_voltage.raw"
_LISTING_NAME = sim_expanded_listing.FILENAME

#: Corner statuses, least severe first.
_RANK = {"pass": 0, "fail": 1, "inconclusive": 2, "error": 3}

Config = dict[str, dict[str, float]]

# A development build can share the release segment yet ignore `checks`. A
# worker that has the check refuses an empty rating table, even in a dry run.
WORKER_PROBE = """(
    probe=$(mktemp -d) || exit 1
    trap 'rm -rf -- "$probe"' EXIT
    echo 'V1 out 0 1' > "$probe/deck.spice" || exit 1
    cat > "$probe/request.json" <<'KLT_TERMINAL_VOLTAGE_PROBE' || exit 1
{"netlist":"deck.spice","analysis":{"kind":"tran","args":"1n 4n"},
 "checks":{"terminal_voltage":{"limits":{}}}}
KLT_TERMINAL_VOLTAGE_PROBE
    out=$(klt sim "$probe/request.json" --backend local --dry-run \\
        --format json 2>&1) || :
    case "$out" in *checks.terminal_voltage.limits*) exit 0 ;; esac
    exit 1
)"""


# --------------------------------------------------------------------------- #
# Request
# --------------------------------------------------------------------------- #


def is_declared(request: dict[str, Any]) -> bool:
    """Whether ``request`` enables the check."""
    checks = request.get(REQUEST_KEY)
    return isinstance(checks, dict) and checks.get(CHECK_KEY) is not None


def _object(value: Any, field_name: str, allowed: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SimError(f"{field_name} must be an object (got {value!r})")
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise SimError(
            f"{field_name} has unknown key(s) {unknown}; allowed: {list(allowed)}"
        )
    return value


def _model_limits(value: Any, field_name: str) -> dict[str, float]:
    body = _object(value, field_name, _PAIR_NAMES)
    if not body:
        raise SimError(f"{field_name} must rate at least one of {list(_PAIR_NAMES)}")
    for pair, limit in body.items():
        if not is_number(limit) or not math.isfinite(limit) or limit < 0:
            raise SimError(
                f"{field_name}.{pair} must be a finite number of volts >= 0 "
                f"(got {limit!r})"
            )
    return {pair: float(body[pair]) for pair in _PAIR_NAMES if pair in body}


def resolve(
    request: dict[str, Any], analysis: dict[str, Any], engine: str
) -> Config | None:
    """The validated ``{model (lower-case): {pair: limit_v}}`` table, or
    ``None`` when the check is not enabled."""
    if request.get(REQUEST_KEY) is None:
        return None
    checks = _object(request[REQUEST_KEY], "request.checks", (CHECK_KEY,))
    if checks.get(CHECK_KEY) is None:
        return None
    where = "request.checks.terminal_voltage"
    _require_supported(request, analysis, engine, where)
    body = _object(checks[CHECK_KEY], where, ("limits",))
    limits = body.get("limits")
    if not isinstance(limits, dict) or not limits:
        raise SimError(
            f"{where}.limits is required: an object keyed by model name, e.g. "
            '{"nfet_03v3": {"vgs": 3.6, "vds": 3.6}}'
        )
    config: Config = {}
    for model, value in limits.items():
        if model.lower() in config:
            raise SimError(f"{where}.limits names model {model!r} twice (any case)")
        config[model.lower()] = _model_limits(value, f"{where}.limits.{model}")
    return config


def _require_supported(
    request: dict[str, Any], analysis: dict[str, Any], engine: str, where: str
) -> None:
    if engine != "ngspice":
        raise SimError(f"{where} requires engine 'ngspice' (got {engine!r})")
    if request.get("analysis_steps") is not None:
        raise SimError(
            f"{where} checks a single transient analysis; it does not support "
            "analysis_steps"
        )
    if str(analysis.get("kind", "")).lower() != "tran":
        raise SimError(
            f'{where} requires analysis.kind "tran" (got {analysis.get("kind")!r})'
        )
    if (request.get("options") or {}).get("save_vectors"):
        raise SimError(
            f"{where} needs every MOS terminal voltage, which "
            "options.save_vectors would drop; remove one of the two"
        )


# --------------------------------------------------------------------------- #
# Deck emission
# --------------------------------------------------------------------------- #


def control_lines(config: Config | None, *, listed: bool = False) -> list[str]:
    """The ``.control`` lines run right after the analysis; empty (deck
    unchanged) when the check is off."""
    if config is None:
        return []
    return [
        "set filetype=ascii",
        f"write {_RAW_NAME} all",
        *([] if listed else [sim_expanded_listing.COMMAND]),
    ]


def clear_stale(config: Config | None, corner_dir: str) -> None:
    """Remove an earlier run's files from a reused corner directory, so a run
    that writes nothing cannot be graded on them. Nothing when the check is
    off."""
    if config is None:
        return
    for name in (_RAW_NAME, _LISTING_NAME):
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(corner_dir, name))


# --------------------------------------------------------------------------- #
# Grading
# --------------------------------------------------------------------------- #


def _node_pair(device: Any, first: str, second: str) -> tuple[str, str]:
    a, b = sorted((device.nodes[first], device.nodes[second]))
    return a, b


def _grade_pair(
    peak: tuple[float, float] | None, limit: float | None
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "peak_v": None if peak is None else peak[0],
        "peak_time_s": None if peak is None else peak[1],
        "limit_v": limit,
        "margin_v": None,
        "status": "unavailable" if peak is None else "unrated",
    }
    if peak is None or limit is None:
        return entry
    margin = limit - peak[0]
    passed = margin >= -TOLERANCE_V
    entry["margin_v"] = max(margin, 0.0) if passed else margin
    entry["status"] = "pass" if passed else "exceeds"
    return entry


def _grade_device(
    device: Any, config: Config, waveforms: observed.Waveforms
) -> dict[str, Any]:
    limits = config.get(device.model.lower(), {})
    pairs = {
        pair: _grade_pair(
            waveforms.peaks.get(_node_pair(device, first, second)), limits.get(pair)
        )
        for pair, first, second in PAIRS
    }
    statuses = {entry["status"] for entry in pairs.values()}
    status = "pass" if statuses == {"pass"} else "incomplete"
    return {
        "instance": device.name,
        "model": device.model,
        "nodes": dict(device.nodes),
        "status": "fail" if "exceeds" in statuses else status,
        "pairs": pairs,
    }


def _empty_block(config: Config, reason: str) -> dict[str, Any]:
    return {
        "limits": config,
        "status": "incomplete",
        "simulation_status": None,
        "window": None,
        "devices": [],
        "unresolved": [],
        "reasons": [reason],
    }


def _truncated(waveforms: observed.Waveforms, analysis_args: str) -> bool:
    """Whether the recorded samples end before the requested ``tstop``."""
    window = sim_window.parse_tran_window({"kind": "tran", "args": analysis_args})
    if window is None or waveforms.stop is None:
        return False
    return waveforms.stop < window[3] * (1 - 1e-6)


def _has_unrated(device: Any, config: Config) -> bool:
    return len(config.get(device.model.lower(), {})) < len(PAIRS)


def extract_corner(
    config: Config | None,
    netlist_path: str,
    corner_dir: str,
    analysis_args: str,
    *,
    expanded: sim_expanded_listing.Expanded | None = None,
) -> dict[str, Any] | None:
    """One finished corner's result block (``None`` when the check is off).
    Never raises for a missing or unreadable input: that is a ``reasons``
    entry. Both intermediate files are removed once both were read."""
    if config is None:
        return None
    listing = observed.read_listing(os.path.join(corner_dir, _LISTING_NAME), expanded)
    literal_gnd = listing is not None and listing.literal_gnd
    try:
        devices, uncertain = observed.discover(netlist_path, config, literal_gnd)
    except (OSError, ValueError, RecursionError):
        return _empty_block(config, "netlist_unreadable")
    pairs = dict.fromkeys(
        _node_pair(device, first, second)
        for device in devices
        for _, first, second in PAIRS
    )
    waveforms = observed.read_waveforms(
        os.path.join(corner_dir, _RAW_NAME), list(pairs)
    )
    # Only a device matched to a simulated instance is held to a rating.
    matched, unmatched = (
        ([], [])
        if listing is None
        else observed.match_instances(devices, listing, uncertain)
    )
    graded = [_grade_device(device, config, waveforms) for device in matched]
    seen = {entry["status"] for device in graded for entry in device["pairs"].values()}
    conditions = (
        ("no_data", waveforms.stop is None),
        ("late_start", waveforms.start is not None and waveforms.start > 0),
        ("truncated_window", _truncated(waveforms, analysis_args)),
        ("listing_unavailable", listing is None),
        ("no_mos_devices", not devices),
        ("unresolved_devices", bool(unmatched)),
        ("unavailable_waveform", "unavailable" in seen),
        ("unrated_pairs", any(_has_unrated(device, config) for device in matched)),
    )
    if waveforms.stop is not None and listing is not None:
        for name in (_RAW_NAME, _LISTING_NAME):
            discard_rawfile(os.path.join(corner_dir, name))
    return {
        # The ratings the corner was held to: a shard merge compares them.
        "limits": config,
        "status": "incomplete",
        "simulation_status": None,
        "window": None
        if waveforms.stop is None
        else {"from": waveforms.start, "to": waveforms.stop},
        "devices": graded,
        "unresolved": unmatched,
        "reasons": [reason for reason, holds in conditions if holds],
    }


# --------------------------------------------------------------------------- #
# Corner status, diagnostics, coverage
# --------------------------------------------------------------------------- #


def _exceeded_message(block: dict[str, Any]) -> str:
    over = [
        (entry["margin_v"], device["instance"], pair, entry)
        for device in block["devices"]
        for pair, entry in device["pairs"].items()
        if entry["status"] == "exceeds"
    ]
    _, instance, pair, worst = min(over, key=lambda item: item[0])
    return (
        f"terminal-voltage rating exceeded on {len(over)} device pair(s); worst: "
        f"{instance} {pair} {worst['peak_v']:.6g} V > {worst['limit_v']:.6g} V "
        f"at t={worst['peak_time_s']:.6g} s"
    )


def attach(corner: dict[str, Any], block: dict[str, Any] | None) -> None:
    """Put ``block`` on ``corner`` and let it escalate the corner's status:
    an exceeded rating to at least ``fail``, an incomplete check to at least
    ``inconclusive``. A no-op when the check is off (``block`` is ``None``).

    A block is ``fail`` whenever any pair exceeds; otherwise it is
    ``incomplete`` while any reason stands, and ``pass`` only with none."""
    if block is None:
        return
    status = corner["status"]
    reasons = [reason for reason in block["reasons"] if reason != UNTRUSTED_REASON]
    if status in ("error", "inconclusive"):
        reasons.append(UNTRUSTED_REASON)
    exceeded = any(device["status"] == "fail" for device in block["devices"])
    verdict = "incomplete" if reasons else "pass"
    block.update(
        status="fail" if exceeded else verdict,
        simulation_status=status,
        reasons=reasons,
    )
    corner[CHECK_KEY] = block
    target = {"fail": "fail", "incomplete": "inconclusive"}.get(block["status"])
    if target is not None and _RANK[target] > _RANK[status]:
        corner["status"] = target
    if exceeded:
        corner["diagnostics"].append(
            {
                "severity": "warning",
                "code": EXCEEDED_CODE,
                "message": _exceeded_message(block),
            }
        )
    if reasons:
        corner["diagnostics"].append(
            {
                "severity": "warning",
                "code": INCOMPLETE_CODE,
                "message": (
                    "terminal-voltage check is incomplete "
                    f"({', '.join(reasons)}); see this corner's terminal_voltage"
                ),
            }
        )


def reapply(corner: dict[str, Any]) -> None:
    """Re-attach an archived corner's block after its grade was recomputed."""
    block = corner.get(CHECK_KEY)
    if block is None:
        return
    corner["diagnostics"] = [
        d for d in corner["diagnostics"] if d.get("code") not in DIAGNOSTIC_CODES
    ]
    attach(corner, block)


def finalize(corners: list[dict[str, Any]], config: Config | None) -> None:
    """Give every corner of an enabled run a result: one that never ran, or
    came from a worker without this check, reads ``incomplete``."""
    if config is None:
        return
    for corner in corners:
        if CHECK_KEY not in corner:
            attach(corner, _empty_block(config, "no_data"))


def declared_ratings(report: dict[str, Any]) -> list[str]:
    """The distinct rating tables behind a report's corners (``null``: the
    check was off), for the shard merge's consistency refusal."""
    return sorted(
        {
            json.dumps((c.get(CHECK_KEY) or {}).get("limits"), sort_keys=True)
            for c in report["corners"]
        }
    )


def raised_by_check(corner: dict[str, Any]) -> bool:
    """Whether ``corner`` is ``inconclusive`` only because of this check, so
    its measurements remain as trustworthy as before."""
    block = corner.get(CHECK_KEY)
    return (
        block is not None
        and corner.get("status") == "inconclusive"
        and block.get("simulation_status") in ("pass", "fail")
    )


def coverage(
    corners: list[dict[str, Any]],
    checked: list[str],
    skipped: list[dict[str, str]],
) -> None:
    """One coverage row per checked corner: ``checked`` when every pair was
    evaluated against a rating, else ``skipped``. A skipped corner that still
    evaluated some ratings also gets a ``checked`` row ending ``/rated_pairs``,
    so a real verdict never reads as nothing checked."""
    for index, corner in enumerate(corners):
        block = corner.get(CHECK_KEY)
        if block is None:
            continue
        row = work_id("corner", index, corner["corner_id"]) + "/terminal_voltage"
        if not set(block["reasons"]) - {UNTRUSTED_REASON}:
            checked.append(row)
            continue
        skipped.append({"id": row, "reason": INCOMPLETE_CODE})
        if any(
            entry["status"] in ("pass", "exceeds")
            for device in block["devices"]
            for entry in device["pairs"].values()
        ):
            checked.append(row + "/rated_pairs")
