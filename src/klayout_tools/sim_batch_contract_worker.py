"""Batch contract: worker capture and runner-support assessment.

Split from :mod:`klayout_tools.sim_batch_contract` (issue #4065), moved verbatim.
"""

from __future__ import annotations

import hashlib
import re
import shlex
from collections.abc import Callable, Iterable, Sequence
from importlib.resources import files
from typing import TYPE_CHECKING, Any

from ._digest import normalize_sha256
from ._jsonnum import is_int
from .pdk_store import worker_store_evidence_source
from .sim_batch_contract import (
    _BATCH_PREFLIGHT_REJECT_EXIT,
    _DECKS_BASE_RELEASE,
    _DECKS_FIRST_DEV,
    _PAR_BACKEND_FIRST_DEV,
    BATCH_REPORT_FILENAME,
    BATCH_RUNNER_LACKS_DECKS_CODE,
    BATCH_RUNNER_LACKS_PLACE_AND_ROUTE_BACKEND_CODE,
)
from .sim_batch_contract_spec import (
    _release_segment,
)
from .sim_batch_contract_worker_capture import WORKER_CAPTURE_TEMPLATE
from .sim_errors import SimError
from .sim_staging import MAX_STAGED_MODEL_FILES

if TYPE_CHECKING:
    from .sim_batch import BatchConfig


BATCH_WORKER_ENVIRONMENT_FILENAME = "worker_environment.json"

#: Bounds shared by the worker-side capture and the client-side re-validation.
WORKER_CAPTURE_BANNER_MAX = 2000
WORKER_CAPTURE_STR_MAX = 300
WORKER_CAPTURE_FILE_MAX = 65536
WORKER_CAPTURE_PROBE_TIMEOUT_S = 10
#: Staged model files the worker capture digests: the stager's own cap, so a
#: closure the stager accepts is compared in full (issue #10090).
WORKER_CAPTURE_MODEL_INPUTS_MAX = MAX_STAGED_MODEL_FILES
#: Per-file entries the capture keeps beside the closure digest and the client
#: re-reads: a bounded sample that names differing files, never the comparison's
#: coverage.
WORKER_CAPTURE_MODEL_INPUTS_REPORT_MAX = 64

#: Bounds for init lines retained from the worker's simulation report.
WORKER_INIT_LINES_MAX = 256
WORKER_INIT_LINE_MAX = 2000
WORKER_INIT_CHARS_MAX = 32768


def _bounded_str(value: Any, limit: int = WORKER_CAPTURE_STR_MAX) -> str | None:
    """A JSON-safe, bounded, control-character-free copy of a captured string
    (``None`` for anything that is not a string)."""
    if not isinstance(value, str):
        return None
    cleaned = "".join(ch if (ch >= " " or ch in "\n\t") else "?" for ch in value)
    return cleaned[:limit]


def _capture_engine_digest(request: dict[str, Any]) -> bool:
    """Whether the worker capture digests the selected executable: every
    ngspice request, deck lists included (issue #11629), never Xyce."""
    return request.get("engine", "ngspice") == "ngspice"


def _bounded_simulator(
    raw: Any, request: dict[str, Any] | None
) -> dict[str, str | None]:
    """Sanitize the simulator capture before incorporating it into a report."""
    sim = raw if isinstance(raw, dict) else {}
    result = {
        "requested_binary": _bounded_str(sim.get("requested_binary")),
        "binary_source": _bounded_str(sim.get("binary_source"), 40),
        "selected_path": _bounded_str(sim.get("selected_path")),
        "version_banner": _bounded_str(
            sim.get("version_banner"), WORKER_CAPTURE_BANNER_MAX
        ),
        "version_probe": _bounded_str(sim.get("version_probe"), 40),
    }
    if "binary_sha256" in sim and _capture_engine_digest(request or {}):
        result["binary_sha256"] = normalize_sha256(sim["binary_sha256"])
        result.update(_bounded_launcher(sim))
    return result


