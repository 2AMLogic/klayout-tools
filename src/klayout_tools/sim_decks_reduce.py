"""Worker-side reduction of deck-list units (``decks[].reduce``, issue #12336).

A unit that declares ``reduce`` runs its deck as usual. Only when ngspice
exits 0 does an operator-approved command then read what the deck wrote (a
transient rawfile, say) and write the unit's declared ``outputs``. The whole
unit runs in a scratch directory outside the ``--outdir`` tree, and
``<outdir>/<id>/`` receives only the declared outputs, the engine's and the
reducer's streams and ``unit.json``. On ``batch`` that tree is what the job
uploads, so an intermediate file never leaves the worker.

The trust model is the command-list one (:mod:`sim_commands`):

1. **Approval comes from outside the request** (``--command-approvals`` /
   ``$KLT_SIM_COMMAND_APPROVALS``): exact interpreter and arguments, plus
   ``bound_inputs``. A reducer's entry must bind the staged code -- the input
   the first non-option argument names -- and every input its arguments name.
2. **Refused before any upload**, and checked again on the worker: the client
   ships the matched entries as a job input, and the bound files are hashed
   once more after the simulation, before the reducer starts.
3. **A trusted-code policy, not isolation.** A deck can run shell commands
   itself.

:func:`approve` is the only thing that lets a unit's reducer start: without the
hashes it records, :func:`after_engine` refuses.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from . import _provenance, sim_decks_layout, sim_include_env
from .sim_decks_engine import spawn_reducer_process
from .sim_decks_record import DECK_STDERR_FILENAME, DECK_STDOUT_FILENAME
from .sim_decks_record import REDUCER_STDERR_FILENAME as STDERR_FILENAME
from .sim_decks_record import REDUCER_STDOUT_FILENAME as STDOUT_FILENAME
from .sim_errors import SimError, ensure_fresh_dir, positive_seconds

# The runner-feature registry imports this module, so ``sim_batch`` and
# ``sim_commands`` are imported where they are used.
if TYPE_CHECKING:
    from . import sim_batch, sim_commands

#: ``decks[]`` entry field, unit-plan field and unit-report field.
FIELD = "reduce"

#: Unit-plan field holding the approved ``{input name: content hash}``. Only
#: :func:`approve` sets it; it is never read from a request.
APPROVED = "reduce_approved_inputs"

#: Job input carrying the approvals the worker checks again.
APPROVALS_FILENAME = "reducer-approvals.json"

#: Worker-side probe of the ``decks[].reduce`` runner feature. A development
#: image can share the release segment yet ignore ``reduce``. A worker that has
#: it refuses an unapproved reducer, even in a dry run.
WORKER_PROBE = """(
    probe=$(mktemp -d) || exit 1
    trap 'rm -rf -- "$probe"' EXIT
    echo '* probe' > "$probe/deck.spice" || exit 1
    cat > "$probe/request.json" <<'KLT_REDUCE_PROBE' || exit 1
{"decks":[{"id":"probe","deck":"deck.spice","outputs":["out"],
 "reduce":{"argv":["true"]}}]}
KLT_REDUCE_PROBE
    out=$(KLT_SIM_COMMAND_APPROVALS= klt sim "$probe/request.json" \\
        --backend local --dry-run --format json 2>&1) || :
    case "$out" in *command_approvals_missing*) exit 0 ;; esac
    exit 1
)"""

_SPEC_KEYS = frozenset({"argv", "timeout_s"})
_STDERR_TAIL_BYTES = 1500

#: ``--command-approvals`` of the run in progress (``None``: the environment).
_APPROVALS_PATH: ContextVar[str | None] = ContextVar(
    "klt_sim_reducer_approvals", default=None
)


def declared(request: dict[str, Any]) -> bool:
    """Whether any deck entry (or planned unit) of ``request`` declares a
    reducer."""
    decks = request.get("decks")
    return isinstance(decks, list) and any(
        isinstance(entry, dict) and entry.get(FIELD) is not None for entry in decks
    )


def parse(entry: dict[str, Any], unit: dict[str, Any], *, where: str) -> None:
    """Validate ``entry``'s ``reduce`` object and set it on the planned
    ``unit``; a unit without one is left untouched."""
    spec = entry.get(FIELD)
    if spec is None:
        return
    where = f"{where}.{FIELD}"
    if not isinstance(spec, dict) or set(spec) - _SPEC_KEYS:
        raise SimError(
            f"{where} must be an object with 'argv' and an optional 'timeout_s'"
        )
    argv = spec.get("argv")
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(arg, str) and arg and "\0" not in arg for arg in argv)
    ):
        raise SimError(f"{where}.argv must be a non-empty list of non-empty strings")
    if not unit["outputs"]:
        raise SimError(
            f"{where} needs at least one entry in the deck's 'outputs' -- the "
            "result the reducer writes"
        )
    refs = (unit["deck"], *unit["inputs"], *unit["includes"])
    names = {ref["name"] for ref in refs} | set(unit["outputs"])
    clash = sorted(names & {STDOUT_FILENAME, STDERR_FILENAME})
    if clash:
        raise SimError(f"{where}: {clash[0]!r} is reserved for the reducer's stream")
    unit[FIELD] = {
        "argv": list(argv),
        "timeout_s": positive_seconds(
            spec.get("timeout_s"), f"{where}.timeout_s", unit["timeout_s"]
        ),
    }


def worker_fields(unit: dict[str, Any]) -> dict[str, Any]:
    """The reducer of a planned unit, for the worker request."""
    return {FIELD: unit[FIELD]} if FIELD in unit else {}


# --------------------------------------------------------------------------- #
# Approval
# --------------------------------------------------------------------------- #


def _load_approvals() -> tuple[sim_commands.CommandApproval, ...]:
    from . import sim_commands

    path = (
        _APPROVALS_PATH.get()
        or os.environ.get(sim_commands.APPROVALS_ENV, "").strip()
        or None
    )
    if path is None:
        raise SimError(
            "a deck 'reduce' step runs staged code and needs trusted approvals "
            "outside the request: pass --command-approvals FILE or set "
            f"${sim_commands.APPROVALS_ENV}",
            code=sim_commands.CODE_APPROVALS_MISSING,
        )
    return sim_commands.load_approvals(path)


def _approval_for(
    approvals: Sequence[sim_commands.CommandApproval],
    unit: dict[str, Any],
    path_of: Callable[[Mapping[str, str]], str],
) -> tuple[sim_commands.CommandApproval, dict[str, str]]:
    """The entry permitting ``unit``'s reducer and the hashes of its inputs
    (``path_of`` locates an input on this host); ``SimError`` when none does."""
    from . import sim_commands

    hashes = {
        ref["name"]: _provenance.content_hash_required(path_of(ref))
        for ref in unit["inputs"]
    }
    argv = unit[FIELD]["argv"]
    named = {arg.removeprefix("./") for arg in argv} & hashes.keys()
    # The code the interpreter reads. The approval itself must pin it: one that
    # pins data alone says nothing about what runs.
    operand = next((arg for arg in argv[1:] if not arg.startswith("-")), "")
    reducer = operand.removeprefix("./")
    for approval in approvals:
        bound = {name for name, _ in approval.bound_inputs}
        if (
            reducer in hashes
            and reducer in bound
            and named <= bound
            and sim_commands._match_step([approval], argv, hashes)
        ):
            return approval, hashes
    raise SimError(
        f"deck unit {unit['id']!r}: reducer ({shlex.join(argv)}) matches no "
        "operator approval -- the first argument after the interpreter that is "
        "not an option must name the staged reducer (an 'inputs' file), and the "
        "interpreter and exact arguments must match an entry whose bound_inputs "
        "pin, by content hash, that reducer and every input the arguments name",
        code=sim_commands.CODE_NOT_APPROVED,
    )


def approve(
    units: list[dict[str, Any]], approvals_path: str | None, *, backend: str
) -> None:
    """Refuse, before anything runs or uploads, a reducer the operator has not
    approved; record the approved input hashes on each reducing unit."""
    _APPROVALS_PATH.set(approvals_path)
    reducing = [unit for unit in units if FIELD in unit]
    if not reducing:
        return
    if backend == "remote":
        raise SimError(
            "decks[].reduce is supported on the 'batch', 'local' and "
            "'local-parallel' backends, not 'remote'"
        )
    approvals = _load_approvals()
    for unit in reducing:
        approval, hashes = _approval_for(approvals, unit, lambda ref: ref["staged"])
        unit[APPROVED] = {name: hashes[name] for name, _ in approval.bound_inputs}


def job_inputs(
    units: list[dict[str, Any]], local_paths: Mapping[str, str]
) -> tuple[sim_batch.BatchJobInput, ...]:
    """The approvals a deck job ships for its worker to check again: only the
    entries these worker-form ``units`` match, narrowed to the arguments they
    run. ``local_paths`` maps a staged name to its source on this host. Empty
    when no unit reduces; refuses an unapproved unit."""
    from . import sim_batch, sim_commands

    reducing = [unit for unit in units if FIELD in unit]
    if not reducing:
        return ()
    approvals = _load_approvals()
    entries: dict[str, dict[str, Any]] = {}
    for unit in reducing:
        approval, _ = _approval_for(
            approvals, unit, lambda ref: local_paths[ref["staged"]]
        )
        entry = entries.setdefault(
            approval.id,
            {
                "id": approval.id,
                "interpreter": approval.interpreter,
                "allowed_arguments": [],
                "bound_inputs": dict(approval.bound_inputs),
            },
        )
        arguments = unit[FIELD]["argv"][1:]
        if arguments not in entry["allowed_arguments"]:
            entry["allowed_arguments"].append(arguments)
    document = {
        "schema_version": sim_commands.APPROVALS_SCHEMA_VERSION,
        "approvals": list(entries.values()),
    }
    return (
        sim_batch.BatchJobInput(
            name=APPROVALS_FILENAME,
            label="reducer approvals",
            content=json.dumps(document),
        ),
    )


def job_flag(worker_request: dict[str, Any]) -> str:
    """The job command's approvals flag; empty when no unit reduces."""
    if not declared(worker_request):
        return ""
    return f' --command-approvals "$EDA_INPUT_DIR/{APPROVALS_FILENAME}"'


