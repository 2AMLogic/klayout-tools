"""Async submit/attach for ``klt pex`` on the ``batch`` backend (issue #4619).

A pex run is several ``run_sim`` calls -- a schematic leg and an extracted leg
per testbench, plus a device-only leg under ``--device-only-leg`` (issue
#9558) -- so no single job id can address it. ``--submit-only`` runs
each leg with ``run_sim(submit_only=True)`` and records what every leg
returned (its ``job_id``, or the ``batch-shards.json`` path of a sharded leg)
in a ``pex-submit.json`` manifest under the run's artifact root.
``--attach MANIFEST`` re-runs the same ``klt pex`` command, but hands each
leg's recorded value to ``run_sim(attach_job_id=...)`` instead of simulating,
so the rest of the run -- extraction, diagnostics, ``_build_delta_rows`` --
produces the normal report unchanged.
"""

import json
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from .pex_attach_replay import (
    SKIPS_KEY,
    netlist_verified,
    replayed_extraction,
)
from .pex_attach_replay import (
    keeps_submitted_netlist as keeps_submitted_netlist,
)
from .pex_errors import PexError
from .sim_errors import SimError

#: File name of the submit manifest, written under the pex artifact root.
MANIFEST_NAME = "pex-submit.json"

#: Schema of the manifest and of the ``submitted`` status payload.
ASYNC_SCHEMA_VERSION = 2

#: The ``side`` of every testbench's two measured legs, in submission order.
MEASURED_SIDES = ("schematic", "extracted")

#: The ``side`` of the parasitic-free third leg ``--device-only-leg`` adds
#: (issue #9558), submitted and collected like the two measured legs.
DEVICE_ONLY_SIDE = "device-only"

#: ``PexError.code`` values this module raises.
MANIFEST_INVALID_CODE = "pex_manifest_invalid"
FINGERPRINT_MISMATCH_CODE = "resume_fingerprint_mismatch"
LEG_MISSING_CODE = "pex_attach_leg_missing"
MANIFEST_INCOMPLETE_CODE = "pex_manifest_incomplete"
ASYNC_UNSUPPORTED_CODE = "pex_async_unsupported"
MANIFEST_NO_REQUEST_CODE = "pex_manifest_no_request"

#: Diagnostic codes of a corner whose collected results a required PDK
#: revision check withheld (``options.require_pdk_match``, issue #3462): its
#: shard job ran and was collected, but the corner came back unrun-style,
#: coded ``pdk_stamp_mismatch`` (a proven different revision) or
#: ``pdk_stamp_not_comparable`` (missing or unusable evidence). Such a leg
#: leaves its shard jobs to collect again (issue #10812). Deliberately not in
#: ``sim_batch_resume.UNRUN_BATCH_CODES``, which also decides what a
#: checkpoint records and which units ``--resume`` submits again.
WITHHELD_BATCH_CODES = frozenset({"pdk_stamp_mismatch", "pdk_stamp_not_comparable"})


def validate_async_flags(
    *,
    submit_only: bool,
    attach: str | None,
    backend: str | None,
    resume: bool | None,
    measure_command: Sequence[str] | None,
    extract_only: bool,
) -> None:
    """Refuse every combination the async forms cannot represent, by name,
    before anything is extracted or written."""
    if not submit_only and attach is None:
        return
    flag = "--submit-only" if submit_only else "--attach"
    reason = None
    if submit_only and attach is not None:
        reason = (
            "--submit-only and --attach are mutually exclusive: attach collects "
            "an already-submitted run, submit-only launches a new one"
        )
    elif backend is not None and backend != "batch":
        reason = f"{flag} requires backend 'batch' (got '{backend}')"
    elif resume:
        reason = f"{flag} cannot be combined with --resume"
    elif measure_command is not None:
        reason = f"{flag} cannot be combined with --measure-command"
    elif extract_only:
        reason = f"{flag} cannot be combined with --extract-only (nothing is simulated)"
    if reason is not None:
        raise PexError(reason, code=ASYNC_UNSUPPORTED_CODE)


def validate_capacity_wait(capacity_wait_s: float | None, backend: str | None) -> None:
    """Issue #5280: refuse a bad ``--wait-for-capacity`` before any I/O, by the
    resolver ``klt sim`` applies per leg."""
    if capacity_wait_s is None:
        return
    from .sim_batch import resolve_capacity_wait_s

    try:
        resolve_capacity_wait_s({"capacity_wait_s": capacity_wait_s})
    except SimError as exc:
        raise PexError(str(exc), code=exc.code) from exc
    if backend is not None and backend != "batch":
        raise PexError(
            f"--wait-for-capacity requires backend 'batch' (got {backend!r})"
        )


def batch_shard_flags(**flags: int | float | bool | None) -> dict[str, Any]:
    """The given (non-``None``) batch flags, for the ``run_sim`` kwargs."""
    return {key: value for key, value in flags.items() if value is not None}


