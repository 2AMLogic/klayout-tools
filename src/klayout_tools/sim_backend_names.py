"""The ``klt sim`` backend names and the refusal of one that is not usable.

Lives outside :mod:`klayout_tools.sim`, which re-exports every name here, so
the list of backends can grow without that module doing so.
"""

from __future__ import annotations

from .sim_batch_service_errors import BACKEND as BATCH_SERVICE
from .sim_batch_service_errors import UNSUPPORTED_CODE
from .sim_errors import SimError

#: Execution backends behind ``run_sim``. ``local`` runs the corner matrix
#: sequentially in-process (the original behaviour). ``local-parallel`` fans
#: the same expanded corner list across a bounded local worker pool (Epic
#: #253 Phase 1) -- corners share nothing (each is a pure function of
#: netlist + models + corner), so this is purely a concurrency seam: same
#: request in, same report out, just faster on a multi-core box. ``remote``
#: (Epic #253 Phase 2, issue #265) provisions one right-sized EC2 instance
#: (``remote_launcher.RemoteLauncher``, #264) and runs the *same*
#: ``local-parallel`` worker-pool code on that box instead of the caller's
#: own cores, via the SSH/SCP push-then-pull transport in
#: :mod:`klayout_tools.remote_transport` -- see ``_run_remote`` and
#: ``docs/design/remote-sim-backend-spike.md`` decisions 2/5. Like
#: ``engine``, ``backend`` is a request *data* field, not part of the JSON
#: shape. Unknown names raise :class:`SimError` before any corner runs,
#: mirroring ``engine`` validation. ``batch`` (issue #2080) submits the
#: same ``local-parallel`` invocation to 2am's EDA batch fleet as an S3 job
#: contract instead of provisioning an instance itself -- see
#: :mod:`klayout_tools.sim_batch` and docs/cli/sim.md's "Batch backend".
#: ``batch-service`` runs the same job on the same fleet through the fleet's
#: launch service, so the submitting host holds no cloud credential -- see
#: :mod:`klayout_tools.sim_batch_service`.
SUPPORTED_BACKENDS = ("local", "local-parallel", "remote", "batch", "batch-service")

#: Host-level default backend (2am#1004): consulted only when neither the
#: ``--backend`` flag nor the request's own ``backend`` field names one. A
#: fleet host that should not run SPICE grids itself (the AWS dispatch
#: workers) sets ``KLT_SIM_BACKEND=batch`` in its daemon environment so every
#: sweep's ``klt sim`` goes to the Spot batch fleet without editing ~20
#: repos' request files. It is a *preference*, not a requirement -- see
#: :func:`resolve_backend` and ``yield_host_default_backend`` for the cases
#: where it steps aside to ``local``.
BACKEND_ENV = "KLT_SIM_BACKEND"


def refuse_unknown_backend(
    backend: str, from_host_default: bool, list_kind: str | None = None
) -> None:
    """Refuse an unsupported backend, naming ``$KLT_SIM_BACKEND`` as source.

    ``list_kind`` names a deck-list or command-list request: those do not go
    through the launch service yet, so ``batch-service`` is refused for one
    by name instead of running it some other way. Callers ask after the
    host-default yield, so a one-entry list the host default only preferred
    to send away runs on this host; a longer one is told how to."""
    if backend not in SUPPORTED_BACKENDS:
        source = f" (from ${BACKEND_ENV})" if from_host_default else ""
        raise SimError(
            f"unsupported backend '{backend}'{source} "
            f"(supported: {', '.join(SUPPORTED_BACKENDS)})"
        )
    if list_kind is not None and backend == BATCH_SERVICE:
        here = (
            f" (selected by ${BACKEND_ENV}; pass --backend local to run this "
            "one on this host)"
            if from_host_default
            else ""
        )
        raise SimError(
            f"backend 'batch-service' does not run {list_kind} requests yet; "
            f"only corner requests go through the launch service{here}",
            code=UNSUPPORTED_CODE,
        )
