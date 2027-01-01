"""What a ``batch-service`` submission states: who is asking, for which issue,
and the request body the launch service stores.

**The charge.** The service charges a request to a repo's monthly compute
budget and proves the claim against an issue in that repo, so both are part of
every submission. The repo is ``--repo``, else ``$LOOM_REPO``, else the git
``origin`` remote of the request's directory. The issue is ``--issue``, else
``$LOOM_ISSUE``, and has no fallback: a submission that cannot name one fails
before anything is sent.

**Replay.** The service treats the job id as an idempotency key: the same id
with the same ``request_digest`` answers with the stored request and holds
nothing twice. :class:`OpenRequests` keeps the job id of each submission this
artifacts directory has not seen finish, keyed by what was asked, so running
the same command again after a lost connection or a stopped client re-attaches
to the request already made instead of paying for a second one.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
import re
import subprocess
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import sim_batch_transport
from .sim_batch_contract import BatchError
from .sim_batch_service_transfer import StagedInput
from .sim_errors import SimError

if TYPE_CHECKING:
    from .sim_batch_contract_spec import BatchJobSpec
    from .sim_batch_estimate import Hold

ENV_REPO = "LOOM_REPO"
ENV_ISSUE = "LOOM_ISSUE"
REPO_REQUIRED_CODE = "batch_service_repo_required"
ISSUE_REQUIRED_CODE = "batch_service_issue_required"
INPUT_LIMIT_CODE = "batch_service_input_limit"

#: Open submissions of one artifacts directory.
OPEN_REQUESTS_FILENAME = "batch-service-requests.json"
_OPEN_REQUESTS_SCHEMA = 1

_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
_REMOTE_RE = re.compile(r"[:/]([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]+?)/?$")
_GIT_TIMEOUT_S = 10.0
_HASH_CHUNK = 1 << 20


@dataclass(frozen=True)
class ServiceOptions:
    """What the ``klt sim`` invocation said about a service submission."""

    repo: str | None = None
    issue: int | None = None
    estimate_only: bool = False


_NO_OPTIONS = ServiceOptions()
_OPTIONS: contextvars.ContextVar[ServiceOptions] = contextvars.ContextVar(
    "klt_sim_batch_service_options", default=_NO_OPTIONS
)


def current_options() -> ServiceOptions:
    return _OPTIONS.get()


@contextlib.contextmanager
def service_options(
    repo: str | None = None, issue: int | None = None, estimate_only: bool = False
) -> Iterator[None]:
    """Scope the invocation's ``--repo`` / ``--issue`` / ``--estimate-only``."""
    token = _OPTIONS.set(ServiceOptions(repo, issue, estimate_only))
    try:
        yield
    finally:
        _OPTIONS.reset(token)


