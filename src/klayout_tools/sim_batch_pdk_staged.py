"""Compare the model files a batch run staged with the ones its worker read.

Split out of :mod:`klayout_tools.sim_batch_pdk` to keep that module under its
per-file size limit.
"""

from __future__ import annotations

from typing import Any

from .sim_batch_contract_worker import (
    WORKER_CAPTURE_MODEL_INPUTS_REPORT_MAX,
    model_inputs_closure_digest,
)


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
