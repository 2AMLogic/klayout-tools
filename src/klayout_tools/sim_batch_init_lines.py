"""Which batch artifacts can say what ``options.ngspice_init`` produced them
(issue #11270).

The resume fingerprint did not always key those lines, so a shard map or
completion record written before it did matches a request with or without
them. One is used only when it carries :data:`MARKER` (its fingerprint keys
the lines) or a request digest naming this exact request. Anything else is
refused before a result is reused or a job is submitted.

A blocking run's shard map has neither, even for a request that never declared
a line. ``--resume --adopt-legacy-fingerprint`` is the way back for it (issue
#11960, :func:`adoptable`): the user asserts that its jobs ran without
declared lines, the map and report record that (:class:`InitAdoption`), and a
job whose worker evidence says otherwise is not reused.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from typing import Any, NoReturn

from . import sim_batch, sim_batch_legacy_fingerprint
from .sim_checkpoint_file import INIT_KEYED
from .sim_errors import SimError

#: Added to new shard maps and completion records, never to a legacy rewrite.
MARKER = {INIT_KEYED: True}

#: Written into a shard map adopted for its unknown init lines.
ADOPTED_KEY = "adopted_unkeyed_ngspice_init"
#: The ``environment.remote`` block of a run that read such a map.
REPORT_KEY = "unkeyed_ngspice_init"
#: The last clients whose resume fingerprint did not key the lines.
LAST_UNKEYED_CLIENT = "klayout-tools 0.10.14.dev1098 or earlier"
#: ``reason`` of a unit whose job's worker evidence contradicts the assertion.
REQUEST_LINES = (
    "worker evidence shows the job ran request-declared options.ngspice_init "
    "lines, which this request does not declare"
)
#: ``reason`` of a unit the collected report does not file exactly once.
NO_ROW = "the job's report has no single row for this unit"


def _refuse(what: str, then: str) -> NoReturn:
    raise SimError(
        f"{what} was written before options.ngspice_init was fingerprinted, with "
        f"nothing to show which lines produced it; {then}",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def refuse_record(path: str, document: dict[str, Any], request: dict[str, Any]) -> None:
    """A completion record, before ``--resume`` replays it."""
    from . import sim_batch_shards  # deferred: it imports this module

    if document.get(INIT_KEYED) is True or document.get(
        "request_sha256"
    ) == sim_batch_shards.resume_request_sha256(request):
        return
    _refuse(
        f"--resume: completion record {path}",
        "delete it or drop --resume to run the request again",
    )


def adoptable(document: dict[str, Any], request: dict[str, Any]) -> bool:
    """Whether ``--adopt-legacy-fingerprint`` may adopt a shard map whose
    fingerprint already matches: it records neither the marker nor any request
    digest (a mismatched one stays refused), and the request declares no init
    lines."""
    from . import sim_batch_shard_map

    return not (
        document.get(INIT_KEYED) is True
        or isinstance(document.get(ADOPTED_KEY), dict)
        or "request_sha256" in document
        or sim_batch_shard_map.DISPATCH_DIGEST_FIELD in document
        or (request.get("options") or {}).get("ngspice_init")
    )


def _resume_route(document: dict[str, Any], request: dict[str, Any]) -> str:
    """What a ``--resume`` refusal says to do instead: the map is the record of
    the paid-for jobs, so it is kept."""
    from . import sim_batch_shard_fingerprint

    then = (
        f"{sim_batch_shard_fingerprint.kept_map_route(document)} The client "
        "that wrote the map, one from before #11270 keyed the init lines "
        f"({LAST_UNKEYED_CLIENT}), can still resume it."
    )
    if adoptable(document, request):
        then += (
            " If its jobs ran without options.ngspice_init lines, re-run with "
            f"--resume {sim_batch_legacy_fingerprint.FLAG} to reuse them on that "
            "assertion, which is recorded."
        )
    return then


def refuse_map(
    action: str, path: str, document: dict[str, Any], request: dict[str, Any]
) -> None:
    """Check the loaded map before collecting or retaining its jobs."""
    from . import sim_batch_shard_fingerprint, sim_batch_shards

    if document.get(INIT_KEYED) is True or isinstance(document.get(ADOPTED_KEY), dict):
        return
    if (
        sim_batch_shards.shard_map_mismatch(document, request, require_digest=True)
        is None
    ):
        return
    if action == "--attach":
        then = sim_batch_shard_fingerprint.kept_map_route(document)
    elif action == "--submit-only":
        then = "use a distinct -o directory to submit the request again"
    else:
        then = _resume_route(document, request)
    _refuse(f"{action}: shard map {path}", then)


class InitAdoption:
    """What a run collected under a map adopted for its unknown init lines. It
    offers what ``LegacyAdoption`` does, so the same collection paths verify
    through either. ``entry`` is the map's own :data:`ADOPTED_KEY` object, kept
    current so a rewrite of the map keeps the verdicts. Thread-safe: a fleet's
    shards record concurrently."""

    KEY = REPORT_KEY
    LABEL = "init-line adoption"

    def __init__(self, path: str, entry: dict[str, Any]) -> None:
        self.path = path
        self.entry = entry
        self._lock = threading.Lock()
        self._unobserved: set[str] = set()
        #: Forgets checkpointed results of units set aside; set by a harvest.
        self.discard: Callable[[list[str]], None] | None = None
        self._jobs = frozenset(entry.get("job_ids") or ())
        self.verified = set(entry.get("worker_verified_units") or ())
        self.asserted = set(entry.get("asserted_units") or ())
        self.unverified: dict[str, str] = {
            row["corner_id"]: row["reason"]
            for row in entry.get("unverified_units") or ()
        }
        entry.update(self._report())

    def covers(self, environment: dict[str, Any] | None) -> bool:
        """Whether a collected job is one the map listed when it was adopted.
        A job submitted since ran this client's own request."""
        job_id = (environment or {}).get("job_id")
        return job_id is None or job_id in self._jobs

    def judge(
        self,
        corner_id: str,
        corner: dict[str, Any] | None,
        point: Any,
        environment: dict[str, Any] | None,
    ) -> str | None:
        """Why ``corner`` is not reused, ``None`` to keep it. A kept unit is
        worker-verified when its job reported an init file no request line
        produced (``thread_pin``, ``home``, ``none``), else only asserted."""
        from .sim_batch_contract_worker import bounded_ngspice_init

        if corner is None:
            return NO_ROW
        worker = (environment or {}).get("worker_environment")
        observed = worker.get("ngspice_init") if isinstance(worker, dict) else None
        if isinstance(observed, dict) and observed.get("source") == "request":
            return REQUEST_LINES
        if bounded_ngspice_init(worker) is None:
            self._unobserved.add(corner_id)
        return None

    def record(self, kept: Iterable[str], unverified: dict[str, str]) -> None:
        kept = set(kept)
        with self._lock:
            asserted = kept & self._unobserved
            self.asserted |= asserted
            self.verified |= kept - asserted
            self.unverified.update(unverified)
            self.entry.update(self._report())

    def unconfirmed(self) -> set[str]:
        """Units kept on the assertion alone."""
        with self._lock:
            return self.asserted - self.verified - set(self.unverified)

    def fresh(self) -> InitAdoption:
        """An empty collector over the same adopted jobs."""
        return InitAdoption(self.path, {"job_ids": sorted(self._jobs)})

    def merge(self, other: InitAdoption) -> None:
        # Before the verdict can reach the map: a harvest stopped after that
        # write must not leave the set-aside result checkpointed (#11772).
        if other.unverified and self.discard is not None:
            self.discard(sorted(other.unverified))
        with self._lock:
            self.verified |= other.verified
            self.asserted |= other.asserted
            self.unverified.update(other.unverified)
            self.entry.update(self._report())

    def _report(self) -> dict[str, Any]:
        verified = self.verified - set(self.unverified)
        asserted = self.asserted - verified - set(self.unverified)
        return {
            "established_by": _established_by(verified, asserted),
            "worker_verified_units": sorted(verified),
            "asserted_units": sorted(asserted),
            "unverified_units": [
                {"corner_id": corner_id, "reason": reason}
                for corner_id, reason in sorted(self.unverified.items())
            ],
        }

    def report(self) -> dict[str, Any]:
        """``environment.remote.unkeyed_ngspice_init``."""
        with self._lock:
            return self._report()

    def attach(self, environment: dict[str, Any] | None) -> dict[str, Any]:
        return {**(environment or {}), self.KEY: self.report()}


