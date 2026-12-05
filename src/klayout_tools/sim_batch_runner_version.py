"""The pre-launch runner/client ``klt`` version gate (issue #2851).

Split out of :mod:`klayout_tools.sim_batch` to keep that module under its
per-file size ratchet.
"""

from __future__ import annotations

from typing import Any

from . import _warn
from .sim_batch_contract import BATCH_RUNNER_MISMATCH_CODE
from .sim_batch_contract_spec import _runner_gate_release
from .sim_batch_image import separate_image_profile
from .sim_errors import SimError


def unknown_runner_warning(client: str) -> str | None:
    """The stderr line for an ``unknown`` published runner under
    ``runner_version_check: "enforce"`` (issue #9009): the client cannot
    compare versions before launch, so the rule the runner will apply is
    stated instead, with the client's major.minor named. The runner's
    version is unknown, so none is named for it.

    ``None`` when the client's own version has no major.minor: such a
    client cannot be pinned at all and the job command refuses it with its
    own error, whatever the runner runs.
    """
    release = _runner_gate_release(client)
    if release is None:
        return None
    return (
        "klt sim: warning: the fleet runner's klt version could not be read "
        "from the published batch image pointer, so it cannot be checked "
        f"against this client (klt {client}) before launch; the runner-side "
        "gate requires the runner's klt major.minor to equal the client's "
        f"({release}) and otherwise refuses the job with exit 87 after the "
        "instance launches -- submit from a client of the runner's "
        "major.minor, or update the runner image (see docs/cli/sim.md)"
    )


def warn_unknown_runner(request: dict[str, Any], assessment: dict[str, Any]) -> None:
    """Warn once per request when the published runner's version is
    ``unknown`` under ``enforce``, then let the submission proceed as
    before: the runner-side preflight still decides on the job instance.

    Silent for a request whose PDK runs on a separate image profile: that
    is unknown by design (:func:`separate_image_profile`), the same silence
    as for ``match``, ``mismatch`` and under ``"warn"``.
    """
    if assessment["status"] != "unknown" or assessment["check"] != "enforce":
        return
    pdk = (request.get("models") or {}).get("pdk")
    if separate_image_profile(str(pdk) if pdk else None):
        return
    warning = unknown_runner_warning(assessment["client_klt_version"])
    if warning is not None:
        _warn.warn(warning)


def _enforce_published_runner_version(
    request: dict[str, Any], assessment: dict[str, Any]
) -> None:
    """Act on :func:`klayout_tools.sim_batch._assess_published_runner`
    before any S3 write or launch: under ``runner_version_check: "enforce"``
    a known mismatch is one request-level :class:`~klayout_tools.sim.SimError`
    with code :data:`BATCH_RUNNER_MISMATCH_CODE` -- nothing is submitted, so
    no instance launches and no per-corner ``batch_job_failed`` diagnostics
    exist. Under ``"warn"`` the same message goes to stderr and the request
    is submitted as before. ``match`` does nothing here; ``unknown`` under
    ``"enforce"`` prints :func:`unknown_runner_warning` and proceeds (issue
    #9009); the runner-side preflight (issue #2719) still decides on the job
    instance."""
    if assessment["status"] != "mismatch":
        warn_unknown_runner(request, assessment)
        return
    message = assessment["message"]
    if assessment["check"] == "enforce":
        raise SimError(
            f"backend 'batch' refused before submission: {message} -- the "
            "request was not submitted and no instance was launched (rebuild "
            "the runner image, use a client of the runner's major.minor, or "
            'set request.batch.runner_version_check to "warn" to submit '
            "anyway; see docs/cli/sim.md)",
            code=BATCH_RUNNER_MISMATCH_CODE,
        )
    _warn.warn(f"klt sim: warning: {message}; submitting anyway")
