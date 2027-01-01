"""Compare kept corner decks without changing their local replay paths (#12435)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ._digest import normalize_sha256
from ._report_verify import get_path, load_committed_report, resolve_committed_path
from .sim_artifact_paths import report_entries
from .sim_batch_features import _joined_osdi_sha256
from .sim_batch_fleet_rollups import RECORD_STATUS, RECORD_UNKNOWN, job_records
from .sim_batch_kept_artifacts import _INCLUDE, _include_path, _read
from .sim_closure_paths import entry_path
from .sim_errors import SimError
from .sim_include_digest import RUNNER_SHA256, _job_digest
from .sim_netlist_scope import RUNNER_CLOSURE
from .sim_replay_init import DIGEST, agree, settings


def _load(path: str, corner_id: str) -> tuple[str, str, dict[str, Any]]:
    """The corner's deck path, deck text and recorded inputs."""
    report = load_committed_report(path, SimError)
    matches = [
        c
        for c in report_entries(report.get("corners"))
        if c.get("corner_id") == corner_id
    ]
    if len(matches) != 1:
        raise SimError(f"{path}: expected exactly one corner with id {corner_id!r}")
    deck = _deck_path(report, matches[0], path)
    text = _read(Path(deck)) if os.path.isfile(deck) else None
    if not text:
        raise SimError(f"{path}: cannot read a nonempty deck for corner {corner_id!r}")
    return os.path.realpath(deck), text, _inputs(report, matches[0], path)


def _deck_path(report: dict[str, Any], corner: dict[str, Any], path: str) -> str:
    """Where the report says the deck is. ``--portable-paths`` names it
    relative to ``outdir``, which is withheld when outside the checkout. A
    file of that name beside the report can belong to another run."""
    name = get_path(corner, ("artifacts", "deck"))
    if not isinstance(name, str) or not name:
        raise SimError(f"{path}: no kept deck for corner {corner['corner_id']!r}")
    if os.path.isabs(name):
        return name
    outdir = corner.get("outdir", report.get("outdir"))
    base = (
        resolve_committed_path(outdir, report_path=path)
        if isinstance(outdir, dict)
        else None
    )
    if base is None:
        raise SimError(
            f"{path}: cannot locate the deck {name!r}: the report does not place its "
            "output directory in the Git checkout that holds the report. Collect "
            "again with -o inside the checkout, or without --portable-paths"
        )
    return os.path.join(base, name)


def _job(
    report: dict[str, Any], corner: dict[str, Any], path: str
) -> dict[str, Any] | None:
    """The record of the job that ran ``corner``: ``{}`` when no batch job
    did, ``None`` when the report kept no record of it.

    A resumed report describes the jobs of its last round. Those of earlier
    rounds are in ``run.jobs[]`` (#12137)."""
    env = report["environment"]
    remote = env.get("remote")
    current = [job for job in job_records(remote) if job]
    records = [
        job
        for job in (*current, *report_entries(get_path(remote, ("run", "jobs"))))
        if job.get("job_id") and job.get(RECORD_STATUS) != RECORD_UNKNOWN
    ]
    job_id = corner.get("job_id")
    if job_id is not None:
        return next((job for job in records if job["job_id"] == job_id), None)
    if not records:
        return None if get_path(remote, ("run", "jobs")) else {}
    # A report written before #11576 does not name each corner's job.
    if len(records) == 1 and "resume" not in env:
        return records[0]
    raise SimError(
        f"{path}: cannot tell which batch job ran corner {corner['corner_id']!r}"
    )


def _retained_library(env: dict[str, Any], corner_id: str) -> str | None:
    """The worker library a resume kept for a corner it reused (#10653)."""
    reuse = get_path(env, ("resume", "models_lib_reuse", "libraries"))
    for library in report_entries(reuse):
        ids = library.get("corner_ids")
        if isinstance(ids, list) and corner_id in ids:
            return normalize_sha256(library.get("runner_models_lib_sha256"))
    return None


def _rows(entries: Any, *keys: str) -> list[list[Any]] | None:
    """Only the named keys of each entry: paths depend on the checkout."""
    if not isinstance(entries, list):
        return None
    return [[entry.get(key) for key in keys] for entry in report_entries(entries)]


_Libraries = list[list[Any]] | None


def _selected_libs(
    host: _Libraries, used: Any, default: str | None, *, client: _Libraries = None
) -> tuple[_Libraries, _Libraries]:
    """Select by digest on the executing host only. Keep both lists intact
    if that host cannot account for every section."""
    if not host or not isinstance(used, list) or not used:
        return host, client
    known = [digest for _, digest in host]
    known.append(default)
    if not all(digest and digest in known for digest in used):
        return host, client
    # By repr: a row without a name has None there, which str cannot sort with.
    selected = sorted((row for row in host if row[1] in used), key=repr)
    return selected or None, _client_libs(client, selected)