def _leg_names(legs: Iterable[tuple[str, str]]) -> str:
    """``testbench/side`` per leg, sorted and comma-joined, for an error."""
    return ", ".join(f"{testbench}/{side}" for testbench, side in sorted(legs))


def _unfinished(testbench: str, side: str, report: Mapping[str, Any]) -> bool:
    """Whether an attach leg's report leaves work to collect (issue #10804): it
    yields an ``unfinished[]`` entry, by the rule the report itself is built
    with, or has a corner that never ran. The latter covers a poll timeout or a
    Spot-interrupted job, which return such corners instead of raising and may
    still be running. So does a corner whose collected results a required PDK
    revision check withheld (issue #10812): the jobs ran, and a repeated
    ``--attach`` that reads a matching stamp collects them.
    ``pex_sim_evidence`` is imported lazily: it may import this module back
    (#10797), which a module-level import here would turn into a cycle."""
    from . import pex_sim_evidence
    from .sim_batch_resume import UNRUN_BATCH_CODES

    if pex_sim_evidence.unfinished_leg(testbench, side, report) is not None:
        return True
    uncollected = UNRUN_BATCH_CODES | WITHHELD_BATCH_CODES
    return any(
        diagnostic.get("code") in uncollected
        for corner in report.get("corners") or []
        for diagnostic in corner.get("diagnostics") or []
    )


def load_request(manifest_path: str) -> dict[str, Any]:
    """The ``klt pex`` request a ``--submit-only`` run recorded in its
    manifest, for a bare ``--attach`` (issue #4692). A manifest without one
    (written before schema 2) is refused by name."""
    manifest = AsyncLegs._load(manifest_path)
    request = manifest.get("request")
    if not isinstance(request, dict):
        raise PexError(
            f"--attach: manifest '{manifest_path}' (schema_version "
            f"{manifest.get('schema_version')}) records no request, so a bare "
            "--attach cannot rebuild the run; re-run `klt pex --attach` with "
            "the original layout, --deck and testbench arguments, or submit "
            "again to write a schema-2 manifest",
            code=MANIFEST_NO_REQUEST_CODE,
        )
    return request


