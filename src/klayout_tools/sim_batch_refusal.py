"""Fleet launch errors and their evidence for simulation callers."""

from __future__ import annotations

import contextlib
import os
import re
import shlex
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from .sim_batch_contract import (
    BATCH_CONCURRENCY_CAP_CODE,
    BATCH_NO_CAPACITY_CODE,
    BatchError,
)
from .sim_errors import SimError

RETRYABLE_LAUNCH_CODES = frozenset({BATCH_NO_CAPACITY_CODE, BATCH_CONCURRENCY_CAP_CODE})
#: A ``klt sim`` launch whose capacity wait budget ran out before any paid
#: command could be sent (issue #12243). Not a refusal: the fleet said nothing.
BUDGET_EXPIRED_CODE = "batch_launch_budget_expired"
#: Every way a launch ends with its job known unlaunched because the wait for
#: the fleet ran out, so a later pass may launch it.
UNLAUNCHED_LAUNCH_CODES = RETRYABLE_LAUNCH_CODES | {BUDGET_EXPIRED_CODE}
_PROFILE_SLICE = re.compile(r"exceeds the [\w-]+ slice BATCH_[A-Z0-9_]+_MAX_VCPU=")
LAUNCH_UNKNOWN = "batch_launch_unknown"
_DESCRIPTIONS = {
    "spot_pools": "no instance from the Spot pools",
    "instance_cap": "fleet instance cap reached",
    "shared_vcpu_budget": "shared vCPU budget exceeded",
    "profile_vcpu_slice": "profile vCPU slice exceeded",
    "unidentified": "temporary refusal (limit unidentified)",
}


def capacity_limit(stderr: str, returncode: int) -> str | None:
    """Keep the provisioner's historical stderr precedence and exit-75 fallback."""
    if returncode == 76:  # A terminal launch-attempt limit takes precedence.
        return None
    if "no capacity in any of the" in stderr:
        return "spot_pools"
    if "exceeds BATCH_MAX_CONCURRENT_INSTANCES" in stderr:
        return "instance_cap"
    if "exceeds BATCH_MAX_VCPU" in stderr:
        return "shared_vcpu_budget"
    if returncode == 75:
        if _PROFILE_SLICE.search(stderr):
            return "profile_vcpu_slice"
        return "unidentified"
    return None


def reported_limit(output: str) -> str | None:
    """The fleet limit a launcher's output names, whether or not it has exited."""
    limit = capacity_limit(output, 0)
    if limit is None and _PROFILE_SLICE.search(output):
        return "profile_vcpu_slice"
    return limit


def describe_limit(limit: str) -> str:
    return _DESCRIPTIONS[limit]


def capacity_code(limit: str) -> str:
    return (
        BATCH_CONCURRENCY_CAP_CODE
        if limit == "instance_cap"
        else BATCH_NO_CAPACITY_CODE
    )


_POOL_ROW = re.compile(r"([A-Za-z][\w.-]*)\s+([\w.\-?]+)/(subnet-[\w-]+|\?)")


def pool_error_counts(stdout: str) -> dict[str, int]:
    counts: Counter[str] = Counter()
    seen: set[tuple[str, str, str]] = set()
    in_rows = False
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("pools that refused"):
            in_rows = True
        elif in_rows:
            row = _POOL_ROW.fullmatch(line)
            if row is None:
                in_rows = False
                continue
            code, instance, subnet = row.groups()
            key = (code, instance, subnet)
            if key not in seen or "?" in (instance, subnet):
                counts[code] += 1
                seen.add(key)
    return dict(sorted(counts.items()))


def capacity_error(message: str, profile: str, limit: str, stdout: str) -> BatchError:
    counts = pool_error_counts(stdout) if limit == "spot_pools" else {}
    message = re.sub(r"\bsubnet-[A-Za-z0-9-]+", "<subnet>", message)
    message += f" (image profile {profile}: {_DESCRIPTIONS[limit]}"
    if limit == "spot_pools":
        summary = ", ".join(f"{code}={count}" for code, count in counts.items())
        message += (
            f"; pool errors: {summary}"
            if counts
            else "; no per-pool error codes were printed"
        )
    return BatchError(
        message + ")",
        code=capacity_code(limit),
        refusal={"image_profile": profile, "limit": limit, "pool_error_counts": counts},
    )


