"""Pre-composed deck transport for ``klt sim`` (issue #2804).

`klt sim`'s ``remote`` and ``batch`` backends only accept a `klt sim`
*request* -- klt composes the corner wrapper itself from ``corners.*``,
``analysis`` and ``measurements[]``. This module is the other half of the
contract: a caller whose own harness has **already composed** its per-corner
decks (PDK ``.lib`` section selection, derived ``.meas`` expressions,
per-point ``.param`` s, ``.save`` retention lists) hands klt the deck list
and gets back each deck's raw stdout/stderr and declared output files from
the same off-host capacity. klt supplies the *transport*, never the corner
engine: decks are executed verbatim -- no corner expansion, no deck
composition, no measurement parsing, no pass/fail grading of the circuit.

A request carrying a ``decks`` list is a **deck-list request**; every other
`klt sim` request keeps its corner meaning unchanged (see ``sim.py``'s
detection in ``run_sim``). The same four backends accept it:

- ``local`` runs the units sequentially in this process;
- ``local-parallel`` runs them across a bounded worker pool (the same
  sizing rules as the corner backend, including the
  ``$KLT_SIM_MAX_WORKERS`` cap);
- ``remote`` provisions one EC2 instance (``models.pdk`` selects the AMI,
  exactly as for corners) and pushes the deck closure over SSH/SCP;
- ``batch`` submits one S3 job contract to 2am's EDA fleet.

The off-host dispatch is the same "the worker runs a plain ``klt sim
... --backend local-parallel`` invocation" shape the corner backends use --
the worker's own ``run_sim`` sees the worker-form deck-list request and
lands back in :func:`run_deck_request` on the executing host, so deck
execution is one code path everywhere and is never reimplemented per
transport.

Preservation contract (the point of this module):

- **Deck bytes are never modified.** Unlike the corner path, whose stager
  rewrites ``.include`` directives to flat staged names
  (:mod:`klayout_tools.sim_staging`), a deck ships byte-for-byte. Its
  ``.include``/``.inc`` closure -- and the file of every
  ``.lib <file> <section>`` model reference -- is instead staged at the
  *declared relative paths* inside the unit's own directory, so the
  unmodified directives resolve there. A target that cannot be staged
  that way -- absolute paths outside the PDK roots, ``..``-climbing
  relatives, files that resolve nowhere on the submitting host -- is a
  named error *before* any billable launch, never a silent remote
  failure. ``$VAR``-bearing and PDK-rooted targets stay the executing
  host's to resolve, exactly as in the corner path.
- **Units are isolated.** Every unit runs in its own directory
  (``<outdir>/<id>/``); its deck, declared inputs and include closure are
  copied there under the declared names, so two units may share filenames
  freely. ``ngspice -b <deck>`` runs with that directory as ``cwd``.
- **Streams are evidence.** Each unit's engine stdout and stderr are
  captured as separate **binary** files (``stdout.bin``/``stderr.bin``)
  with no decoding, stripping, or normalization -- byte-for-byte what the
  worker's engine emitted. The result report records per-unit exit code,
  timeout status, engine identity, stream paths, and which declared outputs
  exist vs. are missing. This module never grades a deck; the caller diffs
  its own evidence.

Every failure that can be detected on the submitting host (bad ids, path
traversal, destination collisions, unstageable includes, unsupported engine
or image selection) raises before any upload, SSH push, or fleet launch --
the same "refuse before anything billable" discipline the corner backends
apply.

``sim.py`` imports this module's entry point; submitting a batch job lives
in :mod:`sim_decks_batch`, and polling, collecting and grading one in
:mod:`sim_decks_collect`, both imported lazily.
The shared ``SimError`` comes from ``sim_errors``. Functions import the
remaining ``sim`` helpers when called. Tests patch ``RemoteLauncher`` and
the ``remote_transport``/``sim_batch`` call sites by this module's
namespace, the same way ``tests/test_sim.py`` patches ``sim.RemoteLauncher``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from . import (
    _provenance,
    ngspice_build,
    remote_transport,
    sim_batch,
    sim_deck_expand,
    sim_decks_launch,
    sim_decks_record,
    sim_decks_staging,
    sim_decks_unit_ids,
    sim_memory_cap,
    sim_staging,
    sim_xspice_bridge,
)
from ._jsonnum import is_int, is_number
from .remote_launcher import RemoteLauncher
from .sim_decks_engine import spawn_engine_process
from .sim_decks_record import (
    DECK_STDERR_FILENAME,
    DECK_STDOUT_FILENAME,
    UNIT_RECORD_FILENAME,
)
from .sim_decks_record import UNIT_RECORD_VERSION as UNIT_RECORD_VERSION
from .sim_errors import SimError, ensure_outdir, request_options
from .sim_remote_common import (
    build_remote_environment,
    build_remote_launcher,
    require_remote_config,
    wait_for_remote_ssh,
)
from .sim_spiceinit import (
    add_deck_init_hints,
    validate_ngspice_init,
    write_deck_spiceinit,
)

#: Top-level request field that marks a deck-list request.
DECKS_FIELD = "decks"

#: ``mode`` value every deck-list report carries, so a consumer (and the
#: CLI's text renderer and exit-code mapping) can tell a deck report from a
#: corner report at a glance.
DECK_MODE = "decks"

#: Unit-relative names the runner itself writes (the captured engine
#: streams). No staged file or declared output may claim them -- a stream
#: write would silently overwrite the one, and the other would misreport a
#: stream as a declared output.
_RESERVED_UNIT_NAMES = frozenset(
    {DECK_STDOUT_FILENAME, DECK_STDERR_FILENAME, UNIT_RECORD_FILENAME}
)

#: Exit codes a remote deck job may return with a parseable report on
#: stdout: 0 (every unit passed) and 4 (at least one unit errored/timed
#: out). Exit 1 means "could not run" and stays a transport failure, exactly
#: as for corner jobs.
_REMOTE_DECK_SUCCESS_EXIT_CODES = (0, 4)

#: Request fields that belong to a *corner* request only; a deck-list
#: request declaring any of them is ambiguous about what should run, so it
#: is rejected by name rather than silently ignoring one side.
_CORNER_ONLY_FIELDS = (
    "netlist",
    "netlist_source",
    "corners",
    "analysis",
    "analysis_steps",
    "measurements",
    "monte_carlo",
    "exclude",
)


# --------------------------------------------------------------------------- #
# Request validation -> worker-form unit plans
# --------------------------------------------------------------------------- #


def _is_worker_form(value: Any) -> bool:
    """Is ``value`` (a ``deck``/``inputs[]`` entry) the *worker* form -- the
    ``{"staged": ..., "name": ...}`` object the off-host worker request
    carries -- rather than the caller's plain local path or
    ``{"path": ..., "name": ...}`` input object?"""
    return isinstance(value, dict) and "staged" in value


def _validate_unit_id(unit_id: Any, where: str) -> str:
    """A unit ``id`` doubles as the unit's directory name under ``outdir``,
    so it must be one safe path segment: non-empty, no path separators, no
    ``.``/``..``, no NUL. Spaces and most punctuation are fine -- the deck
    runner spawns the engine with an argv list, never a shell string."""
    if not isinstance(unit_id, str) or not unit_id.strip():
        raise _deck_error(f"{where}.id must be a non-empty string")
    if "/" in unit_id or "\\" in unit_id or "\x00" in unit_id:
        raise _deck_error(
            f"{where}.id ({unit_id!r}) must be a single path segment -- no "
            "path separators"
        )
    if unit_id in (".", ".."):
        raise _deck_error(f"{where}.id ({unit_id!r}) must not be '.' or '..'")
    return unit_id


def _validate_relative_dest(name: Any, where: str) -> str:
    """Validate a unit-relative destination/output path: relative, no
    ``~``, and no empty/``.``/``..`` segments -- the same rule
    :func:`remote_transport._validate_job_relative_name` applies to pushed
    names, so nothing declared by a deck can escape its unit directory."""
    if not isinstance(name, str) or not name:
        raise _deck_error(f"{where} must be a non-empty relative path")
    if os.path.isabs(name) or name.startswith("~"):
        raise _deck_error(f"{where} must be relative, not an absolute path: {name!r}")
    parts = name.replace("\\", "/").split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise _deck_error(
            f"{where} must not contain empty or '.'/'..' path segments: {name!r}"
        )
    return name


def _resolve_local_path(ref: str, *, request_dir: str, where: str) -> str:
    if not isinstance(ref, str) or not ref:
        raise _deck_error(f"{where} must be a non-empty path string")
    path = ref if os.path.isabs(ref) else os.path.join(request_dir, ref)
    if not os.path.isfile(path):
        raise _deck_error(f"{where} does not resolve to a readable file: {path}")
    return path


def _validated_timeout(value: Any, where: str) -> float:
    if not is_number(value) or value <= 0:
        raise _deck_error(f"{where} must be a positive number of seconds")
    return float(value)


def _deck_error(message: str):
    return SimError(message)


def plan_deck_units(
    request: dict[str, Any], *, request_dir: str, allow_worker_form: bool = True
) -> list[dict[str, Any]]:
    """Validate a deck-list request and return its units in **worker form**:
    one dict per unit with every file reference normalized to
    ``{"staged": <source path or staged name>, "name": <unit-relative
    destination>}``, ready for the runner (:func:`run_deck_units`) or the
    transport staging (:func:`_stage_deck_job`).

    Caller form (a request written by a caller): ``deck`` and ``inputs[]``
    entries are local paths (relative ones resolve against ``request_dir``).
    The deck's ``.include``/``.inc`` closure is resolved here -- see this
    module's docstring for the preservation rules -- and attached as the
    unit's ``includes`` entries. This is also where every submitting-host
    check runs, so an invalid deck list fails before any off-host work.

    Worker form (the request document an off-host job carries):
    ``deck``/``inputs[]``/``includes[]`` entries are already
    ``{"staged", "name"}`` objects naming files that sit beside the request
    document (``staged`` resolves against ``request_dir``). No closure scan
    happens -- the closure ships precomputed -- but existence is checked, so
    a truncated upload is a named error on the worker too. Worker form is
    only meaningful on the executing host: with ``allow_worker_form=False``
    (every remote/batch submit) it is rejected by name, so a caller-written
    request can never skip the closure scan on its way to a billable launch.

    Raises ``sim.SimError`` naming the offending ``request.decks[i]`` field
    for every rejection.
    """
    from .sim import DEFAULT_TIMEOUT_S, _validate_threads_per_worker

    decks = request.get(DECKS_FIELD)
    if not isinstance(decks, list) or not decks:
        raise _deck_error(
            f"request.{DECKS_FIELD} must be a non-empty list of deck objects"
        )
    _reject_corner_only_fields(request)
    engine = request.get("engine", "ngspice")
    if engine != "ngspice":
        raise _deck_error(
            f"deck-list requests support engine 'ngspice' only (got {engine!r})"
        )
    hosts = (request.get("remote") or {}).get("hosts", 1)
    if hosts != 1:
        raise _deck_error(
            "remote.hosts sharding is not supported for deck-list requests "
            "-- one off-host job runs the whole deck list across its own "
            "worker pool (options.max_workers)"
        )
    options = request_options(request)  # issue #7720
    default_timeout = DEFAULT_TIMEOUT_S
    if options.get("timeout_s") is not None:
        default_timeout = _validated_timeout(
            options.get("timeout_s"), "request.options.timeout_s"
        )
    # Issue #5738: the deck path honours options.ngspice_init exactly as the
    # corner path does. Validate it here -- plan_deck_units is the check
    # every backend (and the off-host worker's own run) funnels through, so
    # a malformed value is a named error before any unit runs or anything
    # is uploaded, never a silently dropped option.
    ngspice_init_lines = validate_ngspice_init(options.get("ngspice_init"))
    # Issue #9908: the thread pin is the corner path's, validated the same
    # way and by name in the check every backend funnels through.
    _validate_threads_per_worker(options.get("threads_per_worker"))
    roots = sim_staging.host_resolved_roots(request)
    seen_ids = sim_decks_unit_ids.DeckIdClaims()
    units: list[dict[str, Any]] = []
    for index, entry in enumerate(decks):
        where = f"request.{DECKS_FIELD}[{index}]"
        if not isinstance(entry, dict):
            raise _deck_error(f"{where} must be a JSON object")
        unit_id = _validate_unit_id(entry.get("id"), where)
        seen_ids.claim(unit_id, where)
        units.append(
            _plan_one_unit(
                entry,
                unit_id,
                where=where,
                roots=roots,
                request_dir=request_dir,
                default_timeout=default_timeout,
                allow_worker_form=allow_worker_form,
            )
        )
    if ngspice_init_lines:
        sim_decks_launch.refuse_staged_spiceinit(units)
    sim_xspice_bridge.validate_deck_units(units)
    return units


def _reject_corner_only_fields(request: dict[str, Any]) -> None:
    """Refuse the corner request's own fields on a deck-list request: a
    document declaring both is ambiguous about what should run, so it is
    rejected by name rather than silently ignoring one side."""
    for field in _CORNER_ONLY_FIELDS:
        if field in request:
            raise _deck_error(
                f"a deck-list request must not declare {field!r} -- deck-list "
                "requests transport caller-composed decks and take no corner "
                "matrix; move the deck list to its own request document"
            )


def _plan_one_unit(
    entry: dict[str, Any],
    unit_id: str,
    *,
    where: str,
    roots: tuple[str, ...],
    request_dir: str,
    default_timeout: float,
    allow_worker_form: bool = True,
) -> dict[str, Any]:
    """Validate and normalize one deck entry (see :func:`plan_deck_units`
    for the two forms): shared id/timeout/output checks around the
    form-specific file planning."""
    timeout_s = entry.get("timeout_s")
    if timeout_s is not None:
        timeout_s = _validated_timeout(timeout_s, f"{where}.timeout_s")
    else:
        timeout_s = default_timeout
    if _is_worker_form(entry.get("deck")):
        if not allow_worker_form:
            raise _deck_error(
                f"{where}.deck uses the worker {{staged, name}} form, which only "
                "the off-host worker's own request may carry -- a remote/batch "
                "submit takes the deck as a path so its include closure is "
                "validated before launch"
            )
        unit = _plan_worker_unit(entry, request_dir=request_dir, where=where)
    else:
        unit = _plan_caller_unit(
            entry,
            request_dir=request_dir,
            where=where,
            roots=roots,
        )
    unit["id"] = unit_id
    unit["timeout_s"] = timeout_s
    occupied = {unit["deck"]["name"], *(item["name"] for item in unit["inputs"])}
    occupied |= {item["name"] for item in unit["includes"]}
    reserved = occupied & _RESERVED_UNIT_NAMES
    if reserved:
        raise _deck_error(
            f"{where}: staged destination {sorted(reserved)[0]!r} is reserved "
            "for the unit's captured engine stream -- rename the deck, input, "
            "or include"
        )
    occupied |= _RESERVED_UNIT_NAMES
    unit["outputs"] = _validated_outputs(entry, occupied=occupied, where=where)
    return unit


def _validated_outputs(
    entry: dict[str, Any], *, occupied: set[str], where: str
) -> list[str]:
    """The unit's declared output paths: relative, traversal-free, unique,
    and never naming a file the staging itself placed (an "output" that is
    really the untouched input copy would read as stale evidence)."""
    raw = entry.get("outputs", [])
    if not isinstance(raw, list):
        raise _deck_error(f"{where}.outputs must be a list of relative paths")
    outputs: list[str] = []
    for out_index, target in enumerate(raw):
        out_where = f"{where}.outputs[{out_index}]"
        name = _validate_relative_dest(target, out_where)
        if name in outputs:
            raise _deck_error(f"{out_where} ({name!r}) is declared twice")
        if name in occupied:
            raise _deck_error(
                f"{out_where} ({name!r}) collides with a staged deck/input "
                "destination -- declared outputs must be files the engine "
                "writes, not its inputs"
            )
        outputs.append(name)
    return outputs


def _plan_caller_unit(
    entry: dict[str, Any],
    *,
    request_dir: str,
    where: str,
    roots: tuple[str, ...],
) -> dict[str, Any]:
    """Normalize one caller-form unit: resolve local paths, validate
    destinations, and resolve the deck's include closure."""
    if "includes" in entry:
        raise _deck_error(
            f"{where}.includes is internal to the off-host worker request -- "
            "a caller's includes are derived from the deck's own "
            "`.include`/`.inc` directives, never declared"
        )
    deck_ref = entry.get("deck")
    deck_path = _resolve_local_path(
        deck_ref, request_dir=request_dir, where=f"{where}.deck"
    )
    deck_name = _validate_relative_dest(os.path.basename(deck_path), f"{where}.deck")
    occupied: dict[str, str] = {deck_name: os.path.realpath(deck_path)}
    inputs: list[dict[str, Any]] = []
    raw_inputs = entry.get("inputs", [])
    if not isinstance(raw_inputs, list):
        raise _deck_error(f"{where}.inputs must be a list")
    for input_index, item in enumerate(raw_inputs):
        input_where = f"{where}.inputs[{input_index}]"
        if _is_worker_form(item):
            raise _deck_error(
                input_where + " uses the worker {staged, name} form, which only an "
                "off-host worker request may carry"
            )
        if isinstance(item, dict):
            source = item.get("path")
            name = item.get("name", os.path.basename(source or ""))
        else:
            source = item
            name = os.path.basename(source)
        path = _resolve_local_path(
            source, request_dir=request_dir, where=f"{input_where}.path"
        )
        name = _validate_relative_dest(name, f"{input_where}.name")
        _claim_destination(occupied, name, path, where=input_where)
        inputs.append({"staged": path, "name": name})

    includes, host_resolved = _scan_deck_closure(
        deck_path,
        deck_name,
        roots=roots,
        occupied=occupied,
        where=f"{where}.deck",
    )
    return {
        "deck": {"staged": deck_path, "name": deck_name},
        "inputs": inputs,
        "includes": includes,
        "host_resolved": host_resolved,
    }


