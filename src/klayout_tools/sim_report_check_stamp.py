"""The PDK revision stamp ``klt sim --check`` accepts an unhashed include on,
and the corners it covers (issues #9462, #9474, #12399); split out of
:mod:`klayout_tools.sim_report_check` (size ratchet, #2766).

A split batch run keeps one ``environment.remote.fleet[]`` slot per shard,
including a ``null`` one for a shard that never returned (a refused launch, an
unfinished job under ``--collect-partial``). Such a slot supplied no result, so
it does not have to carry a stamp for the corners that did run to be verified.

That exception rests on the report's ``corners[]`` rows, so it applies only
when some corner never ran and every row establishes which named corner it is,
whether it ran and, if so, which recorded job produced it
(:func:`_attributions`). Any other report needs a stamp from every slot.
"""

from __future__ import annotations

from collections import Counter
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


def _name(value: Any) -> str | None:
    """``value`` when it is a usable identifier (a non-blank string)."""
    return value if isinstance(value, str) and value.strip() else None


def _worker_stamps(report: dict[str, Any]) -> list[tuple[str | None, dict | None]]:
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
        stamps.append((_name(record.get("job_id")), stamp))
    return stamps


def _corners(report: dict[str, Any]) -> list[Any]:
    """Every ``corners[]`` row, including one that is not an object: a garbled
    row is an unknown corner, not an absent one."""
    corners = report.get("corners")
    return corners if isinstance(corners, list) else []


def _never_ran(corner: Any) -> bool | None:
    """Whether this row stands in for a unit that never ran; ``None`` when its
    diagnostics do not say."""
    from .sim_batch_resume import NEVER_RAN_CODES  # deferred: it imports sim_batch

    diagnostics = corner.get("diagnostics") if isinstance(corner, dict) else None
    if not isinstance(diagnostics, list):
        return None
    codes = [item.get("code") for item in diagnostics if isinstance(item, dict)]
    if len(codes) != len(diagnostics) or not all(isinstance(c, str) for c in codes):
        return None
    return not NEVER_RAN_CODES.isdisjoint(codes)


def _produced(report: dict[str, Any], job_id: str, corner_id: str) -> bool:
    """Whether the report records the job ``job_id`` and nothing on that job's
    record says it did not return ``corner_id``. A record that predates
    ``corner_ids`` says nothing. Another job listing the corner too is no
    conflict: a retry leaves the superseded job's record in ``fleet[]``."""
    claims = [
        member.get("corner_ids")
        for _, member in _worker_records(report)
        if isinstance(member, dict) and member.get("job_id") == job_id
    ]
    return bool(claims) and all(
        ids is None or (isinstance(ids, list) and corner_id in ids) for ids in claims
    )


def _attributions(report: dict[str, Any]) -> list[tuple[str, str | None] | None]:
    """Per ``corners[]`` row, ``(corner_id, job_id)`` -- the job ``None`` for a
    corner that never ran -- or ``None`` for a row that does not establish
    both: one that is not an object, has no ``corner_id`` of its own (missing,
    blank or shared with another row), does not say whether it ran, or ran
    without naming a recorded job that produced it (:func:`_produced`)."""
    corners = _corners(report)
    names = [
        _name(c.get("corner_id")) if isinstance(c, dict) else None for c in corners
    ]
    seen = Counter(names)
    rows: list[tuple[str, str | None] | None] = []
    for corner, corner_id in zip(corners, names, strict=True):
        never_ran = _never_ran(corner)
        if corner_id is None or seen[corner_id] > 1 or never_ran is None:
            rows.append(None)
        elif never_ran:
            rows.append((corner_id, None))
        else:
            job_id = _name(corner.get("job_id"))
            known = job_id is not None and _produced(report, job_id, corner_id)
            rows.append((corner_id, job_id) if known else None)
    return rows


def _required_stamps(report: dict[str, Any]) -> list[dict[str, str] | None]:
    """The stamps that must all be present for the workers to vouch for the
    report: one per worker, less, on a partial run, the shards that supplied no
    result (issue #12399). A shard is left out only when some corner is
    positively one that never ran, some corner ran, and every row is
    attributed (:func:`_attributions`): a row that is not could be any
    shard's."""
    workers = _worker_stamps(report)
    rows = _attributions(report)
    established = [row for row in rows if row is not None]
    ran = {job for _, job in established if job is not None}
    partial = any(job is None for _, job in established)
    if len(established) != len(rows) or not (ran and partial):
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


def stamp_coverage(report: dict[str, Any]) -> dict[str, list[str]] | None:
    """Which corners the workers' stamp covers, for a report some of whose
    corners never ran (issue #12399); ``None`` otherwise. Call it only when the
    accepted stamp is a worker's: every job a corner is attributed to then
    carries one. A row that attributes no job is not covered, and one without a
    ``corner_id`` can be named in neither list."""
    corners = _corners(report)
    if not any(_never_ran(corner) for corner in corners):
        return None
    covers: dict[str, list[str]] = {"corner_ids": [], "uncovered_corner_ids": []}
    for corner, row in zip(corners, _attributions(report), strict=True):
        if row is not None and row[1] is not None:
            covers["corner_ids"].append(row[0])
        elif isinstance(corner, dict) and _name(corner.get("corner_id")):
            covers["uncovered_corner_ids"].append(corner["corner_id"])
    return covers
