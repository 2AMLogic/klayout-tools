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

``sim`` keeps the backend vocabulary (``OFFHOST_BACKENDS``), the shared
version comparison and the local engine probe, so those are reached through
a deferred ``from . import sim`` -- ``sim`` imports this module at import
time, and the attribute access also keeps ``sim._probe_engine_version``
patchable, which is how it is tested.
"""

from __future__ import annotations

import os
from typing import Any

from .pdk import PdkNotFoundError, find_pdk
from .sim_errors import SimError

#: Where a collected deck report its ``engine_version`` pin refused is kept
#: (issue #10833): under the client's output directory, beside the unit trees
#: the collection installed. Never ``report.json`` -- that is the report of a
#: run klt vouches for, and this one the pin refused.
UNVOUCHED_REPORT_FILENAME = "report.unvouched.json"

#: ``SimError.details`` key naming that file: the error envelope's
#: ``error.collected_report``.
COLLECTED_REPORT_FIELD = "collected_report"


def check_local_engine_version_pin(
    pin: tuple[int, ...] | None, backend: str, engine: str, binary: str
) -> None:
    """Enforce the pin before any corner runs, where this process can see the
    engine (local backends); a no-op when unset or for off-host backends."""
    from . import sim

    if pin is None or backend in sim.OFFHOST_BACKENDS:
        return
    sim._check_engine_version_pin(
        pin,
        sim._probe_engine_version(engine, binary),
        engine,
        where="the local engine probe",
    )


def check_offhost_engine_version_pin(
    pin: tuple[int, ...] | None,
    backend: str,
    engine: str,
    engine_version: str | None,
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
    report is an error envelope carrying no ``environment.engine_version``."""
    from . import sim

    if pin is None or backend not in sim.OFFHOST_BACKENDS:
        return
    sim._check_engine_version_pin(
        pin, engine_version, engine, where=f"the {backend} runner's report"
    )


def settle_deck_engine_version_pin(
    pin: tuple[int, ...] | None,
    backend: str,
    report: dict[str, Any],
    dry_run: bool,
    submit_only: bool,
    request_dir: str | None = None,
) -> None:
    """Settle a deck-list request's off-host ``engine_version`` pin against
    the document its dispatcher got back (issue #9181): compare a collected
    report, and defer a plan or a receipt to that collection.

    ``dry_run`` / ``submit_only`` name the operation the dispatcher ran,
    which is what identifies ``report``: a ``--dry-run`` plan or a
    ``--submit-only`` receipt. The dispatcher gets one document back from
    every operation and used to run all of them through
    :func:`check_offhost_engine_version_pin`. A plan and a receipt carry no
    ``environment.engine_version`` (nothing ran), so a satisfiable pin failed
    the dry run every time and the submit *after* it had launched the job --
    ``engine_version_unmet``, which reads as "the job did not run on the
    engine you pinned", with the job id on stderr only. A collected report
    (a blocking run or ``--attach``) is still compared there and still fails
    closed on a missing or mismatching version (issue #3625). The plan now
    records the deferral under ``warnings``, which the CLI prints in text
    mode; the receipt keeps its format. Everything a submit or a dry run can
    refuse before any launch -- a malformed pin, a local probe, the pre-submit
    manifest check (:func:`_enforce_published_engine_version_pin`) -- has
    already run by the time the dispatcher calls this.

    A collected report the comparison refuses is kept rather than discarded
    with the error (issue #10833): by then the job is collected and its unit
    trees installed, so :func:`refused_report_error` writes the report beside
    them and the refusal raised names the file. ``request_dir`` is the
    request file's directory -- what the dispatcher resolves a returned
    report's paths against -- and given it, the kept copy is resolved the
    same way; without it the pin's own error propagates as it is.
    """
    from . import sim

    if submit_only:
        return
    if dry_run:
        if pin is not None and backend in sim.OFFHOST_BACKENDS:
            required = ".".join(str(part) for part in pin)
            collector = (
                "a blocking run or --attach"
                if backend == "batch"
                else "the blocking run"
            )
            report["warnings"].append(
                f"engine_version pin {required} is checked when the job is "
                f"collected, not by this dry run: {collector} compares the "
                f"{backend} runner's reported ngspice version with the pin "
                f"and fails closed with {sim.ENGINE_VERSION_UNMET_CODE} on a "
                "mismatch or a missing version"
            )
        return
    try:
        check_offhost_engine_version_pin(
            pin,
            backend,
            "ngspice",
            (report.get("environment") or {}).get("engine_version"),
        )
    except SimError as exc:
        raise refused_report_error(exc, report, request_dir) from exc


