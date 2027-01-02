"""Translate the default sim fleet's published eda-batch-image/1 record."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from ._jsonnum import is_finite_number
from .pdk_families import pdk_variant_family
from .sim_batch_contract import BATCH_IMAGE_PROFILE_CODE, SIM_IMAGE_PROFILES
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch import BatchConfig


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _open_pdks_commit(inventory: dict[str, Any], family: str) -> str | None:
    pin = _text(inventory.get(f"{family}_open_pdks"))
    return pin if pin and re.fullmatch(r"[0-9a-f]{40}", pin) else None


def _identity_rows(
    record: Any, pdk: str | None, region: str | None
) -> list[dict[str, Any]]:
    if not isinstance(record, dict) or record.get("schema") != "eda-batch-image/1":
        return []
    ami, location = _text(record.get("ami_id")), _text(record.get("region"))
    if not ami or not re.fullmatch(r"ami-(?:[a-f0-9]{8}|[a-f0-9]{17})", ami):
        return []
    if not location or (region and region != location):
        return []
    tools, inventory = record.get("tools"), record.get("pdk")
    if not isinstance(tools, dict) or not isinstance(inventory, dict):
        return []
    variants = _text(inventory.get("variants"))
    if not variants:
        return []
    installed = variants.split()
    families = {pdk_variant_family(v) for v in ([pdk] if pdk else installed)}
    version = _text(tools.get("klt_build")) or _text(tools.get("klt"))
    engine = _text(tools.get("ngspice"))
    return [
        {
            "pdk": "sky130A" if family == "sky130" else family,
            "region": location,
            "ami_id": ami,
            "klt_version": version,
            "klt_ref": None,  # source_commit identifies the 2am bake, not klt.
            "pdk_variants": installed,
            "open_pdks_commit": _open_pdks_commit(inventory, family),
            "ngspice_version": engine.removeprefix("ngspice-") if engine else None,
            "pdk_snapshot": None,
        }
        for family in sorted(families)
    ]


def reportable_runner_images(images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``images`` as a report may carry them (#9187): every published runner
    identity field except ``ami_id``, which names a cloud image. A report is
    public evidence; the launcher still resolves the AMI to boot."""
    return [
        {key: value for key, value in image.items() if key != "ami_id"}
        for image in images
    ]


def separate_image_profile(pdk: str | None) -> bool:
    """The provisioner routes this PDK variant to a separate image profile,
    whose runner the default pointer does not describe: its identity is
    unknown by design, not through a failed read."""
    return pdk is not None and pdk.startswith("ihp-sg13cmos5l")


def require_profile_carries_pdk(request: dict[str, Any], outcome: str) -> None:
    """Refuse an opt-in ``klt sim`` profile (``simlong``, ``simxlong``) for
    SG13CMOS5L (issues #12105, #10889): each runs on the ``sim`` image, and
    naming it overrides the PDK route to the CMOS5L image. Every name after
    the default in :data:`SIM_IMAGE_PROFILES` is covered, so a profile added
    there is refused too. Reads only the request, never the image pointer."""
    pdk = str((request.get("models") or {}).get("pdk") or "")
    profile = (request.get("batch") or {}).get("image_profile")
    opt_in = profile in SIM_IMAGE_PROFILES[1:]
    if not opt_in or pdk_variant_family(pdk) != "sg13cmos5l":
        return
    remedy = "omit request.batch.image_profile or set it to 'sim'"
    if not separate_image_profile(pdk):
        remedy += ", and set models.pdk to 'ihp-sg13cmos5l'"
    raise SimError(
        f"backend 'batch': request.batch.image_profile {profile!r} cannot run "
        f"models.pdk {pdk!r} -- {outcome}. {profile!r} runs on the 'sim' image, "
        f"which does not carry SG13CMOS5L; {remedy} (SG13CMOS5L has no "
        "long-running profile)",
        code=BATCH_IMAGE_PROFILE_CODE,
    )


def unshipped_variant_remedy(pdk: str) -> str:
    """Suggest the separate image's variant for the bare CMOS5L family name."""
    if pdk == "sg13cmos5l":
        return (
            "use models.pdk: 'ihp-sg13cmos5l' (SG13CMOS5L runs on a separate "
            "image profile, which that list does not describe)"
        )
    return "use one of those variants as models.pdk"


#: Seconds one attempt to read the pointer gets (issue #11336). The AWS CLI
#: child that serves it resolves its own profile before answering, and on a
#: loaded client host it can outlast this; the budget is a knob, and a read
#: that times out is tried once more before the runner is reported unknown.
DEFAULT_IMAGE_POINTER_TIMEOUT_S = 5.0