def _bounded_launcher(sim: dict[str, Any]) -> dict[str, str | None]:
    """The capture's account of what the selected executable is (issue
    #11664), kept only beside a digest of that executable:
    ``binary_kind`` is ``"binary"`` or ``"launcher"``, and a launcher's
    ``launcher_target`` is an absolute path and ``launcher_target_sha256`` a
    lowercase digest. Anything else -- an older capture, a value that is not
    one of these -- adds nothing, as if the executable were a plain binary."""
    kind = sim.get("binary_kind")
    if kind not in ("binary", "launcher"):
        return {}
    result: dict[str, str | None] = {"binary_kind": kind}
    if kind == "launcher":
        target = _bounded_str(sim.get("launcher_target"))
        absolute = target if target and target.startswith("/") else None
        result["launcher_target"] = absolute
        result["launcher_target_sha256"] = normalize_sha256(
            sim.get("launcher_target_sha256")
        )
    return result


def _bounded_model_inputs(doc: dict[str, Any]) -> list[dict[str, str | None]] | None:
    """The worker-reported ``model_inputs`` sample, re-validated and bounded.
    ``None`` (not ``[]``) when the capture carries no list at all."""
    models_in = doc.get("model_inputs")
    if not isinstance(models_in, list):
        return None
    return [
        {
            "name": _bounded_str(entry.get("name")),
            "sha256": _bounded_str(entry.get("sha256"), 64),
        }
        for entry in models_in[:WORKER_CAPTURE_MODEL_INPUTS_REPORT_MAX]
        if isinstance(entry, dict)
    ]


def _bounded_model_inputs_closure(doc: dict[str, Any]) -> dict[str, Any] | None:
    """The worker's digest over every staged model file it hashed (issue
    #10090), ``{"count": <files digested>, "sha256": <hex>}``; ``None`` when
    the capture carries none, or a malformed one."""
    raw = doc.get("model_inputs_closure")
    if not isinstance(raw, dict):
        return None
    sha256 = normalize_sha256(raw.get("sha256"))
    count = raw.get("count")
    if sha256 is None or not is_int(count) or count < 0:
        return None
    return {"count": count, "sha256": sha256}


def model_inputs_closure_digest(entries: Iterable[tuple[str, str]]) -> str:
    """SHA-256 over the sorted ``(name, sha256)`` pairs of a staged model
    closure (issue #10090). The client recomputes it from
    ``environment.staged_model_inputs`` and compares it with the worker's
    ``model_inputs_closure.sha256``; :data:`_WORKER_CAPTURE_PROGRAM`'s
    ``closure_digest`` is the worker-side mirror, so a change here is a
    change there."""
    digest = hashlib.sha256()
    for name, sha256 in sorted(entries):
        digest.update(name.encode("utf-8") + b"\0" + sha256.encode("ascii") + b"\n")
    return digest.hexdigest()


def _bounded_init_lines(value: Any) -> list[str] | None:
    """Reject oversized/malformed content rather than truncating a hashed file."""
    if not isinstance(value, list) or not 0 < len(value) <= WORKER_INIT_LINES_MAX:
        return None
    if any(not isinstance(line, str) for line in value):
        return None
    if any(len(line) > WORKER_INIT_LINE_MAX for line in value):
        return None
    if sum(len(line) + 1 for line in value) > WORKER_INIT_CHARS_MAX:
        return None
    if any(ch < " " and ch not in "\n\t" for line in value for ch in line):
        return None
    return list(value)