def unconfirmed_shard_way_out(job_id: str) -> str:
    """What a sharded corner ``--resume`` says of a shard whose paid launch
    timed out unconfirmed and still has no evidence (issue #10665). Its units
    come back ``lost_shard`` with this appended. The request's path is not
    known there, so the command holds a placeholder for it."""
    return (
        "--resume keeps this job and launches nothing for it, however long its "
        "status is absent. To give it up, run `klt sim <request> --cancel "
        f"{job_id}` (replace <request> with the original request file path), then "
        "repeat --resume, which submits its units as a new job. An older "
        "provisioner refuses that cancel (batch_cancel_nothing_to_cancel), and "
        "the job stays held"
    )


class BatchLaunchUnknown(BatchError):
    """The paid launch may still allocate an instance for this job."""

    def __init__(
        self, job_id: str, detail: str, *, recovery_hint: str | None = None
    ) -> None:
        super().__init__(
            f"{detail}. Job {job_id} may still start.",
            code=LAUNCH_UNKNOWN,
            recovery_hint=recovery_hint,
        )
        self.job_id = job_id
        self.attach_target = job_id
        self.deck_ids: tuple[str, ...] = ()

    def sim_recovery(self, request: str, options: Mapping[str, Any]) -> str:
        command = shell_join(["klt", "sim", request])
        job = shell_arg(self.job_id)
        attach = batch_attach_command(
            request,
            self.attach_target,
            {**options, "backend": "batch"},
            deck_ids=self.deck_ids,
        )
        return (
            f"Check `{command} --job-status {job}`, collect with `{attach}`, "
            f"or cancel with `{command} --cancel {job}`. "
            "Without a matching receipt or shard map, `--resume` can submit a new job."
        )


class ShardMapRetired(SimError):
    """``--attach <shard map>`` of a map that is gone beside a completion record
    (issue #12139). Attach reports nothing from the record: ``--resume`` does,
    after checking that it was written for this request and circuit."""

    def __init__(self, manifest_path: str, record: str, *, code: str) -> None:
        self.directory = os.path.dirname(manifest_path) or "."
        super().__init__(
            f"--attach: shard map {manifest_path} does not exist, and {record} "
            "holds the results of a completed run (a run that completes retires "
            "its shard map); nothing was collected. Report them with --resume -o "
            f"{self.directory}, which first checks that they belong to this "
            "request and circuit.",
            code=code,
            carried=(manifest_path, record, self.directory),
        )

    def sim_recovery(self, request: str, options: Mapping[str, Any]) -> str:
        return f"Run `{batch_resume_command(request, self.directory, options)}`."


def refuse_retired_map(manifest_path: str, exc: Exception, *, code: str) -> None:
    """Raise :class:`ShardMapRetired` when ``exc`` says ``manifest_path`` is
    gone and its directory holds a completion record; else return."""
    from .sim_batch_complete import record_path  # deferred: it imports the caller

    record = record_path(os.path.dirname(manifest_path))
    if isinstance(exc, FileNotFoundError) and os.path.isfile(record):
        raise ShardMapRetired(manifest_path, record, code=code) from exc


# Request overrides that an attach may need to match the submitted job.
_ATTACH_FLAGS = (
    ("backend", "--backend"),
    ("hosts", "--hosts"),
    ("max_units_per_job", "--max-units-per-job"),
    ("capacity_retries", "--capacity-retries"),
    ("max_workers", "--max-workers"),
    ("budget_s", "--budget-s"),
    ("pdk_root", "--pdk-root"),
    ("timeout_s", "--timeout-s"),
    ("require_pdk_match", "--require-pdk-match"),
    ("artifacts_dir", "-o"),
)


def batch_attach_command(
    request: str,
    target: str,
    options: Mapping[str, Any],
    *,
    deck_ids: Sequence[str] = (),
) -> str:
    """Repeat submit-time overrides that attach needs to find the same work."""
    argv = ["klt", "sim", request, "--attach", target]
    if not target.endswith(".json"):
        # The request can declare more hosts even if the run followed one job.
        options = {**options, "hosts": 1}
    argv.extend(_flag_argv(_ATTACH_FLAGS, options))
    argv.extend(f"--attach-deck={deck_id}" for deck_id in deck_ids)
    return shell_join(argv)


def batch_resume_command(
    request: str, directory: str, options: Mapping[str, Any]
) -> str:
    """The command that reports a completed run from the record in
    ``directory``, with an attach's overrides and report destinations."""
    options = {**options, "backend": "batch", "artifacts_dir": directory}
    flags = (*_ATTACH_FLAGS, ("plot", "--plot"), ("report_out", "--report-out"))
    return shell_join(["klt", "sim", request, "--resume", *_flag_argv(flags, options)])