def _plan_worker_unit(
    entry: dict[str, Any], *, request_dir: str, where: str
) -> dict[str, Any]:
    """Normalize one worker-form unit (an off-host request's own): every
    file reference is ``{"staged", "name"}``; ``staged`` must exist beside
    the request document. No closure scan -- the submitting host already
    resolved it."""
    inputs: list[dict[str, Any]] = []
    occupied: dict[str, str] = {}
    deck_ref = entry.get("deck")
    if not _is_worker_form(deck_ref):
        raise _deck_error(f"{where}.deck must be a JSON object")
    deck = _worker_ref(deck_ref, request_dir=request_dir, where=f"{where}.deck")
    occupied[deck["name"]] = deck["staged"]
    raw_inputs = entry.get("inputs", [])
    if not isinstance(raw_inputs, list):
        raise _deck_error(f"{where}.inputs must be a list")
    for input_index, item in enumerate(raw_inputs):
        input_where = f"{where}.inputs[{input_index}]"
        ref = _worker_ref(item, request_dir=request_dir, where=input_where)
        _claim_destination(occupied, ref["name"], ref["staged"], where=input_where)
        inputs.append(ref)
    raw_includes = entry.get("includes", [])
    if not isinstance(raw_includes, list):
        raise _deck_error(f"{where}.includes must be a list")
    includes = [
        _worker_ref(item, request_dir=request_dir, where=f"{where}.includes[{i}]")
        for i, item in enumerate(raw_includes)
    ]
    for include in includes:
        _claim_destination(
            occupied,
            include["name"],
            include["staged"],
            where=f"{where}.includes",
        )
    return {
        "deck": deck,
        "inputs": inputs,
        "includes": includes,
        "host_resolved": [
            target
            for target in entry.get("host_resolved", [])
            if isinstance(target, str)
        ],
    }


