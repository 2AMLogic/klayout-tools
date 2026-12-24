"""Statistical yield analysis (``klt yield``, issue #816, Phase 1a of the
statistical/yield epic #710).

Turns a Monte Carlo **sample set** plus **spec limits** into a yield estimate
that always carries its confidence interval, its Cpk/sigma-to-spec, and a
sample-size verdict. The tool never emits a bare point estimate: a request
that could only produce one (a single sample, a confidence level of 0 or 1, a
measurement with no limits) is an **error**, not a warning.

Pure library: :func:`run_yield` returns plain Python data (a
JSON-serialisable ``dict``) and never prints -- serialisation and
human-readable formatting live in ``cli/yield_cmd.py``, matching every other
``klt`` verb.

The Rust/Python split mirrors ``mom.py``: everything
statistical (distribution fit, the exact and parametric estimators, their
confidence intervals, Cp/Cpk, the sample-size verdict) runs in the
``klt_yield_native`` extension (``native/yield/``, this repo's third Rust
component). This module's job is only to read the input document -- either a
`klt sim` Monte Carlo report or a plain sample-set document -- into the JSON
request that extension expects, and to hand its response back out as the
command's payload.

**No new intermediate format.** A `klt sim` MC report (``docs/cli/sim.md``'s
"Monte Carlo sampling") is consumed directly: the per-sample values come from
``corners[]`` entries carrying a non-null ``monte_carlo`` block, and the spec
limits from the report's own ``measurements[].limits``. That is the record
format the canary blocks' MC harnesses already produce, so `klt yield` runs
against real canary output with nothing in between.

See ``docs/cli/yield.md`` for the full input/output schema.

This module is the public entry point of the ``yield`` group and remains the
import path every CLI adapter, sibling and test uses (issue #8724). The
measurement readers live in :mod:`klayout_tools.yield_readers`, ``klt
yield-samples`` (:func:`derive_sample_set`, issue #2563) in
:mod:`klayout_tools.yield_samples`, ``klt yield-csv``
(:func:`derive_sample_set_from_csv`, issue #2931) in
:mod:`klayout_tools.yield_csv_control`, the count-entry readers (issue
#9989) in :mod:`klayout_tools.yield_counts`, and the shared vocabulary
(:class:`YieldError`, :data:`SAMPLE_SET_SCHEMA_VERSION`,
:data:`_SIM_INCONCLUSIVE_STATUS`) in the leaf :mod:`klayout_tools.yield_base`;
every moved name is re-exported here under its existing name. ``klt
yield-samples`` reads both of its inputs through
:func:`_measurements_from_sim_report` -- the same sim-report reader ``klt
yield`` uses -- so the draw-screening rules are never duplicated.
"""

from __future__ import annotations

import gzip
import json
import os
from typing import Any