def _origin_repo(cwd: str | None) -> str | None:
    """``owner/name`` of the ``origin`` remote of the checkout at ``cwd``."""
    try:
        result = subprocess.run(
            ["git", "-C", cwd or os.curdir, "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    url = result.stdout.strip().removesuffix(".git")
    match = _REMOTE_RE.search(url)
    return f"{match.group(1)}/{match.group(2)}" if match else None


def resolve_repo(cwd: str | None) -> str:
    """The repo the request is charged to, as ``owner/name``."""
    repo = (
        current_options().repo
        or os.environ.get(ENV_REPO, "").strip()
        or _origin_repo(cwd)
    )
    if not repo:
        raise SimError(
            "backend 'batch-service' needs the repo the run is for: pass --repo "
            f"OWNER/NAME, set ${ENV_REPO}, or run from a checkout with an origin "
            "remote",
            code=REPO_REQUIRED_CODE,
        )
    if not _REPO_RE.fullmatch(repo):
        raise SimError(
            f"backend 'batch-service': {repo!r} is not a repo in OWNER/NAME form",
            code=REPO_REQUIRED_CODE,
        )
    return repo


def resolve_issue() -> int:
    """The issue or pull request number the request is made for."""
    explicit = current_options().issue
    raw: Any = explicit if explicit is not None else os.environ.get(ENV_ISSUE, "")
    text = str(raw).strip().removeprefix("#")
    if not text:
        raise SimError(
            "backend 'batch-service' needs the issue or pull request the run is "
            f"for: pass --issue NUMBER or set ${ENV_ISSUE}. The launch service "
            "charges the run to that issue's repo and records a budget refusal "
            "on it",
            code=ISSUE_REQUIRED_CODE,
        )
    if not text.isascii() or not text.isdigit() or int(text) < 1:
        raise SimError(
            f"backend 'batch-service': {text!r} is not an issue number",
            code=ISSUE_REQUIRED_CODE,
        )
    return int(text)


def canonical_sha256(document: Any) -> str:
    """Hex digest of ``document`` as canonical JSON."""
    text = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(_HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def stage_inputs(
    spec: BatchJobSpec, staging: str, limits: dict[str, Any]
) -> list[StagedInput]:
    """Write ``spec``'s inputs under ``staging`` and describe each for the
    request body, in name order. Refuses, before anything is sent, a set the
    service's published limits would refuse."""
    try:
        root = sim_batch_transport.stage_job_inputs(spec, staging)
    except BatchError as exc:
        raise SimError(f"batch-service backend failed: {exc}", code=exc.code) from exc
    staged: list[StagedInput] = []
    for folder, _dirs, names in os.walk(root):
        for name in names:
            path = os.path.join(folder, name)
            relative = os.path.relpath(path, root).replace(os.sep, "/")
            staged.append(
                StagedInput(relative, path, os.path.getsize(path), _file_sha256(path))
            )
    staged.sort(key=lambda item: item.path)
    for key, measured, unit in (
        ("max_input_files", len(staged), "input files"),
        ("max_input_bytes", sum(item.size for item in staged), "input bytes"),
    ):
        ceiling = limits.get(key)
        if isinstance(ceiling, int) and not isinstance(ceiling, bool):
            if measured > ceiling:
                raise SimError(
                    f"backend 'batch-service': the job has {measured} {unit}, "
                    f"over the launch service's limit of {ceiling}",
                    code=INPUT_LIMIT_CODE,
                )
    return staged


def create_body(
    *,
    job_id: str,
    repo: str,
    issue: int,
    shape: str,
    max_seconds: int,
    units: int,
    spec: BatchJobSpec,
    inputs: Sequence[StagedInput],
    hold: Hold,
    wait_seconds: int | None,
) -> dict[str, Any]:
    """The ``POST /v1/requests`` body for one job.

    ``request_digest`` covers everything the job is: replaying the same job
    id reproduces it, and a changed input under a reused id is refused by the
    service as a conflict instead of being run in the earlier one's place."""
    job: dict[str, Any] = {"kind": "sim", "tool": spec.tool or "ngspice"}
    job["cmd"] = spec.cmd
    for key in ("pdk_variant", "pdk_root", "cores_per_job", "max_launch_attempts"):
        value = getattr(spec, key)
        if value is not None:
            job[key] = value
    body: dict[str, Any] = {
        "idempotency_key": job_id,
        "workload": "sim",
        "job_id": job_id,
        "repo": repo,
        "issue": issue,
        "shape": {
            "name": shape,
            "capacity_class": "spot",
            "max_seconds": max_seconds,
            "can_checkpoint": False,
        },
        "instances": 1,
        "units": units,
        "job": job,
        "inputs": [
            {"path": item.path, "bytes": item.size, "sha256": item.sha256}
            for item in inputs
        ],
    }
    body["request_digest"] = f"sha256:{canonical_sha256(body)}"
    # Outside the digest: neither changes what the job is.
    body["estimate_usd_micros"] = hold.hold_usd_micros
    if wait_seconds is not None:
        body["wait_seconds"] = wait_seconds
    return body


class OpenRequests:
    """Job ids of submissions not yet seen to finish, by what was asked.

    Kept in ``<artifacts dir>/batch-service-requests.json``. An entry is
    written before the request is posted and removed once its outcome is
    collected or final, so a later run of the same request finds the id to
    replay. Without an artifacts directory it lives in memory only.
    """

    def __init__(self, artifacts_dir: str | None) -> None:
        self._path = (
            os.path.join(artifacts_dir, OPEN_REQUESTS_FILENAME)
            if artifacts_dir
            else None
        )
        self._lock = threading.Lock()
        self._memory: dict[str, str] = {}

    def _load(self) -> dict[str, str]:
        if self._path is None:
            return dict(self._memory)
        try:
            with open(self._path, encoding="utf-8") as handle:
                document = json.load(handle)
        except (OSError, ValueError, RecursionError):
            return {}
        entries = document.get("open") if isinstance(document, dict) else None
        if not isinstance(entries, dict):
            return {}
        return {
            key: value
            for key, value in entries.items()
            if isinstance(key, str) and isinstance(value, str)
        }

    def _store(self, entries: dict[str, str]) -> None:
        self._memory = dict(entries)
        if self._path is None:
            return
        document = {"schema_version": _OPEN_REQUESTS_SCHEMA, "open": entries}
        scratch = f"{self._path}.{os.getpid()}.tmp"
        with contextlib.suppress(OSError):  # the record is a convenience
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with open(scratch, "w", encoding="utf-8") as handle:
                json.dump(document, handle, indent=2, sort_keys=True)
            os.replace(scratch, self._path)

    def job_id(self, asked: str, mint: Callable[[], str]) -> tuple[str, bool]:
        """``(job id, replayed)`` for the submission keyed ``asked``: the open
        one's id when there is one, else a newly minted id, recorded."""
        with self._lock:
            entries = self._load()
            if asked in entries:
                return entries[asked], True
            entries[asked] = mint()
            self._store(entries)
            return entries[asked], False

    def close(self, asked: str) -> None:
        """Forget ``asked``: its request is finished, or must not be replayed."""
        with self._lock:
            entries = self._load()
            if entries.pop(asked, None) is not None:
                self._store(entries)
