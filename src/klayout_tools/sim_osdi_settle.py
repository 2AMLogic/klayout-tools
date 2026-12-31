"""Settling ``options.osdi_preload`` against the backend that actually runs.

The backend an OSDI list is settled against and the backend that executes
the corners must not be able to disagree. Two steps keep them in step:
:func:`finalize_osdi_preload` settles the list once, as soon as the backend
is first known (issue #3819), and :func:`resettle_osdi_preload_for_local`
re-settles it when a *late* host-default yield steps an off-host default
back to ``local`` (issue #5492). :func:`osdi_runner_environment_fields` is
how a report names the entries the executing host resolved for itself --
each with its declared index and an explicit ``sha256`` slot the ``batch``
backend fills from the runner's own report (issue #5562).

Both halves of that one invariant live here, next to each other, rather than
a thousand lines apart inside ``sim``. ``sim`` owns the backend vocabulary
(``OFFHOST_BACKENDS``) and passes the classification in as ``offhost``, the
same way it hands :func:`sim_op_check.require_echo` the tuple.

The two things a submitter is told about an off-host list are here too:
:func:`refuse_unstaged_offhost_osdi`, and, before anything is submitted,
:func:`disclose_runner_resolved_osdi` for the entries this host neither stages
nor checks (issue #11825).
"""

from __future__ import annotations

from typing import Any

from ._broken_pipe import print_best_effort
from .sim_errors import SimError
from .sim_osdi_manifest import unavailable
from .sim_osdi_pin import resolve_osdi_preload, resolve_request_osdi


def _settle_on_host(
    options: dict[str, Any],
    request_dir: str,
    pdk_root: str | None,
    pdk_variant: str | None,
) -> tuple[tuple[str, ...], list[dict[str, Any]]]:
    """Settle for a run that executes here: every entry is expanded and
    existence-checked now (see :func:`sim_osdi_pin.resolve_osdi_preload`) and
    nothing is deferred to a runner, so no entry can reach a deck
    unresolved."""
    return resolve_osdi_preload(
        options, request_dir, pdk_root=pdk_root, pdk_variant=pdk_variant
    ), []


def refuse_unstaged_offhost_osdi(
    osdi_preload: tuple[str, ...],
    backend: str,
    offhost: bool,
    stage_model_inputs: bool,
) -> None:
    """Refuse an off-host run whose host-local ``.osdi`` files would not reach
    the runner. ``osdi_preload`` holds only those: runner-resolved entries
    (issue #3819) are not in it yet at this point."""
    if not (osdi_preload and offhost and not stage_model_inputs):
        return
    raise SimError(
        f"options.osdi_preload is not supported for backend {backend!r}: "
        "an `.osdi` file is a host-architecture shared library compiled "
        "against this host's ngspice, so it is neither staged to nor "
        "resolved on the off-host instance -- run OSDI-model sweeps with "
        "backend 'local' or 'local-parallel', or set "
        "options.stage_model_inputs: true to upload binaries built for "
        "the runner's platform and ngspice OSDI ABI, or name an "
        "image-baked `.osdi` as `$PDK_ROOT/<rel>` (or under "
        "models.pdk_root) so the runner resolves it"
    )


def finalize_osdi_preload(
    options: dict[str, Any],
    request_dir: str,
    offhost: bool,
    osdi_preload: tuple[str, ...],
    osdi_runner_resolved: dict[int, str],
    pdk_root: str | None = None,
    pdk_variant: str | None = None,
) -> tuple[tuple[str, ...], list[dict[str, Any]]]:
    """Settle ``osdi_preload`` once the backend is known (issue #3819).

    Off-host, the runner-resolved entries are reported by name in
    ``environment.osdi_preload_runner_resolved`` and the already-resolved
    host-local ones stand. A run that stays on this host reads every entry
    here, so the full existence check and expansion apply, exactly as before.

    Each off-host entry carries its ``index`` in the request's *declared*
    ``options.osdi_preload`` (issue #5562). That index is the only sound join
    key for the digest the runner's own report computed
    (:func:`klayout_tools.sim_batch_features.attach_runner_osdi_digests`): a
    declared list may name the same entry twice, which makes a match on the
    entry string ambiguous where the index never is. It is reported, not
    merely passed, so a consumer can relate an entry back to
    ``options.osdi_preload[index]`` for itself.
    """
    if not offhost:
        return _settle_on_host(options, request_dir, pdk_root, pdk_variant)
    return osdi_preload, [
        {
            "entry": options["osdi_preload"][index],
            "index": index,
            "reason": reason,
        }
        for index, reason in sorted(osdi_runner_resolved.items())
    ]