from ._digest import content_hash_bytes
from ._jsongz import GZIP_MAGIC, READ_ERRORS
from ._jsonnum import (  # noqa: F401 -- re-exports for existing Python callers
    is_finite_number,
    is_int,
    is_number,
)
from ._native import load_native_extension, native_provenance
from .yield_base import (
    _SIM_INCONCLUSIVE_STATUS as _SIM_INCONCLUSIVE_STATUS,
)
from .yield_base import (
    SAMPLE_SET_SCHEMA_VERSION as SAMPLE_SET_SCHEMA_VERSION,
)
from .yield_base import YieldError
from .yield_counts import (  # noqa: F401 -- re-exports for existing Python callers
    _count_control_from,
    _criterion_from,
    _operating_point_from,
    _seed_from,
    _stop_from,
)
from .yield_csv_control import (  # noqa: F401 -- re-exports for existing Python callers
    _csv_reader,
    _csv_row_group,
    _csv_row_sample,
    _read_csv_bytes,
    draw_csv_rows,
)
from .yield_csv_control import (
    derive_sample_set_from_csv as derive_sample_set_from_csv,
)
from .yield_provenance import (  # noqa: F401 -- re-exports for existing Python callers
    _attach_spec_rows,
    _provenance_from,
    _request_without_spec_rows,
    _spec_row_from,
    _spec_rows_for,
    nominal_provenance,
    spec_rows_from_limits,
)
from .yield_readers import (  # noqa: F401 -- re-exports for existing Python callers
    _apply_qualification_defaults,
    _count_from,
    _draw_from_mc_corners,
    _is_distrusted,
    _limits_from,
    _measurements_from_sample_set,
    _negative_control_from,
    _not_applicable_control_from,
    _read_qualification_keys,
)
from .yield_readers import (
    _measurements_from_sim_report as _measurements_from_sim_report,
)
from .yield_samples import (  # noqa: F401 -- re-exports for existing Python callers
    _derived_entry,
    _draw_count,
    _index_by_name,
    _load_sim_report_bytes,
    _matched_pair,
    _selected_names,
    _sim_report_entries,
    _unique_match,
)
from .yield_samples import derive_sample_set as derive_sample_set
from .yield_sampling_fields import (  # noqa: F401 -- re-exports for existing Python callers
    _analytic_cross_check_from,
    _sampling_from,
)

#: Mirrors ``native/yield/src/contract.rs``'s ``SCHEMA_VERSION`` -- kept in
#: sync manually, the same convention ``mom.py`` uses for the constants it
#: shares with its own crate.
SCHEMA_VERSION = 1

#: Mirrors ``native/yield/src/contract.rs``'s defaults. Repeated here so the
#: CLI can report the effective value even when the request omits it.
DEFAULT_CONFIDENCE = 0.95
DEFAULT_TARGET_CI_HALFWIDTH = 0.01
ABSOLUTE_MIN_SAMPLES = 2


def _load_native() -> Any:
    return load_native_extension(
        "klt_yield_native",
        YieldError,
        "native/yield/",
        "uv sync --group yield",
        docs_link="docs/cli/yield.md#building-the-native-extension",
        extra="yield",
    )


def _load_json_with_digest(path: str, what: str) -> tuple[Any, str]:
    """``(document, digest)``: an input read **once**, so its ``sha256:``
    digest is over the exact bytes parsed -- the file as stored, a gzip input
    hashed compressed, the bytes ``klt yield --check`` re-hashes (issue
    #10807)."""
    if not os.path.exists(path):
        raise YieldError(f"{what} file not found: {path}")
    if os.path.isdir(path):
        raise YieldError(f"not a file: {path}")
    try:
        with open(path, "rb") as f:
            raw = f.read()
        text = gzip.decompress(raw) if raw[:2] == GZIP_MAGIC else raw
        return json.loads(text.decode("utf-8")), content_hash_bytes(raw)
    except READ_ERRORS + (json.JSONDecodeError,) as exc:
        raise YieldError(f"could not read {what} '{path}': {exc}") from exc


def _load_json(path: str, what: str) -> Any:
    return _load_json_with_digest(path, what)[0]


# --------------------------------------------------------------------------- #
# Input documents
# --------------------------------------------------------------------------- #


def _source_netlist(raw: Any) -> str | None:
    """Extract the plain netlist path a `klt sim` report names, as a string.

    `klt sim`'s own ``netlist`` field changed shape in its ``schema_version``
    2 (issue #1261): a raw path string became a ``{"path", "scope"}`` object
    so an absolute path outside the invocation's repo is never echoed. `klt
    yield` echoes that field into its own ``source.netlist``, whose
    documented contract is a **string** (see ``docs/cli/yield.md``) -- so
    unwrap the object here rather than letting the upstream shape change
    ripple, unannounced, through a second command's contract:

    - schema-v2 sim report -> the resolved repo-relative path string, or
      ``None`` when the netlist lives outside the repo (``scope`` is
      ``external``/``absent``, whose ``path`` is ``null`` by construction).
    - schema-v1 sim report (or any hand-written sample document) -> the raw
      string, unchanged.
    - anything else (missing field, unexpected type) -> ``None``, matching
      the "no netlist recorded" case the sample-set branch already emits.
    """
    if isinstance(raw, dict):
        path = raw.get("path")
        return path if isinstance(path, str) else None
    return raw if isinstance(raw, str) else None