def _worker_ref(value: Any, *, request_dir: str, where: str) -> dict[str, Any]:
    """Validate one worker-form file reference and check its staged source
    exists beside the worker request document."""
    if not isinstance(value, dict):
        raise _deck_error(f"{where} must be a {{'staged', 'name'}} object")
    staged = value.get("staged")
    if not isinstance(staged, str) or not staged:
        raise _deck_error(f"{where}.staged must be a non-empty string")
    path = staged if os.path.isabs(staged) else os.path.join(request_dir, staged)
    if not os.path.isfile(path):
        raise _deck_error(
            f"{where}.staged does not resolve to a readable file beside the "
            f"request document: {path}"
        )
    name = _validate_relative_dest(value.get("name"), f"{where}.name")
    # Resolved against request_dir here, so the copy step never reads it
    # relative to the process cwd.
    return {"staged": path, "name": name}


def _claim_destination(
    occupied: dict[str, str], name: str, source: str, *, where: str
) -> None:
    """One destination per file per unit: two *different* files claiming the
    same unit-relative name is a staging collision (one would silently
    overwrite the other); the same file claiming it twice is deduplicated."""
    real = os.path.realpath(source)
    existing = occupied.get(name)
    if existing is not None and os.path.realpath(existing) != real:
        raise _deck_error(
            f"{where}: destination {name!r} is already claimed by a different "
            "file -- unit destinations (deck name, inputs, staged includes) "
            "must be unique within a unit"
        )
    occupied[name] = source


