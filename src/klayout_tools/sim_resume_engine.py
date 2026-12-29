"""The executable a local ``--resume`` may reuse corners from (issue #10329).

``sim_checkpoint``'s fingerprint covers the request, not the engine, so a
local ``ngspice`` sweep interrupted under one executable and resumed under
another -- an upgrade, a rebuild, a changed ``options.ngspice_binary``,
``$KLT_NGSPICE_BINARY`` or ``PATH`` -- reused the first engine's corners
while the report named the second. A local ngspice checkpoint therefore also
records its executable (:func:`local_engine_identity`), and
:func:`open_resume_checkpoint` reuses a recorded corner only under the same
one. Off-host workers and ``xyce`` have no local executable to compare.

A ``batch`` checkpoint must also name this request (issue #10546): its corners
end up in a completion record that vouches for the whole sweep.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import _warn, sim_batch_worker_library
from ._digest import sha256_file
from ._ngspice_launcher import what_runs
from .ngspice_build import engine_version, probe_engine_build
from .sim_batch_shards import resume_request_sha256
from .sim_checkpoint import _Checkpoint, restore_checkpoint
from .sim_echo_checks import OFFHOST_BACKENDS

if TYPE_CHECKING:
    from .sim import _ResolvedSimRequest


def local_engine_identity(ngspice_binary: str | None) -> dict[str, Any] | None:
    """The resume identity of the local ngspice executable ``ngspice_binary``:
    the path ``_resolve_ngspice_binary`` settled on, the binary's content hash
    and its ``--version`` banner -- what a local report already carries as
    ``environment.ngspice_binary`` and ``engine_build``. A rebuilt binary at
    the same path hashes differently. A replacement behind an unchanged
    wrapper with an identical banner goes undetected -- unless the wrapper is
    a launcher whose ``exec`` chain :func:`what_runs` can read (issue
    #11664): the identity then also names the file the chain ends at and
    hashes every file along it, so a rebuilt target -- or an edited launcher
    in between -- is told apart too, and a determinable chain that cannot be
    hashed prevents reuse. One that cannot be read at all still hides a
    replacement with an identical banner. An unreadable field stays ``None``
    and prevents reuse. Returns ``None`` when there is no binary."""
    if ngspice_binary is None:
        return None
    build = probe_engine_build(ngspice_binary) or {}
    identity: dict[str, Any] = {
        "ngspice_binary": ngspice_binary,
        "binary_sha256": build.get("binary_sha256"),
        "version_banner": build.get("version_banner"),
    }
    if build.get("binary_kind") == "launcher":
        identity["launcher_target"] = build.get("launcher_target")
        digests = _chain_digests(ngspice_binary)
        identity["launcher_chain_sha256"] = (
            None if digests is None or None in digests else digests
        )
    return identity


def _chain_digests(ngspice_binary: str) -> list[str | None] | None:
    """The content hash of every file ``ngspice_binary``'s ``exec`` chain
    names, in order (:func:`what_runs`); ``None`` when the chain cannot be
    read or one of its files cannot be hashed, which prevents reuse rather
    than failing the run. A checkpoint written under one chain must not be
    resumed under another, so an edited launcher anywhere along it counts
    too."""
    _, chain = what_runs(ngspice_binary)
    if chain is None:
        return None
    try:
        return [sha256_file(target) for target in chain]
    except OSError:
        return None


def open_resume_checkpoint(
    checkpoint_path: str,
    resume: bool | None,
    fingerprint: Callable[[], str],
    run: _ResolvedSimRequest,
    netlist: Any = None,
) -> tuple[dict[str, dict[str, Any]], str | None, _Checkpoint | None]:
    """Hash the request inputs and open a checkpoint only when resuming.

    Only a local ngspice sweep's checkpoint answers for its executable
    (issue #10329). Whatever it sets aside is announced on stderr: a silent
    rerun is indistinguishable from no checkpoint at all, as for an
    unharvested shard (issue #7115). So is a ``batch`` checkpoint whose
    ``netlist`` snapshot loads a library only the worker reads (#10632)."""
    if not resume:
        return {}, None, None
    key = fingerprint()
    request_sha256 = resume_request_sha256(run.request)
    if worker_checkpoint := sim_batch_worker_library.open_worker_checkpoint(
        checkpoint_path, key, netlist, request_sha256
    ):
        return (
            dict(worker_checkpoint.completed),
            worker_checkpoint.engine_version,
            worker_checkpoint,
        )
    identity = None
    if run.backend not in OFFHOST_BACKENDS and run.engine == "ngspice":
        identity = local_engine_identity(run.ngspice_binary)
    completed, engine_version, checkpoint = restore_checkpoint(
        checkpoint_path,
        key,
        engine_identity=identity,
        request_sha256=request_sha256,
        match_request=run.backend == "batch",
    )
    checkpoint.keyed_by = fingerprint
    if checkpoint.discarded_corners:
        _notice_discarded(
            checkpoint.discarded_corners, checkpoint.recorded_engine_identity, identity
        )
    if checkpoint.superseded_corners:
        _warn.warn(
            f"klt sim: notice: --resume discarded {checkpoint.superseded_corners} "
            "checkpointed corner(s) recorded for a different request "
            "(request_sha256) -- re-running every corner"
        )
    if checkpoint.unverified_init_corners:
        _warn.warn(
            "klt sim: notice: --resume discarded "
            f"{checkpoint.unverified_init_corners} checkpointed corner(s) written "
            "before options.ngspice_init was fingerprinted, with nothing to show "
            "they ran under this request's lines -- re-running every corner"
        )
    return completed, engine_version, checkpoint


def close_resume_checkpoint(checkpoint: _Checkpoint | None, outstanding: int) -> bool:
    """Finish a run's checkpoint: with ``outstanding`` units still unrun it is
    kept for the next ``--resume``, otherwise it is cleared. Returns whether
    it was kept; ``False`` when the run opened no checkpoint."""
    if checkpoint is None:
        return False
    if outstanding:
        return True
    # Nothing left to resume -- remove the checkpoint rather than leave a
    # stale file a future --resume could misread (its fingerprint guard
    # makes that safe even if left behind, but a completed sweep has no
    # reason to leave one).
    checkpoint.clear()
    return False


_NOTICE_FIELD_MAX = 300


def _describe_engine(identity: Any) -> str:
    """``identity`` as the notice prints it: each field cut to
    :data:`_NOTICE_FIELD_MAX` characters (a longer one ends in ``...``), then
    its control characters shown as escapes. A ``checkpoint.json`` may be
    edited or written by anything, so a recorded path must neither drive the
    terminal nor flood the log (issue #10359)."""
    from .cli._stdout_encoding import escaped

    if not isinstance(identity, dict):
        return "an executable the checkpoint does not record (written before #10329)"

    def field(name: str) -> str:
        value = identity.get(name)
        return value if isinstance(value, str) and value else "?"

    def shown(text: str) -> str:
        if len(text) > _NOTICE_FIELD_MAX:
            text = text[: _NOTICE_FIELD_MAX - 3] + "..."
        return escaped(text)

    build = shown(engine_version(field("version_banner")) or "?")
    digest = shown(field("binary_sha256")[:12])
    chain = identity.get("launcher_chain_sha256")
    if isinstance(chain, list) and chain and isinstance(chain[-1], str) and chain[-1]:
        digest += f" (launcher of sha256 {shown(chain[-1][:12])})"
    return f"{shown(field('ngspice_binary'))} ngspice-{build} sha256 {digest}"


def _notice_discarded(completed: int, recorded: Any, current: Any) -> None:
    _warn.warn(
        f"klt sim: notice: --resume discarded {completed} checkpointed "
        f"corner(s) recorded under {_describe_engine(recorded)}; "
        f"{_describe_engine(current)} resolves now -- re-running every corner"
    )