#: Host-wide default for ``request.batch.image_pointer_timeout_s``, like
#: :data:`~klayout_tools.sim_batch_contract.MAX_JOB_SECONDS_ENV`: a busy
#: shared client sets it once for every request it submits.
IMAGE_POINTER_TIMEOUT_ENV = "KLT_BATCH_IMAGE_POINTER_TIMEOUT_S"

#: Reads of the pointer before a slow one is reported ``"timeout"``: the
#: first and one retry, so the whole read is bounded by twice the budget.
IMAGE_POINTER_READ_ATTEMPTS = 2


def _resolve_image_pointer_timeout_s(batch_spec: dict[str, Any]) -> float:
    """``request.batch.image_pointer_timeout_s`` (issue #11336): the budget,
    in seconds, for each attempt to read the published image pointer.
    Resolution order: this field, ``$KLT_BATCH_IMAGE_POINTER_TIMEOUT_S``,
    else :data:`DEFAULT_IMAGE_POINTER_TIMEOUT_S`. A present but not
    positive-finite number is a SimError naming its source, raised before
    any S3 write, never a silent fall-through to a less specific source; as
    for ``max_job_seconds``, only the value that gets selected is read."""
    candidates: tuple[tuple[str, Any], ...] = (
        (
            "request.batch.image_pointer_timeout_s",
            batch_spec.get("image_pointer_timeout_s"),
        ),
        (f"${IMAGE_POINTER_TIMEOUT_ENV}", os.environ.get(IMAGE_POINTER_TIMEOUT_ENV)),
    )
    for label, raw in candidates:
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            continue
        value: Any = raw
        if isinstance(raw, str):
            try:
                value = float(raw.strip())
            except ValueError:
                value = None
        if not is_finite_number(value) or value <= 0:
            raise SimError(
                f"{label} must be a positive number of seconds (got {raw!r})"
            )
        return float(value)
    return DEFAULT_IMAGE_POINTER_TIMEOUT_S


class PointerRead(NamedTuple):
    """One read of the published image pointer: the runner identities its
    record yields and, when there are none, why (issue #11336)."""

    images: list[dict[str, Any]]
    #: ``"timeout"`` -- the read outlasted its budget on every attempt, as on
    #: a loaded client host; re-run, or raise the budget. ``"read_failed"``
    #: -- the read command exited non-zero or could not run, which also
    #: covers credential, profile and access errors, so it is never proof
    #: that no pointer is published. ``"invalid"`` -- a record was fetched
    #: but is not a usable ``eda-batch-image/1``. ``None`` when there are
    #: identities, or when nothing was read (a separate image profile).
    reason: str | None


def read_batch_runner_pointer(
    pdk: str | None,
    region: str | None,
    get_object: list[str],
    run: Callable[[list[str], float], subprocess.CompletedProcess[str]],
    *,
    timeout_s: float = DEFAULT_IMAGE_POINTER_TIMEOUT_S,
) -> PointerRead:
    """Read one small S3 object. An unavailable or invalid pointer is
    unknown, with :attr:`PointerRead.reason` saying which; a read that
    times out is retried once, so the read is bounded by
    ``IMAGE_POINTER_READ_ATTEMPTS * timeout_s`` in all."""
    if separate_image_profile(pdk):
        return PointerRead([], None)
    for attempt in range(1, IMAGE_POINTER_READ_ATTEMPTS + 1):
        try:
            with tempfile.TemporaryDirectory() as scratch:
                path = Path(scratch) / "current.json"
                result = run([*get_object, str(path)], timeout_s)
                if result.returncode:
                    return PointerRead([], "read_failed")
                payload = path.read_bytes()
        except subprocess.TimeoutExpired:
            if attempt < IMAGE_POINTER_READ_ATTEMPTS:
                continue
            return PointerRead([], "timeout")
        except (OSError, ValueError, subprocess.SubprocessError):
            return PointerRead([], "read_failed")
        break
    try:
        images = _identity_rows(json.loads(payload), pdk, region)
    except (ValueError, RecursionError):
        return PointerRead([], "invalid")
    return PointerRead(images, None if images else "invalid")


def _with_runner_read(config: BatchConfig, pdk: str | None) -> BatchConfig:
    """``config`` with the pointer snapshot read into it once -- its runner
    identities and, when there are none, why -- so every gate and shard of
    the request reuses it instead of reading again (issue #11336).

    Moved from :mod:`klayout_tools.sim_batch` unchanged, to keep that
    module's size ratchet green (issue #11352)."""
    if config.runner_images is not None:
        return config
    read = config.read_runner_pointer(pdk)
    return replace(config, runner_images=read.images, runner_read_reason=read.reason)