class AsyncLegs:
    """Routes every pex ``run_sim`` leg: blocking (``mode=None``), submit
    (``"submit"``) or attach (``"attach"``)."""

    def __init__(
        self,
        *,
        submit_only: bool,
        attach: str | None,
        work_dir: str,
        request: Mapping[str, Any] | None = None,
        device_only_leg: bool = False,
    ) -> None:
        self._request = dict(request) if request is not None else None
        # Issue #9558: the manifest's expected leg set follows --device-only-leg.
        self._sides = MEASURED_SIDES + ((DEVICE_ONLY_SIDE,) if device_only_leg else ())
        self.mode = "submit" if submit_only else "attach" if attach else None
        self.submitting = self.mode == "submit"
        self.manifest_path = (
            os.path.join(work_dir, MANIFEST_NAME)
            if self.submitting
            else os.path.abspath(attach)
            if attach
            else None
        )
        self._legs: list[dict[str, Any]] = []
        self._recorded: dict[tuple[str, str], dict[str, Any]] = {}
        self._manifest: dict[str, Any] = {}
        self._schematic_top: str | None = None
        self._bind_pins_by_name = False
        self._extracted_netlist_sha256: str | None = None
        self._request_sha256: dict[str, str] = {}
        self._collected: set[tuple[str, str]] = set()
        self._skips: list[list[Any]] | None = None
        # Issue #4686: a re-run of an interrupted --submit-only replays the
        # legs the earlier run recorded instead of submitting them again.
        if self.mode == "attach" or (
            self.submitting and os.path.isfile(self.manifest_path or "")
        ):
            self._manifest = self._load(self.manifest_path, flag=self._flag())
            self._recorded = {
                (leg["testbench"], leg["side"]): leg for leg in self._manifest["legs"]
            }
            if self.submitting:
                self._legs = list(self._manifest["legs"])

    def extract(self, extract: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run the extraction, repeating a recorded manifest's per-net
        time-budget choices (issue #11175)."""
        result, self._skips = replayed_extraction(
            extract,
            *args,
            manifest=self._manifest,
            attaching=self.mode == "attach",
            **kwargs,
        )
        return result

    def _flag(self) -> str:
        return "--submit-only" if self.submitting else "--attach"

    @staticmethod
    def _load(path: str | None, *, flag: str = "--attach") -> dict[str, Any]:
        try:
            with open(path or "", encoding="utf-8") as handle:
                manifest = json.load(handle)
            legs = manifest["legs"]
            for leg in legs:
                leg["testbench"], leg["side"], leg["attach"]
            manifest["testbenches"], manifest["extracted_netlist_sha256"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise PexError(
                f"{flag}: cannot read pex submit manifest '{path}': {exc!r}",
                code=MANIFEST_INVALID_CODE,
                carried=(path,) if path else (),
            ) from exc
        return manifest

    def verify(
        self,
        *,
        extracted_netlist_sha256: str | None,
        request_sha256: Mapping[str, str],
        schematic_top: str | None = None,
        bind_pins_by_name: bool = False,
    ) -> None:
        """Refuse a manifest recorded for different inputs than this
        invocation extracted/loaded (the sim ``--attach`` precedent), one
        whose leg set is not this invocation's (issue #9558), and an
        ``--attach`` of a manifest whose submit never finished."""
        self._schematic_top = (
            schematic_top.lower() if schematic_top is not None else None
        )
        self._bind_pins_by_name = bind_pins_by_name
        self._extracted_netlist_sha256 = extracted_netlist_sha256
        self._request_sha256 = dict(request_sha256)
        if not self._manifest:
            return
        if self._manifest.get("schematic_top") != self._schematic_top:
            raise PexError(
                f"{self._flag()}: schematic DUT selection differs from the manifest",
                code=FINGERPRINT_MISMATCH_CODE,
            )
        if self._manifest.get("bind_pins_by_name", False) != bind_pins_by_name:
            raise PexError(
                f"{self._flag()}: --bind-pins-by-name differs from the manifest",
                code=FINGERPRINT_MISMATCH_CODE,
            )
        recorded = {
            tb["label"]: tb["request_sha256"] for tb in self._manifest["testbenches"]
        }
        if self._manifest[
            "extracted_netlist_sha256"
        ] != extracted_netlist_sha256 or recorded != dict(request_sha256):
            raise PexError(
                f"{self._flag()}: manifest '{self.manifest_path}' was submitted for "
                "different inputs (extracted netlist or testbench requests "
                "changed); re-run the same klt pex command that produced it, "
                "or submit again into a fresh --outdir",
                code=FINGERPRINT_MISMATCH_CODE,
            )
        self._refuse_unrequested_legs()
        if self.mode == "attach":
            self._refuse_missing_legs()
        netlist_verified()

    def _expected(self) -> set[tuple[str, str]]:
        """Every ``(testbench, side)`` leg this invocation requests."""
        return {(label, side) for label in self._request_sha256 for side in self._sides}

    def _refuse_unrequested_legs(self) -> None:
        """Issue #9558: a recorded leg this invocation does not request -- a
        device-only leg, without ``--device-only-leg`` -- would be silently
        dropped by an attach, so the manifest/flag mismatch is refused like
        any other manifest written for a different command."""
        unrequested = set(self._recorded) - self._expected()
        if unrequested:
            raise PexError(
                f"{self._flag()}: manifest '{self.manifest_path}' was submitted "
                "with legs this invocation does not request ("
                f"{_leg_names(unrequested)}): re-run the same klt pex command "
                "that produced it, passing the flags it was submitted with "
                "(--device-only-leg), or submit again into a fresh --outdir",
                code=FINGERPRINT_MISMATCH_CODE,
            )

    def _refuse_missing_legs(self) -> None:
        """``--attach`` of a manifest lacking a leg this invocation requests:
        an interrupted submit, or one made without ``--device-only-leg``.
        Nothing is simulated to fill the gap."""
        missing = self._expected() - set(self._recorded)
        names = _leg_names(missing) or "unknown"
        path = self.manifest_path
        if not self._manifest.get("complete", True):
            raise PexError(
                f"--attach: manifest '{path}' is incomplete -- the "
                "--submit-only run that wrote it was interrupted before every "
                f"leg was submitted (missing legs: {names}); re-run the same "
                "`klt pex --submit-only` command to finish submitting",
                code=MANIFEST_INCOMPLETE_CODE,
            )
        if missing:
            raise PexError(
                f"--attach: manifest '{path}' was submitted without every leg "
                f"this attach requests (missing legs: {names}); re-run the "
                "same `klt pex --submit-only` command with this attach's "
                "flags -- the legs already recorded are kept, only the "
                "missing ones are submitted -- or attach with the flags it "
                "was submitted with",
                code=MANIFEST_INCOMPLETE_CODE,
            )

    def run(
        self,
        run_sim: Callable[..., dict[str, Any]],
        request_path: str,
        *,
        testbench: str,
        side: str,
        artifacts_dir: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """One leg. Blocking mode is exactly the plain ``run_sim`` call."""
        if self.mode is None:
            return run_sim(request_path, artifacts_dir=artifacts_dir, **kwargs)
        if self.mode == "attach":
            leg = self._recorded.get((testbench, side))
            if leg is None:
                raise PexError(
                    f"--attach: manifest '{self.manifest_path}' has no "
                    f"{side}-side leg for testbench '{testbench}'",
                    code=LEG_MISSING_CODE,
                )
            # Attach launches nothing, so there is no capacity to wait for;
            # `sim` refuses the flag with --attach, but "re-run the same
            # command" must stay true (issue #5683). Validation already ran.
            kwargs.pop("capacity_wait_s", None)
            report = run_sim(
                request_path,
                artifacts_dir=artifacts_dir,
                attach_job_id=leg["attach"],
                **kwargs,
            )
            if not _unfinished(testbench, side, report):
                self._collected.add((testbench, side))
            return report
        replayed = self._recorded.get((testbench, side))
        if replayed is not None:
            # Already submitted by an earlier, interrupted run: no new job.
            return replayed
        try:
            report = run_sim(
                request_path, artifacts_dir=artifacts_dir, submit_only=True, **kwargs
            )
        except SimError as exc:
            # A leg that cannot be submitted is fatal here: unlike a blocking
            # run there is no half-report to keep.
            raise PexError(
                f"testbench '{testbench}': {side}-side submit failed: {exc}",
                code=exc.code,
            ) from exc
        sharded = bool(report.get("sharded"))
        self._legs.append(
            {
                "testbench": testbench,
                "side": side,
                "sharded": sharded,
                "attach": report["manifest_path"] if sharded else report["job_id"],
                "unit_count": report.get("unit_count"),
            }
        )
        # Issue #4686: persist before the next leg, so a caller killed
        # mid-submit leaves a manifest a re-run can pick up.
        self._write(complete=False)
        return report

    def remove_collected_shard_maps(self) -> None:
        """After a fully successful ``--attach`` (issue #4721): drop every
        sharded leg's ``batch-shards.json``. ``run_sim`` keeps the map of a
        sharded attach so an interrupted multi-leg attach can be re-run;
        only now is nothing left to re-attach to.

        All or nothing (issue #10804): unless every leg of the manifest was
        collected clean during this attach, every map is kept -- a leg that
        raised, lost shards, left corners unrun or had its collected results
        withheld by a required PDK revision check (issue #10812), or was never
        attempted (a device-only leg behind a failed extracted leg) leaves its
        shard jobs to be collected by a repeated ``--attach``, which runs every
        leg again and refuses a map it cannot read. A no-op outside attach."""
        if self.mode != "attach" or not self._every_leg_collected():
            return
        for leg in self._legs_to_clean():
            try:
                os.remove(leg)
            except OSError:
                pass

    def _every_leg_collected(self) -> bool:
        """Issue #10804: whether every leg the manifest records returned a
        report with no unfinished shards or unrun corners during this attach.
        A leg whose ``run_sim`` call raised, or that was never attempted, is
        not among ``_collected``."""
        return set(self._recorded) <= self._collected

    def _legs_to_clean(self) -> list[str]:
        return [
            str(leg["attach"])
            for leg in (self._manifest.get("legs") or [])
            if leg.get("sharded") and str(leg.get("attach", "")).endswith(".json")
        ]

    def _write(self, *, complete: bool) -> None:
        payload: dict[str, Any] = {
            "schema_version": ASYNC_SCHEMA_VERSION,
            **(
                {"schematic_top": self._schematic_top}
                if self._schematic_top is not None
                else {}
            ),
            **({"bind_pins_by_name": True} if self._bind_pins_by_name else {}),
            "complete": complete,
            "extracted_netlist_sha256": self._extracted_netlist_sha256,
            "testbenches": [
                {"label": label, "request_sha256": sha}
                for label, sha in self._request_sha256.items()
            ],
            "legs": self._legs,
        }
        if self._request is not None:
            payload["request"] = self._request
        if self._skips is not None:
            payload[SKIPS_KEY] = self._skips
        path = self.manifest_path or ""
        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(tmp_path, path)

    def finish_submit(
        self,
        *,
        extracted_netlist_sha256: str | None,
        request_sha256: Mapping[str, str],
    ) -> dict[str, Any]:
        """Write the final (``complete``) manifest and return the
        ``submitted`` status payload."""
        self._extracted_netlist_sha256 = extracted_netlist_sha256
        self._request_sha256 = dict(request_sha256)
        recorded = {(leg["testbench"], leg["side"]) for leg in self._legs}
        missing = [
            f"{label}/{side}"
            for label in self._request_sha256
            for side in self._sides
            if (label, side) not in recorded
        ]
        if missing:
            raise PexError(
                "--submit-only: refusing to mark the manifest complete -- "
                f"missing legs: {', '.join(missing)}",
                code=MANIFEST_INCOMPLETE_CODE,
            )
        self._write(complete=True)
        return {
            "schema_version": ASYNC_SCHEMA_VERSION,
            "status": "submitted",
            "manifest_path": self.manifest_path,
            "leg_count": len(self._legs),
            "legs": self._legs,
        }
