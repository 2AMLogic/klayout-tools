"""``klt sim-replay``: grade seed replay between two ``klt sim`` reports (#11154).

A Monte Carlo campaign sometimes has to prove that two runs with the same
seed list agree sample by sample. This reads the two saved reports, pairs
their samples by ``corner_id``, requires the three seeds of every pair to be
equal, and compares each selected measurement against a caller-declared
absolute tolerance. It runs no simulation.

The rules are fail-closed. A sample list that differs or is incomplete is an
error (:class:`SimReplayError`), never a comparison of the overlapping part,
and a pair that cannot be compared (no value, or an ``error``/``inconclusive``
corner or measurement) keeps the report from grading ``pass``. Equal seeds
are also not equal draws under different ngspice init settings (issue
#11959): settings known to differ are an error, and settings a report does
not record are ``unknown`` in the payload, never a confirmed match. See
``docs/cli/sim-replay.md``.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import env_provenance, env_provenance_repo, sim_replay_init
from ._jsongz import GZIP_MAGIC, READ_ERRORS
from ._jsonnum import is_finite_number, is_int, is_number

SCHEMA_VERSION = 1

STATUS_PASS = "pass"
STATUS_FAIL = "fail"
STATUS_INCONCLUSIVE = "inconclusive"

INIT_MATCH = "match"
INIT_UNKNOWN = "unknown"

#: ``error.code`` of the refusal to pair samples that drew under different
#: ngspice init settings.
INIT_SETTINGS_DIFFER = "init_settings_differ"

#: The per-sample seeds a pair must agree on (``corners[].monte_carlo``).
SEED_KEYS = ("seed", "process_seed", "mismatch_seed")

#: Corner and measurement statuses whose value is evidence. A measurement
#: ``fail`` missed its ``limits`` but still carries a real value. Anything
#: else (``error``, ``inconclusive``, ``absent``, ``not_reached``, or a status
#: this build does not know) is not compared.
_GRADED_STATUSES = ("pass", "fail")

#: ``measurements[]`` rollup keys marking a figure computed over the whole
#: grid (``derive``, ``probit_sigma``), which no single sample carries.
_GRID_ONLY_KEYS = ("derive", "statistic")

#: What reading, decompressing and parsing one report can raise.
_LOAD_ERRORS: tuple[type[Exception], ...] = (*READ_ERRORS, ValueError, RecursionError)


class SimReplayError(Exception):
    """The two reports could not be compared; ``code`` is the refusal's
    ``error.code``, ``None`` for the errors that predate codes."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class _Report:
    """One validated input report."""

    label: str
    content_hash: str
    #: Sampled ``corners[]`` entries by ``corner_id``, in report order.
    samples: dict[str, dict[str, Any]]
    #: Each sample's ``measurements[]`` entries by name.
    entries: dict[str, dict[str, dict[str, Any]]]
    #: Names of the measurements this report samples, in report order.
    names: list[str]
    #: Names that only exist as a grid-wide figure.
    grid_only: set[str]
    #: The ngspice init settings the report records.
    init: sim_replay_init.InitSettings


