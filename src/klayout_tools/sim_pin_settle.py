"""Settling the ``engine_version`` and ``models.pdk_version`` pins against
the backend that actually runs.

Both pins are backend-dependent: ``engine_version`` is probed here for a
local backend and read off the runner's report for an off-host one
(:func:`check_local_engine_version_pin` /
:func:`check_offhost_engine_version_pin`, issue #3041), and
``models.pdk_version`` can only be compared where the PDK resolves, so an
off-host backend refuses it outright (:func:`check_pdk_version_pin`, issue
#4046, with a separate worker stamp pin in #3462).

That makes *which* backend they are evaluated against part of their meaning,
and ``sim`` resolves the backend in stages: two host-default yields run
*after* the pre-checks' natural place (the resume yield in
``sim._prepare_sim_request`` and the single-unit yield in
``sim._run_sim_corners``, where the unit count is first known). Evaluated
against the pre-yield backend, as they were before issue #5500, an
env-sourced off-host default that steps back to ``local`` left
``engine_version`` checked by *neither* half -- a declared pin silently
unenforced -- and turned a valid single-corner ``models.pdk_version``
request into the ``#3462`` refusal, which is exactly the "a host default
must not turn a valid request into a refusal" rule the yields exist to
honour.

:func:`check_pdk_version_pin_early` and :func:`settle_version_pins` are the
two halves of the fix, and they live here together, next to the checks they
schedule, rather than a few hundred lines apart inside ``sim``. This is the
same split :mod:`klayout_tools.sim_osdi_settle` makes for
``options.osdi_preload`` (issue #5492), whose ``resettle_osdi_preload_for_local``
is called from the same two yield sites.

A deck list's ``engine_version`` pin has its own settle,
:func:`settle_deck_engine_version_pin`: the deck dispatcher's dry-run plan and
submit receipt carry no report to compare, so it defers those two to the
collection and compares only a collected report (issue #9181). A collected
report it refuses is kept rather than thrown away with the error
(:func:`refused_report_error`, issue #10833).

An off-host report without a version fails closed with
``engine_version_unreported`` unless a unit carries the runner's own pin
refusal. The error includes the recorded job failure (issue #11029).

The pin's value forms (exact, or a ``>=`` minimum) and the one comparison
every check here shares are :mod:`klayout_tools.sim_engine_version`'s.
``sim`` keeps the backend vocabulary (``OFFHOST_BACKENDS``) and the local
engine probe, so those are reached through a deferred ``from . import sim``
-- ``sim`` imports this module at import time, and the attribute access also
keeps ``sim._probe_engine_version`` patchable, which is how it is tested.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any

from .pdk import PdkNotFoundError, find_pdk
from .sim_engine_version import (
    ENGINE_VERSION_UNMET_CODE,
    ENGINE_VERSION_UNREPORTED_CODE,
    EngineVersionPin,
    check_engine_version_pin,
    format_pin,
    validate_engine_version_pin,
    version_satisfies_pin,
)
from .sim_errors import SimError
from .sim_report_destination import enable_error_report

#: Per-unit diagnostics of an off-host job that ended without a usable report.
#: A corner report and a deck-list report both use them, so one reading of
#: either serves :func:`check_offhost_engine_version_pin` (issue #11029).
_FAILED_JOB_CODES = frozenset({"batch_job_failed", "batch_job_timeout"})

#: Where a collected deck report its ``engine_version`` pin refused is kept
#: (issue #10833): under the client's output directory, beside the unit trees
#: the collection installed. Never ``report.json`` -- that is the report of a
#: run klt vouches for, and this one the pin refused.
UNVOUCHED_REPORT_FILENAME = "report.unvouched.json"

#: ``SimError.details`` key naming that file: the error envelope's
#: ``error.collected_report``.
COLLECTED_REPORT_FIELD = "collected_report"


def check_local_engine_version_pin(
    pin: EngineVersionPin | None, backend: str, engine: str, binary: str
) -> None:
    """Enforce the pin before any corner runs, where this process can see the
    engine (local backends); a no-op when unset or for off-host backends."""
    from . import sim

    if pin is None or backend in sim.OFFHOST_BACKENDS:
        return
    check_engine_version_pin(
        pin,
        sim._probe_engine_version(engine, binary),
        engine,
        where="the local engine probe",
    )


def check_offhost_engine_version_pin(
    pin: EngineVersionPin | None,
    backend: str,
    engine: str,
    engine_version: str | None,
    units: Sequence[dict[str, Any]] | None = None,
) -> None:
    """Enforce the pin for off-host backends.

    This process cannot probe a remote/batch runner's engine, and the pin is
    not post-run-only. ``batch`` refuses a pin every AMI manifest image's
    published ``ngspice_version`` fails before submitting
    (:func:`_enforce_published_engine_version_pin`, issue #5851), and the
    forwarded request runs on the runner as
    ``klt sim --backend local-parallel``, whose own
    :func:`check_local_engine_version_pin` refuses the job before any corner
    simulates there (issue #5853). This check is the backstop: it compares
    the version the runner's reports carried after the run, which is also
    what fails closed for a runner too old to know the field (its reports
    carry no version) and what raises the submitter's own
    ``engine_version_unmet`` when a runner-side refusal means the recovered
    report is an error envelope carrying no ``environment.engine_version``.

    ``units`` are that report's per-unit rows (``corners[]``, or ``units[]``
    of a deck list). A report that carries no version is not a mismatch, and
    since issue #11029 is not called one: the code is
    ``engine_version_unreported`` unless a unit's job-failure diagnostic
    carries the runner's own ``engine_version_unmet`` as its ``runner_code``,
    which keeps that code. Either way the error ends with the cause the units
    recorded -- the runner's exit code, and with a recovered envelope its
    ``runner_code`` and message -- so a runner preflight reject (exit 87) no
    longer reads as an engine mismatch without saying why it happened. Every
    case fails closed."""
    from . import sim

    if pin is None or backend not in sim.OFFHOST_BACKENDS:
        return
    where = f"the {backend} runner's report"
    if engine_version is not None:
        check_engine_version_pin(pin, engine_version, engine, where=where)
        return
    _raise_missing_engine_version(pin, engine, where, units)


def _raise_missing_engine_version(
    pin: EngineVersionPin,
    engine: str,
    where: str,
    units: Sequence[dict[str, Any]] | None,
) -> None:
    failure = _failed_job_diagnostic(units)
    runner_code = failure.get("runner_code")
    cause = str(failure.get("message") or failure.get("code") or "")
    if runner_code:
        cause += f" (runner_code: {runner_code})"
    if runner_code == ENGINE_VERSION_UNMET_CODE:
        state, code = "unavailable", ENGINE_VERSION_UNMET_CODE
    else:
        state, code = "unverified", ENGINE_VERSION_UNREPORTED_CODE
    required = format_pin(pin)
    detail = f"{where} reported no {engine} version"
    raise SimError(
        f"pinned simulator {state}: request requires {engine} {required}; {detail}"
        + (f"; {cause}" if cause else ""),
        code=code,
        carried=(cause,),
    )


def _failed_job_diagnostic(units: Sequence[dict[str, Any]] | None) -> dict[str, Any]:
    """Prefer an explicit pin refusal from any shard, then the first job failure."""
    first: dict[str, Any] = {}
    for unit in units or ():
        diagnostics = unit.get("diagnostics") if isinstance(unit, dict) else None
        if not isinstance(diagnostics, list):
            continue
        for diagnostic in diagnostics:
            if not isinstance(diagnostic, dict):
                continue
            code = diagnostic.get("code")
            if not isinstance(code, str) or code not in _FAILED_JOB_CODES:
                continue
            if diagnostic.get("runner_code") == ENGINE_VERSION_UNMET_CODE:
                return diagnostic
            if not first:
                first = diagnostic
    return first


def _check_deck_report_versions(
    pin: EngineVersionPin, backend: str, report: dict[str, Any]
) -> None:
    units = report.get("units") or []
    first_unreported_id = None
    for unit in units:
        version = unit.get("engine_version")
        if version is not None:
            check_engine_version_pin(
                pin, version, "ngspice", where=f"deck {unit['id']!r}"
            )
        elif (
            _failed_job_diagnostic([unit]).get("runner_code")
            == ENGINE_VERSION_UNMET_CODE
        ):
            # This deck's runner refused the pin before any engine run, so another
            # job's matching ``environment.engine_version`` cannot answer for it.
            where = f"the {backend} runner's report for deck {unit['id']!r}"
            _raise_missing_engine_version(pin, "ngspice", where, [unit])
        elif first_unreported_id is None and (
            unit.get("exit_code") is not None
            or unit.get("timed_out")
            or unit.get("status") == "pass"
        ):
            # Prefer a demonstrated mismatch anywhere in the list to a missing version.
            first_unreported_id = unit["id"]

    check_offhost_engine_version_pin(
        pin,
        backend,
        "ngspice",
        (report.get("environment") or {}).get("engine_version"),
        units,
    )
    if first_unreported_id is not None:
        _raise_missing_engine_version(
            pin, "ngspice", f"deck {first_unreported_id!r}", units
        )


def settle_deck_engine_version_pin(
    pin: EngineVersionPin | None,
    backend: str,
    report: dict[str, Any],
    dry_run: bool,
    submit_only: bool,
    request_dir: str | None = None,
) -> None:
    """Settle a deck-list request's off-host ``engine_version`` pin against
    the document its dispatcher got back (issue #9181): compare a collected
    report, and defer a plan or a receipt to that collection.

    A blocking run or ``--attach`` compares both the environment version and
    the version of each deck whose engine ran, including resumed decks and
    decks collected from different jobs, and honours a runner's pin refusal on
    any deck whatever the other jobs reported. A plan or receipt carries none
    of these.
    The plan records the deferral under ``warnings``; the receipt keeps its
    format. The pre-submit manifest check has already run.

    A collected report the comparison refuses is kept rather than discarded
    with the error (issue #10833): by then the job is collected and its unit
    trees installed, so :func:`refused_report_error` writes the report beside
    them and the refusal raised names the file. ``request_dir`` is the
    request file's directory -- what the dispatcher resolves a returned
    report's paths against -- and given it, the kept copy is resolved the
    same way; without it the pin's own error propagates as it is.
    """
    from . import sim

    if pin is None or backend not in sim.OFFHOST_BACKENDS or submit_only:
        return
    if dry_run:
        collector = (
            "a blocking run or --attach" if backend == "batch" else "the blocking run"
        )
        report["warnings"].append(
            f"engine_version pin {format_pin(pin)} is checked when the job is "
            f"collected, not by this dry run: {collector} compares the "
            f"{backend} runner's reported ngspice version with the pin "
            f"and fails closed with {ENGINE_VERSION_UNMET_CODE} on a "
            "mismatch or runner pin refusal, and with "
            f"{ENGINE_VERSION_UNREPORTED_CODE} for a missing version alone"
        )
        return
    # Collected, or assembled from verified records with nothing launched: a
    # refusal from here on replaces the report destinations (#11288).
    enable_error_report()
    try:
        _check_deck_report_versions(pin, backend, report)
    except SimError as exc:
        outdir = report.get("outdir")
        if request_dir is None or not isinstance(outdir, str):
            raise
        raise refused_report_error(exc, report, outdir, request_dir) from exc


def refused_report_error(
    refusal: SimError, report: dict[str, Any], outdir: str, request_dir: str
) -> SimError:
    """Keep the refused report beside the units installed in the client's outdir.

    Scope the copy as the dispatcher would a returned report. Both outcomes
    name the path on the text line. Only a successful write advertises the
    file in the structured error.
    """
    from .cli.output import write_json_file
    from .sim_list_report import scope_list_outdir

    path = os.path.join(outdir, UNVOUCHED_REPORT_FILENAME)
    carried = (*refusal.carried, path)
    details = refusal.details
    try:
        os.makedirs(outdir, exist_ok=True)
        kept = scope_list_outdir(dict(report), outdir, request_dir)
        write_json_file(kept, path)
    except OSError as exc:
        reason = exc.strerror or str(exc)
        message = (
            f"{refusal}; the report collected before the refusal could not be kept "
            f"at {path} ({reason})"
        )
        carried = (*carried, reason)
    else:
        message = (
            f"{refusal}; the pin does not vouch for this result; "
            f"the report collected before the refusal was kept at {path}"
        )
        details = {**(details or {}), COLLECTED_REPORT_FIELD: path}
    return SimError(message, code=refusal.code, carried=carried, details=details)


def _enforce_published_engine_version_pin(
    request: dict[str, Any], assessment: dict[str, Any]
) -> None:
    """Pre-submit half of the off-host ``engine_version`` pin (issue #5851):
    refuse with ``engine_version_unmet`` before any S3 write or launch when
    *every* image the AMI manifest publishes carries an ``ngspice_version``
    the request's ``engine_version`` pin excludes, so a drifted runner image
    no longer costs a provisioned, executed job per submission. Fails open
    exactly like the runner-identity checks: an image without a readable
    version (legacy entry, unparseable value), or any one image that
    satisfies the pin, defers to :func:`check_offhost_engine_version_pin`
    above -- a manifest records what was *published*, not what the launched
    instance runs. Shares
    :func:`klayout_tools.sim_engine_version.version_satisfies_pin` with
    that check so the two can never disagree about a match, and
    ``runner_version_check`` does not relax it: the pin is a request-level
    requirement, not version-skew policy. A non-``ngspice`` ``engine``
    defers too -- the manifest publishes no identity for any other engine.

    ``models.pdk_version`` has no pre-submit gate here: an off-host backend
    still rejects the field outright (worker-side comparison tracked in
    #3462).
    """
    images = assessment["images"]
    pin = validate_engine_version_pin(request) if images else None
    if pin is None or str(request.get("engine") or "ngspice") != "ngspice":
        return
    unmet: list[dict[str, Any]] = []
    for image in images:
        found = image.get("ngspice_version")
        if version_satisfies_pin(pin, found) is not False:
            return  # unknown version, or one image satisfies the pin
        unmet.append(image)
    published = "; ".join(
        f"pdk {image['pdk']}, region {image['region']} running "
        f"ngspice {image['ngspice_version']}"
        for image in unmet
    )
    raise SimError(
        f"backend 'batch' refused before submission: pinned simulator "
        f"unavailable: request requires ngspice {format_pin(pin)}; the AMI "
        f"manifest publishes runner images for {published} -- the request was "
        "not submitted and no instance was launched (rebuild the runner image "
        "with the pinned ngspice or drop the pin; the manifest is publication "
        "metadata, so the post-run report comparison stays as the backstop; "
        "see docs/cli/sim.md)",
        code=ENGINE_VERSION_UNMET_CODE,
    )


def validate_pdk_version_pin(models: Any) -> str | None:
    """The request's ``models.pdk_version`` pin (issue #4046), ``None`` when
    unset. Same value forms as ``klt pdk check --expect-version``."""
    if not isinstance(models, dict):
        return None
    pin = models.get("pdk_version")
    if pin is None:
        return None
    if not isinstance(pin, str) or not pin.strip():
        raise SimError(
            f"request.models.pdk_version must be a non-empty string (got {pin!r})"
        )
    return pin.strip()


def check_pdk_version_pin(pin: str | None, models: Any, backend: str) -> None:
    """Enforce ``models.pdk_version`` before any corner runs (issue #4046).

    Local backends resolve the PDK the way ``provenance.pdk`` does and fail
    closed (``pdk_version_unmet``) on ``mismatch``/``unknown`` or when no PDK
    resolves. Batch accepts a separate SOURCES stamp pin (#3462)."""
    from . import sim

    if pin is None:
        return
    if backend in sim.OFFHOST_BACKENDS:
        raise SimError(
            f"models.pdk_version is not supported for backend {backend!r}: "
            "use a local backend for an installed-version pin, or use a batch "
            "worker stamp pin with --require-pdk-match (#3462)"
        )
    variant = models.get("pdk")
    root = models.get("pdk_root")
    if not (variant or root):
        raise SimError(
            f"models.pdk_version pins {pin!r} but no PDK is named: set "
            "models.pdk and/or models.pdk_root so the installed revision can "
            "be checked",
            code=sim.PDK_VERSION_UNMET_CODE,
        )
    try:
        found = find_pdk(variant=variant, root=root, expect_version=pin)
    except PdkNotFoundError as exc:
        raise SimError(
            f"models.pdk_version pins {pin!r} but the PDK could not be resolved: {exc}",
            code=sim.PDK_VERSION_UNMET_CODE,
        ) from exc
    expectation = found.get("version_expectation") or {}
    status = expectation.get("status")
    if status == "match":
        return
    installed = expectation.get("installed")
    if status == "mismatch":
        detail = f"installed PDK is {installed!r}"
    elif installed:
        detail = f"installed PDK {installed!r} could not be compared"
    else:
        detail = "installed PDK identity could not be determined"
    raise SimError(
        f"pinned PDK unavailable: request requires {pin!r}; {detail}",
        code=sim.PDK_VERSION_UNMET_CODE,
    )


def check_pdk_version_pin_early(
    models: Any, backend: str, backend_from_host_default: bool
) -> None:
    """Run the ``models.pdk_version`` pre-check at its natural, early place --
    unless the backend is an off-host *host default* a later yield may still
    step back to ``local`` (issue #5500).

    The pin's value is always validated here, so a malformed
    ``models.pdk_version`` is still refused as early as it ever was. What is
    deferred is only the comparison, and only for the one backend state whose
    answer is not final yet: refusing a run off-host (the ``#3462`` message)
    while a yield could still bring it on-host is how a host default turned a
    valid single-corner request into a refusal. :func:`settle_version_pins`
    picks it up after the last yield, where ``batch`` means ``batch``.

    An explicitly named backend -- ``--backend``, ``request.backend``, or the
    ``--batch-set`` preflight's ``backend="batch"`` -- is never a host
    default, so it is checked here and fails exactly as early as before.
    """
    from . import sim

    pin = validate_pdk_version_pin(models)
    if backend_from_host_default and backend in sim.OFFHOST_BACKENDS:
        return
    check_pdk_version_pin(pin, models, backend)


def settle_version_pins(
    request: dict[str, Any],
    backend: str,
    engine: str,
    engine_binary: str,
    engine_version_pin: EngineVersionPin | None,
    *,
    settle: bool,
) -> None:
    """Evaluate both pins against ``backend`` at a *late* host-default yield
    site (issue #5500); a no-op unless ``settle``.

    Callers pass ``settle=True`` for exactly the two states the early
    pre-checks could not answer:

    * the yield just moved an off-host run on-host (``yielded_on_host``), so
      ``engine_version`` must be probed here -- otherwise neither
      :func:`check_local_engine_version_pin` (skipped, the backend looked
      off-host) nor :func:`check_offhost_engine_version_pin` (skipped, the
      backend is now local) ever enforces it -- and ``models.pdk_version``
      must be compared against the PDK this host resolves;
    * the *last* yield did not fire and the run really is leaving this host
      under a host default, so the deferred ``models.pdk_version`` refusal
      (``#3462``) is due now, before anything is submitted.

    ``engine_version`` is checked through the same local helper the early
    site uses, so it stays a no-op when the run stays off-host and the
    runner's report is the thing checked instead. Both are evaluated at most
    once per request: the early site skips what it defers, and only one of
    the two yields can move a run on-host.
    """
    if not settle:
        return
    check_local_engine_version_pin(engine_version_pin, backend, engine, engine_binary)
    models = request.get("models") or {}
    check_pdk_version_pin(validate_pdk_version_pin(models), models, backend)