def _flag_argv(
    flags: Sequence[tuple[str, str]], options: Mapping[str, Any]
) -> list[str]:
    argv: list[str] = []
    for field, flag in flags:
        value = options.get(field)
        if value is True:
            argv.append(flag)
        elif value is not None and value is not False:
            argv.extend((flag, str(value)))
    return argv


def shell_arg(value: str) -> str:
    """Quote a recovery command's argument on one physical terminal line."""
    from .cli._stdout_encoding import escaped  # ``cli`` imports this module

    if escaped(value) == value:
        return shlex.quote(value)
    # $'...' restores control bytes in the shell without printing them literally.
    text = os.fsencode(value).decode("latin-1").encode("unicode_escape").decode()
    return "$'" + text.replace("'", "\\'") + "'"


def shell_join(argv: Sequence[str]) -> str:
    """``shlex.join`` whose arguments survive the text line's escaping."""
    return " ".join(map(shell_arg, argv))


def unfinished_shard_cause(
    error: BatchError | SimError | None, state: str, job_id: str, manifest_path: str
) -> BatchError | SimError | None:
    """Why a shard is unfinished. A launch an earlier run left unconfirmed is
    unknown too, and every unknown launch attaches through the shard map."""
    if state == "launching" and error is None:
        error = BatchLaunchUnknown(job_id, "An earlier launch is unconfirmed")
    if isinstance(error, BatchLaunchUnknown):
        error.attach_target = manifest_path
    return error


#: What the blocking ``--resume`` of an unconfirmed split submit does, by the
#: kind of unit its request holds.
_RESUME_OUTCOMES = {
    "decks": (
        "It submits the cancelled jobs' decks as new "
        "jobs. A finished job not yet collected is collected under its existing "
        "ID. For a job already collected, by the --collect-partial above for "
        "instance, it reuses the verified passing decks and submits the errored, "
        "timed out or incomplete ones again as new jobs. It also launches shards "
        "never launched and waits on other recorded jobs that may still run."
    ),
    "corners": (
        "It submits the cancelled jobs' corners as new jobs, collects finished "
        "jobs under their existing IDs, launches shards never launched and "
        "waits on other recorded jobs that may still run. It submits no new job "
        "in place of an unconfirmed one you did not cancel."
    ),
}


class SplitSubmitUnconfirmed(SimError):
    """A split ``--submit-only`` that failed with shards left ``launching``
    (issues #12192, #12300). Repeating the submit skips those map rows, so the
    message says so and names every such job; the CLI appends the recovery
    commands. ``units`` is ``"decks"`` or ``"corners"``."""

    def __init__(
        self,
        failure: str,
        job_ids: Sequence[str],
        manifest_path: str,
        *,
        code: str,
        units: str,
    ) -> None:
        super().__init__(
            f"{failure} Re-run the same --submit-only to retry only shards whose "
            "map row is pending or submitted. It launches nothing for a launching "
            "row, whatever --job-status reads. Unconfirmed job(s): "
            f"{', '.join(job_ids)}.",
            code=code,
            carried=(manifest_path,),
        )
        self.manifest_path = manifest_path
        self.job_ids = tuple(job_ids)
        self.units = units

    def sim_recovery(self, request: str, options: Mapping[str, Any]) -> str:
        command = shell_join(["klt", "sim", request])
        attach = batch_attach_command(
            request, self.manifest_path, {**options, "backend": "batch"}
        )
        status, cancel = (
            ", ".join(f"`{command} {flag} {shell_arg(job)}`" for job in self.job_ids)
            for flag in ("--job-status", "--cancel")
        )
        return (
            f"Check each unconfirmed job with {status}. Collect the available work "
            f"with `{attach} --collect-partial`. For each unfinished job you want "
            f"to abandon, run its cancel command ({cancel}). After any cancel "
            "attempt, even an `already finished` refusal, recheck --job-status "
            f"and `{command} --list-jobs` on the same fleet. Keep the map and job "
            "records and repeat both checks until each affected job has no live "
            "instance and reads `cancelled`, `done`, `failed` or `timeout`. "
            "--job-status, --cancel and --list-jobs read the request file without "
            "the submit's flags. If one refuses a `batch` field that a flag "
            "overrode, run them with a copy of the request, saved beside it, that "
            "has the flag's value in that field and the same fleet settings. Keep "
            "the original request and flags for --attach and --resume. "
            "Then repeat the submit command with --resume in place of --submit-only "
            "(same request file, split settings and -o directory). This run blocks "
            f"and can start paid jobs. {_RESUME_OUTCOMES[self.units]}"
        )


