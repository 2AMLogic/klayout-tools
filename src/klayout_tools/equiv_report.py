"""Side-spec resolution, report envelope and ``--check``/``--rerun`` helpers.

Leaf module of the ``equiv`` verb group (#8630): resolving a request's
``gold``/``gate`` side, building the shared report envelope both engines
return, hashing the inputs, and the verification half of ``klt equiv
--check`` / ``--rerun``. Split out of ``equiv.py`` so ``equiv_sequential``
imports :func:`_build_report` directly instead of back through the ``equiv``
facade, which is what broke the ``equiv`` <-> ``equiv_sequential`` import
cycle. Behaviour and JSON output are unchanged; ``equiv.py`` re-exports every
name moved here.

This module imports only ``equiv_errors`` and ``equiv_stage`` from the
``equiv`` group; both are themselves leaves.
The two verification entry points take the request loader / proof runner as
arguments (:func:`check_equiv_report_with`, :func:`rerun_equiv_report_with`),
so the public ``equiv.check_equiv_report`` / ``equiv.rerun_equiv_report``
stay thin wrappers that pass their own module-level ``load_request_arg`` /
``run_equiv`` -- no import of ``equiv`` and no ``_paths.load_request_json``
import needed here.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any

from ._provenance import (
    INPUT_ROLE_SOURCE,
    build_provenance,
    combined_content_hash,
    content_hash,
)
from ._report_verify import (
    VOLATILE_FLOW_PATHS,
    build_check_result,
    get_path,
    hash_check,
    load_committed_report,
    strip_keys,
)
from ._verilog_params import validate_defines, validate_parameters
from .equiv_errors import EquivError
from .equiv_stage import stage_record_path
from .evidence_canonicalize import rerun_result_for
from .request_paths import RequestPaths, resolve_readable_files

_rpath = RequestPaths(EquivError)
#: Bumped only on a non-additive (breaking) change to this command's own
#: JSON shape -- see docs/json-contract.md.
SCHEMA_VERSION = 1


def _resolve_side(spec: Any, request_dir: str, label: str) -> dict[str, Any]:
    """Validate and resolve ``request.<label>`` (``gold``/``gate``) into
    ``{"top": str, "sources": [absolute paths], "liberty": absolute path or None}``.

    Raises :class:`EquivError` naming ``label`` for every failure mode:
    not an object, missing/empty ``sources``/``top``, a malformed optional
    ``parameters`` override (Verilog top-level ``chparam``, issue #3466), or an
    unreadable source/liberty file.

    ``liberty`` (optional) is a standard-cell liberty file, read via
    Yosys's ``read_liberty`` *without* ``-lib`` -- i.e. with each cell's
    liberty ``function`` string turned into real combinational logic, not a
    blackbox -- before ``sources`` is read. This is what makes a genuine
    post-synthesis gate-level netlist (``klt synthesize``'s own
    ``netlist_path`` output, which references standard-cell instances like
    ``sky130_fd_sc_hd__and2_1`` with no logic definition of their own)
    usable as an ``equiv`` side at all: without it, ``hierarchy -check``
    fails outright on the undefined cell instances. Omit it for a side that
    is already self-contained RTL (the common case for two independent RTL
    implementations, or two synthesised netlists sharing the same
    already-resolved liberty on the *other* side).

    Three more optional fields declare modules ``sources`` leave undefined
    (issue #9652) -- the ones ``klt synthesize`` itself loads before
    ``hierarchy``, so its ``--verify-equivalence`` gate sees the same design.
    Each is carried into the resolved side **only when given**, so a request
    that does not use them resolves, hashes and reports exactly as before:

    - ``liberty_fallback`` (a path): a standard-cell liberty read **after**
      ``sources``, expanded into real logic exactly like ``liberty``, but with
      ``-ignore_redef`` -- a cell the RTL itself defines (a legacy stub) keeps
      the RTL's definition, every other cell resolves from the liberty. This
      is what lets RTL instantiate a library cell by name with no stub. It is
      a separate field from ``liberty`` because ``liberty`` is read *first*,
      where a stub for the same cell fails as a module re-definition.
    - ``blackbox_verilog`` (an array of paths): opaque module declarations
      (e.g. a hard macro's ``(* blackbox *)`` stub), each read with
      ``read_verilog -lib``.
    - ``blackbox_liberty`` (an array of paths): liberty files whose cells are
      opaque (a macro's own timing liberty), each read with
      ``read_liberty -lib``.

    The blackbox lists must be given for **both** sides when the design
    instantiates the macro on both: a side that instantiates a module nothing
    declares fails ``hierarchy -check``.
    """
    if not isinstance(spec, dict):
        raise EquivError(f"request.{label} must be a JSON object")

    sources = spec.get("sources")
    if not isinstance(sources, list) or not sources:
        raise EquivError(f"request.{label}.sources must be a non-empty array of paths")
    if not all(isinstance(entry, str) and entry for entry in sources):
        raise EquivError(f"request.{label}.sources entries must be non-empty strings")

    top = spec.get("top")
    if not isinstance(top, str) or not top:
        raise EquivError(
            f"request.{label}.top is required and must be a non-empty string"
        )

    liberty = spec.get("liberty")
    if liberty is not None and not (isinstance(liberty, str) and liberty):
        raise EquivError(
            f"request.{label}.liberty must be a non-empty string when given"
        )

    resolved = resolve_readable_files(
        sources,
        request_dir,
        EquivError,
        field=f"request.{label}.sources entry",
        noun=f"{label} source",
    )

    resolved_liberty = None
    if liberty is not None:
        liberty_path = _rpath(liberty, request_dir, f"request.{label}.liberty")
        if not os.path.isfile(liberty_path):
            raise EquivError(f"{label} liberty file not found: {liberty}")
        resolved_liberty = os.path.abspath(liberty_path)

    parameters = validate_parameters(
        spec.get("parameters"), EquivError, f"request.{label}.parameters"
    )
    defines = validate_defines(
        spec.get("defines"), EquivError, f"request.{label}.defines"
    )
    side: dict[str, Any] = {
        "top": top,
        "sources": resolved,
        "liberty": resolved_liberty,
        "parameters": parameters,
        "defines": defines,
    }
    # Issue #9652: only present when given, so an unchanged request's report
    # (and every consumer that iterates a side's keys) is byte-identical.
    side.update(_resolve_declarations(spec, request_dir, label))
    return side


def _resolve_declarations(
    spec: dict[str, Any], request_dir: str, label: str
) -> dict[str, Any]:
    """The resolved ``liberty_fallback`` / ``blackbox_verilog`` /
    ``blackbox_liberty`` of a side (see :func:`_resolve_side`) -- only the
    ones the request gave, so ``{}`` for a side that declares none."""
    declared: dict[str, Any] = {}
    fallback = spec.get("liberty_fallback")
    if fallback is not None:
        declared["liberty_fallback"] = _resolve_declared_file(
            fallback, request_dir, label, "liberty_fallback"
        )
    for key in ("blackbox_verilog", "blackbox_liberty"):
        entries = spec.get(key)
        if entries is None:
            continue
        if not isinstance(entries, list) or not entries:
            raise EquivError(
                f"request.{label}.{key} must be a non-empty array of paths when given"
            )
        declared[key] = [
            _resolve_declared_file(entry, request_dir, label, key, index=index)
            for index, entry in enumerate(entries)
        ]
    return declared


def _resolve_declared_file(
    value: Any, request_dir: str, label: str, key: str, *, index: int | None = None
) -> str:
    """The absolute path of one declaration file (``liberty_fallback`` or one
    ``blackbox_*`` entry), raising :class:`EquivError` naming the field for a
    non-string, empty, or missing file."""
    field = f"request.{label}.{key}" + ("" if index is None else f"[{index}]")
    if not isinstance(value, str) or not value:
        raise EquivError(f"{field} must be a non-empty string path")
    path = _rpath(value, request_dir, field)
    if not os.path.isfile(path):
        raise EquivError(f"{field} not found: {value}")
    return os.path.abspath(path)


def _build_report(
    *,
    engine: str,
    engine_version: str | None,
    yosys_binary: str | None,
    sim_backend: str,
    status: str,
    gold: dict[str, Any],
    gate: dict[str, Any],
    port_map: dict[str, str] | None,
    timeout_s: float,
    elapsed_s: float,
    counterexample: dict[str, Any] | None,
    diagnostics: list[dict[str, str]],
    script_path: str,
    netlist_path: str,
    log_path: str,
    resume: dict[str, Any] | None = None,
    induction_depth: int | None = None,
    extra_artifacts: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    provenance = build_provenance()
    # Issue #2027: `klt equiv`'s inputs are HDL sources (the golden and
    # gate-level designs), never a layout stream -- see
    # `docs/json-contract.md`'s `provenance.input.role`.
    input_block: dict[str, Any] = {
        "content_hash": _equiv_input_hash(gold, gate),
        "role": INPUT_ROLE_SOURCE,
    }
    if _equiv_aux_files(gold, gate):
        input_block[_AUX_HASH_KEY] = _equiv_aux_hash(gold, gate)
    provenance["input"] = input_block

    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "engine": engine,
        "engine_version": engine_version,
        # Issue #2423: the absolute path `_resolve_yosys_binary` settled on
        # for this run -- alongside `engine_version`, so a committed report
        # distinguishes a native yosys build from a WASI-sandboxed one (or
        # from an explicitly named build) the same way `klt lvs`'s
        # `environment.netgen_binary` (issue #2373) does for netgen. Always
        # present (both engines always invoke Yosys), never null.
        "yosys_binary": yosys_binary,
        "sim_backend": sim_backend,
        "status": status,
        "gold": gold,
        "gate": gate,
        "port_map": port_map,
        "timeout_s": timeout_s,
        "elapsed_s": elapsed_s,
        "induction_depth": induction_depth,
        "counterexample": counterexample,
        "diagnostics": diagnostics,
        "artifacts": {
            "script_path": script_path,
            "netlist_path": netlist_path if os.path.isfile(netlist_path) else None,
            "log_path": log_path if os.path.isfile(log_path) else None,
            **(extra_artifacts or {}),
        },
        "provenance": provenance,
    }
    if induction_depth is None:
        del report["induction_depth"]
    if resume is not None:
        report["resume"] = resume
    return report


def _build_resume_block(
    engine: str, output_dir: str, resume: bool
) -> dict[str, Any] | None:
    """The additive `resume` envelope block (issue #2280), built once in
    :func:`run_equiv` and attached to whichever report the run produces:
    present only when ``resume`` was requested (the same
    present-only-when-requested convention ``klt sim``'s
    ``environment.resume`` block uses), so a run without ``--resume`` is
    byte-identical to pre-#2280 output. ``resumed_stage`` starts at 0 and
    is upgraded to 1 by :func:`_resume_report_from_committed_stage1` iff a
    committed stage record is actually adopted; the combinational engine
    has no stage records, so its ``record_path`` is null (the
    resolved-fields-are-null convention)."""
    if not resume:
        return None
    return {
        "resumed_stage": 0,
        "record_path": (
            stage_record_path(output_dir, 1) if engine == "yosys-sequential" else None
        ),
    }


# --------------------------------------------------------------------------- #
# --check / --rerun: verify a previously committed report (issue #2224's
# shared machinery, wired for `klt equiv` by issue #2280 so a retrieved
# remote-run envelope can be verified against local inputs -- see
# docs/guides/remote-evidence-runs.md)
# --------------------------------------------------------------------------- #

#: Run-scoped bookkeeping keys dropped from *both* sides of a ``--rerun``
#: diff, via :func:`klayout_tools._report_verify.strip_keys` -- the same
#: mechanism ``synthesize.RERUN_BOOKKEEPING_KEYS`` uses (issue #2224).
#:
#: ``elapsed_s`` differs between *every* pair of runs, including two runs of
#: the identical request on the identical host -- wall-clock time is not a
#: property of the evidence. ``resume`` is issue #2280's own run-scoped
#: block: it records what *this* invocation reused from on-disk stage
#: artifacts, which a fresh re-run (that did not pass ``--resume``) will
#: legitimately not carry, or carry with a different ``resumed_stage``.
#: Neither key is verdict-bearing: ``status``/``counterexample``/
#: ``diagnostics`` all stay in the diff.
RERUN_BOOKKEEPING_KEYS: frozenset[str] = frozenset({"elapsed_s", "resume"})

#: `klt equiv`'s own ``--rerun`` exclusion set: everything
#: :data:`klayout_tools._report_verify.VOLATILE_FLOW_PATHS` already covers,
#: plus the three host-local absolute binary paths issue #2423 added
#: (``yosys_binary`` and the counterexample-replay
#: ``counterexample.simulation.iverilog_binary``/``vvp_binary``) -- the same
#: "resolved against *this* host's PATH, not a property of the evidence"
#: reasoning ``lvs.py``'s own ``_LVS_RERUN_EXCLUDE_PATHS`` documents for
#: ``environment.netgen_binary`` (issue #2373): a second host resolving the
#: identical tool at a different path (or under an explicitly named build)
#: is not a change in what was proved/replayed. Deliberately module-local
#: rather than folded into the shared ``VOLATILE_FLOW_PATHS`` constant --
#: `klt synthesize`/`klt place-and-route` (that constant's other two
#: callers) have no analogous binary-path field to exclude, so widening it
#: would be correct here but dead configuration there (mirrors
#: `_LVS_RERUN_EXCLUDE_PATHS`'s own module-local-vs-shared reasoning).
#: A report committed before #2423 carries none of these three keys at all;
#: excluding them (rather than requiring presence) means such a report
#: re-runs clean instead of spuriously drifting on a field it never had --
#: the same "a field a report never carried cannot itself have drifted"
#: rule `_LVS_RERUN_EXCLUDE_PATHS`'s own docstring states.
_EQUIV_RERUN_EXCLUDE_PATHS: frozenset[tuple[str, ...]] = VOLATILE_FLOW_PATHS | {
    ("yosys_binary",),
    ("counterexample", "simulation", "iverilog_binary"),
    ("counterexample", "simulation", "vvp_binary"),
}


def _canonicalize_equiv_report_for_rerun_diff(
    report: dict[str, Any],
) -> dict[str, Any]:
    """``report`` with :data:`RERUN_BOOKKEEPING_KEYS` removed at every depth
    -- the comparison view :func:`rerun_equiv_report` diffs, never what it
    embeds as ``fresh``. See
    :func:`klayout_tools._report_verify.strip_keys` for why the exclusion is
    keyed by name rather than by path."""
    return strip_keys(report, RERUN_BOOKKEEPING_KEYS)


def _equiv_input_hash(gold: dict[str, Any], gate: dict[str, Any]) -> str | None:
    """The ``provenance.input.content_hash`` a fresh run of this request
    would record -- the one recipe :func:`_build_report` writes for both
    engines and :func:`check_equiv_report` re-derives **without invoking
    Yosys**, so a committed report can never drift from its own ``--check``."""
    all_sources = gold["sources"] + gate["sources"]
    if len(all_sources) == 1:
        return content_hash(all_sources[0])
    return combined_content_hash(all_sources)


_AUX_FILE_KEYS: tuple[str, ...] = ("liberty",)
_AUX_HASH_KEY = "aux_content_hash"
_AUX_HASH_FIELD = f"provenance.input.{_AUX_HASH_KEY}"
_AUX_UNRECORDED_REASON = (
    "committed report predates the field (issue #9665); gold/gate liberty "
    "inputs are unverified -- rerun klt equiv to record their digest"
)


def _equiv_aux_files(gold: dict[str, Any], gate: dict[str, Any]) -> list[str]:
    """Every input file of the two resolved sides other than ``sources`` --
    the paths :data:`_AUX_FILE_KEYS` name, gold's before gate's. Empty for a
    request that declares none."""
    candidates: list[Any] = []
    for side in (gold, gate):
        for key in _AUX_FILE_KEYS:
            value = side.get(key)
            candidates.extend(value if isinstance(value, list) else [value])
    return [path for path in candidates if path]


def _equiv_aux_hash(gold: dict[str, Any], gate: dict[str, Any]) -> str | None:
    """The ``provenance.input.aux_content_hash`` of a report, or ``None``
    when the request declares no aux input file.

    A gate-level verdict is a function of the liberty's ``function``
    strings as much as of the sources, and :func:`_equiv_input_hash` sees
    only the latter (issue #9665). That recipe is deliberately not widened
    -- every committed report re-hashes under it -- so the aux files get a
    digest of their own, built the same way: one file is its own content
    hash, several the combined, order-independent digest.
    :func:`_build_report` writes the key only when the request has such a
    file, so a request without one is byte-identical to before."""
    files = _equiv_aux_files(gold, gate)
    if not files:
        return None
    if len(files) == 1:
        return content_hash(files[0])
    return combined_content_hash(files)


def check_equiv_report_with(
    report_path: str,
    request: str,
    load_request_arg_fn: Callable[[str], tuple[dict[str, Any], str]],
) -> dict[str, Any]:
    """``klt equiv <request> --check <report>`` (cheap mode, issues #2224 +
    #2280): verify a previously committed ``klt equiv --format json``
    report at ``report_path`` still reproduces from the request at
    ``request``, without invoking Yosys at all.

    Re-resolves the request's ``gold``/``gate`` sources (the same
    :func:`_resolve_side` a real run uses, so an unreadable source is the
    same clean :class:`EquivError` a run would raise) and re-hashes them
    (:func:`_equiv_input_hash`), comparing against the committed report's
    ``provenance.input.content_hash``. The side-level input files beside
    ``sources`` (:data:`_AUX_FILE_KEYS`, i.e. a side's liberty) are compared
    the same way on ``provenance.input.aux_content_hash`` (issue #9665).
    Returns the shared ``--check`` payload built by
    :func:`klayout_tools._report_verify.build_check_result` -- ``status:
    "match"`` when every hash agrees, ``"drifted"`` otherwise -- the same
    contract every other ``--check`` verb shares. A recorded hash that is
    itself ``None`` never counts as a match (see
    :func:`klayout_tools._report_verify.hash_check`'s "nothing recorded is
    never a pass" rule).

    A committed report that carries ``aux_content_hash`` is compared against
    the request as it stands now, so one that has since dropped its liberty
    drifts (``actual: null``): the proof no longer reproduces from it. A
    report that predates the field records nothing to compare the liberty
    against -- not drift, since nothing is known to have changed, but not a
    full ``"match"`` either. The payload then carries a ``skipped`` entry
    naming the field, and a consumer must read its ``status`` as a partial
    verification (``docs/json-contract.md``).

    Because the hash is content-derived and path-independent, this is the
    verification step for a **retrieved remote-run envelope** (issue
    #2280's remote round-trip): the committed report may carry the remote
    host's absolute source paths, and ``--check`` still verifies it against
    the local copies of the same sources.

    Raises :class:`EquivError` for a missing/unparseable committed report
    or an unresolvable request -- never a traceback.

    This is the body of :func:`klayout_tools.equiv.check_equiv_report`; the
    request loader is injected so this module never imports ``equiv`` (#8630).
    The committed report is loaded *first* and the request second, so a
    missing report and an unresolvable request surface in that order exactly
    as they did before the split.
    """
    committed = load_committed_report(report_path, EquivError)
    request_doc, request_dir = load_request_arg_fn(request)
    gold = _resolve_side(request_doc.get("gold"), request_dir, "gold")
    gate = _resolve_side(request_doc.get("gate"), request_dir, "gate")
    checks = [
        hash_check(
            "provenance.input.content_hash",
            get_path(committed, ("provenance", "input", "content_hash")),
            _equiv_input_hash(gold, gate),
        )
    ]
    committed_input = get_path(committed, ("provenance", "input"))
    skipped = None
    if isinstance(committed_input, Mapping) and _AUX_HASH_KEY in committed_input:
        checks.append(
            hash_check(
                _AUX_HASH_FIELD,
                committed_input[_AUX_HASH_KEY],
                _equiv_aux_hash(gold, gate),
            )
        )
    elif _equiv_aux_files(gold, gate):
        skipped = [{"field": _AUX_HASH_FIELD, "reason": _AUX_UNRECORDED_REASON}]
    return build_check_result(report_path=report_path, checks=checks, skipped=skipped)


def rerun_equiv_report_with(
    report_path: str,
    request: str,
    run_equiv_fn: Callable[..., dict[str, Any]],
    *,
    timeout_s: float | None = None,
    sim_backend: str | None = None,
) -> dict[str, Any]:
    """``klt equiv <request> --check <report> --rerun`` (full mode, issues
    #2224 + #2280): verify a committed report by actually re-running the
    proof the request declares and diffing the fresh report against the
    committed one.

    Diffs via :func:`klayout_tools._report_verify.diff_verdict_fields`,
    excluding :data:`_EQUIV_RERUN_EXCLUDE_PATHS`
    (``provenance.klt_version``/``klayout_version``/``pdk.version``, the
    Yosys ``engine_version`` build string, and -- issue #2423 -- the
    host-local ``yosys_binary``/``counterexample.simulation.iverilog_binary``/
    ``vvp_binary`` absolute paths) and canonicalizing
    :data:`RERUN_BOOKKEEPING_KEYS` (``elapsed_s``, the ``resume`` block)
    out of both sides first. ``status: "drifted"`` names every other field
    that changed -- a moved ``status``, a different ``counterexample``,
    new ``diagnostics``, a changed ``provenance.input.content_hash``.

    **Known limitation, the mirror image of ``--check``'s cross-host
    strength:** the echoed ``gold``/``gate`` source paths are absolute, so
    a full-mode re-run on a *different* host (or from a moved checkout)
    legitimately drifts on those paths even when the proof result is
    identical -- cheap mode (:func:`klayout_tools.equiv.check_equiv_report`) is the
    cross-host verification path; full mode answers "does this reproduce
    *here*". As with every ``--rerun`` verb, pass the same
    ``--timeout-s``/``--sim-backend`` the original run used (the CLI does),
    since the response does not echo them.

    Raises :class:`EquivError` for a missing/unparseable committed report
    or any error the re-run itself raises -- never a traceback.

    This is the body of :func:`klayout_tools.equiv.rerun_equiv_report`; the
    proof runner is injected so this module never imports ``equiv`` (#8630).
    The committed report is loaded before the re-run, as before the split.
    """
    committed = load_committed_report(report_path, EquivError)
    fresh = run_equiv_fn(request, timeout_s=timeout_s, sim_backend=sim_backend)
    return rerun_result_for("equiv", report_path, committed=committed, fresh=fresh)
