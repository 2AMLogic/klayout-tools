"""Per-pass ``detailed_route`` checkpoints of the ``"route"`` stage (issue
#11979).

The route stage runs ``global_route``, the initial ``detailed_route`` and
each ``repair_antennas``/reroute pair in one OpenROAD script, and writes its
database and DEF only at the end. A repair reroute that does not converge,
or a run stopped by ``stage_timeout_s``, therefore discarded a completed
initial route -- observed at 0 violations after about 35 minutes.

Now every ``detailed_route`` pass of the route stage leaves a checkpoint
right after it returns: ``<top>_route_pass_<i>.odb``, the design as the pass
left it (no fillers, none of the end-of-stage reports). The script writes it
through a ``.tmp`` name and renames it into place, so a file at the final
name is complete and an interrupted write is only ever the ``.tmp``. The
per-pass DRC report beside it (``<top>_route_pass_<i>_drc.rpt``;
``<top>_route_drc.rpt`` for the last pass) is the pass's violation count.

``<top>_route_checkpoints.json`` is the on-disk record: the route stage's
checkpoint binding (an input hash, :func:`binding_hash`), a ``status`` and
the complete checkpoints. Python writes it before the stage launches
(``running``) and again once the engine returned, failed or was stopped.
The response's route ``stages[]`` entry carries the same list as
``route_checkpoints``; a failed route error carries it as
``error.route_checkpoints``.

``--resume --route-checkpoint <i>`` finishes the route stage from pass
``i``'s checkpoint: ``read_db`` of that file replaces ``global_route`` and
the passes up to ``i``, the repair passes after it and every finishing step
(fillers, reports, DEF, netlist, ODB) run as before, and the stage commits
like any other. The record's binding must equal the current one, so changed
inputs refuse the checkpoint. The binding follows the stage records' own
exclusions (:data:`~klayout_tools.place_and_route_resume._REQUEST_HASH_EXCLUDE`),
which leave out ``max_antenna_repair_iterations`` and
``antenna_repair_ratio_margin``: no stage before ``route`` reads them and a
checkpoint does not depend on them, so a request may finish from a
checkpoint with no further repair, or retry with another margin, without
routing the earlier passes again.

Format: OpenROAD's ``write_db``/``read_db`` carry the global-route guides
and the detailed wiring -- ORFS's own ``detail_route.tcl`` loads
``5_1_grt.odb`` through ``read_db`` in a separate process and checks
``grt::have_routes`` before ``detailed_route`` and ``repair_antennas`` --
and the ``--eco`` repair reads a routed ODB the same way. Measured on
OpenROAD ``26Q3-1510-g6cb3f2b704``: ``write_db`` accepts the ``.tmp`` name
and the rename is atomic on Linux.
"""

from __future__ import annotations

import json
import os
import re
from glob import escape as _glob_escape
from glob import glob as _glob
from pathlib import Path
from shutil import copyfile
from typing import Any

from ._openroad_io import stage_script_path
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_reports import count_route_drc_violations
from .place_and_route_resume import _REQUEST_HASH_EXCLUDE, stage_input_hash

RECORD_SCHEMA = "klt.place_and_route.route_checkpoints/1"

#: The record's ``status``: written before the stage launches, and once the
#: engine returned (``complete``), exited nonzero or was stopped (``failed``).
STATUS_RUNNING = "running"
STATUS_COMPLETE = "complete"
STATUS_FAILED = "failed"


def checkpoint_odb_path(output_dir: str, hdl_toplevel: str, pass_index: int) -> str:
    """``<top>_route_pass_<i>.odb``: the checkpoint after pass ``i``."""
    return os.path.join(output_dir, f"{hdl_toplevel}_route_pass_{pass_index}.odb")


def pass_drc_report_path(
    output_dir: str, hdl_toplevel: str, pass_index: int, final_pass: int | None
) -> str:
    """The ``detailed_route -output_drc`` report of pass ``pass_index`` when
    ``final_pass`` is the last pass: the historical unqualified name for the
    last pass, ``_pass_<i>`` before it (:func:`detailed_route_lines`)."""
    suffix = "" if pass_index == final_pass else f"_pass_{pass_index}"
    return os.path.join(output_dir, f"{hdl_toplevel}_route{suffix}_drc.rpt")


def record_path(output_dir: str, hdl_toplevel: str) -> str:
    """The on-disk record of the route stage's checkpoints."""
    return os.path.join(output_dir, f"{hdl_toplevel}_route_checkpoints.json")


def binding_hash(
    *,
    previous_hash: str | None,
    request: dict[str, Any],
    input_files: list[str | None],
    identities: dict[str, str | None] | None = None,
) -> str:
    """What a checkpoint depends on: the previous stage's hash, the request
    without :data:`~klayout_tools.place_and_route_resume._REQUEST_HASH_EXCLUDE`
    (the repair keys included), and the input files' content hashes -- the
    route stage's own :func:`~klayout_tools.place_and_route_resume.
    stage_input_hash` over no script text, since the script is what a resume
    leaves out. A later run computes the same digest to decide whether an
    earlier run's checkpoint is its own."""
    trimmed = {k: v for k, v in request.items() if k not in _REQUEST_HASH_EXCLUDE}
    return stage_input_hash(
        stage="route",
        previous_hash=previous_hash,
        request=trimmed,
        script_lines=[],
        input_files=input_files,
        identities=identities,
    )