def _established_by(verified: set[str], asserted: set[str]) -> str:
    """``worker_evidence`` only when every reused unit has it."""
    return "worker_evidence" if verified and not asserted else "user_assertion"


def recorded_adoption(document: dict[str, Any], path: str) -> InitAdoption | None:
    """The init-line adoption a retained map records, if any."""
    entry = document.get(ADOPTED_KEY)
    return InitAdoption(path, entry) if isinstance(entry, dict) else None


def settled_units(
    adoption: Any,
    known: frozenset[str] | set[str],
    discard: Callable[[list[str]], None] | None,
) -> frozenset[str] | set[str]:
    """The reused units a harvest need not read a job again for. One kept on
    the assertion alone is read again while its job's outputs last: they may
    say which init file ran. An init-line adoption also takes the harvest's
    ``discard``, for the units that reading sets aside."""
    if isinstance(adoption, InitAdoption):
        adoption.discard = discard
        return known - adoption.unconfirmed()
    return known


def drop_set_aside(
    environment: dict[str, Any] | None,
    corners: list[dict[str, Any]],
    pre_completed: dict[str, dict[str, Any]],
    checkpoint: Any,
) -> None:
    """Forget the checkpointed results of units a harvest set aside: their
    job's worker evidence contradicts the assertion they were kept under."""
    block = (environment or {}).get(REPORT_KEY) or {}
    set_aside = {row["corner_id"] for row in block.get("unverified_units", ())}
    # A row that ran is a later job's result for a unit set aside earlier.
    dropped = [
        corner["corner_id"]
        for corner in corners
        if corner["corner_id"] in set_aside
        and sim_batch_legacy_fingerprint.never_ran(corner)
    ]
    for corner_id in dropped:
        pre_completed.pop(corner_id, None)
    checkpoint.discard(dropped)


