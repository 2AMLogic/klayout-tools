"""``klt place-and-route --check --rerun``'s diff canonicalization.

Extracted from ``place_and_route.py`` and extended by issue #5863: a
committed report is lint-clean, so a consumer has scrubbed its output paths
repo-relative or to `~/`/`$PDK_ROOT/...`-form (``env-provenance
lint-envelope`` requires exactly that), while the fresh side of a ``--rerun``
diff echoes absolute host paths -- every path field would drift
unconditionally, on the producing host included, and the mode could never
exit ``0`` against committed evidence. The fix compares path fields by *file
name* on both sides; ``provenance.pdk.source`` is excluded separately, as a
``_report_verify.VOLATILE_PROVENANCE_PATHS`` entry (shared with the
drc/lvs/extract/equiv/erc verbs that echo the same ``_pdk_block``).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from ._report_verify import load_committed_report, strip_keys, strip_path_patterns
from ._report_verify_exclude import LIST_ITEM
from .evidence_canonicalize import rerun_result_for
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_macro_echo import LIB_HASHES_KEY

#: Run-scoped bookkeeping keys dropped from *both* sides of a ``--rerun``
#: diff (issue #2224), via :func:`klayout_tools._report_verify.strip_keys`.
#:
#: ``engine_logs`` is the whole reason this exists: every entry is keyed by a
#: fresh ``uuid4`` ``invocation_id`` (``_openroad_engine.run_openroad``) and
#: its retained log ``directory``/``stdout_path``/``stderr_path``/
#: ``metadata_path`` are named after that id, so two identical runs never
#: agree on the block. The stage scripts' own ``script_sha256`` goes with it
#: -- the script embeds those same per-invocation paths. Unlike ``klt
#: synthesize``, the output artifacts (``def_path``/``gds_path``/
#: ``verilog_path``) are *not* dropped: this verb writes them to a fixed
#: ``.klt/place-and-route/`` directory, so they are stable across re-runs
#: from the same request and a change in one is real drift.
#:
#: ``odb_content_hash`` (issue #11872) is the byte identity of the database
#: *this* run wrote, for binding a later ``--eco`` input to it. No output
#: artifact is compared by content across runs, only by file name
#: (``odb_path`` below), so the digest is dropped too.
RERUN_BOOKKEEPING_KEYS: frozenset[str] = frozenset({"engine_logs", "odb_content_hash"})

#: Path-bearing keys of this verb's response -- reduced to their *file
#: names* on both sides of a ``--rerun`` diff (issue #5863). The directory
#: is host- and scrub-shape-specific; the file name is the identity (each
#: artifact lands in this request's fixed ``.klt/place-and-route/`` under a
#: name derived from the top module), so a renamed artifact -- or one going
#: ``null`` <-> path -- still drifts. Every name here is a filesystem path
#: *everywhere* in this verb's response, the precondition
#: :func:`normalize_path_fields`' recursion-by-key-name shares with
#: :func:`strip_keys`: the ``{path, scope}`` envelopes (``netlist``,
#: ``provenance.deck.path``, ``layer_map.path``,
#: ``macro_views.lef.path``/``.lib.path``/``timing_models[].lib.path``), the
#: artifacts
#: (``def_path``/``unrouted_def_path``/``gds_path``/``verilog_path``, at the
#: top level, under ``power.placed``, and inside every ``corner_runs[]``
#: entry), ``corner_runs[].output_dir``, ``macros[].lef`` (``macros[].lib``
#: maps corners to paths: :func:`_restore_macro_lib_maps`), and
#: ``spef_sta.spef_path``/``.sdf_path`` and each ``route_checkpoints[]``
#: entry's ``odb_path``/``drc_report_path`` (issue #11979). Message prose
#: that embeds a path
#: (``warnings[]``, ``power.placed.unavailable_reason``) is deliberately not
#: reduced: it is prose, not a path field, and re-scraping embedded paths
#: would re-implement the consumer's scrub -- the approach issue #5863
#: rejected.
RERUN_PATH_FIELD_KEYS: frozenset[str] = frozenset(
    {
        "netlist",
        "path",
        "def_path",
        "odb_path",
        "unrouted_def_path",
        "gds_path",
        "verilog_path",
        "output_dir",
        "lef",
        "lib",
        "spef_path",
        "sdf_path",
        "library_limit_report_path",
        "antenna_report_path",
        "drc_report_path",
    }
)


#: Run-scoped keys of the pin audit's ``pin_connectivity`` block (issue
#: #11743), dropped from both sides: wall time, the host's time limit and the
#: input file sizes. The verdict fields still drift, and a report committed
#: before these keys existed still compares clean.
RERUN_PIN_AUDIT_RUN_KEYS: tuple[str, ...] = ("elapsed_s", "time_limit_s", "workload")


def drop_pin_audit_run_keys(node: dict[str, Any]) -> None:
    """``node`` is a report, a corner run or a stage: each echoes the block."""
    completeness = (node.get("congestion") or {}).get("completeness") or {}
    audit = completeness.get("pin_connectivity")
    if isinstance(audit, dict):
        for key in RERUN_PIN_AUDIT_RUN_KEYS:
            audit.pop(key, None)


#: ``--backend batch``'s per-job values (issue #11718), dropped from both sides
#: of a ``--rerun`` diff: what names or times one job, where the fleet placed
#: it, and the submitting client's version (excluded as
#: ``provenance.klt_version`` is; ``runner_compatibility_warning`` is prose
#: restating it). The rest of the block stays compared, the runner's version
#: and compatibility verdict included. Named by path, not by key, so a
#: same-named field elsewhere in the report is still compared.
_BATCH_REMOTE_KEYS = (
    "job_id",
    "elapsed_seconds",
    "region",
    "instance_type",
    "lifecycle",
    "spot",
    "client_klt_version",
    "runner_compatibility_warning",
)

#: :data:`_BATCH_REMOTE_KEYS` under both block shapes (single-unit and
#: multi-corner ``fleet[]``), plus each corner's own ``job_id``.
RERUN_BATCH_PATHS: frozenset[tuple[str, ...]] = frozenset(
    (*block, key)
    for block in (
        ("environment", "remote"),
        ("environment", "remote", "fleet", LIST_ITEM),
    )
    for key in _BATCH_REMOTE_KEYS
) | {("corner_runs", LIST_ITEM, "job_id")}


def _basename_of_path(path: Any) -> Any:
    """One path string's final segment -- ``/`` and ``\\`` both split, so a
    committed value carrying Windows separators still compares."""
    if isinstance(path, str):
        return path.replace("\\", "/").rsplit("/", 1)[-1]
    return path


def _normalize_one_path_value(value: Any) -> Any:
    """The file-name view of one matched path-bearing value. ``None`` stays
    ``None`` (an artifact going missing, or appearing, stays a diff); a
    string reduces to its final segment; a ``{"path": ..., "scope": ...}``
    envelope keeps its other members verbatim and reduces its ``path``
    member the same way. Anything else passes through untouched, so an
    unanticipated shape fails loudly as drift rather than silently comparing
    reduced forms."""
    if isinstance(value, str):
        return _basename_of_path(value)
    if isinstance(value, dict):
        return {
            key: _normalize_one_path_value(item) if key == "path" else item
            for key, item in value.items()
        }
    return value


def normalize_path_fields(value: Any, keys: frozenset[str]) -> Any:
    """``value`` with every mapping entry whose key is in ``keys`` replaced
    by its *file name* view (:func:`_normalize_one_path_value`), recursively
    (issue #5863) -- the basename canonicalization a flow verb feeds
    ``_report_verify.build_rerun_result``'s ``committed_for_diff``/
    ``fresh_for_diff`` so a committed, path-scrubbed report still diffs
    against the raw fresh one. Returns a new structure; the input is not
    mutated.

    Recursion is by key *name*, like :func:`strip_keys`, deliberately: the
    same path-bearing key recurs at several nesting depths (``klt
    place-and-route`` echoes ``def_path`` at the top level, under
    ``power.placed``, and inside every ``corner_runs[]`` entry), so a
    path-keyed list would need re-registering every time one of those blocks
    gains a sibling. ``keys`` must therefore name fields that are filesystem
    paths *everywhere* in the verb's response -- a name that is
    verdict-bearing in some other position belongs on a
    ``strip_path_patterns`` list instead (see ``strip_keys``'s own docstring
    for the full trade).
    """
    if isinstance(value, dict):
        return {
            key: (
                _normalize_one_path_value(item)
                if key in keys
                else normalize_path_fields(item, keys)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [normalize_path_fields(item, keys) for item in value]
    return value


def _macro_entries(
    report: Mapping[str, Any],
) -> Iterator[tuple[tuple[str, ...], dict[str, Any]]]:
    """Every ``macros[]`` entry of ``report`` with its exact diff path: the
    report's own, and those of each ``corner_runs[]`` entry."""
    units: list[tuple[tuple[str, ...], Any]] = [((), report)]
    corners = report.get("corner_runs")
    if isinstance(corners, list):
        units.extend((("corner_runs", str(i)), run) for i, run in enumerate(corners))
    for prefix, unit in units:
        macros = unit.get("macros") if isinstance(unit, Mapping) else None
        if isinstance(macros, list):
            for index, macro in enumerate(macros):
                if isinstance(macro, dict):
                    yield (*prefix, "macros", str(index)), macro


def _restore_macro_lib_maps(
    comparison: dict[str, Any], report: Mapping[str, Any]
) -> None:
    """Put the per-corner maps of ``report``'s ``macros[]`` entries back into
    ``comparison``, in place: ``lib`` with each path reduced to its file name,
    the digests as they are (issue #12660). Their keys are corner names, which
    a request may spell like any report field, so the removals and reductions
    by key name that made ``comparison`` must not decide what is in them."""
    pairs = zip(_macro_entries(comparison), _macro_entries(report), strict=True)
    for (_path, macro), (_same_path, original) in pairs:
        lib, hashes = original.get("lib"), original.get(LIB_HASHES_KEY)
        if isinstance(lib, dict):
            macro["lib"] = {
                corner: _normalize_one_path_value(path) for corner, path in lib.items()
            }
        if isinstance(hashes, dict):
            macro[LIB_HASHES_KEY] = dict(hashes)


def unrecorded_macro_lib_hash_paths(
    committed: Mapping[str, Any],
) -> frozenset[tuple[str, ...]]:
    """The exact paths of the ``macros[]`` Liberty digests a ``committed``
    report written before issue #12660 does not carry -- the diff's
    ``extra_exclude``, so a fresh run that records them is not drift by
    itself. The Liberty file names are still compared."""
    return frozenset(
        (*path, LIB_HASHES_KEY)
        for path, macro in _macro_entries(committed)
        if LIB_HASHES_KEY not in macro
    )


def canonicalize_place_and_route_report_for_rerun_diff(
    report: dict[str, Any],
) -> dict[str, Any]:
    """``report`` with :data:`RERUN_BOOKKEEPING_KEYS` removed at every depth
    but the corner-keyed ``macros[]`` maps, :data:`RERUN_BATCH_PATHS` removed
    and every :data:`RERUN_PATH_FIELD_KEYS` value reduced to its file name
    (issue #5863) -- the comparison view ``rerun_place_and_route_report``
    diffs, never what it embeds as ``fresh``."""
    comparison = normalize_path_fields(
        strip_path_patterns(
            strip_keys(report, RERUN_BOOKKEEPING_KEYS), RERUN_BATCH_PATHS
        ),
        RERUN_PATH_FIELD_KEYS,
    )
    _restore_macro_lib_maps(comparison, report)
    corners = comparison.get("corner_runs")
    units = [comparison]
    if isinstance(corners, list):
        units.extend(corner for corner in corners if isinstance(corner, dict))
    for unit in units:
        environment = unit.get("environment")
        if isinstance(environment, dict):
            environment.pop("threads", None)
            if not environment:
                unit.pop("environment")
        stages = unit.get("stages")
        if isinstance(stages, list):
            for stage in stages:
                if isinstance(stage, dict):
                    stage.pop("threads", None)
                    drop_pin_audit_run_keys(stage)
        drop_pin_audit_run_keys(unit)
    return comparison


def rerun_place_and_route_report(
    report_path: str,
    request_path: str,
    *,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
    backend: str | None = None,
    threads: int | str | None = None,
    capacity_wait_s: float | None = None,
) -> dict[str, Any]:
    """``klt place-and-route <request> --check <report> --rerun`` (full mode,
    issue #2224): verify a committed report by actually re-running the
    place-and-route flow the request declares and diffing the fresh report
    against the committed one.

    Diffs via :func:`klayout_tools._report_verify.diff_verdict_fields`,
    excluding :data:`klayout_tools._report_verify.VOLATILE_FLOW_PATHS`
    (``provenance.klt_version``/``klayout_version``/``pdk.version`` plus
    ``engine_version``; ``pdk.source``, *how* the PDK was resolved, rides in
    the shared set since issue #5863) and canonicalizing both sides first:
    :data:`RERUN_BOOKKEEPING_KEYS` and a batch run's
    :data:`RERUN_BATCH_PATHS` are stripped and every
    :data:`RERUN_PATH_FIELD_KEYS` value is reduced to its file name, so a
    committed report whose output paths were scrubbed repo-relative or to
    `~/`-form (what ``env-provenance lint-envelope`` requires) still diffs
    against the raw fresh envelope -- the file name is the identity; a
    renamed, missing, or newly-appearing artifact still drifts.
    ``status: "drifted"`` names every other field that changed -- a moved
    ``worst_slack_ns``/``wirelength_um``/``setup_violation_count``, a
    ``power.placed`` count that stopped being reported, a changed
    ``provenance.input.content_hash``, a macro Liberty file whose bytes
    changed (``macros.<n>.lib_content_hashes.<corner>``, issue #12660; a
    committed report without those digests is compared by file name only).

    **Re-running overwrites this request's own artifacts.** Unlike ``klt
    synthesize``'s retained per-``run_id`` directories, this verb writes to a
    fixed ``.klt/place-and-route/`` next to the request (or the request's
    ``outputs.dir``, issue #4231, which a re-run reuses in place rather than
    refusing it as populated), so a ``--rerun`` rewrites the DEF/GDS/Verilog
    the committed report names. That is the same
    thing invoking the verb again would do, and is why ``--check`` (cheap
    mode, which touches nothing) is the default.

    ``backend`` and ``capacity_wait_s`` (``--backend`` / ``--wait-for-capacity``,
    issue #9692) reach the re-run unchanged: a ``batch`` re-run waits out a
    capacity refusal just as a fresh run does.

    Raises :class:`PlaceAndRouteError` for a missing/unparseable committed
    report or any error the re-run itself raises -- never a traceback.
    """
    from . import place_and_route  # lazy: place_and_route imports this module

    committed = load_committed_report(report_path, PlaceAndRouteError)
    fresh = place_and_route.run_place_and_route(
        request_path,
        threads=threads,
        pdk_variant=pdk_variant,
        pdk_root=pdk_root,
        backend=backend,
        capacity_wait_s=capacity_wait_s,
        reuse_outputs_dir=True,
    )
    return rerun_result_for(
        "place-and-route",
        report_path,
        committed=committed,
        fresh=fresh,
        extra_exclude=unrecorded_macro_lib_hash_paths(committed),
    )
