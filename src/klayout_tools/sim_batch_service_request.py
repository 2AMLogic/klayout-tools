"""What a ``batch-service`` submission states: who is asking, for which issue,
and the request body the launch service stores.

**The charge.** The service charges a request to a repo's monthly compute
budget and proves the claim against an issue in that repo, so both are part of
every submission. The repo is ``--repo``, else ``$LOOM_REPO``, else the git
``origin`` remote of the request's directory. The issue is ``--issue``, else
``$LOOM_ISSUE``, and has no fallback: a submission that cannot name one fails
before anything is sent.

**Replay.** The service treats the job id as an idempotency key: the same id
with the same body answers with the stored request and holds nothing twice.
:func:`asked_key` names what a run asked for, and
:mod:`klayout_tools.sim_batch_service_record` keeps the ids and bodies posted
for it until the result is in.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import sim_batch_transport
from ._jsonnum import is_int
from .sim_batch_contract import BatchError
from .sim_batch_service_transfer import StagedInput
from .sim_errors import SimError

if TYPE_CHECKING:
    from .sim_batch_contract_spec import BatchJobSpec
    from .sim_batch_estimate import Hold
    from .sim_corner_point import CornerPoint

ENV_REPO = "LOOM_REPO"
ENV_ISSUE = "LOOM_ISSUE"
REPO_REQUIRED_CODE = "batch_service_repo_required"
ISSUE_REQUIRED_CODE = "batch_service_issue_required"
INPUT_LIMIT_CODE = "batch_service_input_limit"

#: ``request.batch`` knobs that say how this client waits or what it refuses,
#: and those only ``batch``'s own launch path reads: not what is run. Changing
#: one between runs still re-attaches to the same requests.
_CLIENT_KNOBS = (
    "poll_interval_s",
    "poll_timeout_s",
    "interrupted_grace_s",
    "capacity_wait_s",
    "max_concurrent_jobs",
    "job_ceiling_check",
    # The bound and the split they led to are in each recorded request, which
    # is checked against the limits of the run that replays it.
    "max_job_seconds",
    "max_units_per_job",
    "capacity",  # Spot, or refused before this is asked.
    "capacity_retries",
    "capacity_backoff_cap_s",
    "launch_timeout_s",
    "image_pointer_timeout_s",
    "provision_script_path",
    "bucket",
    "jobs_prefix",
    "profile",
    "region",
)
#: Body keys outside ``request_digest``: what the run may cost and how long it
#: may queue, neither of which changes what is run.
_TERMS = ("request_digest", "estimate_usd_micros", "wait_seconds")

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
    # A derived regrade request may be written outside the original checkout.
    request_dir: str | None = None


_NO_OPTIONS = ServiceOptions()
_OPTIONS: contextvars.ContextVar[ServiceOptions] = contextvars.ContextVar(
    "klt_sim_batch_service_options", default=_NO_OPTIONS
)


def current_options() -> ServiceOptions:
    return _OPTIONS.get()


@contextlib.contextmanager
def service_options(
    repo: str | None = None,
    issue: int | None = None,
    estimate_only: bool = False,
    *,
    request_dir: str | None = None,
) -> Iterator[None]:
    """Scope the invocation's ``--repo`` / ``--issue`` / ``--estimate-only``."""
    token = _OPTIONS.set(ServiceOptions(repo, issue, estimate_only, request_dir))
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
    options = current_options()
    repo = options.repo
    if repo is None:
        repo = os.environ.get(ENV_REPO, "").strip() or _origin_repo(
            options.request_dir or cwd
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


def request_digest(body: dict[str, Any]) -> str:
    """The ``request_digest`` of a request body: everything the job is."""
    job = {key: value for key, value in body.items() if key not in _TERMS}
    return f"sha256:{canonical_sha256(job)}"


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
        if is_int(ceiling) and measured > ceiling:
            raise SimError(
                f"backend 'batch-service': the job has {measured} {unit}, "
                f"over the launch service's limit of {ceiling}",
                code=INPUT_LIMIT_CODE,
            )
    return staged


def execution_request(request: dict[str, Any]) -> dict[str, Any]:
    """``request`` without the knobs that only steer this client. Looking a run
    up, building its jobs and recovering their results all use this one: the
    job's command carries a digest of the request, so a knob left in there
    would make the same simulation look like a changed one."""
    batch_spec = {
        key: value
        for key, value in (request.get("batch") or {}).items()
        if key not in _CLIENT_KNOBS
    }
    return {**request, "batch": batch_spec}


def ordered_points(points: Sequence[CornerPoint]) -> list[CornerPoint]:
    """``points`` with the keys of their maps sorted. A job of a split run is
    sent its points, and the order a request names its rails or parameters in
    must not make them different ones."""
    ordered = []
    for point in map(copy.copy, points):
        for name in ("supply_v", "params", "options"):
            if value := getattr(point, name):
                setattr(point, name, dict(sorted(value.items())))
        ordered.append(point)
    return ordered


def asked_key(
    repo: str, issue: int, request: dict[str, Any], hosts: int, corner_ids: list[str]
) -> str:
    """What a run asks for, as the key its open requests are recorded under.
    Nothing the service publishes is part of it: a changed rate or limit
    between two runs must not hide the first one's requests."""
    return canonical_sha256(
        [repo.lower(), issue, hosts, corner_ids, execution_request(request)]
    )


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

    ``request_digest`` covers everything the job is, so comparing it with a
    recorded body's says whether the job has changed since. The estimate and
    the wait are outside it: neither changes what is run."""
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
    body["request_digest"] = request_digest(body)
    body["estimate_usd_micros"] = hold.hold_usd_micros
    if wait_seconds is not None:
        body["wait_seconds"] = wait_seconds
    return body
