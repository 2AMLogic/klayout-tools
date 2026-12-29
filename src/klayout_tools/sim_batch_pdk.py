"""Compare batch worker PDK stamps and staged model digests."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from typing import Any

from .pdk_store import STORE_LAYOUTS, client_pdk_stamp, install_facts
from .sim_batch_contract_worker import (
    WORKER_CAPTURE_MODEL_INPUTS_REPORT_MAX,
    _bounded_str,
    model_inputs_closure_digest,
)
from .sim_errors import SimError, request_options

PDK_EXPECT_FIELD = "pdk_expect"
PDK_EXPECT_KEYS = ("stamp_sha256",)
#: The text fields of the PDK requirement :func:`checkpoint_requirement` keys
#: into the resume fingerprint; beside ``staged`` they are what a gated run's
#: shard map records (issue #10900).
_REQUIREMENT_TEXT_KEYS = ("variant", "scheme", "stamp_sha256")
#: The worker ``pdk`` fields a deck unit record keeps (issue #11978).
STAMP_KEYS = ("variant", "stamp_scheme", "stamp_sha256")
_SHA256_HEX = re.compile(r"[0-9a-fA-F]{64}")


def _client_pdk_stamp(request: dict[str, Any] | None) -> dict[str, Any] | None:
    """The submitter's local view of the requested PDK variant's stamp (``SOURCES``,
    else bundle ``.pdk-store.json``, #5318); ``None`` when nothing comparable is
    readable. The root is ``models.pdk_root``, else the install the PDK search
    order resolves -- the one ``provenance.pdk`` names (#5474), so a host that
    pins nothing still gets a comparison rather than ``client_stamp_unavailable``
    (``models.pdk_root`` is refused for batch).

    ``$PDK_ROOT`` is that search order's first candidate, not a pin of its own
    (#10163): a flat root discovery does not take for the variant is skipped
    for the stamp exactly as it is for ``models.lib``, so both describe one
    install. It is read directly only when the search selects none."""
    models = (request or {}).get("models") or {}
    return client_pdk_stamp(
        models.get("pdk"),
        models.get("pdk_root"),
        fallback_root=os.environ.get("PDK_ROOT"),
    )


def pdk_expectation(request: dict[str, Any] | None) -> dict[str, Any] | None:
    """The validated ``models.pdk_expect`` pin (``{"stamp_sha256": <hex>}``),
    or ``None`` when the request states none. A malformed pin raises
    :class:`~klayout_tools.sim.SimError` -- never silently ignored, since an
    ignored pin would let a run pass that the caller meant to gate."""
    models = (request or {}).get("models")
    if not isinstance(models, dict) or PDK_EXPECT_FIELD not in models:
        return None
    pin = models[PDK_EXPECT_FIELD]
    if not isinstance(pin, dict):
        raise SimError(
            f"models.{PDK_EXPECT_FIELD} must be an object "
            '({"stamp_sha256": "<64 hex characters>"})'
        )
    unknown = sorted(set(pin) - set(PDK_EXPECT_KEYS))
    if unknown:
        raise SimError(
            f"models.{PDK_EXPECT_FIELD} has unknown key(s) {unknown} "
            f"(supported: {', '.join(PDK_EXPECT_KEYS)})"
        )
    value = pin.get("stamp_sha256")
    if not (isinstance(value, str) and _SHA256_HEX.fullmatch(value)):
        raise SimError(
            f"models.{PDK_EXPECT_FIELD}.stamp_sha256 must be a 64-character "
            "hex sha256 (the worker's pdk.stamp_sha256)"
        )
    return {"stamp_sha256": value.lower()}


def require_pdk_match_requested(request: dict[str, Any] | None) -> bool:
    """``options.require_pdk_match`` (issue #3462), validated: a non-boolean
    raises :class:`~klayout_tools.sim.SimError`."""
    options = (request or {}).get("options")
    value = (
        options.get("require_pdk_match", False) if isinstance(options, dict) else False
    )
    if not isinstance(value, bool):
        raise SimError("options.require_pdk_match must be a boolean")
    return value


def observed_stamp(value: Any, request: dict[str, Any] | None) -> Any:
    """A shortened or invalid digest cannot support a revision check."""
    if require_pdk_match_requested(request) or pdk_expectation(request) is not None:
        if not isinstance(value, str) or not _SHA256_HEX.fullmatch(value):
            return None
        return value.lower()
    return value


def bounded_store_evidence(capture: dict[str, Any]) -> dict[str, Any]:
    """The worker's own install evidence (issue #8007), re-validated and
    bounded: ``{"install": {sha256, version, via, synced} | None,
    "store_layout": manager_family | legacy_manager | flat | None}``. Each is
    ``None`` -- unknown -- when the capture carries no usable value: an older
    worker's capture has neither field, and an object with no valid fact is
    no evidence."""
    install = capture.get("install")
    facts = install_facts(install) if isinstance(install, dict) else None
    layout = capture.get("store_layout")
    return {
        "install": {key: _bounded_str(value) for key, value in facts.items()}
        if facts
        else None,
        "store_layout": layout
        if isinstance(layout, str) and layout in STORE_LAYOUTS
        else None,
    }


def decks_execute_declared_inputs(request: dict[str, Any] | None) -> bool:
    """Whether a deck-list request holds a unit whose ``.include``/``.lib``
    closure stages one of that unit's own declared ``inputs[]`` (issue
    #7981): the engine then executes client-supplied bytes, so the worker
    image's PDK stamp does not describe every model file the job ran. The
    unit-relative destinations are compared within a unit; a declared input
    no directive reads does not count. Never raises."""
    decks = (request or {}).get("decks")
    if not isinstance(decks, list):
        return False
    for unit in decks:
        if not isinstance(unit, dict):
            continue
        declared = _destinations(unit.get("inputs"))
        staged = _destinations(unit.get("includes"))
        if not declared.isdisjoint(staged):
            return True
    return False


def _destinations(refs: Any) -> set[str]:
    """The unit-relative ``name`` of every well-formed ``{staged, name}``
    reference in a worker-form unit list."""
    if not isinstance(refs, list):
        return set()
    return {
        ref["name"]
        for ref in refs
        if isinstance(ref, dict) and isinstance(ref.get("name"), str)
    }


def stamp_scope(captured: dict[str, Any], request: dict[str, Any] | None) -> str:
    """What the worker's ``pdk.stamp_*`` covers: ``image`` when the model
    bytes that ran were not the image tree's own -- ``models_staged`` (issue
    #4020) or a deck executing a declared input (issue #7981) -- and
    ``executed`` otherwise."""
    if captured.get("models_staged") is True or decks_execute_declared_inputs(request):
        return "image"
    return "executed"


def _compare_pdk_stamps(
    worker_pdk: dict[str, Any],
    client: dict[str, Any] | None,
    expected: dict[str, Any] | None = None,
    expected_variant: str | None = None,
) -> dict[str, Any]:
    """Compare worker and client PDK stamps -- only when both provide the
    same variant under the same stamp scheme. Anything else is
    ``not_comparable``, never a proven mismatch. A match is not model-closure
    equality (see docs/cli/sim.md)."""
    if expected is not None:
        pinned_client = {
            "variant": expected_variant or worker_pdk.get("variant"),
            "stamp_scheme": "sources-sha256",
            "stamp_sha256": expected["stamp_sha256"],
        }
        observed = {
            **worker_pdk,
            "stamp_sha256": (worker_pdk.get("stamp_sha256") or "").lower(),
        }
        comparison = _compare_observed_stamp(observed, pinned_client)
        if comparison["status"] == "mismatch":
            comparison["warning"] = (
                "the worker PDK stamp differs from models.pdk_expect.stamp_sha256"
            )
        return {**comparison, "expected": expected}
    return _compare_observed_stamp(worker_pdk, client)


def _compare_observed_stamp(
    worker_pdk: dict[str, Any], client: dict[str, Any] | None
) -> dict[str, Any]:
    worker_ok = (
        worker_pdk.get("variant")
        and worker_pdk.get("stamp_scheme")
        and worker_pdk.get("stamp_sha256")
    )
    # Issue #3946: say *why* a pair is not comparable (a closed vocabulary,
    # documented in docs/cli/sim.md) so a reader can tell the submitter's own
    # configuration from a runner-side gap without opening the raw capture.
    if not worker_ok:
        return {"status": "not_comparable", "reason": "worker_stamp_unavailable"}
    if client is None:
        return {"status": "not_comparable", "reason": "client_stamp_unavailable"}
    if client.get("variant") != worker_pdk.get("variant"):
        return {"status": "not_comparable", "reason": "variant_differs"}
    if client.get("stamp_scheme") != worker_pdk.get("stamp_scheme"):
        return {"status": "not_comparable", "reason": "scheme_differs"}
    if client.get("stamp_sha256") == worker_pdk.get("stamp_sha256"):
        return {"status": "match"}
    return {
        "status": "mismatch",
        "warning": (
            f"the worker's PDK revision stamp for {worker_pdk['variant']} differs "
            "from the one the submitter resolved locally; results may differ "
            "from a local run (a matching stamp would not prove identical models)"
        ),
    }


def apply_request_gate(
    request: dict[str, Any], override: bool | None
) -> dict[str, Any]:
    if override is not None:
        request = {
            **request,
            "options": {**request_options(request), "require_pdk_match": override},
        }
    pdk_expectation(request)
    # A deck-list request takes the gate too (issue #9399): the dispatcher
    # keeps it on batch, and the collector grades each collected job.
    if require_pdk_match_requested(request) and "commands" in request:
        raise SimError(
            "--require-pdk-match applies only to batch corner and deck-list requests"
        )
    return request


def require_expected_stamp(
    request: dict[str, Any], submit_only: object, attach: object
) -> None:
    """Refuse before launch a gated run that grading could only fail: one
    that stages its model inputs (issue #11965), or one with no
    ``models.pdk_expect`` pin and no PDK stamp on this host (issue #11852),
    whose units would all be ``pdk_stamp_not_comparable`` after the job ran.
    Staging is checked first, since no pin would help it. A truthy ``attach``
    refuses nothing here: it collects a job already run and fails closed in
    grading, and a shard map attach that still has to launch a shard calls
    :func:`require_gradable_launch` there. A truthy ``submit_only`` skips only
    the no-stamp check: the
    collector may hold a pin or an install, but it grades the same request,
    so staging stays refused."""
    if attach or not require_pdk_match_requested(request):
        return
    _refuse_staged_model_inputs(request)
    if submit_only:
        return
    if pdk_expectation(request) is None and _client_pdk_stamp(request) is None:
        raise SimError(
            "--require-pdk-match/options.require_pdk_match has no expected PDK "
            "stamp, so every unit would fail as pdk_stamp_not_comparable "
            "(client_stamp_unavailable). Set models.pdk_expect.stamp_sha256 (a "
            "known-good worker's pdk.stamp_sha256), or set models.pdk to a "
            "variant installed on this host with a readable SOURCES or "
            ".pdk-store.json"
        )


def require_gradable_launch(request: dict[str, Any]) -> None:
    """The check a ``--attach <shard map>`` makes before it launches a shard an
    interrupted submit left unstarted (issue #11965). Only staging is
    refused: as under ``--submit-only``, a later collector may hold a pin or
    an install."""
    if not require_pdk_match_requested(request):
        return
    try:
        _refuse_staged_model_inputs(request)
    except SimError as exc:
        raise SimError(
            f"{exc}. The shard was already submitted and no recovery instance "
            "was launched; --attach <shard map> --collect-partial collects the "
            "launched shards and leaves this one unstarted"
        ) from exc


def _refuse_staged_model_inputs(request: dict[str, Any]) -> None:
    """With ``options.stage_model_inputs`` the worker executes the
    submitter's files rather than its image's PDK, so the image stamp cannot
    stand for the revision that ran, and :func:`mark_required` reads that off
    the request alone -- every unit would end as ``pdk_stamp_not_comparable``
    (``models_staged``), whatever the stamps or a ``models.pdk_expect`` pin
    say. A deck-list request is left alone: its grading never stages."""
    if "decks" in request:
        return
    if request_options(request).get("stage_model_inputs") is True:
        raise SimError(
            "--require-pdk-match/options.require_pdk_match cannot be combined "
            "with options.stage_model_inputs: the worker then executes the "
            "staged files rather than its image's PDK, so the image stamp "
            "cannot stand for the revision that ran, and every unit would end "
            "as pdk_stamp_not_comparable (models_staged) after the job ran. "
            "Drop one: unset options.stage_model_inputs to grade against the "
            "worker's PDK stamp, or drop the gate and compare the staged-file "
            "digests in worker_environment.staged_model_comparison"
        )


def mark_required(worker: dict[str, Any], request: dict[str, Any] | None) -> None:
    if not require_pdk_match_requested(request):
        return
    comparison = worker["pdk_stamp_comparison"]
    comparison["required"] = True
    expected = pdk_expectation(request)
    if expected:
        comparison["expected"] = expected
    pdk = worker.get("pdk") or {}
    if (
        pdk.get("models_staged")
        or request_options(request or {}).get("stage_model_inputs") is True
    ):
        # The worker's image stamp does not identify the files it executed.
        comparison.pop("warning", None)
        comparison.update(status="not_comparable", reason="models_staged")
    elif pdk.get("stamp_scope") == "image":
        # Issue #7981: a deck unit executed one of its own declared inputs,
        # so again the image stamp does not describe the model bytes it ran.
        comparison.pop("warning", None)
        comparison.update(status="not_comparable", reason="stamp_scope_image")


def recorded_stamp_check(request: dict[str, Any]) -> Callable[[Any], bool]:
    """A predicate for a gated ``request``: would the gate pass, today, the
    worker stamp a deck unit record kept (issue #11978)? Same expectation and
    rules as at collection. Anything but a whole stamp fails: a record is a
    file anyone can edit."""
    client = _client_pdk_stamp(request)
    expected = pdk_expectation(request)
    variant = (request.get("models") or {}).get("pdk")

    def passes(stamp: Any) -> bool:
        if not isinstance(stamp, dict) or not all(
            isinstance(stamp.get(key), str) and stamp[key] for key in STAMP_KEYS
        ):
            return False
        if not _SHA256_HEX.fullmatch(stamp["stamp_sha256"]):
            return False
        comparison = _compare_pdk_stamps(stamp, client, expected, variant)
        mark_required({"pdk": stamp, "pdk_stamp_comparison": comparison}, request)
        return comparison["status"] == "match"

    return passes


def failure_message(worker: dict[str, Any], client: dict[str, Any] | None) -> str:
    comparison = worker["pdk_stamp_comparison"]
    observed = (worker.get("pdk") or {}).get("stamp_sha256") or "absent"
    expected = (comparison.get("expected") or client or {}).get(
        "stamp_sha256"
    ) or "none available"
    reason = comparison.get("reason", "revision differs")
    return (
        f"options.require_pdk_match: worker stamp_sha256: {observed}, "
        f"expected stamp_sha256: {expected}, comparison: {comparison['status']} "
        f"({reason})"
    )


def allow_backend_fallback(
    request: dict[str, Any], backend: str, from_host: bool
) -> bool:
    """Keep a gated run on batch through later host-default yields."""
    if not require_pdk_match_requested(request):
        return from_host
    if backend != "batch":
        raise SimError(
            f"--require-pdk-match needs the 'batch' backend (got {backend!r})"
        )
    return False


def checkpoint_requirement(request: dict[str, Any]) -> dict[str, Any] | None:
    """Only reuse completed corners checked against the same PDK requirement.
    A gated run's shard map records it as well (issue #10900), so a later
    ``--attach`` can tell a host stamp that changed in between -- no pin, so
    the stamp is this host's -- from a changed request."""
    if not require_pdk_match_requested(request):
        return None
    models = request.get("models") or {}
    pin = pdk_expectation(request)
    local = {} if pin else (_client_pdk_stamp(request) or {})
    return {
        "variant": models.get("pdk") or local.get("variant"),
        "scheme": "sources-sha256" if pin else local.get("stamp_scheme"),
        "stamp_sha256": (pin or local).get("stamp_sha256"),
        "staged": request_options(request).get("stage_model_inputs") is True,
    }


def requirement_read_from_host(request: dict[str, Any] | None) -> bool:
    """Whether a run's PDK requirement is the host's own PDK stamp: a gated
    run without a ``models.pdk_expect`` pin. Only then is that stamp keyed
    into the resume fingerprint, where a stamp changed on the host makes a
    retained shard map differ from the request that reads it again (issue
    #10900)."""
    return require_pdk_match_requested(request) and pdk_expectation(request) is None


def recorded_requirement(value: Any) -> dict[str, Any] | None:
    """The PDK requirement a shard map recorded (issue #10900), or ``None``
    unless it has exactly the shape :func:`checkpoint_requirement` writes:
    a map is a file anyone can edit, so no other value is taken for the
    requirement its fingerprint was keyed with."""
    if not (
        isinstance(value, dict)
        and set(value) == {*_REQUIREMENT_TEXT_KEYS, "staged"}
        and isinstance(value["staged"], bool)
        and all(
            value[key] is None or isinstance(value[key], str)
            for key in _REQUIREMENT_TEXT_KEYS
        )
    ):
        return None
    return value


def _differing_staged_model_inputs(
    clients: list[dict[str, Any]], sample: list[Any], *, require_all: bool
) -> list[str]:
    """Name mismatched files, including missing worker entries for legacy captures.

    When the worker reports a closure digest, omissions from its bounded
    sample are covered by the closure comparison instead.
    """
    worker_digests: dict[str | None, set[str | None]] = {}
    for entry in sample:
        if isinstance(entry, dict):
            worker_digests.setdefault(entry.get("name"), set()).add(entry.get("sha256"))
    return sorted(
        {
            entry["name"]
            for entry in clients
            if (require_all or entry["name"] in worker_digests)
            and worker_digests.get(entry["name"]) != {entry["sha256"]}
        }
    )


def _compare_staged_model_inputs(
    client_inputs: Any,
    worker_inputs: Any,
    client_stamp: dict[str, Any] | None,
    *,
    worker_closure: dict[str, Any] | None = None,
    worker_variant: str | None = None,
    expected_variant: str | None = None,
) -> dict[str, Any]:
    """``pdk_stamp_comparison`` for a run whose models were staged (issue
    #4020): the worker's ``pdk.stamp_*`` then describes the image tree, not
    the executed files, so compare the digests of the files the client shipped
    (``environment.staged_model_inputs``) with the digests the worker hashed
    in ``$EDA_INPUT_DIR``. ``worker_closure`` (issue #10090) is the worker's
    digest over every staged file it hashed; recomputed here from the complete
    client list, it covers a closure as large as the stager accepts, while
    the bounded ``model_inputs`` sample only names differing files. Without
    one (a capture written by an older client) the sample is compared file by
    file. ``match`` proves those files are byte-identical, not that the whole
    model closure is. Anything short of that evidence -- a client entry
    without a name or digest, a worker that ran another ``models.pdk``
    variant -- is ``not_comparable``, never a match. ``client_stamp`` (the
    submitter's ``SOURCES`` stamp, when readable) is carried so a caller can
    pin the revision."""
    result: dict[str, Any] = {"basis": "staged_model_inputs"}
    if client_stamp is not None:
        result["client_stamp"] = client_stamp
    listed = client_inputs if isinstance(client_inputs, list) else []
    clients = [
        entry
        for entry in listed
        if isinstance(entry, dict) and entry.get("name") and entry.get("sha256")
    ]
    if not clients:
        return {
            **result,
            "status": "not_comparable",
            "reason": "client_staged_inputs_unavailable",
        }
    if len(clients) != len(listed):
        return {
            **result,
            "status": "not_comparable",
            "reason": "client_staged_inputs_incomplete",
        }
    sample = worker_inputs if isinstance(worker_inputs, list) else None
    if sample is None and worker_closure is None:
        return {
            **result,
            "status": "not_comparable",
            "reason": "worker_model_inputs_unavailable",
        }
    if expected_variant and worker_variant and worker_variant != expected_variant:
        return {**result, "status": "not_comparable", "reason": "variant_differs"}
    if worker_closure is None and len(clients) > WORKER_CAPTURE_MODEL_INPUTS_REPORT_MAX:
        return {
            **result,
            "status": "not_comparable",
            "reason": "worker_model_inputs_truncated",
        }
    differing = _differing_staged_model_inputs(
        clients, sample or [], require_all=worker_closure is None
    )
    if (
        not differing
        and worker_closure is not None
        and (
            worker_closure["sha256"]
            != model_inputs_closure_digest(
                (entry["name"], entry["sha256"]) for entry in clients
            )
        )
    ):
        return {
            **result,
            "status": "mismatch",
            "worker_file_count": worker_closure["count"],
            "warning": (
                "the model closure the worker read differs from the "
                f"{len(clients)} files the submitter staged (the worker hashed "
                f"{worker_closure['count']}; the per-file sample agrees); "
                "results may differ from a local run"
            ),
        }
    if not differing:
        return {**result, "status": "match"}
    return {
        **result,
        "status": "mismatch",
        "differing": differing[:WORKER_CAPTURE_MODEL_INPUTS_REPORT_MAX],
        "warning": (
            "the model files the worker read differ from the ones the submitter "
            f"staged ({', '.join(differing[:5])}"
            f"{', ...' if len(differing) > 5 else ''}); results may differ "
            "from a local run"
        ),
    }
