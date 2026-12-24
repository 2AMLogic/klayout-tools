"""The host files ``klt extract --backend batch`` writes from a collected job
(issue #9587).

Split out of :mod:`klayout_tools.extract_batch`, which owns the job, the
transport and the report. Besides the report, two files come back: the netlist
and, when the request carries ``spef``, the SPEF. Each is copied from the
runner's ``$EDA_OUTPUT_DIR`` to the caller's own path after being checked
against the SHA-256 the runner reported for it (``netlist_sha256`` /
``spef_sha256``). The caller's ``spef`` path is never sent to the runner: the
runner writes :data:`BATCH_SPEF_FILENAME` and this client remembers where it
goes.
"""

from __future__ import annotations

import os
from typing import Any

from . import _batch_common, env_provenance, env_provenance_repo
from ._paths import resolve_relative
from .extract_netlist_target import OutputPathError
from .extract_spef import ExtractError

#: Runner-side output names (relative to the extracted tree).
BATCH_NETLIST_FILENAME = "netlist.spice"
BATCH_SPEF_FILENAME = "extract.spef"


def spef_envelope(spef: str | None, layout: str) -> dict[str, Any] | None:
    """The report's ``spef_path`` for the SPEF written to ``spef`` (issue #9586).

    Built here, not taken from the runner: the runner's value names its own
    scratch tree, and ``schema_version`` 5 reports ``spef_path`` as the
    ``{path, scope}`` envelope a local run gives, against the checkout
    containing the input ``layout`` -- so the shape and the no-absolute-path
    guarantee do not depend on the backend. ``None`` when no SPEF was asked for.
    """
    if spef is None:
        return None
    return env_provenance.repo_relative_path(
        spef, repo_root=env_provenance_repo.checkout_root_for(layout)
    )


def checked_spef(request: dict[str, Any], base_dir: str) -> str | None:
    """The caller's ``spef`` path (resolved like every request path), or
    ``None`` when the request carries none.

    Refuses, before any S3 write, what would otherwise only surface after the
    run: ``spef`` without ``parasitics`` (the local rule, same text) and a
    destination this host cannot write -- the extraction is the long part, and
    its scratch copy of the SPEF is gone once the call returns.
    """
    spef = request.get("spef")
    if spef is None:
        return None
    if not isinstance(spef, str) or not spef:
        raise ExtractError("spef must be a non-empty path string")
    if not request.get("parasitics"):
        raise ExtractError("--spef requires --parasitics")
    destination = resolve_relative(spef, base_dir)
    parent = os.path.dirname(os.path.abspath(destination))
    while not os.path.exists(parent):
        parent = os.path.dirname(parent)
    if os.path.isdir(destination) or not (
        os.path.isdir(parent) and os.access(parent, os.W_OK | os.X_OK)
    ):
        raise ExtractError(
            f"cannot write SPEF '{destination}': {parent} is not a writable "
            "directory (checked before submitting, so the run is not wasted)"
        )
    return destination


def write_collected(
    collected: str,
    report: dict[str, Any],
    *,
    netlist: str | None,
    spef: str | None,
    job_id: str,
    no_fallback: str,
) -> None:
    """Write the collected netlist to ``netlist`` and SPEF to ``spef`` (each
    skipped when ``None``).

    Every file is checked first -- present, and equal to the SHA-256 the runner
    reported when it reported one -- so a bad file fails the run
    (``batch_job_failed``) with nothing written.
    """
    from ._provenance import sha256_file

    wanted = (
        (BATCH_NETLIST_FILENAME, netlist, "netlist_sha256", "netlist"),
        (BATCH_SPEF_FILENAME, spef, "spef_sha256", "SPEF"),
    )
    copies: list[tuple[str, str, str]] = []
    for filename, destination, sha_field, what in wanted:
        if destination is None:
            continue
        source = os.path.join(collected, filename)
        expected = report.get(sha_field)
        if not os.path.isfile(source) or (
            expected is not None and sha256_file(source) != expected
        ):
            raise ExtractError(
                f"batch job {job_id}: the collected {filename} is missing or "
                f"does not match the {sha_field} the runner reported "
                f"{no_fallback}",
                code=_batch_common.BATCH_JOB_FAILED_CODE,
                job_id=job_id,
            )
        copies.append((source, destination, what))
    for source, destination, what in copies:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(destination)), exist_ok=True)
            with open(source, "rb") as src, open(destination, "wb") as dst:
                dst.write(src.read())
        except OSError as exc:
            raise OutputPathError(
                f"could not write {what} '{destination}': {exc}", destination
            ) from exc
