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
declared lines. For a recognised pre-#8390 Monte Carlo map with declared
lines (#11973), the assertion covers the lines and other unkeyed settings.
Every reused draw still needs matching worker seeds. The map and report
record the assertion and the per-unit verdicts (:class:`InitAdoption`).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from typing import Any, NoReturn

from . import sim_batch, sim_batch_legacy_fingerprint
from .sim_batch_request_identity import resume_request_sha256
from .sim_checkpoint_file import FINGERPRINT_SCHEME_KEY, INIT_KEYED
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
OTHER_LINES = "the worker's init file differs from this request's options.ngspice_init"
PRE_8390 = "pre_8390"


def require_asserted_request(what: str, entry: Any, request: dict[str, Any]) -> None:
    """A later run may only reuse results under the original assertion."""
    if not isinstance(entry, dict) or PRE_8390 not in entry:
        return
    assertion = entry[PRE_8390]
    if not isinstance(assertion, dict) or assertion.get(
        "asserted_request_sha256"
    ) != resume_request_sha256(request):
        raise SimError(
            f"{what} was adopted with {sim_batch_legacy_fingerprint.FLAG} for a "
            "different request; use the request whose settings were asserted",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )


def _refuse(what: str, then: str) -> NoReturn:
    raise SimError(
        f"{what} was written before options.ngspice_init was fingerprinted, with "
        f"nothing to show which lines produced it; {then}",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def refuse_record(path: str, document: dict[str, Any], request: dict[str, Any]) -> None:
    """A completion record, before ``--resume`` replays it."""
    from . import sim_batch_shards  # deferred: it imports this module

    remote = document.get("remote")
    if isinstance(remote, dict):
        require_asserted_request(
            f"--resume: completion record {path}", remote.get(REPORT_KEY), request
        )
    if document.get(INIT_KEYED) is True or document.get(
        "request_sha256"
    ) == sim_batch_shards.resume_request_sha256(request):
        return
    _refuse(
        f"--resume: completion record {path}",
        "delete it or drop --resume to run the request again",
    )


def _unknown_init(document: dict[str, Any]) -> bool:
    """A blocking map with neither the marker, an adoption nor a digest."""
    from . import sim_batch_shard_map

    return not (
        document.get(INIT_KEYED) is True
        or isinstance(document.get(ADOPTED_KEY), dict)
        or "request_sha256" in document
        or sim_batch_shard_map.DISPATCH_DIGEST_FIELD in document
    )


def adoptable(document: dict[str, Any], request: dict[str, Any]) -> bool:
    """The assertion for a matching current fingerprint requires no declared lines."""
    return _unknown_init(document) and not (request.get("options") or {}).get(
        "ngspice_init"
    )


def legacy_candidate(document: dict[str, Any], request: dict[str, Any]) -> bool:
    """Digestless map with declared lines. Admission also checks the legacy hash."""
    return (
        _unknown_init(document)
        and FINGERPRINT_SCHEME_KEY not in document
        and INIT_KEYED not in document
        and sim_batch_legacy_fingerprint.ADOPTED_KEY not in document
        and bool((request.get("options") or {}).get("ngspice_init"))
    )


def refuse_legacy_blocking(action: str, path: str) -> NoReturn:
    _refuse(
        f"{action}: shard map {path}",
        "for a matching pre-#8390 Monte Carlo map, use --resume "
        f"{sim_batch_legacy_fingerprint.FLAG} to assert the declared init lines "
        "and other unkeyed request settings. Each reused unit must have matching "
        "worker seeds. Keep the map. To inspect one shard, use `--attach <job id>`.",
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

    entry = document.get(ADOPTED_KEY)
    require_asserted_request(f"{action}: shard map {path}", entry, request)
    if document.get(INIT_KEYED) is True or isinstance(entry, dict):
        return
    if (
        sim_batch_shards.shard_map_mismatch(document, request, require_digest=True)
        is None
    ):
        return
    if legacy_candidate(document, request):
        refuse_legacy_blocking(action, path)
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
        #: Saves a verdict: a job is stamped collected before it is judged.
        self.persist: Callable[[], None] | None = None
        self._jobs = frozenset(entry.get("job_ids") or ())
        self.legacy = entry.get(PRE_8390)
        self.verified = set(entry.get("worker_verified_units") or ())
        self.asserted = set(entry.get("asserted_units") or ())
        self.unverified: dict[str, str] = {
            row["corner_id"]: row["reason"]
            for row in entry.get("unverified_units") or ()
        }
        #: Reserved with no saved verdict: stays reserved until released below.
        self.interrupted = set(entry.get("checking_units", ()))
        reason = "the previous dispatch could not record its worker verdict"
        self.unverified.update(dict.fromkeys(self.interrupted, reason))
        self._previous_rejections = self.unverified
        entry.update(self._report())

    @classmethod
    def start(
        cls,
        path: str,
        document: dict[str, Any],
        assertion: dict[str, Any] | None = None,
    ) -> InitAdoption:
        """Add the adoption record to the map, covering every job it lists, a
        ``pending`` one too: an older client only warned on a failed record."""
        entry: dict[str, Any] = {"job_ids": [s["job_id"] for s in document["shards"]]}
        if assertion is not None:
            entry[PRE_8390] = assertion
        document[ADOPTED_KEY] = entry
        return cls(path, entry)

    def covers(self, environment: dict[str, Any] | None) -> bool:
        """Whether the map listed this job when adopted. A later one ran ours."""
        job_id = (environment or {}).get("job_id")
        return job_id is None or job_id in self._jobs

    def judge(
        self,
        corner_id: str,
        corner: dict[str, Any] | None,
        point: Any,
        environment: dict[str, Any] | None,
    ) -> str | None:
        """Check the init observation and, for pre-#8390 draws, the row's seeds."""
        from .sim_batch_contract_worker import bounded_ngspice_init

        worker = (environment or {}).get("worker_environment")
        worker = worker if isinstance(worker, dict) else {}
        observed = bounded_ngspice_init(worker)
        if self.legacy is not None:
            if reason := self._previous_rejections.get(corner_id):
                return reason
            if reason := sim_batch_legacy_fingerprint.bound_evidence(
                corner_id, corner, point
            ):
                return reason
            if reason := _declared_line_mismatch(self.legacy, worker, observed):
                return reason
        elif corner is None:
            return NO_ROW
        elif (
            isinstance(raw := worker.get("ngspice_init"), dict)
            and raw.get("source") == "request"
        ):
            return REQUEST_LINES
        if observed is None:
            self._unobserved.add(corner_id)
        return None

    def begin_dispatch(self, units: Iterable[str]) -> None:
        """Reserve a fail-closed verdict before dispatch reads an original job."""
        if self.persist is not None:
            with self._lock:
                checking = set(self.entry.get("checking_units", ()))
                self.entry["checking_units"] = sorted(checking.union(units))
                self.persist()

    def record(self, kept: Iterable[str], unverified: dict[str, str]) -> None:
        kept = set(kept)
        with self._lock:
            asserted = kept & self._unobserved
            self.asserted |= asserted
            self.verified |= kept - asserted
            self.unverified.update(unverified)
            self.entry.update(self._report())

    def finish_dispatch(
        self, units: set[str], environment: dict[str, Any] | None
    ) -> None:
        """Commit this job's verdict and release its reservation in one map write."""
        with self._lock:
            checking = set(self.entry.get("checking_units", ()))
            if self.persist is None or not (
                self.covers(environment) or units & checking
            ):
                return
            checking -= units
            if checking:
                self.entry["checking_units"] = sorted(checking)
            else:
                self.entry.pop("checking_units", None)
            self.persist()

    def release_interrupted(self) -> None:
        """Discard results, then the reservation: a stop between repeats it."""
        if self.discard is None or not self.interrupted:
            return
        self.discard(sorted(self.interrupted))
        with self._lock:
            checking = set(self.entry.pop("checking_units", ())) - self.interrupted
            if checking:
                self.entry["checking_units"] = sorted(checking)

    def unconfirmed(self) -> set[str]:
        """Units kept on the assertion alone."""
        with self._lock:
            return self.asserted - self.verified - set(self.unverified)

    def fresh(self) -> InitAdoption:
        """An empty collector over the same adopted jobs."""
        collector = InitAdoption(
            self.path, {"job_ids": sorted(self._jobs), PRE_8390: self.legacy}
        )
        # A reread of an original job cannot erase its recorded contradiction.
        # Only new verdicts belong to this shard's replacement decision.
        collector._previous_rejections = self.unverified
        return collector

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
            **({PRE_8390: self.legacy} if self.legacy is not None else {}),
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


def _declared_line_mismatch(
    assertion: dict[str, Any], worker: dict[str, Any], observed: dict[str, Any] | None
) -> str | None:
    """Compare the effective lines (including any thread pin) and their digest."""
    from .sim_spiceinit import effective_init, with_thread_pin

    if worker.get("ngspice_init_malformed"):
        return "the worker reported an unreadable ngspice init observation"
    # With no explicit pin, default_threads_per_worker may pin one thread
    # on the executing host. A larger pin required a different request.
    reported_pin = worker.get("threads_per_worker")
    if reported_pin is not None and reported_pin != assertion.get(
        "threads_per_worker", 1
    ):
        return OTHER_LINES
    if observed is None:
        return None
    declared = tuple(assertion["ngspice_init"])
    pin = assertion.get("threads_per_worker", reported_pin)
    # An older report can show the automatic pin in the file without a
    # separate threads_per_worker field. Check the whole file either way.
    if pin is None and observed["lines"] == list(
        with_thread_pin(declared, 1, "ngspice")
    ):
        pin = 1
    written = with_thread_pin(declared, pin, "ngspice")
    expected = effective_init(declared, written, engine="ngspice", offhost=False)
    return None if observed == expected else OTHER_LINES


def _established_by(verified: set[str], asserted: set[str]) -> str:
    """``worker_evidence`` only when every reused unit has it."""
    return "worker_evidence" if verified and not asserted else "user_assertion"


def recorded_adoption(document: dict[str, Any], path: str) -> InitAdoption | None:
    """The init-line adoption a retained map records, if any."""
    entry = document.get(ADOPTED_KEY)
    return InitAdoption(path, entry) if isinstance(entry, dict) else None


def publish_verdict(manifest: Any) -> None:
    """Retry a required map write and propagate persistent failure out of the fleet."""
    from .sim_batch_launch_seen import publish_shard_map
    from .sim_batch_shard_map import map_document
    from .sim_remote import ShardPersistenceError

    try:
        publish_shard_map(manifest.path, map_document(manifest))
    except SimError as exc:
        raise ShardPersistenceError(
            f"Could not save the adoption verdict to {manifest.path}. "
            "Dispatch stopped. Make the map writable and retry --resume.",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        ) from exc


def checks_legacy_draws(adoption: Any, job_id: str) -> bool:
    """Only these original jobs pass through the per-draw seed and init checks."""
    return (
        isinstance(adoption, InitAdoption)
        and adoption.legacy is not None
        and adoption.covers({"job_id": job_id})
    )


def settled_units(
    adoption: Any,
    known: frozenset[str] | set[str],
    discard: Callable[[list[str]], None] | None,
    writes: Any,
) -> frozenset[str] | set[str]:
    """The reused units a harvest need not read a job again for. One kept on
    the assertion alone is read again while its job's outputs last: they may
    say which init file ran. An init-line adoption also takes the harvest's
    ``discard``, for units set aside, and its map ``writes``, for verdicts."""
    if isinstance(adoption, InitAdoption):
        adoption.discard = discard
        # One lock, so no map write serialises a half-updated entry.
        adoption._lock, adoption.persist = writes.lock, writes.save_verdict
        adoption.release_interrupted()
        return known - adoption.unconfirmed() - adoption.interrupted
    return known


def drop_set_aside(
    environment: dict[str, Any] | None,
    corners: list[dict[str, Any]],
    pre_completed: dict[str, dict[str, Any]],
    checkpoint: Any,
) -> None:
    """Forget checkpointed results of units a harvest set aside on evidence."""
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
