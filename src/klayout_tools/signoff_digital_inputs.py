"""Freshness of a digital-flow citation's inputs (issue #10460): the refusal
of a ``klt sta`` or ``klt functional-verification`` report whose input was
read and differs from what the report ran on.

:func:`~klayout_tools.signoff_evidence_pin.layout_stream_refusal` refuses a
``drc``, ``lvs``, ``extract`` or ``erc`` report on a drifted layout (issues
#9705, #10181, #10212). An ``sta`` citation computed the same
``input_verified: false`` and stayed ``met``, and a ``functional-verification``
report -- which records one digest per source it built
(``environment.sources[]``) and the canonical digest of its request
(``provenance.request_sha256``) -- was never re-hashed at all, so item 5 of a
digital partition stayed ``met`` over an edited netlist, source or request
while ``klt sta --check`` and ``klt functional-verification --check`` on the
same tree exited ``3``.

This module holds both halves: the per-input re-hash of a functional run
(:func:`with_fv_inputs`) and the refusal itself (:func:`input_drift_refusal`),
which wraps the layout-stream one so the grader asks a single question.

Only an input that was read and differs moves anything. A passing citation
renders exactly as it did before: ``input_verified`` is set to ``False`` by a
``stale`` input and is otherwise left as it was, and the per-input statuses
appear only under the ``detail`` of a refusal.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ._digest import normalize_sha256
from ._provenance import sha256_file
from .signoff_artifact import resolve_input_artifact_value
from .signoff_evidence_pin import layout_stream_refusal
from .signoff_unmet_reasons import (
    _REASON_STALE_EVIDENCE,
    _REASON_UNVERIFIABLE_PROVENANCE,
)

#: The digital-flow report kinds that refuse ``met`` on an input that was
#: re-hashed and differs, wherever an item accepts them -- beside
#: :data:`~klayout_tools.signoff_evidence_pin.LAYOUT_STREAM_KINDS`, which
#: refuse the same way. ``sim`` and ``pex`` stay disclosure-only (#10212).
DIGITAL_INPUT_KINDS: frozenset[str] = frozenset({"sta", "functional-verification"})

_FV_KIND = "functional-verification"

#: The optional evidence-entry key naming the request document a
#: ``functional-verification`` report was produced from. The report records
#: only the request's digest, never its path, so the grader can compare the
#: request only when the manifest names it.
REQUEST_OPTION = "request"

_VERIFIED = "verified"
_STALE = "stale"
_UNVERIFIABLE = "unverifiable"

_ROLE_SOURCE = "source"
_ROLE_REQUEST = "request"


def request_sha256(document: Any) -> str:
    """The digest `klt functional-verification` records as
    ``provenance.request_sha256``: the SHA-256 of the request's canonical
    JSON (sorted keys, no insignificant whitespace), so reformatting a
    request does not move it and changing any value does."""
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


#: The most bytes of a named request the grader reads. The digest is of the
#: parsed document, so the file cannot be streamed as a re-hashed source is;
#: a request is a source list and a handful of options, far under this.
REQUEST_MAX_BYTES = 4 * 1024 * 1024


def _request_file_sha256(path: str) -> str | None:
    """:func:`request_sha256` of the JSON document at ``path``, or ``None``
    when it cannot be compared: not a regular file, over
    :data:`REQUEST_MAX_BYTES`, unreadable, or not a UTF-8 JSON document.

    The path is one the manifest chose, so it is read under the guard
    :func:`~klayout_tools._digest.sha256_file` gives every other re-hash -- a
    regular file only: reading a device such as ``/dev/zero`` never ends,
    and opening a FIFO with no writer never returns -- and at most one byte
    past the bound, whatever size the file reports. A document nested past
    the parser's stack raises ``RecursionError``, which is not a
    ``ValueError``; it is a request that was not compared, like the rest.
    """
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            data = handle.read(REQUEST_MAX_BYTES + 1)
        if len(data) > REQUEST_MAX_BYTES:
            return None
        return request_sha256(json.loads(data.decode("utf-8")))
    except (OSError, ValueError, RecursionError):
        return None


def _input_status(
    candidates: list[str],
    recorded: str | None,
    digest_of: Callable[[str], str | None],
) -> str:
    """``verified`` when any candidate digests to ``recorded``, ``stale``
    when candidates were read and none did, ``unverifiable`` when there was
    no recorded digest or nothing readable to compare it with -- the same
    three answers, and the same match-wins rule, as every other re-hash."""
    if recorded is None:
        return _UNVERIFIABLE
    read_any = False
    for candidate in candidates:
        digest = digest_of(candidate)
        if digest is None:
            continue
        if digest == recorded:
            return _VERIFIED
        read_any = True
    return _STALE if read_any else _UNVERIFIABLE


def _source_inputs(
    envelope: Mapping[str, Any],
    spec: Mapping[str, Any],
    evidence_dir: str | None,
    repo_root: str | Path | None,
) -> list[dict[str, Any]]:
    """One ``{role, path, sha256, status}`` per ``environment.sources[]``
    entry, each compared with its own recorded digest. ``[]`` for a report
    with no usable echo."""
    environment = envelope.get("environment")
    sources = environment.get("sources") if isinstance(environment, Mapping) else None
    if not isinstance(sources, list):
        return []
    entries: list[dict[str, Any]] = []
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        recorded = normalize_sha256(source.get("sha256"))
        candidates = resolve_input_artifact_value(source, spec, evidence_dir, repo_root)
        entries.append(
            {
                "role": _ROLE_SOURCE,
                "path": source.get("path"),
                "sha256": recorded,
                "status": _input_status(candidates, recorded, sha256_file),
            }
        )
    return entries


def _request_input(
    envelope: Mapping[str, Any],
    spec: Mapping[str, Any],
    evidence_dir: str | None,
    repo_root: str | Path | None,
) -> list[dict[str, Any]]:
    """The one ``request`` entry of a citation whose manifest entry names its
    request document, ``[]`` otherwise."""
    named = spec.get(REQUEST_OPTION)
    if not isinstance(named, str):
        return []
    provenance = envelope.get("provenance")
    recorded = normalize_sha256(
        provenance.get("request_sha256") if isinstance(provenance, Mapping) else None
    )
    candidates = resolve_input_artifact_value(named, spec, evidence_dir, repo_root)
    return [
        {
            "role": _ROLE_REQUEST,
            "path": named,
            "sha256": recorded,
            "status": _input_status(candidates, recorded, _request_file_sha256),
        }
    ]


def with_fv_inputs(
    resolution: dict[str, Any], repo_root: str | Path | None = None
) -> dict[str, Any]:
    """``resolution`` with what a ``functional-verification`` report ran on
    re-hashed: ``fv_inputs``, one ``{role, path, sha256, status}`` per source
    and for a named request, and ``input_verified`` folded over them.
    Returned unchanged for any other kind and for a report that names nothing
    to compare.

    Every path resolves as any other re-hashed input does
    (:func:`~klayout_tools.signoff_artifact.resolve_input_artifact_value`):
    ``scope: "repo"`` against the graded checkout, and never a file its git
    index does not track. A ``stale`` input makes ``input_verified``
    ``False``; anything else leaves it as it was, so the report-file pin of
    a legacy or ``options.from_synthesize`` report keeps its ``True``.
    """
    if resolution["kind"] != _FV_KIND:
        return resolution
    envelope, spec = resolution["envelope"], resolution["spec"]
    evidence_file = resolution.get("local_file")
    evidence_dir = (
        os.path.dirname(os.path.abspath(evidence_file)) if evidence_file else None
    )
    checked = [
        *_source_inputs(envelope, spec, evidence_dir, repo_root),
        *_request_input(envelope, spec, evidence_dir, repo_root),
    ]
    if not checked:
        return resolution
    stale = any(entry["status"] == _STALE for entry in checked)
    return {
        **resolution,
        "fv_inputs": checked,
        "input_verified": False if stale else resolution.get("input_verified"),
    }


def _named_request_unverifiable(resolution: Mapping[str, Any]) -> bool:
    return any(
        entry["role"] == _ROLE_REQUEST and entry["status"] == _UNVERIFIABLE
        for entry in resolution.get("fv_inputs") or ()
    )


def _digital_refusal(resolution: Mapping[str, Any]) -> str | None:
    """The refusal of a :data:`DIGITAL_INPUT_KINDS` report, or ``None``."""
    if resolution["kind"] not in DIGITAL_INPUT_KINDS:
        return None
    if resolution.get("input_verified") is False:
        return _REASON_STALE_EVIDENCE
    if _named_request_unverifiable(resolution):
        return _REASON_UNVERIFIABLE_PROVENANCE
    return None


def input_drift_refusal(
    resolution: Mapping[str, Any],
    citation: Mapping[str, Any] | None = None,
    detail: dict[str, Any] | None = None,
    accepted: bool = True,
) -> str | None:
    """Why ``resolution`` cannot stay ``met`` over the input it names, or
    ``None``.

    The layout-stream refusal first, unchanged and with no detail of its
    own. Then, for a :data:`DIGITAL_INPUT_KINDS` report:

    - ``input_verified is False`` -- an input was read and differs --
      :data:`_REASON_STALE_EVIDENCE`. ``True`` and ``None`` keep their grade,
      as they do for a layout stream: a checkout that cannot place an input
      is not punished for it.
    - a request the manifest names (:data:`REQUEST_OPTION`) that could not be
      compared -- :data:`_REASON_UNVERIFIABLE_PROVENANCE`. Naming it is an
      opt-in, and an opt-in does not fail open.

    ``accepted`` is whether the item accepts the report's kind, which keeps
    every refusal here behind the ``wrong_kind`` gate (issue #10212).

    A digital refusal fills ``detail``, when one is given, with
    ``cited_evidence`` -- ``citation``, the block a ``met`` citation would
    have carried: it names the report, carries the ``input_verified`` the
    refusal read, and is what a list-form item's ``citations_graded[]`` entry
    copies its input provenance from -- and, for a functional run,
    ``fv_inputs``, so the changed input is named.
    """
    stale_layout = layout_stream_refusal(resolution, accepted=accepted)
    if stale_layout is not None or not accepted:
        return stale_layout
    refusal = _digital_refusal(resolution)
    if refusal is not None and detail is not None:
        detail["cited_evidence"] = dict(citation or {})
        if resolution.get("fv_inputs"):
            detail["fv_inputs"] = resolution["fv_inputs"]
    return refusal
