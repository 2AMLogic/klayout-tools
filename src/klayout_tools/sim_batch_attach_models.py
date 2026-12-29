"""Check the staged model files each requested unit used on a batch worker."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from .sim_batch_contract_worker import (
    _bounded_model_inputs,
    _bounded_model_inputs_closure,
)
from .sim_batch_pdk import _compare_staged_model_inputs, _differing_staged_model_inputs
from .sim_staging import MAX_STAGED_MODEL_BYTES, StagedFile, StagedSimJob

if TYPE_CHECKING:
    from .sim_batch import BatchConfig

# The stager writes a flat filename in double quotes at every bound directive.
_QUOTED_NAME = re.compile(r'"([A-Za-z0-9._-]+)"')
_Edges = tuple[tuple[int, str], ...]


def _renamed_children(
    file: StagedFile, edges: _Edges, uploaded: bytes
) -> list[tuple[str, str]] | None:
    """Pair the children by directive. Every other byte of the parent must agree."""
    lines = uploaded.decode("utf-8", "surrogateescape").splitlines(keepends=True)
    children = []
    for index, child in edges:
        if index >= len(lines) or not (target := _QUOTED_NAME.search(lines[index])):
            return None
        children.append((child, target[1]))
        start, end = target.span(1)
        lines[index] = lines[index][:start] + child + lines[index][end:]
    # A bound directive always gives the staged file rewritten content.
    return children if "".join(lines) == file.content else None


def _uploaded_children(
    config: BatchConfig,
    job_id: str,
    worker_name: str,
    digest: str,
    file: StagedFile,
    edges: _Edges,
) -> list[tuple[str, str]] | None:
    from .sim_batch_read import read_job_object

    if not edges:
        return None  # a different leaf digest cannot be explained by staging
    with TemporaryDirectory() as directory:
        path = Path(directory, "parent")
        read_job_object(config, job_id, f"inputs/{worker_name}", str(path))
        if path.stat().st_size > MAX_STAGED_MODEL_BYTES:
            return None
        body = path.read_bytes()
    if hashlib.sha256(body).hexdigest() != digest:
        return None
    return _renamed_children(file, edges, body)


def staged_inputs_match(
    config: BatchConfig,
    job_id: str,
    staged: StagedSimJob,
    names: set[tuple[str, str]],
    capture: dict[str, Any],
) -> bool:
    """Walk (local file, worker file) pairs from the submitted input slots.

    Identical parents refer to identical child names. For a renamed dependency,
    read its name from the digest-checked uploaded parent. The same local file
    can have several worker counterparts, each of which must match in context.
    """
    sample = _bounded_model_inputs(capture)
    captured = {entry["name"]: entry["sha256"] for entry in sample or []}
    files = {file.staged_name: file for file in staged.model_files}
    local = {asset.name: asset.sha256 for asset in staged.model_assets}
    pending = [(mine, theirs) for mine, theirs in names if mine in files]
    seen: set[tuple[str, str]] = set()
    worker_files: set[tuple[str, str]] = set()
    while pending:
        mine, theirs = pending.pop()
        if (mine, theirs) in seen:
            continue
        if theirs in (".", "..") or not re.fullmatch(r"[A-Za-z0-9._-]+", theirs):
            return False
        edges = staged.model_edges.get(mine, ())
        digest = captured.get(theirs)
        if digest is None or digest == local[mine]:
            children = [(child, child) for _, child in edges]
            digest = local[mine]
        else:
            renamed = _uploaded_children(
                config, job_id, theirs, digest, files[mine], edges
            )
            if renamed is None:
                return False
            children = renamed
        seen.add((mine, theirs))
        worker_files.add((theirs, digest))
        pending.extend(children)

    expected = [{"name": name, "sha256": digest} for name, digest in worker_files]
    # A full closure can verify names absent from the bounded sample. For a
    # subset of a larger job the sample must confirm every referenced file.
    comparison = _compare_staged_model_inputs(
        expected, sample, None, worker_closure=_bounded_model_inputs_closure(capture)
    )
    return bool(expected) and (
        comparison["status"] == "match"
        or not _differing_staged_model_inputs(expected, sample or [], require_all=True)
    )