def _client_libs(rows: _Libraries, selected: list[list[Any]]) -> _Libraries:
    """An attach can see different bytes for the worker's libraries. Keep
    every client candidate with a selected name, or all if names changed."""
    if not rows:
        return rows
    names = [name for name, _ in selected]
    available = [name for name, _ in rows]
    if not all(name in available for name in names):
        return rows
    return [row for row in rows if row[0] in names] or None


def _model_closure(
    groups: Any,
    libraries: _Libraries,
    default: str | None,
    corner: dict[str, Any],
) -> list[list[dict[str, Any]]] | None:
    """Resolve library references before comparing ordered .lib selections.

    Each host numbers its own overrides in first-use order. Two bundles can
    request the same sections from different libraries, and a shard can
    assign a different index to the same library.
    """
    if not isinstance(groups, list):
        return None
    digests = {"models.lib": default}
    for index, (_, digest) in enumerate(libraries or []):
        digests[f"corner_section_libs[{index}]"] = digest
    rows = []
    for group in groups:
        cards = []
        for root in report_entries(group):
            ref = root.get("library")
            digest = digests.get(ref) if isinstance(ref, str) else None
            cards.append({**root, "library": digest})
        rows.append(cards)
    sections = corner.get("process_sections") or [corner.get("process")]
    candidates = [
        row for row in rows if [root.get("section") for root in row] == sections
    ]
    used = corner.get("process_section_lib_sha256")
    exact = [row for row in candidates if [root["library"] for root in row] == used]
    return exact or candidates or rows


def _model_inputs(
    env: dict[str, Any],
    job: dict[str, Any] | None,
    library: str | None,
    corner: dict[str, Any],
) -> dict[str, Any]:
    """Keep client and worker observations separate, including the worker's
    full staged digest and the bounded sample available in older captures."""
    used = corner.get("process_section_lib_sha256")
    record = job or {}
    client = _rows(env.get("corner_section_libs"), "name", "sha256")
    worker = _rows(record.get("runner_corner_section_libs"), "name", "sha256")
    default = env.get("models_lib_sha256")
    if job == {}:
        selected_client, _ = _selected_libs(client, used, default)
        selected_worker = None
    else:
        selected_worker, selected_client = _selected_libs(
            worker, used, library, client=client
        )
    capture = record.get("worker_environment")
    sample = record.get("runner_model_inputs") or get_path(capture, ("model_inputs",))
    return {
        "models_lib_sha256": default,
        "models_param_file_sha256": env.get("models_param_file_sha256"),
        "staged_model_inputs": _rows(
            env.get("staged_model_inputs"), "name", "sha256", "source_sha256"
        ),
        "corner_section_libs": selected_client,
        "model_library_closure": _model_closure(
            env.get("model_library_closure"), client, default, corner
        ),
        "process_section_lib_sha256": used,
        "runner_models_lib_sha256": library,
        "runner_corner_section_libs": selected_worker,
        "runner_model_library_closure": _model_closure(
            record.get("runner_model_library_closure"), worker, library, corner
        ),
        "runner_model_inputs": _rows(sample, "name", "sha256"),
        "model_inputs_closure": get_path(capture, ("model_inputs_closure",)),
    }


def _init_block(env: dict[str, Any], job: dict[str, Any] | None) -> Any:
    """What the report records of the ``.spiceinit`` this corner ran under.

    That is the block its own job's worker reported. Otherwise it is the
    report's: of this host for a local run, or ``observed`` for a batch one,
    which is set only if every job behind the report saw the same file."""
    block = get_path(job, ("worker_environment", "ngspice_init"))
    if block is None:
        block = env.get("ngspice_init")
    if get_path(block, ("source",)) == "runner":
        return get_path(block, ("observed",))
    return block


def _same_init(a: Any, b: Any) -> bool:
    """Whether two init files hold the same settings. klt's own thread pin
    follows the host's load, so the digest of an unchanged request can change
    between runs: compare the lines. A home file has only its digest."""
    left, right = (settings({"environment": {"ngspice_init": x}}) for x in (a, b))
    if agree(left, right):
        return True
    digests = [get_path(block, ("sha256",)) for block in (a, b)]
    return DIGEST in (left.kind, right.kind) and digests[0] == digests[1]


def _netlist_closure(
    env: dict[str, Any], job: dict[str, Any] | None, path: str
) -> list[dict[str, Any]]:
    """The ordered closure, with each worker-resolved include's digest taken
    from this corner's job. The report joins one only if all its jobs agree."""
    entries = env.get("netlist_closure")
    if not isinstance(entries, list) or not entries:
        raise SimError(f"{path}: missing environment.netlist_closure")
    closure = []
    for index, entry in enumerate(entries):
        key = "sha256"
        target = get_path(entry, ("target",))
        if index and target:
            key = RUNNER_SHA256
            if job != {}:
                digest = _job_digest((job or {}).get(RUNNER_CLOSURE), target)
                entry = {**entry, key: digest}
        if normalize_sha256(get_path(entry, (key,))) is None:
            raise SimError(f"{path}: missing or invalid netlist_closure[{index}].{key}")
        closure.append(entry)
    if env.get("netlist_sha256") != closure[0]["sha256"]:
        raise SimError(f"{path}: netlist_sha256 disagrees with netlist_closure[0]")
    return closure