def bounded_ngspice_init(environment: Any) -> dict[str, Any] | None:
    """Bounded init provenance from a launch record's ``ngspice_init`` block:
    the ``environment`` of the worker's own on-host report (#6045), or of
    the record a deck worker writes before its first unit (issue #11552).

    Preflight runs before klt writes its per-corner init files. Use the
    collected evidence instead of guessing from the client request or HOME.
    Source is a closed, path-free vocabulary; home contents and extra keys
    are never copied. Missing/legacy/Xyce/malformed observations stay null.
    """
    block = environment.get("ngspice_init") if isinstance(environment, dict) else None
    if not isinstance(block, dict):
        return None
    source = block.get("source")
    if source == "none":
        return {"source": "none", "lines": None, "sha256": None}
    if source not in ("request", "thread_pin", "home"):
        return None
    digest = block.get("sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        return None
    lines = _bounded_init_lines(block.get("lines")) if source != "home" else None
    if source != "home" and lines is None:
        return None
    return {"source": source, "lines": lines, "sha256": digest}


def runner_ngspice_init(report: dict[str, Any] | None) -> dict[str, Any] | None:
    """Bounded init provenance from the worker's own on-host report (#6045)."""
    return bounded_ngspice_init(
        report.get("environment") if isinstance(report, dict) else None
    )


def bounded_threads_per_worker(environment: Any) -> int | None:
    """The launch pin a launch record's ``environment`` carries, when it is a
    positive integer; ``None`` for an unpinned launch or a malformed value."""
    pin = (
        environment.get("threads_per_worker") if isinstance(environment, dict) else None
    )
    if is_int(pin) and pin > 0:
        return pin
    return None


def runner_threads_per_worker(report: dict[str, Any] | None) -> int | None:
    """The launch pin recorded by the worker's simulation report, when known."""
    return bounded_threads_per_worker(
        report.get("environment") if isinstance(report, dict) else None
    )


def runner_init_observation(report: dict[str, Any] | None) -> dict[str, Any]:
    """Distinguish an old worker's absent observation from invalid evidence.

    A legacy adoption can assert missing lines, but must not ignore different
    lines just because the same observation also has a malformed digest.
    Only the bounded observation or the fact it was unreadable leaves here.
    """
    environment = report.get("environment") if isinstance(report, dict) else None
    observation: dict[str, Any] = {
        "ngspice_init": bounded_ngspice_init(environment),
        "threads_per_worker": bounded_threads_per_worker(environment),
    }
    if isinstance(environment, dict):
        for key in ("ngspice_init", "threads_per_worker"):
            if environment.get(key) is not None and observation[key] is None:
                observation[f"{key}_malformed"] = True
    return observation


_DESCRIPTOR_READER = files("klayout_tools").joinpath("_pdk_descriptor_reader.py")
_LAUNCHER_READER = files("klayout_tools").joinpath("_ngspice_launcher.py")
_WORKER_CAPTURE_PROGRAM = (
    WORKER_CAPTURE_TEMPLATE.replace("@BAN@", str(WORKER_CAPTURE_BANNER_MAX))
    .replace("@STR@", str(WORKER_CAPTURE_STR_MAX))
    .replace("@TIMEOUT@", str(WORKER_CAPTURE_PROBE_TIMEOUT_S))
    .replace("@MODELS@", str(WORKER_CAPTURE_MODEL_INPUTS_MAX))
    .replace("@MODEL_REPORT@", str(WORKER_CAPTURE_MODEL_INPUTS_REPORT_MAX))
    .replace("@STORE_EVIDENCE@", worker_store_evidence_source())
    .replace("@DESCRIPTOR_READER@", _DESCRIPTOR_READER.read_text("utf-8"))
    .replace("@LAUNCHER_READER@", _LAUNCHER_READER.read_text("utf-8"))
)


def _worker_capture_command(
    remote_request: dict[str, Any], model_names: Sequence[str] = ()
) -> str:
    """The best-effort worker capture invocation (issue #2834), run from the
    runner preflight. Bounded by ``timeout`` when present, stderr discarded,
    ``|| true`` so it can never fail or alter the job."""
    options = remote_request.get("options") or {}
    models = remote_request.get("models") or {}
    binary = options.get("ngspice_binary")
    variant = models.get("pdk")
    staged = "1" if options.get("stage_model_inputs") else "0"
    args = [
        f'"$EDA_OUTPUT_DIR/{BATCH_WORKER_ENVIRONMENT_FILENAME}"',
        shlex.quote(str(binary) if isinstance(binary, str) else ""),
        shlex.quote(str(variant) if isinstance(variant, str) else ""),
        staged,
        *(shlex.quote(name) for name in model_names[:WORKER_CAPTURE_MODEL_INPUTS_MAX]),
    ]
    if isinstance(root := models.get("pdk_root"), str):
        args[:0] = ["--pdk-root", shlex.quote(root)]
    if not _capture_engine_digest(remote_request):
        args.insert(0, "--omit-binary-digest")
    return (
        'wt=; command -v timeout >/dev/null 2>&1 && wt="timeout 30"; '
        "{ command -v python3 >/dev/null 2>&1 && "
        f"$wt python3 -I -c {shlex.quote(_WORKER_CAPTURE_PROGRAM)} "
        f"{' '.join(args)} 2>/dev/null; true; }}"
    )


def _runner_supports_decks(version: str) -> bool | None:
    """Whether a runner ``klt --version`` build string knows ``decks[]``
    (issue #3303): ``None`` when it cannot be established.

    Unlike the major.minor gate (:func:`_runner_gate_release`) this reads the
    full release segment and the ``.devN`` distance, because the capability
    arrived mid-``0.7`` line: after ``0.7.1`` is released, or on a
    ``0.7.1.dev<N>`` build with ``N`` at/after :data:`_DECKS_FIRST_DEV`, or in
    any later minor. :func:`_deck_preflight_lines` repeats this in shell.
    """
    return _runner_supports_since(version, _DECKS_FIRST_DEV)


def _runner_supports_par_backend(version: str) -> bool | None:
    """Whether a runner ``klt --version`` build string accepts ``--backend``
    on ``place-and-route`` (issue #4124); same rule as
    :func:`_runner_supports_decks` with :data:`_PAR_BACKEND_FIRST_DEV`."""
    return _runner_supports_since(version, _PAR_BACKEND_FIRST_DEV)


def _runner_supports_since(version: str, first_dev: int) -> bool | None:
    """A capability that arrived at ``0.7.1.dev<first_dev>``: ``None`` when
    ``version`` cannot be read."""
    release = _release_segment(version)
    if release is None:
        return None
    parts = [int(part) for part in release.split(".")]
    if len(parts) < 2:
        return None
    parts += [0] * (3 - len(parts))
    if tuple(parts[:2]) != _DECKS_BASE_RELEASE:
        return tuple(parts[:2]) > _DECKS_BASE_RELEASE
    if parts[2] >= 2:
        return True
    if parts[2] == 0:
        return False
    dev = re.search(r"\.dev(\d+)", version.split("+", 1)[0])
    return dev is None or int(dev.group(1)) >= first_dev


def _deck_preflight_lines() -> str:
    """Shell appended to the runner preflight of a deck-list job (issue
    #3303; needs ``$rv`` from :func:`runner_preflight_script`). Unlike the
    version gate this is not relaxed by ``runner_version_check: warn``: a
    runner that cannot read ``decks[]`` fails the job for certain, so the
    job exits :data:`_BATCH_PREFLIGHT_REJECT_EXIT` with a klt error envelope
    naming :data:`BATCH_RUNNER_LACKS_DECKS_CODE` before ``klt sim`` runs."""
    return _capability_preflight_lines(
        command="sim",
        code=BATCH_RUNNER_LACKS_DECKS_CODE,
        first_dev=_DECKS_FIRST_DEV,
        lacks="deck-list (decks[]) requests",
        remedy="rebuild the runner image from a klt that includes decks[]",
    )


def par_backend_preflight_lines() -> str:
    """:func:`_deck_preflight_lines` for a ``place-and-route`` batch job
    (issue #4124): a runner whose ``klt place-and-route`` predates
    ``--backend`` exits :data:`_BATCH_PREFLIGHT_REJECT_EXIT` naming
    :data:`BATCH_RUNNER_LACKS_PLACE_AND_ROUTE_BACKEND_CODE`."""
    return _capability_preflight_lines(
        command="place-and-route",
        code=BATCH_RUNNER_LACKS_PLACE_AND_ROUTE_BACKEND_CODE,
        first_dev=_PAR_BACKEND_FIRST_DEV,
        lacks="--backend on place-and-route",
        remedy="rebuild the runner image from a klt that includes "
        "place-and-route --backend",
    )


def _capability_preflight_lines(
    *, command: str, code: str, first_dev: int, lacks: str, remedy: str
) -> str:
    """The shell behind :func:`_deck_preflight_lines` and
    :func:`par_backend_preflight_lines`: reject a runner older than
    ``0.7.1.dev<first_dev>``. ``lacks`` and ``remedy`` are embedded in a
    double-quoted shell string, so they must not hold ``"``, ``$`` or a
    backtick."""
    report_path = f'"$EDA_OUTPUT_DIR/{BATCH_REPORT_FILENAME}"'
    base_major, base_minor = _DECKS_BASE_RELEASE
    return (
        "dk=; rb=${rv%%+*}; dn=; "
        'case "$rb" in *.dev[0-9]*) dn=${rb##*.dev}; dn=${dn%%[!0-9]*}; '
        "rb=${rb%%.dev*} ;; esac; "
        "rb=${rb%%[!0-9.]*}; rb=${rb%.}; "
        'case "$rb" in ""|.*|*..*) ;; *.*) '
        "dma=${rb%%.*}; drest=${rb#*.}; dmi=${drest%%.*}; dpa=0; "
        'case "$drest" in *.*) dpa=${drest#*.}; dpa=${dpa%%.*} ;; esac; '
        f'if [ "$dma" -gt {base_major} ] || '
        f'{{ [ "$dma" -eq {base_major} ] && [ "$dmi" -gt {base_minor} ]; }}; '
        "then dk=yes; "
        f'elif [ "$dma" -eq {base_major} ] && [ "$dmi" -eq {base_minor} ]; then '
        'if [ "$dpa" -ge 2 ]; then dk=yes; '
        'elif [ "$dpa" -eq 1 ] && { [ -z "$dn" ] || '
        f'[ "$dn" -ge {first_dev} ]; }}; then dk=yes; fi; fi ;; esac; '
        'if [ -z "$dk" ]; then '
        'dmsg="the fleet runner runs klt ${rv:-<unknown>}, which does not know '
        f'{lacks} -- the request was not run ({remedy})"; '
        'printf \'{"schema_version": 1, "error": {"command": "' + command + '", '
        f'"code": "{code}", "message": "%s"}}}}\\n\' '
        '"$dmsg" >' + report_path + "; "
        'echo "$dmsg" >&2; '
        "exit " + str(_BATCH_PREFLIGHT_REJECT_EXIT) + "; fi; "
    )


def _assess_deck_support(request: dict[str, Any], config: BatchConfig) -> None:
    """Refuse a deck-list batch submit before any S3 write or launch when
    every image the batch image pointer could boot is known to predate ``decks[]``
    (issue #3303). Same candidate selection as
    :func:`_assess_published_runner`; anything less certain (no manifest,
    a legacy entry without ``klt_version``, a mix) proceeds to the
    runner-side probe in :func:`_deck_preflight_lines`. Raises regardless of
    ``runner_version_check``: the job could not run on any such image."""
    _assess_capability_support(
        request,
        config,
        supports=_runner_supports_decks,
        code=BATCH_RUNNER_LACKS_DECKS_CODE,
        predates="deck-list (decks[]) support",
        remedy="rebuild the runner image from a klt that includes decks[]; "
        "see docs/cli/sim.md",
    )


def assess_par_backend_support(request: dict[str, Any], config: BatchConfig) -> None:
    """:func:`_assess_deck_support` for ``place-and-route --backend batch``
    (issue #4124); ``request`` only needs ``models.pdk``."""
    _assess_capability_support(
        request,
        config,
        supports=_runner_supports_par_backend,
        code=BATCH_RUNNER_LACKS_PLACE_AND_ROUTE_BACKEND_CODE,
        predates="place-and-route --backend (needs klt "
        f"0.7.1.dev{_PAR_BACKEND_FIRST_DEV} or later)",
        remedy="rebuild the runner image from a klt that includes "
        "place-and-route --backend; see docs/cli/place-and-route.md",
    )


def _assess_capability_support(
    request: dict[str, Any],
    config: BatchConfig,
    *,
    supports: Callable[[str], bool | None],
    code: str,
    predates: str,
    remedy: str,
) -> None:
    pdk = (request.get("models") or {}).get("pdk")
    images = config.runner_identities(str(pdk) if pdk else None)
    if not images:
        return
    support = [
        supports(image["klt_version"]) if image["klt_version"] else None
        for image in images
    ]
    if any(item is not False for item in support):
        return
    published = "; ".join(
        f"pdk {image['pdk']}, region {image['region']} running "
        f"klt {image['klt_version']}"
        + (f" from ref {image['klt_ref']}" if image["klt_ref"] else "")
        for image in images
    )
    raise SimError(
        f"backend 'batch' refused before submission: the batch image pointer "
        f"publishes the fleet runner image for {published}, which predates "
        f"{predates} -- the request was not submitted and no "
        f"instance was launched ({remedy})",
        code=code,
    )