def _scan_deck_closure(
    deck_path: str,
    deck_name: str,
    *,
    roots: tuple[str, ...],
    occupied: dict[str, str],
    where: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Resolve local references relative to their parent and leave host paths
    in ``host_resolved``. Stage and count each source/destination pair once.

    A file that any ``.lib <file> <section>`` reference reaches is read as
    a library, however the deck reached it (#10528): ngspice reads a
    commented section header in it either way, and a bare ``.include`` of
    a library fails in ngspice with or without one, so there is no stricter
    reading a second visit of the same file could check.
    """
    includes: list[dict[str, Any]] = []
    host_resolved: list[str] = []
    staged_files: set[tuple[str, str]] = set()
    libraries = _library_destinations(deck_path, deck_name, roots=roots, where=where)
    scheduled = {deck_name}
    queue = [(deck_path, deck_name)]
    total_bytes = 0
    while queue:
        path, dest = queue.pop(0)
        raw = _read_closure_file(path, where=where)
        total_bytes += len(raw)
        if total_bytes > sim_staging.MAX_STAGED_BYTES:
            raise SimError(
                f"{where}: include closure exceeds "
                f"{sim_staging.MAX_STAGED_BYTES // (1024 * 1024)} MiB -- keep "
                "a host-resident library tree under the PDK root or behind an "
                "environment variable (e.g. `$PDK_ROOT/...`) so it is not "
                "staged per unit"
            )
        lines = raw.decode("utf-8", errors="replace").splitlines()
        library = dest in libraries
        for index, line in enumerate(lines, start=1):
            directive_target = sim_deck_expand.closure_directive_target(
                line,
                where=f"{where} line {index}",
                library=library,
                lines=lines,
                index=index,
            )
            if directive_target is None:
                continue
            directive, target = directive_target
            staged, host_target = _classify_include_target(
                target,
                origin_path=path,
                origin_dest=dest,
                roots=roots,
                where=f"{where} line {index}",
                directive=directive,
            )
            if host_target is not None:
                host_resolved.append(host_target)
                continue
            assert staged is not None  # _classify_include_target contract
            resolved, rel_dest = staged
            key = (os.path.realpath(resolved), rel_dest)
            if key not in staged_files:
                _claim_destination(
                    occupied, rel_dest, resolved, where=f"{where} line {index}"
                )
                staged_files.add(key)
                includes.append({"staged": resolved, "name": rel_dest})
                if len(includes) > sim_staging.MAX_STAGED_INCLUDES:
                    raise SimError(
                        f"{where}: include closure exceeds "
                        f"{sim_staging.MAX_STAGED_INCLUDES} files -- same remedy "
                        "as the byte cap: keep host-resident libraries under the "
                        "PDK root or behind an environment variable"
                    )
            if directive == "`.lib`":
                libraries.add(rel_dest)
            if rel_dest not in scheduled:
                scheduled.add(rel_dest)
                queue.append((resolved, rel_dest))
    return includes, host_resolved


def _library_destinations(
    deck_path: str, deck_name: str, *, roots: tuple[str, ...], where: str
) -> set[str]:
    """The unit-relative destinations that a ``.lib <file> <section>``
    reference reaches anywhere in the deck's closure.

    Every file is read as a library on this walk, so a commented section
    header cannot stop it before the reference that justifies it. Nothing
    is staged, counted or refused here, and the walk stops at the staging
    caps: the scan that calls this does all three over, and reads as a
    library every destination this returns."""
    destinations: set[str] = set()
    scheduled = {deck_name}
    queue = [(deck_path, deck_name)]
    total_bytes = 0
    while queue:
        path, dest = queue.pop(0)
        try:
            raw = _read_closure_file(path, where=where)
        except SimError:
            continue
        total_bytes += len(raw)
        if (
            total_bytes > sim_staging.MAX_STAGED_BYTES
            or len(scheduled) > sim_staging.MAX_STAGED_INCLUDES
        ):
            break
        lines = raw.decode("utf-8", errors="replace").splitlines()
        for index, line in enumerate(lines, start=1):
            try:
                found = sim_deck_expand.closure_directive_target(
                    line, where=where, library=True, lines=lines, index=index
                )
                if found is None or found[0] == "`pre_osdi`":
                    continue
                staged, _ = _classify_include_target(
                    found[1],
                    origin_path=path,
                    origin_dest=dest,
                    roots=roots,
                    where=where,
                    directive=found[0],
                )
            except SimError:
                continue
            if staged is None:
                continue
            resolved, rel_dest = staged
            if found[0] == "`.lib`":
                destinations.add(rel_dest)
            if rel_dest not in scheduled:
                scheduled.add(rel_dest)
                queue.append((resolved, rel_dest))
    return destinations


def _read_closure_file(path: str, *, where: str) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise SimError(f"{where}: cannot read include target: {exc}") from exc


def _classify_include_target(
    target: str,
    *,
    origin_path: str,
    origin_dest: str,
    roots: tuple[str, ...],
    where: str,
    directive: str = "`.include`",
) -> tuple[tuple[str, str] | None, str | None]:
    """Decide what one ``.include`` target means for the preservation
    contract: ``("staged", (resolved_path, unit_relative_destination)),
    None`` for a target this host stages at its declared relative path, or
    ``(None, target)`` for one the *executing host* resolves (``$VAR`` or
    PDK-rooted). Anything that would need the deck rewritten -- an absolute
    local path, a ``..``-climbing relative, a file that resolves nowhere --
    raises ``SimError`` naming the directive site."""
    if not target or "$" in target:
        return None, target
    expanded = os.path.expanduser(target)
    if os.path.isabs(expanded):
        resolved = os.path.abspath(expanded)
        if any(sim_staging._is_under(resolved, root) for root in roots):
            return None, target
        raise SimError(
            f"{where}: absolute {directive} target {target!r} cannot be "
            "staged without modifying the deck -- reference the file by a "
            "path relative to the deck, or, for a file in the runner's PDK, "
            "write it as `$PDK_ROOT/<relative path>` (the executing host "
            "expands it; the deck bytes are shipped unchanged)"
        )
    resolved = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(origin_path)), expanded)
    )
    if any(sim_staging._is_under(resolved, root) for root in roots):
        return None, target
    rel_dest = os.path.normpath(os.path.join(os.path.dirname(origin_dest), target))
    if rel_dest.startswith(".."):
        raise SimError(
            f"{where}: {directive} target {target!r} climbs above the deck's "
            "directory and cannot be staged without modifying the deck -- "
            "reference the file by a path relative to the deck's own "
            "directory"
        )
    if not os.path.isfile(resolved):
        raise SimError(
            f"{where}: {directive} target {target!r} does not resolve to a "
            f"readable file on this host (looked for '{resolved}'). A "
            "deck-list request ships the deck byte-for-byte, so every "
            "stageable include must exist here -- fix the path, inline the "
            "file, or, if the target is meant to be resolved by the "
            "executing host, name it under the PDK root or through an "
            "environment variable (e.g. `$PDK_ROOT/...`)"
        )
    return (resolved, rel_dest), None


# --------------------------------------------------------------------------- #
# Off-host staging: flat staged names + the worker request document
# --------------------------------------------------------------------------- #


def stage_deck_job(
    request: dict[str, Any], *, request_dir: str
) -> tuple[list[sim_staging.StagedFile], dict[str, Any]]:
    """Build everything an off-host deck job ships: the flat staged file
    list (``sim_staging.StagedFile`` -- the exact shape
    ``remote_transport.JobInput`` and ``sim_batch.BatchJobInput`` both
    consume) and the worker request document to serialize beside them.

    Every staged source was already existence-checked by
    :func:`plan_deck_units` (called here first -- the same preflight the
    remote/batch entry points rely on to refuse before anything billable),
    so the remaining failure mode is an internal-name collision, which
    would mean a klt bug. The worker request's units carry
    ``{"staged": <flat name>, "name": <unit-relative destination>}`` for
    every deck, input, and staged include, plus the ``host_resolved``
    targets left verbatim for provenance.

    Naming and content dedup are
    :class:`sim_decks_staging.DeckStager`'s: files whose bytes are
    identical ship once, under one shared name every unit that needs them
    references (issue #5539), which neither :func:`_copy_unit_files` (it
    copies, never moves) nor :func:`_unit_input_key` (it hashes by
    unit-relative ``name``) can notice.
    """
    units = plan_deck_units(request, request_dir=request_dir, allow_worker_form=False)
    stager = sim_decks_staging.DeckStager(
        reserved=[remote_transport.REMOTE_REQUEST_FILENAME]
    )
    stage = stager.stage
    worker_units: list[dict[str, Any]] = []
    for index, unit in enumerate(units):
        tag = f"u{index}"
        deck_staged = stage(
            unit["deck"]["staged"],
            tag=tag,
            kind="deck",
            label=f"deck {unit['id']}",
        )
        staged_inputs = [
            {
                "staged": stage(
                    item["staged"],
                    tag=tag,
                    kind=f"in{input_index}",
                    label=f"input {item['name']} of {unit['id']}",
                ),
                "name": item["name"],
            }
            for input_index, item in enumerate(unit["inputs"])
        ]
        staged_includes = [
            {
                "staged": stage(
                    item["staged"],
                    tag=tag,
                    kind=f"inc{include_index}",
                    label=f"include {item['name']} of {unit['id']}",
                ),
                "name": item["name"],
            }
            for include_index, item in enumerate(unit["includes"])
        ]
        worker_units.append(
            {
                "id": unit["id"],
                "deck": {"staged": deck_staged, "name": unit["deck"]["name"]},
                "inputs": staged_inputs,
                "includes": staged_includes,
                "outputs": unit["outputs"],
                "timeout_s": unit["timeout_s"],
                "host_resolved": unit.get("host_resolved", []),
            }
        )
    options = request.get("options") or {}
    worker_options = sim_decks_staging.worker_options(options)
    worker_request = {
        "backend": "local-parallel",
        "engine": "ngspice",
        "models": request.get("models") or {},
        DECKS_FIELD: worker_units,
        "options": worker_options,
    }
    return stager.files, worker_request


# --------------------------------------------------------------------------- #
# Local execution: the one deck runner every backend lands in
# --------------------------------------------------------------------------- #


def _copy_unit_files(unit: dict[str, Any], *, unit_dir: str, staging_root: str) -> None:
    """Copy the unit's deck, declared inputs, and staged include closure
    from the staging root into ``unit_dir`` at their declared destinations.
    ``shutil.copyfile`` copies content only -- the bytes the engine reads
    are the bytes that were submitted."""
    refs = (unit["deck"], *unit["inputs"], *unit["includes"])
    for ref in refs:
        source = ref["staged"]
        if not os.path.isabs(source):
            source = os.path.join(staging_root, source)
        dest = os.path.join(unit_dir, ref["name"])
        parent = os.path.dirname(dest)
        if parent:
            os.makedirs(parent, exist_ok=True)
        shutil.copyfile(source, dest)


def run_deck_unit(
    unit: dict[str, Any],
    *,
    unit_dir: str,
    staging_root: str,
    ngspice_binary: str,
    ngspice_init: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Run one deck unit in isolation and return its evidence-first result.

    The unit directory is recreated fresh (a previous run's leftovers must
    never masquerade as this run's outputs), the unit's files are copied
    in, and ``ngspice -b <deck>`` runs with ``unit_dir`` as ``cwd`` --
    exactly the invocation a local ``ngspice -b`` in the caller's own
    harness would be, so its stdout/stderr bytes are comparable evidence.
    ``ngspice_init`` (issue #5738, the already-validated init lines -- see
    ``sim_spiceinit.validate_ngspice_init``) is what klt generates for the
    unit: ``options.ngspice_init``, preceded by the thread pin when one is in
    effect (issue #9908). It is materialized as ``unit_dir/.spiceinit``
    after the unit's files are copied in and before the engine spawns, so
    ``cwd=unit_dir`` makes ngspice read it; a ``.spiceinit`` the unit staged
    itself follows the generated lines
    (:func:`sim_spiceinit.write_deck_spiceinit`).
    Raw bytes go directly to the unit's ``stdout.bin`` / ``stderr.bin``
    (:func:`_spawn_engine`, issue #10199). A timeout keeps the bytes emitted
    before the kill. A spawn failure leaves empty stream files. Engine
    failures are reported as evidence. Raises ``SimError`` if the unit
    directory cannot be created.
    """
    from .sim import _probe_engine_version

    shutil.rmtree(unit_dir, ignore_errors=True)
    ensure_outdir(unit_dir)
    for relative in unit.get("outputs", ()):
        parent = os.path.dirname(os.path.join(unit_dir, relative))
        if parent:
            os.makedirs(parent, exist_ok=True)
    _copy_unit_files(unit, unit_dir=unit_dir, staging_root=staging_root)
    input_key = _unit_input_key(unit, staging_root=unit_dir, path_field="name")
    # Issue #5738: materialize the generated init in the unit's own
    # directory -- `_spawn_engine` runs with cwd=unit_dir, so ngspice reads
    # exactly this file before touching the deck. Only called with lines
    # set: the directory was just recreated (no stale file can exist), and
    # a caller-staged '.spiceinit' input -- the documented pre-#5738
    # workaround -- is the one file klt leaves in place when it writes its
    # own (issue #9908).
    if ngspice_init:
        write_deck_spiceinit(unit_dir, ngspice_init)

    deck_name = unit["deck"]["name"]
    diagnostics: list[dict[str, str]] = []
    started = time.monotonic()
    spawn = _spawn_engine(
        [
            ngspice_binary,
            "-b",
            sim_deck_expand.prepare_run_deck(unit, unit_dir=unit_dir),
        ],
        unit_dir=unit_dir,
        timeout_s=unit["timeout_s"],
        diagnostics=diagnostics,
        binary=ngspice_binary,
    )
    duration_s = round(time.monotonic() - started, 3)

    # `ngspice -b <deck>` prints no version banner, so the stdout extraction
    # finds nothing; ask the binary itself (issue #4543). A unit whose engine
    # never spawned has no engine to attribute and keeps `null`.
    engine_version = ngspice_build.engine_version(
        spawn.stdout.decode("utf-8", errors="replace")
    )
    if engine_version is None and spawn.exit_code is not None:
        engine_version = _probe_engine_version("ngspice", ngspice_binary)
    status = _unit_status(spawn, diagnostics)
    if status == "error" and spawn.exit_code is not None:
        diagnostics.extend(_engine_failure_diagnostics(spawn))
    outputs, missing_outputs = _resolve_declared_outputs(unit, unit_dir=unit_dir)
    result = {
        "id": unit["id"],
        "status": status,
        "exit_code": spawn.exit_code,
        "timed_out": spawn.timed_out,
        "duration_s": duration_s,
        "engine_version": engine_version,
        "deck": deck_name,
        "deck_sha256": _provenance.sha256_file(os.path.join(unit_dir, deck_name)),
        "stdout": os.path.join(unit["id"], DECK_STDOUT_FILENAME),
        "stderr": os.path.join(unit["id"], DECK_STDERR_FILENAME),
        "stdout_sha256": spawn.stdout_sha256,
        "stderr_sha256": spawn.stderr_sha256,
        "outputs": outputs,
        "missing_outputs": missing_outputs,
        "host_resolved": list(unit.get("host_resolved", ())),
        "diagnostics": diagnostics,
    }
    sim_decks_record.write_unit_record(
        unit_dir,
        key={**input_key, "engine_version": engine_version},
        result=result,
        diagnostics=diagnostics,
    )
    return result


# --------------------------------------------------------------------------- #
# Completion records and --resume (issue #3957)
# --------------------------------------------------------------------------- #


def _unit_input_key(
    unit: dict[str, Any], *, staging_root: str, path_field: str = "staged"
) -> dict[str, Any]:
    """The engine-independent part of a unit's resume key: the content
    hashes of its deck, declared inputs and staged include closure (by
    unit-relative name), its declared outputs, and its timeout. A seed the
    caller bakes into the deck is part of ``deck_sha256``. Resume checks
    the source paths. Execution hashes the copies staged in the unit directory
    before launch configuration or the engine can modify them."""

    def hashes(refs: list[dict[str, Any]]) -> dict[str, str | None]:
        return {
            ref["name"]: _provenance.sha256_file(
                os.path.join(staging_root, ref[path_field])
            )
            for ref in refs
        }

    return {
        "engine": "ngspice",
        "deck": unit["deck"]["name"],
        "deck_sha256": hashes([unit["deck"]])[unit["deck"]["name"]],
        "inputs": hashes(unit["inputs"]),
        "includes": hashes(unit["includes"]),
        "outputs": sorted(unit.get("outputs", ())),
        "timeout_s": unit["timeout_s"],
    }


def _keys_match(recorded: Any, current: dict[str, Any]) -> bool:
    """Equal on every field; ``engine_version`` only when the current side
    knows it (the batch fleet's engine cannot be probed before submit)."""
    if not isinstance(recorded, dict):
        return False
    for field, value in current.items():
        if field == "engine_version" and value is None:
            continue
        if recorded.get(field) != value:
            return False
    return True


def _load_complete_unit(
    unit: dict[str, Any], *, unit_dir: str, key: dict[str, Any]
) -> dict[str, Any] | None:
    """The recorded result of a unit that is verifiably complete for ``key``,
    else ``None`` ("not complete -- run it"): its record verifies as
    :func:`sim_decks_record.verified_unit_record` requires (``pass`` only, so
    every declared output is present) and matches ``key``; nothing raises."""
    record = sim_decks_record.verified_unit_record(
        unit, unit_dir=unit_dir, statuses=("pass",)
    )
    if record is None:
        return None
    result = record["result"]
    if result["missing_outputs"] or not _keys_match(record["key"], key):
        return None
    return {**result, "resumed": True}


class _EngineSpawn:
    """What one engine invocation produced: raw stream bytes (empty on a
    spawn failure), the exit code (``None`` when it never ran), and whether
    the unit's timeout killed it."""

    def __init__(
        self,
        *,
        stdout: bytes | None,
        stderr: bytes | None,
        exit_code: int | None,
        timed_out: bool,
    ) -> None:
        self.stdout = stdout or b""
        self.stderr = stderr or b""
        self.stdout_sha256 = (
            hashlib.sha256(stdout).hexdigest() if stdout is not None else None
        )
        self.stderr_sha256 = (
            hashlib.sha256(stderr).hexdigest() if stderr is not None else None
        )
        self.exit_code = exit_code
        self.timed_out = timed_out


def _spawn_engine(
    argv: list[str],
    *,
    unit_dir: str,
    timeout_s: float,
    diagnostics: list[dict[str, str]],
    binary: str,
) -> _EngineSpawn:
    """Run ``ngspice -b <deck>`` in ``unit_dir``, its stdout and stderr going
    straight into the unit's ``stdout.bin`` / ``stderr.bin`` (issue #10199):
    both are open before the engine spawns and are written as it prints, so a
    runner killed from outside still leaves the transcript in the uploaded
    tree. Read back once it is gone, never reopened for writing. A timeout
    keeps the partial output; a spawn failure records a diagnostic and leaves
    both empty. Never raises for anything the engine (or its absence) did."""
    exit_code: int | None = None
    timed_out = False

    def fail(code: str, message: str) -> None:
        diagnostics.append({"severity": "error", "code": code, "message": message})

    with (
        open(os.path.join(unit_dir, DECK_STDOUT_FILENAME), "wb") as out,
        open(os.path.join(unit_dir, DECK_STDERR_FILENAME), "wb") as err,
    ):
        try:
            process = spawn_engine_process(argv, cwd=unit_dir, stdout=out, stderr=err)
        except FileNotFoundError as exc:
            fail("engine_not_found", f"could not launch ngspice ({binary}): {exc}")
            return _EngineSpawn(stdout=b"", stderr=b"", exit_code=None, timed_out=False)
        try:
            exit_code = process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            fail(
                "timeout",
                f"ngspice did not complete within {timeout_s:g}s, killed -- partial "
                "streams preserved",
            )
        finally:
            if exit_code is None:  # timed out, or the runner was interrupted
                process.kill()
                process.wait()
    return _EngineSpawn(
        stdout=_read_stream(unit_dir, DECK_STDOUT_FILENAME),
        stderr=_read_stream(unit_dir, DECK_STDERR_FILENAME),
        exit_code=exit_code,
        timed_out=timed_out,
    )


def _read_stream(unit_dir: str, name: str) -> bytes | None:
    """The bytes on disk in ``<unit_dir>/<name>``: the copy the diagnostics
    and version probe read back once the engine is gone. The file, never
    reopened for writing, is the evidence. A deck can remove its stream."""
    try:
        with open(os.path.join(unit_dir, name), "rb") as handle:
            return handle.read()
    except (FileNotFoundError, IsADirectoryError):
        return None


def _unit_status(spawn: _EngineSpawn, diagnostics: list[dict[str, str]]) -> str:
    """Evidence-first grading: a timeout is its own status, a nonzero
    engine exit is an error (with the code on a diagnostic), exit 0 is a
    pass. The raw streams remain the caller's real evidence either way --
    klt never grades the circuit."""
    if spawn.timed_out:
        return "timeout"
    if spawn.exit_code == 0:
        return "pass"
    if spawn.exit_code is not None:
        diagnostics.append(
            {
                "severity": "error",
                "code": "engine_exit",
                "message": f"ngspice exited with code {spawn.exit_code}",
            }
        )
    return "error"


#: Bytes of each captured stream read for failure classification, and the
#: size of the fallback tail when nothing classifies (issue #4603).
_ENGINE_FAILURE_HEAD_BYTES = 256 * 1024
_ENGINE_FAILURE_TAIL_LINES = 12
_ENGINE_FAILURE_TAIL_CHARS = 1500


def _engine_failure_diagnostics(spawn: _EngineSpawn) -> list[dict[str, str]]:
    """Evidence for a non-zero engine exit (issue #4603): the ngspice
    deck-abort diagnostics ``classify_diagnostics`` finds in the captured
    streams, else a bounded tail of stderr (then stdout) so the cause is
    never only in ``stderr.bin``. Evidence only -- grading is unchanged."""
    from .sim import _NGSPICE_FATAL_CODES, classify_diagnostics

    def decode(payload: bytes) -> str:
        return payload[:_ENGINE_FAILURE_HEAD_BYTES].decode("utf-8", errors="replace")

    stderr_text, stdout_text = decode(spawn.stderr), decode(spawn.stdout)
    combined = f"{stderr_text}\n{stdout_text}"
    fatal = [
        d
        for d in classify_diagnostics(combined)
        if d.get("code") in _NGSPICE_FATAL_CODES
    ]
    if fatal:
        return fatal
    for label, text in (("stderr", stderr_text), ("stdout", stdout_text)):
        lines = [line.rstrip() for line in text.splitlines() if line.strip()]
        if lines:
            tail = "\n".join(lines[-_ENGINE_FAILURE_TAIL_LINES:])
            tail = tail[-_ENGINE_FAILURE_TAIL_CHARS:]
            return [
                {
                    "severity": "error",
                    "code": "engine_output_tail",
                    "message": f"ngspice {label} tail: {tail}",
                }
            ]
    return []


def _resolve_declared_outputs(
    unit: dict[str, Any], *, unit_dir: str
) -> tuple[list[str], list[str]]:
    """Which declared outputs exist after the run: the ones that do are
    reported as ``outputs``, the ones that do not as ``missing_outputs`` --
    a missing output is evidence, never a silent drop."""
    outputs: list[str] = []
    missing_outputs: list[str] = []
    for relative in unit.get("outputs", ()):
        if os.path.isfile(os.path.join(unit_dir, relative)):
            outputs.append(relative)
        else:
            missing_outputs.append(relative)
    return outputs, missing_outputs


def _build_deck_report(
    *,
    units: list[dict[str, Any]],
    results: list[dict[str, Any] | None],
    backend: str,
    outdir: str,
    ngspice_binary: str,
    max_workers: int,
) -> dict[str, Any]:
    """Assemble the deck-list report: request-order units (a timeout or a
    launch failure is folded into its own unit's status, exactly as the
    corner path folds engine failures into the corner's), aggregate counts,
    and the environment block the off-host dispatches extend with their
    ``remote`` sub-block."""
    filled: list[dict[str, Any]] = []
    for unit, result in zip(units, results, strict=False):
        if result is not None:  # pragma: no branch - dispatch fills every slot
            filled.append(result)
            continue
        filled.append(
            _failed_deck_unit(
                unit, "unknown", "unit never ran -- see diagnostics above"
            )
        )
    errored = sum(1 for item in filled if item["status"] == "error")
    timed_out = sum(1 for item in filled if item["status"] == "timeout")
    passed = sum(1 for item in filled if item["status"] == "pass")
    engine_version = next(
        (item["engine_version"] for item in filled if item["engine_version"]),
        None,
    )
    from .sim import SCHEMA_VERSION

    return {
        # Versioned per command (docs/json-contract.md): a deck report is a
        # `klt sim` payload, so it carries `klt sim`'s version; `mode` is
        # the additive discriminator.
        "schema_version": SCHEMA_VERSION,
        "mode": DECK_MODE,
        "backend": backend,
        "engine": "ngspice",
        "status": "error" if (errored or timed_out) else "pass",
        "unit_count": len(filled),
        "passed": passed,
        "errored": errored,
        "timed_out": timed_out,
        "units": filled,
        "outdir": os.path.abspath(outdir),
        "environment": {
            "engine": "ngspice",
            "engine_version": engine_version,
            "ngspice_binary": ngspice_binary,
            "klt_version": _provenance.klt_version(),
            "max_workers": max_workers,
        },
    }


def _run_decks_local(
    units: list[dict[str, Any]],
    *,
    staging_root: str,
    outdir: str,
    ngspice_binary: str,
    max_workers: int,
    backend: str,
    ngspice_init: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Run every unit locally -- serially for ``backend="local"`` (one unit
    at a time, results strictly in request order) or across a bounded
    thread pool for ``local-parallel`` (still reported in request order;
    each unit's fresh directory is its isolation, so pool width changes
    nothing about the evidence). ``ngspice_init`` (issue #5738) is
    materialized per unit by :func:`run_deck_unit`."""
    ensure_outdir(outdir)
    results: list[dict[str, Any] | None] = [None] * len(units)
    if max_workers <= 1 or len(units) <= 1:
        for index, unit in enumerate(units):
            results[index] = run_deck_unit(
                unit,
                unit_dir=os.path.join(outdir, unit["id"]),
                staging_root=staging_root,
                ngspice_binary=ngspice_binary,
                ngspice_init=ngspice_init,
            )
    else:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(units))) as pool:
            futures = {
                pool.submit(
                    run_deck_unit,
                    unit,
                    unit_dir=os.path.join(outdir, unit["id"]),
                    staging_root=staging_root,
                    ngspice_binary=ngspice_binary,
                    ngspice_init=ngspice_init,
                ): index
                for index, unit in enumerate(units)
            }
            for future in as_completed(futures):
                results[futures[future]] = future.result()
    return _build_deck_report(
        units=units,
        results=results,
        backend=backend,
        outdir=outdir,
        ngspice_binary=ngspice_binary,
        max_workers=max_workers,
    )


# --------------------------------------------------------------------------- #
# Remote (EC2) dispatch
# --------------------------------------------------------------------------- #


def _install_unit_trees(
    units: list[dict[str, Any]], *, outdir: str, source_root: str | None
) -> None:
    """Make every unit's ``outdir/<id>/`` reflect *only* this run: each
    unit directory is removed, then -- when ``source_root`` (a fresh
    collection directory holding just what this run brought back) has that
    unit's tree -- replaced by it. ``outdir`` is reused across runs (the
    default ``.klt/sim`` especially), so merging into it would let a
    previous run's streams or outputs masquerade as this run's evidence --
    the off-host analogue of :func:`run_deck_unit` recreating its unit
    directory. Only the request's own unit directories are touched; any
    other content of ``outdir`` is left alone."""
    for unit in units:
        target = os.path.join(outdir, unit["id"])
        shutil.rmtree(target, ignore_errors=True)
        if source_root is None:
            continue
        source = os.path.join(source_root, unit["id"])
        if os.path.isdir(source):
            ensure_outdir(outdir)
            shutil.copytree(source, target)


def _pull_unit_trees(
    units: list[dict[str, Any]],
    *,
    job: remote_transport.JobDescription,
    transport: dict[str, Any],
    outdir: str,
) -> None:
    """Pull the remote job's unit trees into a fresh temp directory and
    install them via :func:`_install_unit_trees`. Every unit directory in
    ``outdir`` is cleared *before* the pull, so a pull that fails (and
    raises ``RemoteTransportError``) leaves no stale tree behind either."""
    _install_unit_trees(units, outdir=outdir, source_root=None)
    with tempfile.TemporaryDirectory(prefix="klt-sim-decks-pull-") as pulled:
        remote_transport.pull_artifacts(
            **transport, local_artifacts_dir=pulled, job=job
        )
        _install_unit_trees(units, outdir=outdir, source_root=pulled)


def _run_decks_remote(
    request: dict[str, Any],
    files: list[sim_staging.StagedFile],
    worker_request: dict[str, Any],
    *,
    outdir: str,
) -> dict[str, Any]:
    """Provision one EC2 instance, push the deck closure plus the worker request, run
    ``klt sim request.json --backend local-parallel --format json`` there (the worker
    lands back in :func:`run_deck_request`), pull the unit trees back, and return the
    worker's report with ``outdir`` repointed at the local collection directory.
    Teardown is guaranteed by ``RemoteLauncher``'s context-manager contract, exactly
    as for corners."""
    from .remote_launcher import RemoteLaunchError

    remote_spec, pdk, ssh_key_path, ssh_user = require_remote_config(request)
    units = worker_request[DECKS_FIELD]

    job_id = f"klt-sim-decks-{uuid.uuid4().hex[:12]}"
    launcher = build_remote_launcher(
        RemoteLauncher,
        pdk=pdk,
        unit_count=len(units),
        job_id=job_id,
        remote_spec=remote_spec,
    )
    job = remote_transport.JobDescription(
        label="klt sim decks",
        inputs=(
            *(
                remote_transport.JobInput(
                    remote_name=item.staged_name,
                    label=item.label,
                    local_path=item.local_path,
                )
                for item in files
            ),
            remote_transport.JobInput(
                remote_name=remote_transport.REMOTE_REQUEST_FILENAME,
                label="request",
                content=json.dumps(worker_request),
            ),
        ),
        command=(
            f"klt sim {remote_transport.REMOTE_REQUEST_FILENAME} "
            "--backend local-parallel --format json"
        ),
        success_exit_codes=_REMOTE_DECK_SUCCESS_EXIT_CODES,
        artifacts_relative_dir=remote_transport.DEFAULT_ARTIFACTS_RELATIVE_DIR,
    )
    # The worker writes every unit under its default artifacts directory (`.klt/sim`
    # beside the pushed request), which `artifacts_relative_dir` above collects --
    # streams are the result, so there is no keep_artifacts switch on this path.
    ssh_timeout_s = remote_spec.get(
        "ssh_timeout_s",
        sum(unit["timeout_s"] for unit in units) + 120.0,
    )
    started = time.monotonic()
    try:
        with launcher:
            info = launcher.provision()
            public_ip = launcher.get_public_ip()
            wait_for_remote_ssh(
                public_ip,
                ssh_user=ssh_user,
                ssh_key_path=ssh_key_path,
                remote_spec=remote_spec,
            )
            spin_up_s = round(time.monotonic() - started, 3)
            remote_job_dir = remote_transport.job_dir(ssh_user, launcher.job_id)
            remote_transport.push_job(
                host=public_ip,
                user=ssh_user,
                identity_file=ssh_key_path,
                remote_job_dir=remote_job_dir,
                job=job,
            )
            transport = {
                "host": public_ip,
                "user": ssh_user,
                "identity_file": ssh_key_path,
                "remote_job_dir": remote_job_dir,
            }
            try:
                report = remote_transport.run_remote_job(
                    **transport, job=job, timeout_s=ssh_timeout_s
                )
            except remote_transport.RemoteTransportError as exc:
                # Recover what the box already wrote *before* the launcher's
                # teardown destroys it -- the remote analogue of batch's
                # `sim_decks_collect.recover_failed`.
                report = _recover_failed_remote_deck_job(
                    exc, worker_request, job=job, transport=transport, outdir=outdir
                )
            else:
                if not (isinstance(report, dict) and report.get("mode") == DECK_MODE):
                    raise SimError(
                        "remote backend failed: the remote klt did not return a "
                        "deck-list report -- is the runner image's klt new "
                        "enough to know deck-list requests?"
                    )
                _pull_unit_trees(units, job=job, transport=transport, outdir=outdir)
                remote_transport.cleanup_job(**transport)
    except (RemoteLaunchError, remote_transport.RemoteTransportError) as exc:
        raise SimError(f"remote backend failed: {exc}") from exc

    report["outdir"] = os.path.abspath(outdir)
    report["backend"] = "remote"
    remote_environment = build_remote_environment(info, spin_up_s=spin_up_s)
    report.setdefault("environment", {})["remote"] = remote_environment
    return report


def _recover_failed_remote_deck_job(
    error: Exception,
    worker_request: dict[str, Any],
    *,
    job: remote_transport.JobDescription,
    transport: dict[str, Any],
    outdir: str,
) -> dict[str, Any]:
    """Best-effort evidence recovery after the remote job's SSH run failed (a dropped
    connection, an unaccepted exit): one ``pull_artifacts`` of the unit trees the worker
    already wrote, then a synthesized ``remote_job_failed`` report naming the transport
    error on every unit. Streams and declared outputs that made it back are reported
    where they landed under ``outdir`` (paths are unit-relative, as always); each unit
    directory is replaced, never merged into, so "recovered" names only what this pull
    actually returned. Never raises -- a recovery problem is recorded on the units while
    the transport failure stays authoritative."""
    message = f"remote job failed: {error}"
    pulled = False
    try:
        _pull_unit_trees(
            worker_request[DECKS_FIELD], job=job, transport=transport, outdir=outdir
        )
        pulled = True
    except (remote_transport.RemoteTransportError, OSError, SimError) as pull_exc:
        message += f" [artifact recovery failed: {pull_exc}]"
    report = _synthesized_deck_report(
        worker_request,
        code="remote_job_failed",
        message=message,
        outdir=outdir,
        environment={},
        backend="remote",
    )
    for unit_report, unit in zip(
        report["units"], worker_request[DECKS_FIELD], strict=True
    ):
        unit_dir = os.path.join(outdir, unit["id"])
        recovered = [
            name
            for name in (DECK_STDOUT_FILENAME, DECK_STDERR_FILENAME)
            if os.path.isfile(os.path.join(unit_dir, name))
        ]
        outputs, missing = _resolve_declared_outputs(unit, unit_dir=unit_dir)
        unit_report["outputs"] = outputs
        unit_report["missing_outputs"] = missing
        if pulled and (
            record := sim_decks_record.verified_unit_record(unit, unit_dir=unit_dir)
        ):
            unit_report.update(sim_decks_record.content_hashes(unit["outputs"], record))
        diagnostic = unit_report["diagnostics"][0]
        diagnostic["message"] += (
            f" (recovered from the instance: {', '.join(recovered)})"
            if recovered
            else " (no unit streams were recovered from the instance)"
        )
    return report


# --------------------------------------------------------------------------- #
# Batch (2am EDA fleet) dispatch
# --------------------------------------------------------------------------- #


def _deck_batch_command(
    version_check: str, worker_request: dict[str, Any], model_names: list[str]
) -> str:
    """The batch job command for a deck-list request: the same preflight +
    ``klt sim --backend local-parallel`` invocation the corner job builds,
    with ``--outdir`` pointed into ``$EDA_OUTPUT_DIR`` **unconditionally**
    (unit streams are the result, not an opt-in artifact) and the report
    redirected to ``report.json`` (stdout is not a clean channel back --
    see ``sim_batch._build_batch_job_spec``). Includes the #5328 capture and
    the registry feature gate the corner job carries (issue #9032); a request
    using none builds the command it built before."""
    return (
        sim_batch._job_stderr_capture_prefix()
        + sim_batch.runner_preflight_script(
            _provenance.klt_version(),
            enforce=version_check == "enforce",
            capture=sim_batch._worker_capture_command(worker_request, model_names),
            required_features=tuple(sim_batch._request_features(worker_request)),
        )
        + sim_batch._deck_preflight_lines()
        + f'klt sim "$EDA_INPUT_DIR/{remote_transport.REMOTE_REQUEST_FILENAME}" '
        "--backend local-parallel --format json"
        f' --outdir "$EDA_OUTPUT_DIR/{sim_batch.BATCH_ARTIFACTS_DIRNAME}"'
        f' > "$EDA_OUTPUT_DIR/{sim_batch.BATCH_REPORT_FILENAME}"'
    )


def _failed_deck_unit(unit: dict[str, Any], code: str, message: str) -> dict[str, Any]:
    """The shared unrun-unit shape for a deck that its job never ran: same
    field-for-field shape as :func:`run_deck_unit`'s result, with the job's
    own failure as the diagnostic -- an unrun unit is indistinguishable,
    downstream, from a unit that ran and errored."""
    return {
        "id": unit["id"],
        "status": "error",
        "exit_code": None,
        "timed_out": False,
        "duration_s": None,
        "engine_version": None,
        "deck": unit["deck"]["name"],
        "deck_sha256": None,
        **sim_decks_record.content_hashes(unit.get("outputs", ())),
        "stdout": os.path.join(unit["id"], DECK_STDOUT_FILENAME),
        "stderr": os.path.join(unit["id"], DECK_STDERR_FILENAME),
        "outputs": [],
        "missing_outputs": list(unit.get("outputs", ())),
        "host_resolved": list(unit.get("host_resolved", ())),
        "diagnostics": [{"severity": "error", "code": code, "message": message}],
    }


def _synthesized_deck_report(
    worker_request: dict[str, Any],
    *,
    code: str,
    message: str,
    outdir: str,
    environment: dict[str, Any],
    runner_code: str | None = None,
    backend: str = "batch",
) -> dict[str, Any]:
    """Every unit of a job that never produced a usable deck report,
    reported through the unrun-unit shape rather than aborting -- the
    client never retries these (a genuine job failure is terminal)."""
    from .sim import SCHEMA_VERSION

    units = [
        _failed_deck_unit(unit, code, message) for unit in worker_request[DECKS_FIELD]
    ]
    if runner_code:
        for unit in units:
            unit["diagnostics"][0]["runner_code"] = runner_code
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": DECK_MODE,
        "backend": backend,
        "engine": "ngspice",
        "status": "error",
        "unit_count": len(units),
        "passed": 0,
        "errored": len(units),
        "timed_out": 0,
        "units": units,
        "outdir": os.path.abspath(outdir),
        "environment": {
            "engine": "ngspice",
            "engine_version": None,
            "klt_version": _provenance.klt_version(),
            "max_workers": None,
            "remote": environment,
        },
    }


# --------------------------------------------------------------------------- #
# Entry point (wired into run_sim by sim.py)
# --------------------------------------------------------------------------- #


def resolve_deck_outdir(artifacts_dir: str | None, request_dir: str) -> str:
    """Resolve the output root shared by deck writes and directory locking."""
    if artifacts_dir is not None:
        return os.path.abspath(artifacts_dir)
    return os.path.join(request_dir, ".klt", "sim")


def _deck_dry_run_report(
    request: dict[str, Any],
    units: list[dict[str, Any]],
    *,
    request_dir: str,
    backend: str,
) -> dict[str, Any]:
    """Report planned deck units after the off-host staging and batch preflight,
    and the pre-launch ``warn`` feature diagnostic, when there is one (#9040)."""
    from . import sim_decks_batch
    from .sim import SCHEMA_VERSION

    staged: list[sim_staging.StagedFile] = []
    prelaunch_fields: dict[str, Any] = {}
    if backend in ("remote", "batch"):
        staged, _worker_request = stage_deck_job(request, request_dir=request_dir)
        if backend == "batch":
            try:
                config, _ceiling = sim_decks_batch.assess_deck_list(
                    request, units, check_runner=True, for_launch=False
                )
                prelaunch_fields = sim_decks_batch.dry_run_fields(request, config)
            except sim_batch.BatchError as exc:
                raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "mode": DECK_MODE,
        "dry_run": True,
        "status": "valid",
        "engine": "ngspice",
        "backend": backend,
        "unit_count": len(units),
        "units": [
            {
                "id": unit["id"],
                "deck": unit["deck"]["name"],
                "outputs": list(unit.get("outputs", ())),
            }
            for unit in units
        ],
        "staged_files": [
            {"name": item.staged_name, "kind": item.label} for item in staged
        ],
        "warnings": [],
    }
    return report | prelaunch_fields


def _run_decks_batch_pending(
    request: dict[str, Any],
    pending: list[dict[str, Any]],
    *,
    request_dir: str,
    backend: str,
    outdir: str,
    ngspice_binary: str,
    capacity_wait_flag: float | None = None,
) -> dict[str, Any]:
    """Submit only the ``pending`` units as one batch job (an empty report
    when a resume left nothing to run), or as one job per slice when the
    split cap cuts them (issue #5378). ``capacity_wait_flag`` reaches every
    launch's report (issue #9944)."""
    if not pending:
        return _build_deck_report(
            units=[],
            results=[],
            backend=backend,
            outdir=outdir,
            ngspice_binary=ngspice_binary,
            max_workers=1,
        )
    pending_ids = {unit["id"] for unit in pending}
    pending_request = {
        **request,
        DECKS_FIELD: [
            entry for entry in request[DECKS_FIELD] if entry.get("id") in pending_ids
        ],
    }
    from . import sim_decks_batch, sim_decks_resume, sim_decks_split

    slices = sim_decks_split.plan_slices(pending_request, pending)
    if len(slices) > 1 or sim_decks_resume.retry_shards():
        return sim_decks_split.run_split(
            request,
            pending_request,
            slices,
            request_dir=request_dir,
            outdir=outdir,
            capacity_wait_flag=capacity_wait_flag,
        )
    files, worker_request = stage_deck_job(pending_request, request_dir=request_dir)
    return sim_decks_batch._run_decks_batch(
        pending_request,
        files,
        worker_request,
        outdir=outdir,
        capacity_wait_flag=capacity_wait_flag,
    )


def _run_decks_offhost(
    request: dict[str, Any],
    units: list[dict[str, Any]],
    pending: list[dict[str, Any]],
    resumed: dict[int, Any],
    *,
    request_dir: str,
    backend: str,
    outdir: str,
    ngspice_binary: str,
    artifacts_dir: str | None,
    resume: bool,
    submit_only: bool,
    attach_job_id: str | None,
    collect_partial: bool = False,
    capacity_wait_flag: float | None = None,
    report_out: str | None = None,
) -> dict[str, Any]:
    """The ``remote`` / ``batch`` leg of :func:`run_deck_request`."""
    from .sim import apply_engine_host

    if backend == "remote":
        files, worker_request = stage_deck_job(request, request_dir=request_dir)
        report = _run_decks_remote(request, files, worker_request, outdir=outdir)
    elif submit_only:
        from . import sim_decks_split_submit

        return sim_decks_split_submit.submit(
            request,
            units,
            request_dir,
            outdir=outdir,
            artifacts_dir=artifacts_dir,
            report_out=report_out,
            capacity_wait_flag=capacity_wait_flag,
        )
    elif attach_job_id is not None:
        from . import sim_decks_split

        _, worker_request = stage_deck_job(request, request_dir=request_dir)
        report = sim_decks_split.attach(
            request,
            worker_request,
            attach_job_id,
            request_dir=request_dir,
            outdir=outdir,
            collect_partial=collect_partial,
        )
    else:
        report = _run_decks_batch_pending(
            request,
            pending,
            request_dir=request_dir,
            backend=backend,
            outdir=outdir,
            ngspice_binary=ngspice_binary,
            capacity_wait_flag=capacity_wait_flag,
        )
    # An older worker can return a complete report with paths alone.
    for result in report.get("units", []):
        if "output_sha256" not in result:
            names = [*result.get("outputs", ()), *result.get("missing_outputs", ())]
            result.update(sim_decks_record.content_hashes(names))
    if resume:
        from . import sim_decks_resume

        sim_decks_resume._apply_resume(report, units, resumed)
    apply_engine_host(report.setdefault("environment", {}), backend=backend)
    return report


def run_deck_request(
    request: dict[str, Any],
    *,
    request_dir: str,
    backend: str,
    max_workers: int | None = None,
    artifacts_dir: str | None = None,
    resume: bool = False,
    submit_only: bool = False,
    attach_job_id: str | None = None,
    dry_run: bool = False,
    collect_partial: bool = False,
    capacity_wait_flag: float | None = None,
    report_out: str | None = None,
) -> dict[str, Any]:
    """Run a deck list and return the report emitted by ``klt sim``.
    The dispatcher rejects corner-only flags. Off-host executors receive
    the CLI worker override in the staged request options.

    The dispatcher folds ``--wait-for-capacity`` into ``batch.capacity_wait_s``
    (#3564); ``capacity_wait_flag`` preserves its flag provenance (#9944).

    Every unit writes its streams and declared outputs under ``artifacts_dir``,
    which defaults to ``.klt/sim/`` next to the request file. A run on
    ``local``/``local-parallel`` pins ngspice's thread count and records its
    launch configuration (:mod:`sim_decks_launch`, issue #9908).

    ``resume`` (``local``/``local-parallel``/``batch``; issue #3957) skips
    every unit whose ``<outdir>/<id>/unit.json`` completion record matches
    the unit's current key and still verifies on disk, and reports it with
    ``resumed: true``; the rest run as usual.

    Batch ``submit_only`` returns a receipt for later ``attach_job_id``
    collection (#3958, #9978). ``report_out`` is the caller's receipt path,
    checked against the actual map by :mod:`sim_decks_split_submit`.
    """
    from . import sim_decks_resume
    from .sim import _resolve_ngspice_binary, apply_engine_host

    if resume and (submit_only or attach_job_id is not None):
        raise SimError(
            "--resume/options.resume cannot be combined with --submit-only or "
            "--attach for a deck-list request -- the submitted job is one "
            "unit of work that is collected whole"
        )
    options = request_options(request)
    if max_workers is not None:
        # The off-host worker receives only the staged JSON, including CLI overrides.
        options = {**options, "max_workers": max_workers}
        request = {**request, "options": options}
    max_workers = options.get("max_workers")
    if max_workers is not None and (not is_int(max_workers) or max_workers < 1):
        raise SimError("options.max_workers must be a positive integer")
    # Issue #8373: refused before any upload or launch, on every backend.
    sim_memory_cap.validate_mem_per_worker_mb(options.get("mem_per_worker_mb"))
    units = plan_deck_units(
        request,
        request_dir=request_dir,
        allow_worker_form=backend not in ("remote", "batch"),
    )
    ngspice_binary = _resolve_ngspice_binary(options, request_dir)
    # Issue #5738: plan_deck_units already rejected a malformed value; this
    # re-read of the (now known-good) option is what threads the lines into
    # the local runner, so each unit's directory gets its .spiceinit.
    ngspice_init_lines = validate_ngspice_init(options.get("ngspice_init"))
    outdir = resolve_deck_outdir(artifacts_dir, request_dir)

    if dry_run:
        return _deck_dry_run_report(
            request, units, request_dir=request_dir, backend=backend
        )

    resumed = sim_decks_resume.resolve_resumed(
        request,
        units,
        resume=resume,
        backend=backend,
        request_dir=request_dir,
        outdir=outdir,
        ngspice_binary=ngspice_binary,
    )
    pending = [unit for index, unit in enumerate(units) if index not in resumed]

    if backend == "remote" or backend == "batch":
        report = _run_decks_offhost(
            request,
            units,
            pending,
            resumed,
            request_dir=request_dir,
            backend=backend,
            outdir=outdir,
            ngspice_binary=ngspice_binary,
            artifacts_dir=artifacts_dir,
            resume=resume,
            submit_only=submit_only,
            attach_job_id=attach_job_id,
            collect_partial=collect_partial,
            capacity_wait_flag=capacity_wait_flag,
            report_out=report_out,
        )

        return add_deck_init_hints(report, ngspice_init_lines)

    # Issue #8373: the memory cap, applied where the deck pool is built.
    workers, pool_env = sim_memory_cap.resolve_deck_pool(backend, max_workers, options)
    launch = sim_decks_launch.resolve(  # issue #9908: pinned where the units run
        options.get("threads_per_worker"), workers, len(pending), ngspice_init_lines
    )
    report = _run_decks_local(
        pending,
        staging_root=request_dir,
        outdir=outdir,
        ngspice_binary=ngspice_binary,
        max_workers=workers,
        backend=backend,
        ngspice_init=launch.init,
    )
    report["environment"].update(pool_env)
    if pending:
        report["environment"].update(launch.environment)
    if resume:
        sim_decks_resume._apply_resume(report, units, resumed)
    apply_engine_host(report["environment"], backend=backend)
    return add_deck_init_hints(report, ngspice_init_lines)