# --------------------------------------------------------------------------- #
# Execution
# --------------------------------------------------------------------------- #


def run_unit(
    run_deck_unit: Callable[..., dict[str, Any]],
    unit: dict[str, Any],
    *,
    unit_dir: str,
    **kwargs: Any,
) -> dict[str, Any]:
    """``run_deck_unit`` for one unit. A reducing unit runs in a scratch
    directory and publishes into ``unit_dir``, which starts empty."""
    if FIELD not in unit:
        return run_deck_unit(unit, unit_dir=unit_dir, **kwargs)
    ensure_fresh_dir(unit_dir)
    with tempfile.TemporaryDirectory(
        prefix="klt-sim-reduce-", ignore_cleanup_errors=True
    ) as scratch:
        sim_decks_layout.check_placement([unit], scratch)
        return run_deck_unit(
            unit,
            unit_dir=os.path.join(scratch, unit["id"]),
            publish_dir=unit_dir,
            **kwargs,
        )


def after_engine(
    unit: dict[str, Any],
    *,
    run_dir: str,
    publish_dir: str | None,
    status: str,
    diagnostics: list[dict[str, str]],
) -> tuple[str, dict[str, Any]]:
    """Once the engine is gone: run the reducer of a unit that passed, then
    publish its declared outputs. Returns the unit's status and the report
    fields to add (none for a unit without a reducer)."""
    if publish_dir is None:
        return status, {}
    block: dict[str, Any] = {
        "status": "skipped",
        "exit_code": None,
        "duration_s": None,
        "stdout": None,
        "stderr": None,
        "stdout_sha256": None,
        "stderr_sha256": None,
    }

    def fail(code: str, message: str) -> str:
        diagnostics.append(
            {
                "severity": "error",
                "code": code,
                "message": f"deck unit {unit['id']!r}: {message}",
            }
        )
        return "error"

    if status == "pass":
        try:
            failure = _reduce(
                unit, run_dir=run_dir, publish_dir=publish_dir, block=block
            )
        except OSError as exc:  # one unit's scratch must not sink its siblings
            failure = "reducer_launch_failed", f"could not set up the reducer: {exc}"
        if failure is None:
            block["status"] = "pass"
        else:
            block["status"] = "timeout" if failure[0] == "reducer_timeout" else "error"
            status = fail(*failure)
    for stream, name in (("stdout", STDOUT_FILENAME), ("stderr", STDERR_FILENAME)):
        if block[stream] is not None:  # what a resume verifies them against
            with suppress(OSError):
                path = os.path.join(publish_dir, name)
                block[f"{stream}_sha256"] = _provenance.sha256_file(path)
    for problem in _publish(run_dir, publish_dir, unit["outputs"]):
        status = fail("reducer_publish_failed", f"could not publish {problem}")
    return status, {FIELD: block}