#: Each adoption's report block, with its unit lists from strongest to weakest.
_BLOCKS = (
    ("legacy_fingerprint", ("verified_units",)),
    (REPORT_KEY, ("worker_verified_units", "asserted_units")),
)


def merged_block(*environments: dict[str, Any] | None) -> dict[str, Any]:
    """The adoption blocks joining what each phase of one run verified and set
    aside (issues #11555, #11960), ``{}`` when none reports an adoption. A unit
    set aside in any phase is listed only as unverified."""
    merged: dict[str, Any] = {}
    for key, fields in _BLOCKS:
        blocks = [
            block
            for environment in environments
            if isinstance(block := (environment or {}).get(key), dict)
        ]
        if not blocks:
            continue
        unverified = {
            row["corner_id"]: row
            for block in blocks
            for row in block["unverified_units"]
        }
        out = {**blocks[0]}
        listed = set(unverified)
        for field in fields:
            units = {unit for block in blocks for unit in block[field]} - listed
            listed |= units
            out[field] = sorted(units)
        out["unverified_units"] = [unverified[unit] for unit in sorted(unverified)]
        if key == REPORT_KEY:
            out["established_by"] = _established_by(
                set(out["worker_verified_units"]), set(out["asserted_units"])
            )
        merged[key] = out
    return merged
