"""``klt signoff --attest 2 --input STREAM [--inventory FILE]`` (issues #4188, #4767).

Item 2 (Layout) is attested from the committed layout stream itself; see
:mod:`.signoff_attest` for the inventory-based items and the shared command
machinery this module reuses.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any

from ._c_stdout import read_layout
from ._jsonnum import is_finite_number
from ._provenance import sha256_file
from .build_identity import build_version, klayout_version
from .env_provenance import find_repo_root
from .signoff_attest import (
    _ITEM_TITLES,
    HASH_ALGORITHM,
    PRODUCER,
    STREAM_ATTESTABLE_ITEM,
    AttestationError,
    _audit_command_checks,
    _command_check,
    _load_committed_attestation,
    _read_inventory,
    _self_check,
    _skipped_check,
    _validate_header,
)
from .signoff_attest_command import bind_check_evidence, new_command_runner
from .signoff_attest_drift import drift_result
from .signoff_attest_env import klt_shim_scope
from .signoff_attest_input import (
    attestation_block,
    attestation_provenance,
    normalized_description,
)
from .signoff_attest_item2_inputs import (
    bound_input,
    input_checks,
    refuse_bare_stream_hash,
    validated_checks,
    validated_inputs,
)
from .signoff_base import (
    _HASH_KIND_BYTES,
    _HASH_KIND_GEOMETRY,
    _REGENERATED_HASH_RE,
    SCHEMA_VERSION,
    input_set_digest,
)

#: ``--hash-kind`` values a stream attestation's regeneration claim accepts.
REGENERATION_HASH_KINDS: tuple[str, ...] = (_HASH_KIND_BYTES, _HASH_KIND_GEOMETRY)

#: A database unit counts as "on grid" when it is a positive length that
#: divides one micron into a whole number of database units (0.001 -> 1000),
#: within this relative tolerance for float representation.
_DBU_GRID_TOLERANCE = 1e-6


def dbu_on_grid(dbu: Any) -> bool:
    """Apply the same grid check to a stream and to its recorded DBU."""
    if not is_finite_number(dbu) or dbu <= 0:
        return False
    per_micron = 1.0 / dbu
    if not is_finite_number(per_micron):
        return False
    units = round(per_micron)
    tolerance = _DBU_GRID_TOLERANCE * max(per_micron, 1.0)
    return units > 0 and abs(per_micron - units) <= tolerance


def _stream_checks(stream: str, digest: str) -> list[dict[str, Any]]:
    """The three item-2 checks, in fixed order: stream readable (loads in
    ``pya``), non-empty top cell(s), database unit on grid. A stream that
    cannot be read fails all three -- nothing else can be said about it."""
    layout = None
    try:
        import klayout.db as kdb

        layout = kdb.Layout()
        read_layout(layout, stream)
    except Exception:
        layout = None
    checks: list[dict[str, Any]] = [
        {
            "check": "stream_readable",
            "role": "layout",
            "passed": layout is not None,
            "content_hash": digest,
        }
    ]
    top_names: list[str] = []
    non_empty = False
    dbu = None
    if layout is not None:
        tops = list(layout.top_cells())
        top_names = sorted(cell.name for cell in tops)
        non_empty = bool(tops) and all(not cell.bbox().empty() for cell in tops)
        dbu = float(layout.dbu)
    checks.append(
        {
            "check": "top_cell_non_empty",
            "role": "layout",
            "passed": non_empty,
            "top_cells": top_names,
        }
    )
    on_grid = dbu_on_grid(dbu)
    checks.append(
        {"check": "dbu_on_grid", "role": "layout", "passed": on_grid, "dbu": dbu}
    )
    return checks


def _validate_regeneration_claim(
    generator: str | None, regenerated_hash: str | None, hash_kind: str
) -> None:
    """Refuse a malformed ``--generator`` / ``--regenerated-hash`` /
    ``--hash-kind`` combination with :class:`AttestationError`."""
    if (generator is None) != (regenerated_hash is None):
        raise AttestationError(
            "--generator and --regenerated-hash must be given together: a "
            "regeneration claim needs both the command and the hash it produced"
        )
    if hash_kind not in REGENERATION_HASH_KINDS:
        raise AttestationError(
            f"--hash-kind must be one of {', '.join(REGENERATION_HASH_KINDS)}; "
            f"got '{hash_kind}'"
        )
    if generator is not None and not generator.strip():
        raise AttestationError("--generator must be a non-empty command string")
    if regenerated_hash is not None and not _REGENERATED_HASH_RE.match(
        regenerated_hash
    ):
        raise AttestationError(
            "--regenerated-hash must be 'sha256:' followed by 64 lowercase hex digits"
        )


def _resolve_stream(stream_path: str) -> tuple[str, str]:
    """``(absolute path, repository-relative path)`` of a committed stream, or
    :class:`AttestationError` for a missing, symlinked, non-file or
    non-repository path."""
    if not os.path.exists(stream_path):
        raise AttestationError(f"stream not found: {stream_path}")
    if os.path.islink(stream_path):
        raise AttestationError(
            f"stream '{stream_path}' is a symlink -- attest the real file so "
            "the pinned path names the bytes that were hashed"
        )
    if not os.path.isfile(stream_path):
        raise AttestationError(f"stream is not a file: {stream_path}")
    absolute = os.path.realpath(os.path.abspath(stream_path))
    root = find_repo_root(os.path.dirname(absolute))
    if root is None:
        raise AttestationError(
            f"stream '{stream_path}' is not inside a git repository -- the "
            "envelope pins it as a repository-relative path"
        )
    return absolute, os.path.relpath(absolute, root).replace(os.sep, "/")


def _resolve_streams(
    stream_paths: Sequence[str],
) -> list[tuple[str, str, str, str]]:
    """``(given path, absolute, repo-relative, sha256:hash)`` per stream, in
    the order given. Refuses a duplicate stream (same real file) and streams
    spread over more than one git repository."""
    resolved: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()
    roots: set[str | None] = set()
    for given in stream_paths:
        absolute, rel = _resolve_stream(given)
        if absolute in seen:
            raise AttestationError(
                f"duplicate --input: '{given}' names a stream already given"
            )
        seen.add(absolute)
        roots.add(find_repo_root(os.path.dirname(absolute)))
        digest = sha256_file(absolute)
        if digest is None:
            raise AttestationError(f"could not read stream '{given}'")
        resolved.append((given, absolute, rel, f"sha256:{digest}"))
    if len(roots) > 1:
        raise AttestationError("all --input streams must be in the same git repository")
    return resolved


def _member_checks(
    streams: list[tuple[str, str, str, str]], multi: bool
) -> list[dict[str, Any]]:
    """The built-in item-2 checks for every resolved stream. With more than
    one stream each check also carries the member's repository-relative
    ``path``."""
    if not multi:
        return _stream_checks(streams[0][1], streams[0][3])
    checks: list[dict[str, Any]] = []
    for _given, member_abs, member_rel, member_hash in streams:
        for check in _stream_checks(member_abs, member_hash):
            checks.append({**check, "path": member_rel})
    return checks


def _input_binding(
    streams: list[tuple[str, str, str, str]], multi: bool, stream_hash: str
) -> dict[str, Any]:
    """``provenance.input``: one path + hash, or the sorted member list bound
    by the set digest."""
    if not multi:
        return {
            "path": {"path": streams[0][2], "scope": "repo"},
            "content_hash": stream_hash,
        }
    return {
        "paths": [
            {"path": {"path": rel, "scope": "repo"}, "content_hash": h}
            for _g, _a, rel, h in streams
        ],
        "content_hash": stream_hash,
    }


def _inventory_checks(
    inventory_path: str,
    absolute: str,
    stream_rels: Sequence[str],
    committed_checks: Sequence[Mapping[str, Any]] | None,
    *,
    hash_kind: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], str | None]:
    """Run the item-2 inventory's declarations; return ``(input checks, audit
    command checks, attestation.inventory block, description)``. The input
    checks are the hash-pinned ``role: "input"`` pins of ``inputs`` (issue
    #5724); empty when the inventory declares none. ``description`` is the
    inventory's normalized ``description`` (issue #5573), or ``None``."""
    run = new_command_runner()
    inventory, inventory_hash = _read_inventory(inventory_path)
    inv_absolute = os.path.realpath(os.path.abspath(inventory_path))
    root = find_repo_root(os.path.dirname(absolute))
    inv_root = find_repo_root(os.path.dirname(inv_absolute))
    if root is None or inv_root != root:
        raise AttestationError(
            f"inventory '{inventory_path}' must be in the same git "
            "repository as the stream"
        )
    _validate_header(inventory, STREAM_ATTESTABLE_ITEM, inventory_path)
    inputs = validated_inputs(inventory, root, stream_rels)
    if inputs and hash_kind == _HASH_KIND_GEOMETRY:
        raise AttestationError(
            "--hash-kind geometry cannot be used with an inventory set binding. "
            "Use --hash-kind bytes with the set digest or remove 'inputs' "
            "from the inventory"
        )
    specs = validated_checks(inventory, root, inputs)

    def command(spec: Mapping[str, Any], role: str, **identity: Any) -> dict[str, Any]:
        if committed_checks is not None and spec.get("local_only"):
            return _skipped_check(spec, role, committed_checks, **identity)
        return bind_check_evidence(
            _command_check(run(root, spec), spec, role, **identity)
        )

    block = {
        "path": {
            "path": os.path.relpath(inv_absolute, root).replace(os.sep, "/"),
            "scope": "repo",
        },
        "content_hash": inventory_hash,
        "schema_version": inventory["schema_version"],
    }
    return (
        input_checks(root, inputs),
        _audit_command_checks(specs, command),
        block,
        normalized_description(inventory),
    )


def build_stream_attestation(
    stream_path: str | Sequence[str],
    *,
    generator: str | None = None,
    regenerated_hash: str | None = None,
    hash_kind: str | None = None,
    inventory_path: str | None = None,
    committed_checks: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """``klt signoff --attest 2 --input STREAM``: run the item-2 checks on a
    committed GDS/OASIS stream and return the artifact-anchored generic
    envelope (``status`` ``"pass"`` iff every check passed).

    ``generator`` and ``regenerated_hash`` must be given together; they
    populate ``provenance.regeneration`` exactly as the grader reads it
    (:func:`~.signoff._regeneration_claim`). The generator is echoed, never
    run. ``hash_kind`` defaults to ``"bytes"`` here rather than at the call
    boundary, so an absent ``--hash-kind`` stays distinguishable from an
    explicit ``--hash-kind bytes`` for :func:`check_stream_attestation`
    (issue #5572). Raises :class:`AttestationError` for a missing, symlinked
    or non-repository stream or a malformed regeneration claim.

    ``inventory_path`` (issue #4767) is an optional item-2 inventory declaring
    ``checks`` -- the user's own geometric / net-width checkers, run as item-10
    style commands (``role: "audit"``) after the three built-in checks -- and/or
    ``inputs`` (issue #5724): the generator's input files, pinned by hash as
    ``role: "input"`` checks and folded into the set-bound
    ``provenance.input.paths`` so editing one grades the item stale. This set
    binding requires ``hash_kind="bytes"`` and a ``regenerated_hash`` equal to
    the set digest (issue #9285) -- a bare stream hash is refused, since the
    grader could only grade it ``stale_artifact``. Audit commands can name the
    stream in their own ``argv``.
    The inventory's ``description``, when declared non-empty, is carried as
    ``attestation.description`` (issue #5573) -- an item-2 scope disclosure
    therefore requires ``--inventory``.
    With ``committed_checks``, ``local_only`` commands carry their recorded
    outcomes."""
    envelope = _build_stream_envelope(
        stream_path,
        generator=generator,
        regenerated_hash=regenerated_hash,
        hash_kind=hash_kind,
        inventory_path=inventory_path,
        committed_checks=committed_checks,
    )
    refuse_bare_stream_hash(regenerated_hash, envelope)
    return envelope


def _build_stream_envelope(
    stream_path: str | Sequence[str],
    *,
    generator: str | None,
    regenerated_hash: str | None,
    hash_kind: str | None,
    inventory_path: str | None,
    committed_checks: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Recompute checks and input bindings, carrying the given regeneration claim."""
    if hash_kind is None:
        hash_kind = _HASH_KIND_BYTES
    _validate_regeneration_claim(generator, regenerated_hash, hash_kind)
    stream_paths = [stream_path] if isinstance(stream_path, str) else list(stream_path)
    if not stream_paths:
        raise AttestationError("at least one --input stream is required")
    multi = len(stream_paths) > 1
    if multi and generator is not None:
        raise AttestationError(
            "--generator/--regenerated-hash describe one regenerated stream "
            "and cannot be combined with more than one --input"
        )
    streams = _resolve_streams(stream_paths)
    absolute, stream_rel, stream_hash = streams[0][1], streams[0][2], streams[0][3]
    if multi:
        streams.sort(key=lambda item: item[2].encode("utf-8"))
        stream_hash = input_set_digest((rel, h) for _g, _a, rel, h in streams)
        absolute, stream_rel = streams[0][1], streams[0][2]
    checks = _member_checks(streams, multi)
    description: str | None = None
    inventory_block: dict[str, Any] | None = None
    declared_inputs: list[dict[str, Any]] = []
    if inventory_path is not None:
        with klt_shim_scope():
            declared_inputs, audit, inventory_block, description = _inventory_checks(
                inventory_path,
                absolute,
                [s[2] for s in streams],
                committed_checks,
                hash_kind=hash_kind,
            )
        checks.extend(declared_inputs)
        checks.extend(audit)
    passed_count = sum(1 for check in checks if check["passed"])
    status = "pass" if passed_count == len(checks) else "fail"
    if declared_inputs:
        input_binding, stream_hash = bound_input(
            [(rel, h) for _g, _a, rel, h in streams], declared_inputs
        )
    else:
        input_binding = _input_binding(streams, multi, stream_hash)
    provenance = attestation_provenance(
        build_version(), klayout_version(), input_binding
    )
    if generator is not None:
        regeneration: dict[str, Any] = {
            "generator": generator,
            "regenerated_hash": regenerated_hash,
        }
        if hash_kind != _HASH_KIND_BYTES:
            regeneration["hash_kind"] = hash_kind
        provenance["regeneration"] = regeneration
    envelope: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "generic",
        "status": status,
        "t1_item": STREAM_ATTESTABLE_ITEM,
        "summary": (
            f"T1 item 2 ({_ITEM_TITLES[2]}): {passed_count}/{len(checks)} "
            f"attestation checks passed ({PRODUCER})"
        ),
        "source": stream_rel,
        "attestation": attestation_block(
            PRODUCER,
            HASH_ALGORITHM,
            checks,
            passed_count,
            description=description,
        ),
        "provenance": provenance,
    }
    if inventory_block is not None:
        envelope["attestation"]["inventory"] = inventory_block
    _self_check(envelope, STREAM_ATTESTABLE_ITEM, stream_hash)
    return envelope


def _adopted_regeneration_claim(
    committed: Mapping[str, Any],
) -> tuple[str | None, str | None, str | None]:
    """The committed ``provenance.regeneration`` claim as ``(generator,
    regenerated_hash, hash_kind)``, for a ``--check`` that passed none of the
    three flags (issue #5572).

    ``provenance.regeneration`` is part of what ``--check`` compares, but
    :func:`build_stream_attestation` only ever writes it from its arguments --
    so without this a flag-less check builds a claim-less fresh envelope and
    reports drift on an envelope that is actually fresh. Re-checking "what was
    claimed" means reading the claim back out of the one place it is already
    committed. ``(None, None, None)`` when there is no claim, so a claim-less
    envelope checks exactly as it did before.

    The caller validates a set-bound claim against the recorded input digest."""
    provenance = committed.get("provenance")
    if not isinstance(provenance, Mapping):
        return None, None, None
    claim = provenance.get("regeneration")
    if claim is None:
        return None, None, None
    if not isinstance(claim, Mapping):
        raise AttestationError(
            "committed provenance.regeneration must be an object holding the "
            "regeneration claim; got "
            f"{type(claim).__name__} -- re-attest the envelope"
        )
    adopted: list[str] = []
    for field, value in (
        ("generator", claim.get("generator")),
        ("regenerated_hash", claim.get("regenerated_hash")),
        ("hash_kind", claim.get("hash_kind", _HASH_KIND_BYTES)),
    ):
        if not isinstance(value, str):
            raise AttestationError(
                f"committed provenance.regeneration.{field} must be a string; "
                f"got {type(value).__name__} -- re-attest the envelope, or pass "
                "--generator/--regenerated-hash to check against explicit values"
            )
        adopted.append(value)
    return adopted[0], adopted[1], adopted[2]


def check_stream_attestation(
    stream_path: str | Sequence[str],
    committed_path: str,
    *,
    generator: str | None = None,
    regenerated_hash: str | None = None,
    hash_kind: str | None = None,
    inventory_path: str | None = None,
) -> dict[str, Any]:
    """``klt signoff --attest 2 --input STREAM --check COMMITTED``: re-attest
    and diff against the committed envelope, writing nothing. Same result
    shape as :func:`check_attestation`.

    With none of ``generator`` / ``regenerated_hash`` / ``hash_kind`` given,
    the committed ``provenance.regeneration`` claim is adopted as recorded
    (:func:`_adopted_regeneration_claim`), so a bare ``--check`` re-checks
    what was attested instead of requiring the claim to be retyped on the
    command line (issue #5572). Given any of the three, the fresh envelope is
    built from the arguments alone exactly as before, which makes passing
    them an explicit cross-check of the committed claim."""
    committed = _load_committed_attestation(committed_path)
    adopt_claim = generator is None and regenerated_hash is None and hash_kind is None
    if adopt_claim:
        generator, regenerated_hash, hash_kind = _adopted_regeneration_claim(committed)
    committed_checks = (committed.get("attestation") or {}).get("checks")
    fresh = _build_stream_envelope(
        stream_path,
        generator=generator,
        regenerated_hash=regenerated_hash,
        hash_kind=hash_kind,
        inventory_path=inventory_path,
        committed_checks=committed_checks if isinstance(committed_checks, list) else [],
    )
    refuse_bare_stream_hash(regenerated_hash, committed if adopt_claim else fresh)
    return drift_result(committed_path, committed, fresh)
