"""The resume fingerprint as ``--attach <shard map>`` reads it (issue #10900).

A gated run without a ``models.pdk_expect`` pin keys the submitting host's
own PDK stamp into its resume fingerprint, and a corner request's shard map
is written with that fingerprint. Nothing is reused from the map on an
attach: every shard's worker evidence is collected and graded again, against
the attaching host's current stamp. So a stamp corrected on the host is
tolerated when it is all that changed -- a submit records the requirement
its map was keyed with when that is the host's stamp, an attach never
rewrites it. A fingerprint mismatch has its own attach diagnostic with the
job IDs needed to collect the paid-for shards individually.

A deck with an include the worker reads for itself keys that entry under a
nonce no later run re-matches, so even an unchanged deck never fingerprints
the same twice; the nonce-tolerant admission of such a map is in
:mod:`sim_batch_shard_nonce` (issue #11581). Split out of
:mod:`sim_batch_shards` to keep both under the per-file size ratchet."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from . import (
    sim_batch,
    sim_batch_legacy_fingerprint,
    sim_batch_pdk,
    sim_batch_shard_nonce,
)
from ._broken_pipe import print_diagnostic
from .sim_checkpoint_file import FINGERPRINT_SCHEME, FINGERPRINT_SCHEME_KEY
from .sim_errors import SimError

if TYPE_CHECKING:
    from .sim_batch_shards import ShardFingerprint


def _requirement_key(value: Any) -> str | None:
    """The cache key of a PDK requirement: its canonical JSON, ``None`` when
    ``value`` is no object (a run keyed with no requirement)."""
    if not isinstance(value, dict):
        return None
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


class RunFingerprint:
    """The one resume fingerprint of a run -- computed lazily and once -- and
    the same run keyed with another PDK requirement (issue #10900).

    ``compute(requirement, closure)`` is the fingerprint of the run with
    ``requirement`` keyed in (``None``: none keyed in) and the include
    closure keyed as ``closure`` (``None``: none keyed in); it runs once per
    distinct requirement under the run's own closure, which ``closure``
    yields once. Calling the object yields the run's own. Elsewhere it stands
    in for the ``str`` or ``Callable[[], str]`` a run's fingerprint always
    was.

    ``legacy`` (issue #11555) recomputes the run's hash as a client before
    #8390 did, so a retained map of that scheme can be recognised;
    :meth:`legacy` is ``None`` without it."""

    def __init__(
        self,
        compute: Callable[[dict[str, Any] | None, Sequence[Any] | None], str],
        requirement: Any,
        closure: Callable[[], Sequence[dict[str, Any]]] | None = None,
        *,
        legacy: Callable[[dict[str, Any] | None], str] | None = None,
        worker_libraries: Sequence[str] = (),
        legacy_model_inputs: Callable[[], Sequence[str]] = tuple,
    ) -> None:
        #: Not hashed; recorded in the shard map (issue #12042).
        self.worker_libraries = tuple(worker_libraries)
        self._compute = compute
        self._own = _requirement_key(requirement)
        self._keyed = closure
        self._closure: Sequence[dict[str, Any]] | None = None
        self._values: dict[str | None, str] = {}
        # Stage request libraries only when a legacy map is being admitted.
        self.legacy_model_inputs = legacy_model_inputs
        self._legacy_compute = legacy
        self._legacy_values: dict[str | None, str] = {}

    @property
    def requirement(self) -> dict[str, Any] | None:
        """A copy of the PDK requirement captured for this fingerprint."""
        return None if self._own is None else json.loads(self._own)

    @property
    def closure(self) -> Sequence[dict[str, Any]] | None:
        """The run's own include-closure key, read once: the part of the
        fingerprint a later run can never re-match (issue #11581). ``None``
        for a run that keys no closure."""
        if self._closure is None and self._keyed is not None:
            self._closure = self._keyed()
        return self._closure

    def __call__(self) -> str:
        return self._value(self._own)

    def legacy(self) -> str | None:
        """The run's fingerprint under the pre-#8390 scheme, ``None`` when
        this run cannot recompute it."""
        if self._legacy_compute is None:
            return None
        if self._own not in self._legacy_values:
            self._legacy_values[self._own] = self._legacy_compute(self.requirement)
        return self._legacy_values[self._own]

    def under(self, requirement: dict[str, Any] | None, closure: Sequence[Any]) -> str:
        """The run's fingerprint keyed with ``requirement`` and ``closure``
        -- a recorded key, whose nonces this run cannot re-match -- in place
        of its own (issue #11581)."""
        return self._compute(requirement, closure)

    def matches_recorded_stamp(
        self, recorded: dict[str, Any], fingerprint: str
    ) -> bool:
        """Compare using the recorded stamp and this run's request inputs."""
        requirement = self.requirement
        if requirement is None:
            return False
        candidate = {
            **requirement,
            "scheme": recorded["scheme"],
            "stamp_sha256": recorded["stamp_sha256"],
        }
        return (
            candidate == recorded
            and self._value(_requirement_key(candidate)) == fingerprint
        )

    def _value(self, key: str | None) -> str:
        if key not in self._values:
            self._values[key] = self._compute(
                None if key is None else json.loads(key), self.closure
            )
        return self._values[key]


def requirement_text(requirement: dict[str, Any] | None) -> str:
    """A PDK requirement as one phrase: variant, scheme and a stamp prefix."""
    requirement = requirement or {}
    return (
        f"{requirement.get('variant') or 'no variant'} "
        f"{requirement.get('scheme') or 'no scheme'} "
        f"{(requirement.get('stamp_sha256') or 'no stamp')[:12]}"
    )


def pdk_note(
    request: dict[str, Any] | None, recorded: Any, now: dict[str, Any] | None
) -> str | None:
    """What a shard-map fingerprint refusal says about the PDK requirement
    (issue #10900): nothing unless the run's requirement is the host's own
    stamp, since no other PDK fact is keyed in; then whether that stamp
    changed, as far as ``recorded`` (the requirement the map kept) and the
    host's stamp now can tell. Without the ``request`` the cause can only be
    named as possible."""
    if request is not None and not sim_batch_pdk.requirement_read_from_host(request):
        return None
    if now is None:
        return (
            "If the run was gated (options.require_pdk_match) without a "
            "models.pdk_expect pin, this host's own PDK stamp is part of the "
            "fingerprint and may be what changed."
        )
    recorded = sim_batch_pdk.recorded_requirement(recorded)
    if recorded is None:
        return (
            "Possible cause: the PDK requirement of this run is this host's "
            "own PDK stamp (options.require_pdk_match without a "
            "models.pdk_expect pin) and is part of the fingerprint; the map "
            "does not record the one it was submitted under, and this host's "
            f"stamp is now {requirement_text(now)}."
        )
    if recorded["variant"] != now["variant"]:
        return (
            f"The requested PDK variant changed from {recorded['variant']} "
            f"to {now['variant']}."
        )
    if recorded["staged"] != now["staged"]:
        return "The PDK requirement changed because options.stage_model_inputs changed."
    if recorded == now:
        return (
            f"The PDK requirement is unchanged ({requirement_text(now)}), so "
            "the change is elsewhere in the fingerprint."
        )
    return (
        "The PDK requirement changed too: the map was submitted under "
        f"{requirement_text(recorded)}, this host's stamp is now "
        f"{requirement_text(now)}, and something else in the fingerprint "
        "changed as well."
    )


def kept_map_route(document: dict[str, Any]) -> str:
    """What an ``--attach <shard map>`` refusal says about the map and its
    jobs (issue #10900): the map is the record of the shard jobs, so it is
    kept -- never to be deleted -- and each shard is collected on its own by
    job id."""
    listed = ", ".join(sim_batch_shard_nonce.job_ids(document)) or "none recorded"
    return (
        "the map is kept and nothing was collected: to collect a shard on its "
        "own, run the same request with the same -o directory and "
        f"`--attach <job id>` (shard job ids: {listed}); to collect all of "
        "them together, submit the request again into another -o directory."
    )


def attach_message(
    path: str,
    stored: dict[str, Any],
    difference: str,
    *,
    request: dict[str, Any] | None,
    requirement: dict[str, Any] | None = None,
    unverified: Sequence[dict[str, str]] = (),
) -> str:
    """The refusal for a shard map whose fingerprint is another request's on
    ``--attach <shard map>`` (issue #10900): what differed, that the map is
    kept and how to reach each shard job, and -- as far as ``request`` tells --
    the PDK requirement's part in it. Given this run's ``unverified`` entries
    (issue #11581), the difference is not claimed to be another request: the
    nonces may be its whole cause, which the kept-map route still resolves."""
    note = pdk_note(request, stored.get("pdk_requirement"), requirement)
    lead = (
        f"--attach: shard map {path} does not match this run's fingerprint"
        if unverified
        else f"--attach: shard map {path} was written for a different request"
    )
    message = f"{lead} ({difference}); {kept_map_route(stored)}"
    if unverified:
        message += f" {sim_batch_shard_nonce.nonce_note(stored, unverified)}"
    return message + (f" {note}" if note else "")


def _tolerance_notice(
    path: str, current: dict[str, Any] | None, recorded: dict[str, Any]
) -> None:
    """Say on stderr that an ``--attach`` accepted a map written under another
    PDK requirement than the attaching host's current one (issue #10900)."""
    now = requirement_text(current)
    print_diagnostic(
        "klt sim: notice: --attach: shard map "
        f"{path} was submitted under another PDK requirement "
        f"({requirement_text(recorded)}); this host's is now {now}, and the "
        "collected results are graded against it"
    )


def scheme_difference(document: dict[str, Any], fingerprint: str) -> str:
    """What a fingerprint refusal compared, as far as the map's recorded
    scheme tells (issue #11555): a map under another scheme than this
    client's, one that records none (written before schemes were), or this
    client's own scheme with a fingerprinted input changed."""
    stored = str(document["fingerprint"])
    prefixes = f"fingerprint: map {stored[:12]}, request {fingerprint[:12]}"
    scheme = document.get(FINGERPRINT_SCHEME_KEY)
    if scheme is None:
        return (
            f"{prefixes} -- one hash of units, seed, netlist and settings, so "
            "which of those changed is not recoverable (the map records no "
            "fingerprint scheme: written before schemes were recorded)"
        )
    if scheme != FINGERPRINT_SCHEME:
        return (
            f"{prefixes} -- the map was written under fingerprint scheme "
            f"{scheme}, this client computes scheme {FINGERPRINT_SCHEME}, so "
            "the client changed; use a client of the map's scheme to resume it"
        )
    return (
        f"{prefixes} -- both under fingerprint scheme {FINGERPRINT_SCHEME}, "
        "so a fingerprinted input changed (units, Monte Carlo seeds, netlist "
        "or .include closure, model library, settings or init lines)"
    )


def attach_fingerprint(
    path: str,
    document: dict[str, Any],
    request: dict[str, Any],
    current: ShardFingerprint | None,
    *,
    adopt_legacy: bool = False,
) -> str | None:
    """The fingerprint ``--attach <shard map>`` opens the map's manifest with
    (issue #10900). ``None`` when the caller has none to compare: the map's
    own is used, as before. Otherwise the map's own when it is the current
    one -- and also when the host's own PDK stamp is all that differs (the
    run was submitted, and is attached, gated and without a pin), which is
    said on stderr: the run then collects and grades against the attaching
    host's current stamp, under the fingerprint the map was written with.
    Also when only the nonces keyed on worker-resolved includes differ
    (issue #11581, :func:`sim_batch_shard_nonce.tolerance`), said on stderr
    too; the caller reports those entries unverified. Anything else is
    refused before a shard is read, the map left as it is.

    A map of this request under the pre-#8390 scheme (issue #11555) is
    collected under its own fingerprint when ``adopt_legacy`` is given and
    its provenance verifies; otherwise it is refused, naming the scheme and
    the flag."""
    stored = str(document["fingerprint"])
    if current is None:
        return None
    now = current() if callable(current) else current
    if now == stored:
        return now
    run = current if isinstance(current, RunFingerprint) else None
    recorded = sim_batch_pdk.recorded_requirement(document.get("pdk_requirement"))
    requirement = run.requirement if run is not None else None
    if (
        run is not None
        and recorded is not None
        and sim_batch_pdk.requirement_read_from_host(request)
        and run.matches_recorded_stamp(recorded, stored)
    ):
        _tolerance_notice(path, requirement, recorded)
        return stored
    if sim_batch_legacy_fingerprint.is_legacy(document, current):
        return _legacy_attach(path, document, request, current, now, adopt_legacy)
    unverified = sim_batch_shard_nonce.tolerance(document, run)
    if unverified:
        sim_batch_shard_nonce.unverified_notice(path, unverified)
        return stored
    raise SimError(
        attach_message(
            path,
            document,
            scheme_difference(document, now),
            request=request,
            requirement=requirement,
            unverified=sim_batch_shard_nonce.candidates(document, run),
        ),
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def attach_admitted(
    path: str,
    document: dict[str, Any],
    request: dict[str, Any],
    current: ShardFingerprint | None,
    *,
    requested: bool,
) -> tuple[str | None, Any]:
    """``--attach <shard map>``'s fingerprint and, for a pre-#8390 map read
    under ``--collect-partial --adopt-legacy-fingerprint``, the adoption its
    collected corners are verified through (issue #11555); ``None`` otherwise."""
    legacy = sim_batch_legacy_fingerprint.attach_adoption(
        document, path, current, requested=requested
    )
    return (
        attach_fingerprint(path, document, request, current, adopt_legacy=requested),
        legacy,
    )


def _legacy_attach(
    path: str,
    document: dict[str, Any],
    request: dict[str, Any],
    current: ShardFingerprint,
    now: str,
    adopt_legacy: bool,
) -> str:
    """Admit a pre-#8390 map for ``--attach <map> --collect-partial
    --adopt-legacy-fingerprint`` under its own fingerprint (issue #11555),
    or refuse it with the scheme, the missing evidence or the flag named."""
    legacy = sim_batch_legacy_fingerprint
    legacy.require_provenance("--attach", path, document, request)
    legacy.require_resolvable_circuit("--attach", path, current)
    if not adopt_legacy:
        raise SimError(
            f"--attach: shard map {path} was written under {legacy.LEGACY_SCHEME} "
            f"(fingerprint: map {str(document['fingerprint'])[:12]}, request "
            f"{now[:12]}); to report its finished shards, re-run with "
            f"--collect-partial {legacy.FLAG}; {kept_map_route(document)}",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    print_diagnostic(
        f"klt sim: notice: --attach: shard map {path} was written under "
        f"{legacy.LEGACY_SCHEME}; its collected units are verified against "
        "this request's drawn seeds and the map is left as written"
    )
    return str(document["fingerprint"])


def _occupied_map_message(path: str, difference: str) -> str:
    return (
        f"--submit-only: shard map {path} belongs to a different request "
        f"({difference}); use a distinct -o directory for this request, or "
        "finish/attach the first one (deleting the map would lose its "
        "--attach path)"
    )


def check_submit_request(
    path: str, document: dict[str, Any], request: dict[str, Any]
) -> None:
    """Check the request against the same map snapshot as the retained jobs.

    The fingerprint can match after a pin is dropped. Reuse jobs only when the
    request digest matches or the difference is confined to batch settings.
    A map predating init-line fingerprinting must name this request (#11270).
    """
    from . import sim_batch_init_lines, sim_batch_resume_receipt, sim_batch_shards

    if not document["shards"]:
        return
    mismatch = sim_batch_shards.shard_map_mismatch(document, request)
    if mismatch is None:
        sim_batch_init_lines.refuse_map("--submit-only", path, document, request)
        return
    if document["request_sha256"] in sim_batch_resume_receipt._accepted_digests(
        document, request
    ):
        return
    sections = document.get("request_sections")
    if document.get(sim_batch_init_lines.INIT_KEYED) is True and isinstance(
        sections, dict
    ):
        differing = sim_batch_shards.differing_request_fields(sections, request)
        if differing and all(field.split(".", 1)[0] == "batch" for field in differing):
            return
    raise SimError(
        _occupied_map_message(path, mismatch),
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def mismatch_error(
    path: str,
    stored: dict[str, Any],
    fingerprint: str,
    submit_only: bool,
    *,
    attach: bool = False,
    request: dict[str, Any] | None = None,
    run: RunFingerprint | None = None,
) -> SimError:
    """Explain the fingerprint mismatch for the operation the caller requested.
    ``run`` is the run's own :class:`RunFingerprint`, when the caller holds
    it: its worker-resolved entries name the likely cause (issue #11581)."""
    difference = scheme_difference(stored, fingerprint)
    unverified = sim_batch_shard_nonce.candidates(stored, run)
    if submit_only:
        message = _occupied_map_message(path, difference)
    elif attach:
        message = attach_message(
            path, stored, difference, request=request, unverified=unverified
        )
    elif unverified:
        message = sim_batch_shard_nonce.resume_message(path, stored, unverified)
    else:
        message = (
            f"--resume: shard map {path} was written for a different request "
            f"({difference}); delete it or drop --resume"
        )
    return SimError(message, code=sim_batch.BATCH_SHARD_MANIFEST_CODE)


def unreadable_message(path: str, exc: Exception, *, attach: bool) -> str:
    """Why a shard map cannot be read. ``--resume`` may say "delete it or
    drop --resume" (resuming would re-submit shards that may already have
    finished); ``--attach`` (issue #10900) may not -- the map is the only
    record of those shards."""
    if attach:
        return f"--attach: shard map {path} is unreadable ({exc}); the map is kept"
    return (
        f"--resume: shard map {path} is unreadable ({exc}); delete it "
        "or drop --resume (resuming would otherwise re-submit shards "
        "that may already have finished)"
    )