def _digest(path: str) -> str | None:
    try:
        return _provenance.content_hash(path)
    except OSError:
        return None


def _reduce(
    unit: dict[str, Any], *, run_dir: str, publish_dir: str, block: dict[str, Any]
) -> tuple[str, str] | None:
    """Run the reducer in ``run_dir``; ``(code, message)`` when it failed."""
    spec = unit[FIELD]
    approved = unit.get(APPROVED)
    if approved is None:
        return "reducer_not_approved", "the reducer has no operator approval"
    changed = [
        name
        for name, digest in approved.items()
        if _digest(os.path.join(run_dir, name)) != digest
    ]
    if changed:
        return (
            "reducer_not_approved",
            "the reducer did not start: approved input(s) changed during the "
            f"simulation: {', '.join(changed)}",
        )
    for name in (DECK_STDOUT_FILENAME, DECK_STDERR_FILENAME):
        source = os.path.join(publish_dir, name)
        if os.path.isfile(source):  # a deck may remove its own stream
            shutil.copyfile(source, os.path.join(run_dir, name))
    block["stdout"] = os.path.join(unit["id"], STDOUT_FILENAME)
    block["stderr"] = os.path.join(unit["id"], STDERR_FILENAME)
    stderr_path = os.path.join(publish_dir, STDERR_FILENAME)
    started = time.monotonic()
    with (
        open(os.path.join(publish_dir, STDOUT_FILENAME), "wb") as out,
        open(stderr_path, "wb") as err,
    ):
        try:
            process = spawn_reducer_process(
                spec["argv"],
                cwd=run_dir,
                stdout=out,
                stderr=err,
                env=sim_include_env.engine_env(unit.get("pdk_root")),
            )
        except OSError as exc:
            return "reducer_launch_failed", f"could not launch the reducer: {exc}"
        try:
            block["exit_code"] = process.wait(timeout=spec["timeout_s"])
        except subprocess.TimeoutExpired:
            return (
                "reducer_timeout",
                f"the reducer exceeded its {spec['timeout_s']:g}s timeout",
            )
        finally:
            if block["exit_code"] is None:  # timed out, or interrupted
                process.kill()
                process.wait()
            block["duration_s"] = round(time.monotonic() - started, 3)
    if block["exit_code"] != 0:
        return (
            "reducer_failed",
            f"the reducer exited with status {block['exit_code']}" + _tail(stderr_path),
        )
    missing = [
        name
        for name in unit["outputs"]
        if not os.path.isfile(os.path.join(run_dir, name))
    ]
    if missing:
        return (
            "reducer_missing_output",
            f"the reducer exited 0 without the declared output(s): "
            f"{', '.join(missing)}",
        )
    return None


def _tail(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - _STDERR_TAIL_BYTES))
            text = handle.read().decode("utf-8", errors="replace").strip()
    except OSError:
        return ""
    return f"; stderr tail: {text}" if text else ""


def _publish(run_dir: str, publish_dir: str, outputs: list[str]) -> list[str]:
    """Copy the declared outputs that exist -- and nothing else -- into the
    published unit directory, each all or nothing. Returns one message for each
    that could not be copied; that output is left missing."""
    failures = []
    for name in outputs:
        source = os.path.join(run_dir, name)
        if not os.path.isfile(source):
            continue
        dest = os.path.join(publish_dir, name)
        partial = os.path.join(os.path.dirname(dest), f".klt-{uuid.uuid4().hex}")
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            try:
                shutil.copyfile(source, partial)
                os.replace(partial, dest)
            finally:
                with suppress(FileNotFoundError):  # renamed, or never made
                    os.unlink(partial)
        except OSError as exc:
            failures.append(f"{name}: {exc}")
    return failures