def refused_report_error(
    refusal: SimError, report: dict[str, Any], request_dir: str | None
) -> SimError:
    """The pin's ``refusal`` of the collected ``report``, keeping that report.

    Issue #10833: a blocking run or ``--attach`` has collected the job and
    installed its unit trees by the time the pin is compared. Discarding the
    report with the error left the caller with an exit code and no document
    to read the units against, bound to the runner's ``unit.json`` record
    instead. ``report["outdir"]`` is where that collection put them -- the
    client's output directory, absolute, as the collector wrote it, before
    the dispatcher retypes the field for the caller -- so the report is kept
    there: a copy whose ``outdir`` is retyped exactly as the returned
    report's would have been (against ``request_dir``) is written to
    ``<outdir>/<UNVOUCHED_REPORT_FILENAME>``, under its own name because the
    pin refused it and it may say ``status: "pass"``. The error returned
    keeps the refusal's ``code``, says in its message where the report is,
    and carries that path under ``details`` (the error envelope's
    ``error.collected_report``). A copy that cannot be written costs only
    the copy: the message says so and no path is carried. Without
    ``request_dir``, or for a report that names no ``outdir``, nothing is
    written and ``refusal`` is returned as it is."""
    message = str(refusal)
    details: dict[str, Any] = {}
    outdir = report.get("outdir")
    if request_dir is not None and isinstance(outdir, str):
        from .cli.output import write_json_file
        from .sim_list_report import scope_list_outdir

        path = os.path.join(outdir, UNVOUCHED_REPORT_FILENAME)
        try:
            os.makedirs(outdir, exist_ok=True)
            kept = scope_list_outdir(dict(report), outdir, request_dir)
            write_json_file(kept, path)
        except OSError as exc:
            message += (
                "; the report collected before the refusal could not be kept "
                f"at {path} ({exc.strerror or exc})"
            )
        else:
            message += (
                "; the report collected before the refusal was kept at "
                f"{path} -- the pin does not vouch for it"
            )
            details[COLLECTED_REPORT_FIELD] = path
    return SimError(message, code=refusal.code, details=details or None)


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
    instance runs. Shares :func:`klayout_tools.sim._version_satisfies_pin` with
    that check so the two can never disagree about a match, and
    ``runner_version_check`` does not relax it: the pin is a request-level
    requirement, not version-skew policy. A non-``ngspice`` ``engine``
    defers too -- the manifest publishes no identity for any other engine.

    ``models.pdk_version`` has no pre-submit gate here: an off-host backend
    still rejects the field outright (worker-side comparison tracked in
    #3462).
    """
    from . import sim

    images = assessment["images"]
    pin = sim._validate_engine_version_pin(request) if images else None
    if pin is None or str(request.get("engine") or "ngspice") != "ngspice":
        return
    unmet: list[dict[str, Any]] = []
    for image in images:
        found = image.get("ngspice_version")
        if sim._version_satisfies_pin(pin, found) is not False:
            return  # unknown version, or one image satisfies the pin
        unmet.append(image)
    required = ".".join(str(part) for part in pin)
    published = "; ".join(
        f"pdk {image['pdk']}, region {image['region']} running "
        f"ngspice {image['ngspice_version']}"
        for image in unmet
    )
    raise SimError(
        f"backend 'batch' refused before submission: pinned simulator "
        f"unavailable: request requires ngspice {required}; the AMI "
        f"manifest publishes runner images for {published} -- the request was "
        "not submitted and no instance was launched (rebuild the runner image "
        "with the pinned ngspice or drop the pin; the manifest is publication "
        "metadata, so the post-run report comparison stays as the backstop; "
        "see docs/cli/sim.md)",
        code=sim.ENGINE_VERSION_UNMET_CODE,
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
    engine_version_pin: tuple[int, ...] | None,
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