def _read_samples(path: str) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Return ``(kind, measurements, source_info)`` for the input document."""
    return _samples_from_doc(_load_json(path, "samples"), path)


def _samples_from_doc(
    doc: Any, path: str
) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """The same, over an already-parsed ``doc``: what :func:`run_yield`
    calls, so the document parsed is the one it hashed."""
    if not isinstance(doc, dict):
        raise YieldError(f"samples '{path}' must be a JSON object")

    if isinstance(doc.get("corners"), list):
        measurements = _measurements_from_sim_report(doc)
        environment = doc.get("environment")
        mc = environment.get("monte_carlo") if isinstance(environment, dict) else None
        source = {
            "kind": "sim-report",
            "netlist": _source_netlist(doc.get("netlist")),
            "monte_carlo": mc,
            "provenance": _provenance_from(doc.get("provenance"), "sim report"),
        }
        return "sim-report", measurements, source

    if isinstance(doc.get("measurements"), list):
        measurements = _measurements_from_sample_set(doc)
        return (
            "sample-set",
            measurements,
            {
                "kind": "sample-set",
                "netlist": None,
                "monte_carlo": None,
                "provenance": _provenance_from(doc.get("provenance"), "sample set"),
            },
        )

    raise YieldError(
        f"samples '{path}' is neither a `klt sim` report (no 'corners' array) nor "
        "a sample-set document (no 'measurements' array) -- see docs/cli/yield.md"
    )


def _read_spec(
    path: str,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any], dict[str, str]]:
    """Read a spec-limits file into ``(limits, run_defaults, spec_rows)``."""
    return _spec_from_doc(_load_json(path, "limits"), path)


def _spec_from_doc(
    doc: Any, path: str
) -> tuple[dict[str, dict[str, Any]], dict[str, Any], dict[str, str]]:
    """:func:`_read_spec` over an already-parsed ``doc``, as
    :func:`_samples_from_doc` is to :func:`_read_samples`."""
    if not isinstance(doc, dict):
        raise YieldError(f"limits '{path}' must be a JSON object")

    defaults: dict[str, Any] = {}
    for key in ("confidence", "target_ci_halfwidth", "min_samples", "target_yield"):
        if doc.get(key) is not None:
            defaults[key] = doc[key]
    _read_qualification_keys(doc, defaults, f"limits '{path}': ")

    raw = doc.get("measurements")
    if raw is None:
        raise YieldError(
            f"limits '{path}' has no 'measurements' object -- see docs/cli/yield.md's "
            "'Spec-limits file' section"
        )
    if not isinstance(raw, dict):
        raise YieldError(
            f"limits '{path}': 'measurements' must be an object keyed by "
            "measurement name"
        )
    limits = {
        name: _limits_from(value, name, f"limits '{path}'")
        for name, value in raw.items()
    }
    spec_rows = spec_rows_from_limits(raw, f"limits '{path}'")
    return limits, defaults, spec_rows


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #


def _strip_not_applicable(
    entry: dict[str, Any], not_applicable: dict[str, str]
) -> dict[str, Any]:
    """Record and drop a ``not_applicable`` negative control (issue #4523) so
    the native core never sees it; other entries pass through unchanged."""
    control = entry.get("negative_control")
    if control is not None and control.get("not_applicable"):
        not_applicable[entry["name"]] = control["reason"]
        return {**entry, "negative_control": None}
    return entry


def _patch_not_applicable(
    response: dict[str, Any], not_applicable: dict[str, str]
) -> None:
    """Write the declared ``not_applicable`` verdicts into the core response
    -- on a sample measurement or a count operating point alike."""
    for entry in (response.get("measurements") or []) + (
        response.get("operating_points") or []
    ):
        if entry.get("name") in not_applicable:
            entry["negative_control"] = {
                "verdict": "not_applicable",
                "reason": not_applicable[entry["name"]],
            }


def _prepare_request_measurements(
    selected: list[dict[str, Any]],
    spec_limits: dict[str, dict[str, Any]],
    spec_defaults: dict[str, Any],
    measurements: list[str] | None,
) -> tuple[list[dict[str, Any]], list[str], dict[str, str]]:
    """Build the native request's ``measurements`` list out of the selected
    entries, as ``(request_measurements, warnings, not_applicable)``.

    Per entry: a spec-limits file's limits win over the sample document's
    own (it is the caller's explicit statement of the spec being verified),
    then the run-level defaults fill the gaps. An entry left with no limit
    is skipped with a warning -- or an error, when it was named explicitly
    on the command line (``measurements``), since there is no yield to
    estimate without a limit to estimate it against. A ``not_applicable``
    negative control (issue #4523) is recorded into ``not_applicable`` and
    dropped from the entry, so the native core never sees it;
    :func:`_patch_not_applicable` writes the verdict back afterwards.
    """
    run_target_yield = spec_defaults.get("target_yield")
    warnings: list[str] = []
    request_measurements: list[dict[str, Any]] = []
    not_applicable: dict[str, str] = {}
    for entry in selected:
        name = entry["name"]
        limits = dict(entry["limits"])
        limits.update(spec_limits.get(name, {}))
        if run_target_yield is not None and "target_yield" not in limits:
            limits["target_yield"] = run_target_yield
        _apply_qualification_defaults(limits, spec_defaults)
        if limits.get("min") is None and limits.get("max") is None:
            if measurements is not None:
                raise YieldError(
                    f"measurement '{name}' was requested explicitly but declares no "
                    "spec limits -- there is no yield to estimate without a limit "
                    "to estimate it against; supply one via --limits"
                )
            warnings.append(
                f"measurement '{name}' declares no spec limits and was skipped; "
                "supply limits via --limits to include it"
            )
            continue
        entry = _strip_not_applicable(entry, not_applicable)
        request_measurements.append({**entry, "limits": limits})
    return request_measurements, warnings, not_applicable


def run_yield(
    samples_path: str,
    *,
    limits_path: str | None = None,
    confidence: float | None = None,
    target_ci_halfwidth: float | None = None,
    min_samples: int | None = None,
    measurements: list[str] | None = None,
) -> dict[str, Any]:
    """Estimate yield for every measurement in ``samples_path``.

    ``samples_path`` is either a `klt sim` Monte Carlo report or a plain
    sample-set document (auto-detected). ``limits_path`` optionally supplies
    or overrides the spec limits, plus run-level defaults. ``measurements``
    restricts the analysis to the named measurements -- an explicitly named
    measurement with no limits is an error rather than a silent skip.

    A sample-set entry that carries ``criteria`` instead of ``samples`` is a
    count entry (issue #9989): an operating point whose per-criterion binary
    counts are graded as given and reported under ``operating_points``. A
    criterion carries its own threshold, so ``limits_path`` never applies to
    one; ``measurements`` selects it by name like any other entry.

    Returns this command's JSON payload (see ``docs/cli/yield.md``) -- with
    the ``samples_sha256``/``limits_sha256`` digests ``klt yield --check``
    re-hashes (issue #10807); raises
    :class:`YieldError` for anything that makes the analysis unrunnable.
    """
    samples_doc, samples_sha256 = _load_json_with_digest(samples_path, "samples")
    kind, entries, source = _samples_from_doc(samples_doc, samples_path)

    spec_limits: dict[str, dict[str, Any]] = {}
    spec_defaults: dict[str, Any] = {}
    spec_rows: dict[str, str] = {}
    limits_sha256: str | None = None
    if limits_path is not None:
        limits_doc, limits_sha256 = _load_json_with_digest(limits_path, "limits")
        spec_limits, spec_defaults, spec_rows = _spec_from_doc(limits_doc, limits_path)

    by_name = {e["name"]: e for e in entries}
    if measurements is not None:
        missing = [n for n in measurements if n not in by_name]
        if missing:
            raise YieldError(
                f"no such measurement in {samples_path}: {', '.join(sorted(missing))} "
                f"(available: {', '.join(sorted(by_name)) or 'none'})"
            )
        selected = [by_name[n] for n in measurements]
    else:
        selected = entries

    # Issue #9989: a count entry (it carries `criteria`) is an operating
    # point whose counts are graded as given, so it bypasses the sample
    # entries' limit merging entirely -- each criterion carries its own
    # threshold, and `--limits` has nothing to merge into it.
    operating_points = [e for e in selected if "criteria" in e]
    selected = [e for e in selected if "criteria" not in e]

    request_measurements, warnings, not_applicable = _prepare_request_measurements(
        selected, spec_limits, spec_defaults, measurements
    )
    request_points = [
        _strip_not_applicable(p, not_applicable) for p in operating_points
    ]
    if not request_measurements and not request_points:
        raise YieldError(
            "no measurement has spec limits to estimate a yield against -- supply "
            "them via --limits (see docs/cli/yield.md)"
        )
    row_by_name = _spec_rows_for(request_measurements, spec_rows)

    request: dict[str, Any] = {
        "confidence": _resolve(
            confidence, spec_defaults.get("confidence"), DEFAULT_CONFIDENCE
        ),
        "target_ci_halfwidth": _resolve(
            target_ci_halfwidth,
            spec_defaults.get("target_ci_halfwidth"),
            DEFAULT_TARGET_CI_HALFWIDTH,
        ),
        "measurements": _request_without_spec_rows(request_measurements),
    }
    if request_points:
        request["operating_points"] = request_points
    resolved_min = _resolve(
        min_samples, spec_defaults.get("min_samples"), ABSOLUTE_MIN_SAMPLES
    )
    request["min_samples"] = int(resolved_min)

    native = _load_native()
    try:
        response_json = native.analyze_yield_json(json.dumps(request))
    except ValueError as exc:
        raise YieldError(str(exc)) from exc
    response = json.loads(response_json)
    _patch_not_applicable(response, not_applicable)

    payload: dict[str, Any] = {
        "samples": samples_path,
        "limits": limits_path,
        "samples_sha256": samples_sha256,
        "limits_sha256": limits_sha256,
        "source": {
            **source,
            "kind": kind,
            # A count criterion's denominator is the number of trials it was
            # graded on -- the count input's own notion of "samples analysed".
            "sample_count": sum(len(m["samples"]) for m in request_measurements)
            + sum(c["denominator"] for p in request_points for c in p["criteria"]),
            "native": native_provenance("klt_yield_native", "klt-yield-native"),
        },
    }
    payload.update(response)
    _attach_spec_rows(payload, row_by_name)
    # The native core owns the shape version; assert our mirror of it matches.
    if response.get("schema_version") != SCHEMA_VERSION:
        raise YieldError(
            "klt_yield_native reports schema_version "
            f"{response.get('schema_version')}, but this klt build expects "
            f"{SCHEMA_VERSION} -- rebuild the extension (`uv sync --group yield`)"
        )
    payload["schema_version"] = SCHEMA_VERSION
    payload["warnings"] = warnings + list(response.get("warnings") or [])
    return payload


def _resolve(explicit: Any, from_spec: Any, fallback: Any) -> Any:
    """CLI flag beats the spec file, which beats the documented default."""
    if explicit is not None:
        return explicit
    if from_spec is not None:
        return from_spec
    return fallback