def _inputs(
    report: dict[str, Any], corner: dict[str, Any], path: str
) -> dict[str, Any]:
    """Every recorded digest of a file this corner's simulation read. The
    client's and the worker's are separate evidence, so both are kept.

    The rescaled sources have no digest. Their levels are in the corner's
    netlist copy, which portable decks include by the same name."""
    env = report.get("environment")
    if not isinstance(env, dict):
        raise SimError(f"{path}: missing environment.netlist_closure")
    corner_id = corner["corner_id"]
    job = _job(report, corner, path)
    closure = _netlist_closure(env, job, path)
    record = job or {}
    library = record.get("runner_models_lib_sha256")
    if library is None and job != {}:
        library = _retained_library(env, corner_id)
        if job is None and library is None:
            raise SimError(
                f"{path}: no record of the batch job that ran corner {corner_id!r}"
            )
    preload = record.get("runner_osdi_preload")
    if not isinstance(preload, list):
        preload = None
    for entry in report_entries(env.get("osdi_preload_runner_resolved")):
        if _joined_osdi_sha256(entry, preload) is None:
            raise SimError(
                f"{path}: no worker digest for options.osdi_preload"
                f"[{entry.get('index')}] of corner {corner_id!r}"
            )
    return {
        "netlist_closure": closure,
        "netlist_overrides": _rows(
            get_path(env, ("netlist_overrides", "subckt")),
            "name",
            "original_sha256",
            "replacement_sha256",
        ),
        **_model_inputs(env, job, library, corner),
        "osdi_preload": _rows(env.get("osdi_preload"), "name", "sha256"),
        "runner_netlist_closure": record.get(RUNNER_CLOSURE),
        "runner_osdi_preload": _rows(preload, "name", "sha256"),
        "ngspice_init": _init_block(env, job),
        "supply_waveforms": corner.get("supply_waveforms"),
    }


def _around_netlist(
    text: str, inputs: dict[str, Any], path: str
) -> tuple[str, str, str] | None:
    """Split only at the generated include of this checkout's top netlist,
    which follows that of any ``models.param_file``.

    Compare both sides verbatim. The argument includes any quotes added by
    collection for spaces. No sentinel string can collide with a real deck.
    """
    top = inputs["netlist_closure"][0]
    netlist = entry_path(top, report_path=path, root=None)
    if netlist is None:
        return None
    found = [
        match
        for match in _INCLUDE.finditer(text)
        if _balanced(match["arg"])
        and _names_netlist(_include_path(match), netlist, top["path"])
    ]
    if len(found) != 1:
        return None
    start, end = found[0].span("arg")
    return text[:start], top["path"], text[end:]


def _names_netlist(target: str, netlist: str, relative: str) -> bool:
    """The installer preserves symlinks in the checkout prefix. Verify only
    that prefix so an alias *inside* the checkout cannot change the target."""
    if target == netlist:
        return True
    suffix = os.sep + relative
    if (
        not os.path.isabs(target)
        or not target.endswith(suffix)
        or os.path.normpath(target) != target
    ):
        return False
    try:
        return os.path.samefile(
            target.removesuffix(suffix), netlist.removesuffix(suffix)
        )
    except (OSError, ValueError):
        return False


def _balanced(arg: str) -> bool:
    """``_INCLUDE`` reads an argument whose quote never closes as a bare word."""
    return arg[0] not in "\"'" or (len(arg) > 1 and arg[-1] == arg[0])


def compare_decks(left: str, right: str, *, corner_id: str) -> dict[str, Any]:
    """Compare a retained corner and its recorded inputs, without running a job."""
    deck_a, a, inputs_a = _load(left, corner_id)
    deck_b, b, inputs_b = _load(right, corner_id)
    if deck_a == deck_b:
        raise SimError(
            f"{left} and {right} name the same deck file, which holds only the "
            f"last deck written there: {deck_a}"
        )
    same_init = _same_init(inputs_a.pop("ngspice_init"), inputs_b.pop("ngspice_init"))
    inputs_match = same_init and inputs_a == inputs_b
    deck = "identical"
    if a != b:
        parts = _around_netlist(a, inputs_a, left)
        if parts is not None and parts == _around_netlist(b, inputs_b, right):
            deck = "checkout_path_only"
        else:
            deck = "different"
    return {
        "schema_version": 1,
        "mode": "compare_decks",
        "corner_id": corner_id,
        "status": "match" if inputs_match and deck != "different" else "different",
        "deck": deck,
        "inputs_match": inputs_match,
    }