def entry(
    output_dir: str, hdl_toplevel: str, pass_index: int, final_pass: int | None
) -> dict[str, Any]:
    """One checkpoint as the response and the record list it: the pass, its
    ODB, its DRC report and that report's distinct violation count (``None``
    when the report is unreadable)."""
    report = pass_drc_report_path(output_dir, hdl_toplevel, pass_index, final_pass)
    return {
        "pass_index": pass_index,
        "odb_path": checkpoint_odb_path(output_dir, hdl_toplevel, pass_index),
        "drc_report_path": report,
        "drc_violation_count": count_route_drc_violations(report),
    }


def completed(
    output_dir: str, hdl_toplevel: str, final_pass: int
) -> list[dict[str, Any]]:
    """Every pass ``0..final_pass`` whose checkpoint ODB is on disk, in pass
    order. The script renames each into place, so presence means complete;
    a ``.tmp`` is never one."""
    return [
        entry(output_dir, hdl_toplevel, index, final_pass)
        for index in range(final_pass + 1)
        if os.path.isfile(checkpoint_odb_path(output_dir, hdl_toplevel, index))
    ]


def _unlink(path: str) -> None:
    if os.path.isfile(path):
        try:
            os.unlink(path)
        except OSError:
            pass


def _report_pair(drc: str) -> tuple[Path, Path]:
    return Path(drc), Path(drc.removesuffix("_drc.rpt") + "_maze.log")


def _copy_reports(source: str, target: str) -> None:
    """Carry both artifacts of one pass to their new names. A missing
    source must leave a missing target, including on a same-directory rerun."""
    if source == target:
        return
    for src, dst in zip(_report_pair(source), _report_pair(target), strict=True):
        dst.unlink(missing_ok=True)  # the engine may own the old inode
        if src.is_file():
            copyfile(src, dst)


def clear(output_dir: str, hdl_toplevel: str, inherited: dict[str, Any] | None) -> None:
    """Keep only the inherited checkpoint and its DRC/maze pair."""
    kept = (
        {Path(inherited["odb_path"]), *_report_pair(inherited["drc_report_path"])}
        if inherited is not None
        else set()
    )
    canonical = pass_drc_report_path(output_dir, hdl_toplevel, 0, 0)
    pattern = os.path.join(
        _glob_escape(output_dir), f"{_glob_escape(hdl_toplevel)}_route_pass_*"
    )
    for path in [*map(Path, _glob(pattern)), *_report_pair(canonical)]:
        if path not in kept and path.is_file():
            path.unlink()
    _unlink(record_path(output_dir, hdl_toplevel))


def write_record(
    output_dir: str,
    hdl_toplevel: str,
    *,
    input_hash: str,
    status: str,
    checkpoints: list[dict[str, Any]],
    max_pass: int | None = None,
) -> None:
    """Atomically rewrite the record. A record that cannot be written costs
    the run its discoverability and its resume path, never the run."""
    record: dict[str, Any] = {
        "schema": RECORD_SCHEMA,
        "input_hash": input_hash,
        "status": status,
        "checkpoints": checkpoints,
    }
    if max_pass is not None:
        # After a hard stop, an unlisted ODB may be the original planned
        # final pass, even if the resuming request changes its repair cap.
        record["max_pass"] = max_pass
    path = record_path(output_dir, hdl_toplevel)
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError):
        _unlink(tmp)


def load_record(output_dir: str, hdl_toplevel: str) -> dict[str, Any] | None:
    """The record iff it parses with this schema and lists checkpoints as
    ``{"pass_index": <int>, ...}`` entries; else ``None``."""
    try:
        with open(record_path(output_dir, hdl_toplevel), encoding="utf-8") as handle:
            record = json.load(handle)
    except (OSError, ValueError):
        return None
    checkpoints = record.get("checkpoints") if isinstance(record, dict) else None
    if (
        not isinstance(record, dict)
        or record.get("schema") != RECORD_SCHEMA
        or not isinstance(record.get("input_hash"), str)
        or not isinstance(checkpoints, list)
        or not all(
            isinstance(item, dict) and isinstance(item.get("pass_index"), int)
            for item in checkpoints
        )
    ):
        return None
    return record