@contextlib.contextmanager
def attach_through(manifest_path: str) -> Iterator[None]:
    """Have an unknown shard launch attach through the shard map: ``--attach``
    refuses a bare job ID with ``--hosts`` above 1."""
    try:
        yield
    except BatchLaunchUnknown as exc:
        exc.attach_target = manifest_path
        raise


def refusal_fields(exc: BaseException) -> dict[str, Any]:
    """The structured ``error`` fields of a sim refusal: whatever the refusal
    itself carries (``SimError.details``, issue #10833), with the launch
    evidence recovered across same-code budget, shard and sim wrappers over
    it."""
    fields: dict[str, Any] = dict(getattr(exc, "details", None) or {})
    cause: BaseException | None = exc
    code = getattr(exc, "code", None)
    if code in RETRYABLE_LAUNCH_CODES:
        while isinstance(cause, (SimError, BatchError)) and cause.code == code:
            if isinstance(cause, BatchError) and cause.refusal is not None:
                return {**fields, **cause.refusal}
            cause = cause.__cause__
    return fields


def sim_launch_error(
    exc: BaseException, request: str, options: Mapping[str, Any]
) -> tuple[str, dict[str, Any]]:
    """Return the recovery suffix and additional ``error`` fields for sim. A
    split submit's recovery covers every unconfirmed shard, so it replaces the
    single-job one; ``error.job_id`` still names the first unknown launch."""
    fields = refusal_fields(exc)
    if isinstance(exc, ShardMapRetired):
        return f" {exc.sim_recovery(request, options)}", fields
    recovery: BatchLaunchUnknown | SplitSubmitUnconfirmed | None = None
    if isinstance(exc, SplitSubmitUnconfirmed):
        recovery = exc
    cause: BaseException | None = exc
    while isinstance(cause, (SimError, BatchError)) and cause.code == LAUNCH_UNKNOWN:
        if isinstance(cause, BatchLaunchUnknown):
            fields["job_id"] = cause.job_id
            recovery = recovery or cause
            break
        cause = cause.__cause__
    return (f" {recovery.sim_recovery(request, options)}" if recovery else ""), fields


#: Longest provisioner reason one refusal line carries, in characters: room for
#: a message naming every pool, without letting one line fill a stderr pipe.
REASON_LIMIT = 2000


def one_line_reason(detail: str) -> str:
    """``detail`` as one bounded line a terminal can be given (issue #10649).

    The text is the provisioner's own, so each unprintable character (ESC,
    backspace, BEL) becomes a space and each run of whitespace one space. Past
    :data:`REASON_LIMIT` the middle is dropped and counted: the message opens
    with what failed and ends with the limit klt read it as."""
    text = "".join(char if char.isprintable() else " " for char in detail)
    reason = " ".join(text.split())
    omitted = len(reason) - REASON_LIMIT
    if omitted <= 0:
        return reason
    half = REASON_LIMIT // 2
    return f"{reason[:half]} ... [{omitted} characters omitted] ... {reason[-half:]}"


#: The shared-budget refusal names the hold its launch asked for: ``+ <want>
#: instance(s) of up to <largest configured vCPU> vCPU exceeds
#: BATCH_MAX_VCPU=<limit>`` (2am's ``cmd_launch``). The hold is what every
#: other launch counts while this one decides, so it is the room the fleet
#: needs before the same launch can be admitted.
_SHARED_BUDGET_HOLD = re.compile(
    r"\+ (\d+) instance\(s\) of up to (\d+) vCPU exceeds BATCH_MAX_VCPU="
)


def shared_budget_hold(exc: BatchError) -> int | None:
    """The vCPU a launch refused for the shared budget reserves, else ``None``.

    Read from the refusal's own message, for a refusal whose limit is
    ``shared_vcpu_budget`` (issue #11399): the fleet's own figure for this
    launch, which the client could not otherwise know -- the hold is the
    instance count times the largest type of the fleet's configured pool.
    ``None`` for any other refusal and for a shared-budget refusal worded
    without the figures: nothing is guessed then, and the capacity wait
    stays on its timer."""
    if refusal_fields(exc).get("limit") != "shared_vcpu_budget":
        return None
    hold = _SHARED_BUDGET_HOLD.search(exc.detail)
    if hold is None:
        return None
    return int(hold[1]) * int(hold[2])