def _read_json(path: str, who: str) -> tuple[dict[str, Any], str]:
    """``(document, content_hash)`` of one report, plain or gzipped.

    The bytes are read once, so the hash describes exactly what was compared.
    """
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
        data = gzip.decompress(raw) if raw.startswith(GZIP_MAGIC) else raw
        doc = json.loads(data)
    except FileNotFoundError:
        raise SimReplayError(f"{who} not found: {path}") from None
    except _LOAD_ERRORS as exc:
        raise SimReplayError(f"{who} is not readable JSON ({path}): {exc}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("corners"), list):
        raise SimReplayError(
            f"{who} is not a `klt sim --format json` report (no corners[] list): {path}"
        )
    return doc, "sha256:" + hashlib.sha256(raw).hexdigest()


def _check_sample(corner: dict[str, Any], who: str) -> None:
    """Require one sampled corner to carry what pairing relies on."""
    corner_id = corner["corner_id"]
    sample = corner.get("monte_carlo")
    if not isinstance(sample, dict):
        raise SimReplayError(
            f"{who}: corner '{corner_id}' has no monte_carlo record, but other "
            "corners of the report do"
        )
    index = sample.get("sample_index")
    if not is_int(index) or index < 0 or not corner_id.endswith(f"/mc{index}"):
        raise SimReplayError(
            f"{who}: corner '{corner_id}' monte_carlo.sample_index ({index!r}) "
            "does not match its corner_id"
        )
    for key in SEED_KEYS:
        if not is_int(sample.get(key)):
            raise SimReplayError(
                f"{who}: incomplete seed list: sample '{corner_id}' has no "
                f"integer monte_carlo.{key}"
            )
    if not isinstance(corner.get("status"), str):
        raise SimReplayError(f"{who}: sample '{corner_id}' has no status")


def _sampled_corners(doc: dict[str, Any], who: str) -> dict[str, dict[str, Any]]:
    """The report's Monte Carlo samples by ``corner_id``."""
    corners = doc["corners"]
    if not all(
        isinstance(c, dict) and isinstance(c.get("corner_id"), str) for c in corners
    ):
        raise SimReplayError(f"{who}: every corners[] entry needs a string corner_id")
    if doc.get("corner_count") != len(corners):
        raise SimReplayError(
            f"{who}: corner_count is {doc.get('corner_count')!r} but corners[] "
            f"holds {len(corners)} -- the report is incomplete"
        )
    if not any(c.get("monte_carlo") is not None for c in corners):
        raise SimReplayError(
            f"{who} has no Monte Carlo corners (corners[].monte_carlo): "
            "sim-replay compares two Monte Carlo reports"
        )
    samples: dict[str, dict[str, Any]] = {}
    for corner in corners:
        _check_sample(corner, who)
        if corner["corner_id"] in samples:
            raise SimReplayError(
                f"{who}: corner_id '{corner['corner_id']}' appears twice"
            )
        samples[corner["corner_id"]] = corner
    return samples


def _check_complete(
    doc: dict[str, Any], samples: dict[str, dict[str, Any]], who: str
) -> None:
    """Every originating corner must hold samples ``0..n-1``.

    Two reports truncated the same way pair cleanly with each other, so the
    requested draw count is checked against each report on its own.
    """
    environment = doc.get("environment")
    echo = environment.get("monte_carlo") if isinstance(environment, dict) else None
    n = echo.get("n") if isinstance(echo, dict) else None
    if not is_int(n) or n < 1:
        raise SimReplayError(
            f"{who} does not record environment.monte_carlo.n, so the "
            "completeness of its sample list cannot be checked"
        )
    drawn: dict[str, set[int]] = {}
    for corner_id, corner in samples.items():
        index = corner["monte_carlo"]["sample_index"]
        base = corner_id.removesuffix(f"/mc{index}")
        drawn.setdefault(base, set()).add(index)
    for base, indices in drawn.items():
        missing = next((i for i in range(n) if i not in indices), None)
        if missing is not None:
            raise SimReplayError(
                f"{who}: incomplete seed list: sample '{base}/mc{missing}' is "
                f"missing (environment.monte_carlo.n is {n})"
            )
        if len(indices) > n:
            raise SimReplayError(
                f"{who}: corner '{base}' holds sample index {max(indices)}, "
                f"beyond environment.monte_carlo.n = {n}"
            )


def _measurement_entries(corner: dict[str, Any], who: str) -> dict[str, dict[str, Any]]:
    """One sample's ``measurements[]`` entries by name."""
    where = f"{who}: sample '{corner['corner_id']}'"
    raw = corner.get("measurements")
    if not isinstance(raw, list):
        raise SimReplayError(f"{where} has no measurements[] list")
    entries: dict[str, dict[str, Any]] = {}
    for entry in raw:
        if not (
            isinstance(entry, dict)
            and isinstance(entry.get("name"), str)
            and isinstance(entry.get("status"), str)
        ):
            raise SimReplayError(f"{where}: a measurement lacks a name or status")
        name = entry["name"]
        if name in entries:
            raise SimReplayError(f"{where} reports measurement '{name}' twice")
        value = entry.get("value")
        if value is not None and not is_number(value):
            raise SimReplayError(
                f"{where}: measurement '{name}' value is not a number: {value!r}"
            )
        entries[name] = entry
    return entries


def _measurement_names(
    doc: dict[str, Any],
    entries: dict[str, dict[str, dict[str, Any]]],
    who: str,
) -> tuple[list[str], set[str]]:
    """``(sampled names, grid-only names)`` from the rollup and the samples.

    The rollup is read too, so that a measurement no sample managed to report
    still counts as declared (and grades ``inconclusive``).
    """
    rollup = doc.get("measurements")
    if not isinstance(rollup, list) or not all(
        isinstance(e, dict) and isinstance(e.get("name"), str) for e in rollup
    ):
        raise SimReplayError(f"{who} has no measurements[] rollup of named entries")
    per_sample = dict.fromkeys(name for names in entries.values() for name in names)
    grid_only = {
        e["name"]
        for e in rollup
        if e["name"] not in per_sample and any(key in e for key in _GRID_ONLY_KEYS)
    }
    declared = [e["name"] for e in rollup if e["name"] not in grid_only]
    return list(dict.fromkeys([*declared, *per_sample])), grid_only


def _load_report(path: str, label: str) -> _Report:
    who = f"report {label.upper()}"
    doc, content_hash = _read_json(path, who)
    samples = _sampled_corners(doc, who)
    _check_complete(doc, samples, who)
    entries = {
        corner_id: _measurement_entries(corner, who)
        for corner_id, corner in samples.items()
    }
    names, grid_only = _measurement_names(doc, entries, who)
    init = sim_replay_init.settings(doc)
    return _Report(label, content_hash, samples, entries, names, grid_only, init)


def _check_init_settings(a: _Report, b: _Report) -> dict[str, str]:
    """The ``init_settings`` payload (issue #11959).

    ``match`` only when both reports record their settings, they agree and
    the records alone fix them; otherwise ``unknown``. Settings known to
    differ refuse the replay.
    """
    reports = {report.label: report.init.kind for report in (a, b)}
    x, y = a.init.identity, b.init.identity
    if x is None or y is None or type(x) is not type(y):
        return {"status": INIT_UNKNOWN, **reports}
    if sim_replay_init.agree(a.init, b.init):
        fixed = a.init.self_contained and b.init.self_contained
        return {"status": INIT_MATCH if fixed else INIT_UNKNOWN, **reports}
    raise SimReplayError(
        sim_replay_init.difference(a.init, b.init), code=INIT_SETTINGS_DIFFER
    )


def _check_pairing(a: _Report, b: _Report) -> None:
    """Both reports must draw the same samples with the same seeds."""
    for held, lacking in ((a, b), (b, a)):
        for corner_id in held.samples:
            if corner_id not in lacking.samples:
                raise SimReplayError(
                    f"different seed list: sample '{corner_id}' is in report "
                    f"{held.label.upper()} but not in report {lacking.label.upper()}"
                )
    for corner_id, corner in a.samples.items():
        for key in SEED_KEYS:
            value_a = corner["monte_carlo"][key]
            value_b = b.samples[corner_id]["monte_carlo"][key]
            if value_a != value_b:
                raise SimReplayError(
                    f"different seed list: sample '{corner_id}' monte_carlo.{key} "
                    f"is {value_a} in report A and {value_b} in report B"
                )


def _select(a: _Report, b: _Report, requested: Sequence[str] | None) -> list[str]:
    """The measurement names to grade; every one must be in both reports."""
    if requested is None:
        names = list(dict.fromkeys([*a.names, *b.names]))
    else:
        names = list(dict.fromkeys(requested))
    for name in names:
        if name in a.grid_only or name in b.grid_only:
            raise SimReplayError(
                f"measurement '{name}' is a figure computed over the whole grid: "
                "it has no per-sample value to replay"
            )
        for report in (a, b):
            if name not in report.names:
                raise SimReplayError(
                    f"measurement '{name}' is missing from report "
                    f"{report.label.upper()} (it has: "
                    f"{', '.join(report.names) or 'none'})"
                )
    return names


def _tolerances(
    names: list[str],
    tolerance: float | None,
    overrides: Mapping[str, float],
) -> dict[str, float]:
    """The declared absolute tolerance of every selected measurement."""
    declared = list(overrides.values())
    if tolerance is not None:
        declared.append(tolerance)
    for value in declared:
        if not is_finite_number(value) or value < 0:
            raise SimReplayError(
                f"a tolerance must be a finite number >= 0 (got {value!r})"
            )
    unused = [name for name in overrides if name not in names]
    if unused:
        raise SimReplayError(
            f"a per-measurement tolerance names '{unused[0]}', which is not a "
            "selected measurement"
        )
    out: dict[str, float] = {}
    for name in names:
        chosen = overrides[name] if name in overrides else tolerance
        if chosen is None:
            raise SimReplayError(
                f"no tolerance declared for measurement '{name}': give "
                f"--tolerance or --measurement-tolerance {name}=X "
                "(0 means exact equality)"
            )
        out[name] = chosen
    return out


def _unavailable_reason(report: _Report, corner_id: str, name: str) -> str | None:
    """Why this side of a pair cannot be compared, or ``None`` when it can.

    Status is screened at both levels: ``options.fail_on_diagnostic`` marks a
    corner ``inconclusive`` while its measurements still read ``pass``.
    """
    side = f"in report {report.label.upper()}"
    status = report.samples[corner_id]["status"]
    if status not in _GRADED_STATUSES:
        return f"corner status '{status}' {side}"
    entry = report.entries[corner_id].get(name)
    if entry is None:
        return f"not reported by this sample {side}"
    if entry["status"] not in _GRADED_STATUSES:
        return f"measurement status '{entry['status']}' {side}"
    if not is_finite_number(entry.get("value")):
        return f"no finite value {side}"
    return None


def _finite_or_none(value: Any) -> float | None:
    """``value`` when it can be written as JSON, else ``None``."""
    return value if is_finite_number(value) else None


def _status(differences: int, not_compared: int, compared: int) -> str:
    """A difference is ``fail``; any gap, or nothing compared, is not ``pass``."""
    if differences:
        return STATUS_FAIL
    if not_compared or not compared:
        return STATUS_INCONCLUSIVE
    return STATUS_PASS


def _grade_measurement(
    a: _Report, b: _Report, name: str, tolerance: float
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """``(summary row, differences, not compared)`` for one measurement."""
    differences: list[dict[str, Any]] = []
    not_compared: list[dict[str, Any]] = []
    compared = 0
    largest: float | None = None
    for corner_id, corner in a.samples.items():
        values: list[Any] = [
            report.entries[corner_id].get(name, {}).get("value") for report in (a, b)
        ]
        value_a, value_b = values
        pair = {
            "measurement": name,
            "corner_id": corner_id,
            "sample_index": corner["monte_carlo"]["sample_index"],
            "value_a": _finite_or_none(value_a),
            "value_b": _finite_or_none(value_b),
        }
        reasons = [
            reason
            for report in (a, b)
            if (reason := _unavailable_reason(report, corner_id, name)) is not None
        ]
        if reasons:
            not_compared.append({**pair, "reason": "; ".join(reasons)})
            continue
        compared += 1
        # Both values are finite, but their difference can still overflow.
        delta = abs(value_a - value_b)
        largest = delta if largest is None else max(largest, delta)
        if delta > tolerance:
            differences.append(
                {
                    **pair,
                    "abs_difference": delta if delta != math.inf else None,
                    "tolerance": tolerance,
                }
            )
    row = {
        "name": name,
        "status": _status(len(differences), len(not_compared), compared),
        "tolerance": tolerance,
        "compared_count": compared,
        "difference_count": len(differences),
        "not_compared_count": len(not_compared),
        "max_abs_difference": _finite_or_none(largest),
    }
    return row, differences, not_compared


def compare_replay(
    path_a: str,
    path_b: str,
    *,
    tolerance: float | None = None,
    measurement_tolerances: Mapping[str, float] | None = None,
    measurements: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Grade whether report B replays report A sample by sample.

    ``tolerance`` is the run-wide absolute tolerance (``0`` is exact
    equality), ``measurement_tolerances`` overrides it by name, and
    ``measurements`` restricts the selection (default: every sampled
    measurement either report names). Returns ``klt sim-replay``'s JSON
    payload; raises :class:`SimReplayError` when the two reports cannot be
    compared. Never writes to either input.
    """
    a = _load_report(path_a, "a")
    b = _load_report(path_b, "b")
    _check_pairing(a, b)
    init_settings = _check_init_settings(a, b)
    names = _select(a, b, measurements)
    tolerances = _tolerances(names, tolerance, measurement_tolerances or {})

    rows: list[dict[str, Any]] = []
    differences: list[dict[str, Any]] = []
    not_compared: list[dict[str, Any]] = []
    for name in names:
        row, differing, gaps = _grade_measurement(a, b, name, tolerances[name])
        rows.append(row)
        differences.extend(differing)
        not_compared.extend(gaps)
    compared = sum(row["compared_count"] for row in rows)

    # One root for both echoes: the checkout holding report A.
    root = env_provenance_repo.checkout_root_for(path_a)
    return {
        "schema_version": SCHEMA_VERSION,
        "status": _status(len(differences), len(not_compared), compared),
        "reports": {
            report.label: {
                "path": env_provenance.repo_relative_path(path, repo_root=root),
                "content_hash": report.content_hash,
            }
            for report, path in ((a, path_a), (b, path_b))
        },
        "sample_count": len(a.samples),
        "compared_count": compared,
        "difference_count": len(differences),
        "not_compared_count": len(not_compared),
        "init_settings": init_settings,
        "measurements": rows,
        "differences": differences,
        "not_compared": not_compared,
    }
