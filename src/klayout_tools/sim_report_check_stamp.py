"""The PDK revision stamp ``klt sim --check`` accepts an unhashed include on,
and the corners it covers (issues #9462, #9474, #12399); split out of
:mod:`klayout_tools.sim_report_check` (size ratchet, #2766).

A split batch run keeps one ``environment.remote.fleet[]`` slot per shard,
including a ``null`` one for a shard that never returned (a refused launch, an
unfinished job under ``--collect-partial``). Such a slot supplied no result, so
it does not have to carry a stamp for the corners that did run to be verified.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._report_verify import get_path

#: A stamp field taken from a worker's own capture starts here (issue #9468).
WORKER_STAMP_PREFIX = "environment.remote."

#: The revision stamps a PDK block can carry, in the order they are taken.
_STAMP_KEYS = ("stamp_sha256", "version", "commit", "install.sha256", "install.version")


def _stamp(where: str, pdk: Any) -> dict[str, str] | None:
    """``{"field", "value"}`` for the first revision stamp the PDK block
    carries, else ``None``. A variant name alone names a PDK, not a revision."""
    if not isinstance(pdk, Mapping):
        return None
    for key in _STAMP_KEYS:
        node: Any = pdk
        for part in key.split("."):
            node = node.get(part) if isinstance(node, Mapping) else None
        if isinstance(node, str) and node.strip():
            return {"field": f"{where}.{key}", "value": node}
    return None


def _worker_records(report: dict[str, Any]) -> list[tuple[str, Any]]:
    """``(field, job record)`` per worker: every ``fleet[]`` slot under
    sharding, else ``environment.remote`` itself."""
    remote = get_path(report, ("environment", "remote"))
    remote = remote if isinstance(remote, dict) else {}
    fleet = remote.get("fleet")
    if not isinstance(fleet, list) or not fleet:
        return [("environment.remote", remote)]
    return [
        (f"environment.remote.fleet[{index}]", member)
        for index, member in enumerate(fleet)
    ]


def _worker_stamps(report: dict[str, Any]) -> list[tuple[Any, dict[str, str] | None]]:
    """Per worker, its ``job_id`` and the PDK stamp it observed: a ``None``
    stamp for a capture that is not ``ok`` or carries none."""
    stamps = []
    for where, member in _worker_records(report):
        record = member if isinstance(member, dict) else {}
        worker = record.get("worker_environment")
        stamp = (
            _stamp(f"{where}.worker_environment.pdk", worker.get("pdk"))
            if isinstance(worker, dict) and worker.get("capture") == "ok"
            else None
        )
        stamps.append((record.get("job_id"), stamp))
    return stamps


def _corners(report: dict[str, Any]) -> list[dict[str, Any]]:
    corners = report.get("corners")
    if not isinstance(corners, list):
        return []
    return [corner for corner in corners if isinstance(corner, dict)]


def _never_ran(corner: dict[str, Any]) -> bool:
    """Whether this row stands in for a unit that never ran."""
    from .sim_batch_resume import NEVER_RAN_CODES  # deferred: it imports sim_batch

    diagnostics = corner.get("diagnostics")
    return isinstance(diagnostics, list) and any(
        isinstance(item, dict) and item.get("code") in NEVER_RAN_CODES
        for item in diagnostics
    )


def _required_stamps(report: dict[str, Any]) -> list[dict[str, str] | None]:
    """The stamps that must all be present for the workers to vouch for the
    report: one per worker, less the shards that supplied no result (issue
    #12399). A shard is left out only when every corner that ran names, by
    ``job_id``, a job the report records: an unattributed result could be any
    shard's. With no result at all nothing is left out."""
    workers = _worker_stamps(report)
    recorded = [job for job, _ in workers if isinstance(job, str)]
    ran = [c.get("job_id") for c in _corners(report) if not _never_ran(c)]
    if not ran or any(job not in recorded for job in ran):
        return [stamp for _, stamp in workers]
    return [stamp for job, stamp in workers if job in ran]


def stamp_disagreement(report: dict[str, Any]) -> list[dict[str, str]]:
    """The workers' stamps when they do not all carry one value (issue #9474),
    else ``[]``. A worker with no stamp takes no part: the others still
    disagree among themselves."""
    stamps = [stamp for _, stamp in _worker_stamps(report) if stamp]
    return stamps if len({stamp["value"] for stamp in stamps}) > 1 else []


def pdk_stamp(report: dict[str, Any]) -> dict[str, str] | None:
    """The PDK revision the report records (issue #9462): the workers' own
    stamps when every worker that has to carry one does
    (:func:`_required_stamps`) -- the host-resolved include came from the
    executing host's tree -- else the submitter's ``provenance.pdk``. ``None``
    when neither carries one.

    A fleet is one revision only when every member's stamp is equal (issue
    #9474): shards that ran against different PDK trees leave no revision to
    accept an include on, so this returns ``None`` there rather than one
    member's stamp, and never falls back to ``provenance.pdk`` -- the
    submitter's record would mask the disagreement."""
    if stamp_disagreement(report):
        return None
    stamps = _required_stamps(report)
    if stamps and all(stamps):
        return stamps[0]
    return _stamp("provenance.pdk", get_path(report, ("provenance", "pdk")))


def stamp_coverage(report: dict[str, Any]) -> dict[str, list[Any]] | None:
    """Which corners the workers' stamp covers, for a report some of whose
    corners never ran (issue #12399); ``None`` for a complete one. A covered
    corner ran in a job whose own capture carries a stamp."""
    corners = _corners(report)
    if not any(_never_ran(corner) for corner in corners):
        return None
    stamped = [job for job, stamp in _worker_stamps(report) if job and stamp]
    covers: dict[str, list[Any]] = {"corner_ids": [], "uncovered_corner_ids": []}
    for corner in corners:
        covered = not _never_ran(corner) and corner.get("job_id") in stamped
        key = "corner_ids" if covered else "uncovered_corner_ids"
        covers[key].append(corner.get("corner_id"))
    return covers