def before_launch(
    output_dir: str,
    hdl_toplevel: str,
    *,
    input_hash: str,
    inherited: dict[str, Any] | None,
    final_pass: int,
) -> None:
    """Clear an earlier run's per-pass artifacts (keeping ``inherited``'s
    checkpoint, when a run resumes from one) and write the ``running``
    record naming the checkpoint this run stands on."""
    try:
        if inherited is not None:
            target = pass_drc_report_path(
                output_dir, hdl_toplevel, inherited["pass_index"], final_pass
            )
            _copy_reports(inherited["drc_report_path"], target)
            inherited = {**inherited, "drc_report_path": target}
        clear(output_dir, hdl_toplevel, inherited)
    except OSError as exc:
        raise PlaceAndRouteError(
            f"could not prepare route checkpoint artifacts: {exc}"
        ) from exc
    write_record(
        output_dir,
        hdl_toplevel,
        input_hash=input_hash,
        status=STATUS_RUNNING,
        max_pass=final_pass,
        checkpoints=[] if inherited is None else [inherited],
    )


def after_stage(
    output_dir: str,
    hdl_toplevel: str,
    *,
    final_pass: int,
    input_hash: str,
    status: str,
    clean_pass: int | None = None,
) -> list[dict[str, Any]]:
    """Once the engine returned, failed or was stopped: the complete
    checkpoints on disk, written into the record under ``status``."""
    if clean_pass is not None:
        try:
            _copy_reports(
                pass_drc_report_path(output_dir, hdl_toplevel, clean_pass, final_pass),
                pass_drc_report_path(output_dir, hdl_toplevel, clean_pass, clean_pass),
            )
        except OSError as exc:
            raise PlaceAndRouteError(
                f"could not publish final route reports: {exc}"
            ) from exc
        final_pass = clean_pass
    checkpoints = completed(output_dir, hdl_toplevel, final_pass)
    write_record(
        output_dir,
        hdl_toplevel,
        input_hash=input_hash,
        status=status,
        checkpoints=checkpoints,
    )
    return checkpoints


def _recorded_cap(record: dict[str, Any], output_dir: str, top: str) -> int | None:
    """Which pass used the stable report names before a hard stop.
    Older running records predate max_pass. The previous generated script
    still exists at resume validation time and names its checkpoint calls."""
    cap = record.get("max_pass")
    if isinstance(cap, int):
        return cap
    try:
        script = Path(stage_script_path(output_dir, top, "route")).read_text()
    except (OSError, UnicodeError):
        return None
    passes = re.findall(r"^klt_route_checkpoint (\d+) ", script, re.M)
    return max(map(int, passes), default=None)


def resume_entry(
    output_dir: str,
    hdl_toplevel: str,
    *,
    pass_index: int,
    final_pass: int,
    input_hash: str,
) -> dict[str, Any]:
    """The checkpoint ``--route-checkpoint <pass_index>`` resumes from, as
    the response lists it, after refusing one that is not this request's:

    - a pass the request does not have (``pass_index`` outside
      ``0..final_pass``);
    - no record on disk, or one whose binding is another input's -- changed
      inputs refuse the checkpoint;
    - a record for these inputs whose pass was never completed (no ODB at
      the final name; a ``.tmp`` does not count).

    Each refusal is a :class:`PlaceAndRouteError` naming the flag.
    """
    odb = checkpoint_odb_path(output_dir, hdl_toplevel, pass_index)
    if not 0 <= pass_index <= final_pass:
        raise PlaceAndRouteError(
            f"--route-checkpoint {pass_index}: this request's route stage has "
            f"{final_pass + 1} detailed_route pass(es) (0..{final_pass}); set "
            "max_antenna_repair_iterations to at least that pass"
        )
    record = load_record(output_dir, hdl_toplevel)
    if record is None:
        raise PlaceAndRouteError(
            f"--route-checkpoint {pass_index}: no route checkpoint record at "
            f"{record_path(output_dir, hdl_toplevel)}; an earlier run of this "
            "request wrote none"
        )
    if record["input_hash"] != input_hash:
        raise PlaceAndRouteError(
            f"--route-checkpoint {pass_index}: the route checkpoints on disk "
            "were written for different inputs (the record at "
            f"{record_path(output_dir, hdl_toplevel)} does not match this "
            "request's route-stage inputs); rerun without --route-checkpoint"
        )
    if not os.path.isfile(odb):
        done = [
            str(item["pass_index"])
            for item in completed(output_dir, hdl_toplevel, final_pass)
        ]
        raise PlaceAndRouteError(
            f"--route-checkpoint {pass_index}: {odb} was not completed; "
            "complete checkpoints on disk: " + (", ".join(done) if done else "none")
        )
    listed = next(
        (
            item
            for item in record["checkpoints"]
            if item["pass_index"] == pass_index
            and isinstance(item.get("drc_report_path"), str)
        ),
        None,
    )
    if listed is None:
        cap = _recorded_cap(record, output_dir, hdl_toplevel)
    else:
        # Bind both reports to the ODB's directory, even for a moved record.
        canonical = f"{hdl_toplevel}_route_drc.rpt"
        cap = pass_index if Path(listed["drc_report_path"]).name == canonical else None
    return entry(output_dir, hdl_toplevel, pass_index, cap)