def resettle_osdi_preload_for_local(
    request: dict[str, Any],
    request_dir: str,
    backend: str,
    engine: str,
    engine_binary: str,
) -> tuple[tuple[str, ...], list[dict[str, Any]]]:
    """Resolve the whole list after an off-host default yields to local execution.

    Both staged files and runner-resolved references now execute on this host.
    Check their existence, declared order, and compatibility with local ngspice
    before dispatching any corner.
    """
    osdi_preload = resolve_request_osdi(request, request_dir)
    # Deferred import: ``sim`` imports this module at import time, and the
    # ABI pre-check lives there because it needs ``sim``'s engine-version
    # probe. Reaching it through the module object also keeps it patchable
    # as ``sim._check_local_osdi_abi``, which is how it is tested.
    from . import sim

    sim._check_local_osdi_abi(osdi_preload, backend, engine, engine_binary)
    return osdi_preload, []


def osdi_runner_environment_fields(
    osdi_runner_environment: list[dict[str, Any]],
) -> dict[str, Any]:
    """The ``environment`` fragment for runner-resolved ``.osdi`` entries.

    Every entry carries an explicit ``sha256`` (issue #5562), ``None`` here:
    the digest is the runner's to report, and on ``batch`` it is joined on
    afterwards from the runner's own inner report
    (:func:`klayout_tools.sim_batch_features.attach_runner_osdi_digests`).
    A *present* ``null`` is the point -- a missing field invites a consumer to
    substitute the submitting host's hash of a file the runner never read,
    which would describe the wrong bytes; ``null`` says "unknown" and cannot
    be mistaken for evidence. Entries are copied rather than annotated in
    place, so the settled list stays the record of what was settled.

    ``build`` (issue #12279) is the runner's to report in the same way, and
    is likewise joined on by ``batch``.
    """
    if not osdi_runner_environment:
        return {}
    return {
        "osdi_preload_runner_resolved": [
            {**entry, "sha256": None, "build": unavailable("not_established")}
            for entry in osdi_runner_environment
        ]
    }


def disclose_runner_resolved_osdi(
    osdi_runner_environment: list[dict[str, Any]],
    stage_model_inputs: bool,
    dry_run: bool,
) -> list[str]:
    """One notice per runner-resolved *string* ``options.osdi_preload`` entry
    (issue #11825): nothing here stages or existence-checks it, so a request
    can look complete while the runner image does not have the file.

    ``osdi_runner_environment`` is the settled list for the final backend, so
    it is empty for a run that executes on this host. A ``pdk_relative``
    object is not named: staged, it is not in the list; unstaged, it already
    asks for the runner's own install.

    A real run prints the notices here, directly: a deferred ``klt: warning:``
    would reach a ``--format json`` submitter only with the job's result, or
    never if the run fails. A dry run prints nothing, because the returned
    lines go into its report's ``warnings[]``.
    """
    remedy = (
        "; to stage this host's PDK copy, set models.pdk and write the entry as "
        '{"pdk_relative": "<path inside the PDK variant>"}'
        if stage_model_inputs
        else ""
    )
    notices = [
        f"options.osdi_preload[{item['index']}] {item['entry']!r} resolves on "
        f"the runner: it is not staged or checked on this host{remedy}"
        for item in osdi_runner_environment
        if isinstance(item["entry"], str)
    ]
    if not dry_run:
        for notice in notices:
            print_best_effort(f"klt sim: notice: {notice}")
    return notices
