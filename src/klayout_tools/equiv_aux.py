"""``klt equiv``'s auxiliary-input digest, ``provenance.input.aux_content_hash``
(issue #9665).

A verdict depends on every input *file* a side declares, not only its
``sources``: the ``liberty``, the ``liberty_fallback`` and the
``blackbox_verilog`` / ``blackbox_liberty`` lists, and -- on the request
itself (issue #10176) -- the ``fsm_encoding`` map. ``content_hash`` is not
widened to cover them -- every committed report re-hashes under it -- so
they get a digest of their own, recorded beside it and compared by
cheap-mode ``--check`` (``docs/json-contract.md``). ``aux_hashes`` (issue
#12330) is its per-file breakdown.

Split out of ``equiv_report`` to keep that module under the file-size
ceiling. It imports nothing from ``equiv_report``; the report builder and
the ``--check`` body import it.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

from ._digest import content_hash_bytes, sha256_file
from ._report_verify import get_path, hash_check
from ._verilog_params import engine_liberty_target
from .equiv_coverage import source_hashes_by_side
from .equiv_dir_moves import DirectoryMoves
from .equiv_errors import EquivError
from .equiv_fsm_encoding import (
    FSM_ENCODING_FIELD,
    FsmEncodingInput,
    resolve_fsm_encoding,
)
from .equiv_snapshot import InputSnapshot, PinnedReads, file_identity

_T = TypeVar("_T")
#: Reads tried before an input that keeps being substituted ends the run.
REVISION_ATTEMPTS = 9
#: Linux file systems (ext4, XFS, Btrfs, tmpfs) stamp a directory's change time
#: when it is renamed. POSIX leaves that open, so elsewhere any stamp counts.
_RENAME_STAMPS_DIRECTORY = sys.platform == "linux"

_AUX_FILE_KEYS = ("liberty", "liberty_fallback", "blackbox_verilog", "blackbox_liberty")
_AUX_HASH_KEY = "aux_content_hash"
_AUX_HASHES_KEY = "aux_hashes"
_AUX_HASH_FIELD = f"provenance.input.{_AUX_HASH_KEY}"
_AUX_UNRECORDED_REASON = (
    "committed report predates the field (issue #9665); the gold/gate liberty, "
    "fallback and blackbox inputs are unverified -- rerun klt equiv to pin them"
)


def _combined_digest(digests: Sequence[str | None]) -> str | None:
    """One file's digest as its content hash, several as the order-independent
    combined one (:func:`klayout_tools._provenance.combined_content_hash`'s
    recipe, over digests already read); ``None`` if any file was unreadable."""
    known = [digest for digest in digests if digest is not None]
    if len(known) != len(digests):
        return None
    if len(known) == 1:
        return f"sha256:{known[0]}"
    return content_hash_bytes("".join(sorted(known)).encode())


def _sources_hash(by_side: dict[str, Any]) -> str | None:
    """``content_hash`` of the captured per-file ``source_hashes``."""
    entries = by_side["gold"] + by_side["gate"]
    return _combined_digest([entry["sha256"] for entry in entries])


def _equiv_input_hash(gold: dict[str, Any], gate: dict[str, Any]) -> str | None:
    """The ``provenance.input.content_hash`` a fresh run of this request
    would record -- the one recipe :func:`_build_report` writes for both
    engines and :func:`check_equiv_report` re-derives **without invoking
    Yosys**, so a committed report can never drift from its own ``--check``."""
    return _sources_hash(source_hashes_by_side(gold, gate))


def _side_aux_files(side: dict[str, Any]) -> list[tuple[str, str]]:
    """``(role, path)`` of each aux file ``side`` names, the role being the
    request field that names it."""
    found: list[tuple[str, str]] = []
    for key in _AUX_FILE_KEYS:
        value = side.get(key)
        paths = value if isinstance(value, list) else [value]
        found.extend((key, path) for path in paths if path)
    return found


def _equiv_aux_files(gold: dict[str, Any], gate: dict[str, Any]) -> list[str]:
    """The aux paths the two sides name, gold's first."""
    return [path for side in (gold, gate) for _, path in _side_aux_files(side)]


def _aux_hashes_by_side(gold: dict[str, Any], gate: dict[str, Any]) -> dict[str, Any]:
    """``{role, path, sha256}`` for each aux file of each side, in
    :func:`_equiv_aux_files`'s order; ``sha256`` is ``None`` for a path that is
    not a file."""
    return {
        label: [
            {"role": role, "path": path, "sha256": sha256_file(path)}
            for role, path in _side_aux_files(side)
        ]
        for label, side in (("gold", gold), ("gate", gate))
    }


def _aux_digest(
    digests: Iterable[str | None], fsm_encoding_digest: str | None
) -> str | None:
    """The aggregate of the per-file ``digests`` and the FSM map's, or ``None``
    when there is no file or one has no digest: one file is its own content
    hash, several the combined digest. ``digests`` is read no further than the
    first ``None``, so a lazy iterable opens no file after that one."""
    known: list[str] = []
    for digest in digests:
        if digest is None:
            return None
        known.append(digest)
    if fsm_encoding_digest is not None:
        known.append(fsm_encoding_digest.removeprefix("sha256:"))
    return _combined_digest(known) if known else None


def _equiv_aux_hash(
    gold: dict[str, Any], gate: dict[str, Any], fsm_encoding_digest: str | None = None
) -> str | None:
    """The report's ``provenance.input.aux_content_hash``, or ``None`` when the
    request has no aux input file or one is gone. Cheap ``--check`` then stops
    at that file: a later one may not be readable. The map digest comes from
    the captured bytes."""
    digests = (sha256_file(path) for path in _equiv_aux_files(gold, gate))
    return _aux_digest(digests, fsm_encoding_digest)


def _equiv_aux_provenance(
    gold: dict[str, Any],
    gate: dict[str, Any],
    fsm_encoding: FsmEncodingInput | None = None,
) -> dict[str, Any]:
    """What :func:`klayout_tools.equiv_report._build_report` adds to
    ``provenance.input``: when the request has an aux file, the per-file
    ``aux_hashes`` (issue #12330) and their aggregate; nothing -- not even the
    keys -- when none does. The FSM map belongs to the request, not to a
    side."""
    if fsm_encoding is None and not _equiv_aux_files(gold, gate):
        return {}
    by_side = _aux_hashes_by_side(gold, gate)
    digest, request = None, []
    if fsm_encoding is not None:
        digest = fsm_encoding.digest
        request.append(
            {
                "role": FSM_ENCODING_FIELD,
                "path": fsm_encoding.path,
                "sha256": digest.removeprefix("sha256:"),
            }
        )
    entries = by_side["gold"] + by_side["gate"]
    return {
        _AUX_HASH_KEY: _aux_digest((entry["sha256"] for entry in entries), digest),
        _AUX_HASHES_KEY: {**by_side, "request": request},
    }


def _equiv_input_provenance(
    gold: dict[str, Any],
    gate: dict[str, Any],
    fsm_encoding: FsmEncodingInput | None = None,
) -> dict[str, Any]:
    """Every input hash ``provenance.input`` records, read in one go:
    ``content_hash``, its per-file breakdown ``source_hashes`` (issue #11252)
    and the aux pair. Each file is read once, and each aggregate is derived
    from the per-file digests recorded beside it."""
    by_side = source_hashes_by_side(gold, gate)
    return {
        "content_hash": _sources_hash(by_side),
        "source_hashes": by_side,
        **_equiv_aux_provenance(gold, gate, fsm_encoding),
    }


def _link_paths(path: str) -> Iterator[Path]:
    """Physical symlink paths traversed when opening a file."""
    pending = [Path(path)]
    seen: set[Path] = set()
    while pending:
        target = pending.pop()
        for part in (target, *target.parents):
            if part.is_symlink():
                link = Path(os.path.realpath(part.parent)) / part.name
                if link not in seen:
                    seen.add(link)
                    yield link
                    pending.append(link.parent / link.readlink())


def _link_states(path: str) -> tuple[int, ...]:
    """Track links that could be retargeted while the file itself stays intact."""
    states: list[int] = []
    for link in _link_paths(path):
        stat = link.lstat()
        states.extend((stat.st_dev, stat.st_ino, stat.st_ctime_ns))
    return tuple(states)


def _file_state(path: str) -> tuple[int, ...]:
    try:
        return (*file_identity(os.stat(path)), *_link_states(path))
    except OSError as exc:
        raise EquivError(f"could not verify equivalence input '{path}': {exc}") from exc


def _file_revisions(paths: Iterable[Path]) -> dict[str, tuple[int, ...]]:
    return {str(path): _file_state(str(path)) for path in paths}


def read_dependencies(
    path: Path, context: str, tee_log_tokens: Set[str] = frozenset()
) -> set[Path]:
    """The files a Yosys run opened, from its ``-E`` make dependency rule."""
    try:
        rule = path.read_text(encoding="utf-8").rstrip("\n")
    except (OSError, UnicodeError) as exc:
        raise EquivError(
            f"{context}: cannot read Yosys input dependencies: {exc}"
        ) from exc
    _, sep, prerequisites = rule.partition(": ")
    if not sep or not prerequisites or "\n" in rule:
        raise EquivError(f"{context}: malformed Yosys input dependencies")
    # Yosys escapes spaces with a backslash. Quotes, dollars and colons are
    # literal filename characters in its dependency output.
    names = {
        token.replace(r"\ ", " ")
        for token in re.findall(r"(?:\\ |[^ ])+", prerequisites)
    }
    # Generated tee logs appear with their script quotes in the dependency rule.
    return {Path(name).absolute() for name in names - tee_log_tokens}


@dataclass(frozen=True)
class DependencyRevision:
    files: dict[str, tuple[int, ...]]
    directories: dict[str, tuple[int, int, int]]
    #: :meth:`DirectoryMoves.count` before the stamps were read, and the
    #: directories watched from then on.
    moves: int = 0
    watched: frozenset[str] = frozenset()

    def directories_held_since(self, earlier: DependencyRevision) -> bool:
        """Whether no directory above the inputs moved after ``earlier``.

        Creating or removing any entry stamps a directory's change time, so
        one stamp cannot tell a swapped directory from an unrelated sibling
        (#11866). Moving a directory away and back stamps it and its parent,
        but so do entries created in both (#12009): there, only a watch held
        since ``earlier`` can tell that neither moved.
        """
        now, before = self.directories, earlier.directories
        if not _RENAME_STAMPS_DIRECTORY or now.keys() != before.keys():
            return now == before
        if self.moves != earlier.moves:
            return False
        stamped = {path for path in now if now[path] != before[path]}
        return not any(
            now[path][:2] != before[path][:2]  # another device or inode
            or (
                path not in earlier.watched
                and (parent := os.path.dirname(path)) != path
                and parent in stamped
            )
            for path in stamped
        )


def dependency_revision(
    deps: Path,
    script_path: str,
    context: str,
    private_root: str | None,
    moves: DirectoryMoves,
) -> DependencyRevision:
    """:func:`input_revision` of the inputs a Yosys run opened. A later read
    must have this same dependency set and these same identities."""
    paths = read_dependencies(deps, context) - {Path(script_path).absolute()}
    return input_revision(paths, context, private_root, moves)


def input_revision(
    paths: set[Path],
    context: str,
    private_root: str | None,
    moves: DirectoryMoves,
) -> DependencyRevision:
    """What must hold still for two reads of ``paths`` to see the same inputs.

    File change times catch edits and replacement even when bytes are restored.
    Check the directory chain too: moving a directory away and back can
    substitute every file underneath without modifying the original files.
    ``moves`` must be the same object for revisions that are compared.
    """
    seen = moves.count()
    files = _file_revisions(paths)
    try:
        locations = paths | {path.resolve(strict=True) for path in paths}
        locations.update(link for path in paths for link in _link_paths(str(path)))
        # Declared inputs already live in a private, immutable mirror. Only
        # paths that escape it need directory-change evidence on the live
        # filesystem, including external targets reached through mirror links.
        if private_root is not None:
            root = Path(private_root)
            locations = {path for path in locations if not path.is_relative_to(root)}
        directories = {
            parent.resolve(strict=True) for path in locations for parent in path.parents
        }
        # Include the physical ancestors of symlink targets as well.
        directories.update(
            ancestor
            for directory in list(directories)
            for ancestor in directory.parents
        )
        watched = moves.watch(map(str, directories))  # before the stamps
        directory_states = {}
        for directory in directories:
            stat = directory.stat()
            directory_states[str(directory)] = (
                stat.st_dev,
                stat.st_ino,
                stat.st_ctime_ns,
            )
    except (OSError, RuntimeError) as exc:
        raise EquivError(
            f"{context}: cannot verify dependency directories: {exc}"
        ) from exc
    return DependencyRevision(files, directory_states, seen, watched)


def read_at_one_revision(
    paths: Iterable[str | Path], read: Callable[[PinnedReads], _T]
) -> _T:
    """``read``'s result, repeated until it opened every input as the file its
    path names before and after, and no input itself changed. ``read`` opens
    each input through the :class:`PinnedReads` it is given, so a directory
    swapped away and back around one open (#10887) shows in the identity
    actually read, while an entry created in a shared ancestor (#11850)
    does not."""
    watched = {Path(path).absolute() for path in paths}
    before = _file_revisions(watched)
    for _ in range(REVISION_ATTEMPTS):
        opened = PinnedReads()
        result = read(opened)
        after = _file_revisions(watched)
        if after != before:
            break  # an input itself changed: no retry
        if opened.named_by(after):
            return result
    raise EquivError(
        "an equivalence input changed during the proof: the inputs could not be "
        "read at one revision"
    )


def _engine_files(key: str, value: Any) -> list[str]:
    """The files a side's ``key`` has Yosys open."""
    files = value if isinstance(value, list) else [value]
    if "liberty" in key:
        return [engine_liberty_target(path) for path in files]
    return files


def _mirrored_side(side: dict[str, Any], snapshot: InputSnapshot) -> dict[str, Any]:
    """``side`` with each input file replaced by its private copy."""
    mirrored = dict(side)
    for key in ("sources", *_AUX_FILE_KEYS):
        value = side.get(key)
        if value:
            copies = [snapshot.path(path) for path in _engine_files(key, value)]
            mirrored[key] = copies if isinstance(value, list) else copies[0]
    return mirrored


def _input_files(side: dict[str, Any]) -> list[str]:
    return [
        path
        for key in ("sources", *_AUX_FILE_KEYS)
        if side.get(key)
        for path in _engine_files(key, side[key])
    ]


@dataclass(frozen=True)
class ProofInputs:
    """The input hashes, and the private copies they were taken from: ``gold``
    and ``gate`` are the sides Yosys reads. The request's own files are
    watched too, since a source can read one that was not declared."""

    hashes: dict[str, Any]
    file_states: dict[str, tuple[int, ...]]
    gold: dict[str, Any]
    gate: dict[str, Any]
    snapshot: InputSnapshot

    @classmethod
    def capture(
        cls,
        gold: dict[str, Any],
        gate: dict[str, Any],
        fsm_encoding: FsmEncodingInput | None = None,
        scratch_dir: str | None = None,
    ) -> ProofInputs:
        paths = gold["sources"] + gate["sources"] + _equiv_aux_files(gold, gate)
        states = {path: _file_state(path) for path in dict.fromkeys(paths)}
        files = [os.path.abspath(p) for p in _input_files(gold) + _input_files(gate)]
        snapshot = InputSnapshot(
            files, scratch_dir, partial(read_at_one_revision, files)
        )
        copies = _mirrored_side(gold, snapshot), _mirrored_side(gate, snapshot)
        try:
            hashes = _equiv_input_provenance(*copies, fsm_encoding)
        except OSError as exc:
            raise EquivError(f"could not hash equivalence inputs: {exc}") from exc
        # Name the originals, not the copies; `paths` has the entries' order.
        recorded = (hashes["source_hashes"], hashes.get(_AUX_HASHES_KEY))
        entries = [e for by in recorded if by for e in by["gold"] + by["gate"]]
        for path, entry in zip(paths, entries, strict=True):
            entry["path"] = path
        return cls(hashes, states, *copies, snapshot)

    def verified_hashes(self) -> dict[str, Any]:
        for path, before in self.file_states.items():
            if _file_state(path) != before:
                name = self.snapshot.restore(path)
                raise EquivError(f"equivalence input '{name}' changed during the proof")
        return self.hashes

    def restore_diagnostics(
        self, diagnostics: list[dict[str, str]]
    ) -> list[dict[str, str]]:
        """``diagnostics`` naming the original files, not the private copies."""
        return [
            {**entry, "message": self.snapshot.restore(entry["message"])}
            for entry in diagnostics
        ]


def _equiv_aux_check(
    committed: dict[str, Any],
    gold: dict[str, Any],
    gate: dict[str, Any],
    request: tuple[dict[str, Any], str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]] | None]:
    """The cheap-mode ``(checks, skipped)`` contribution of the aux digest.

    A report carrying it is compared (``drifted``, ``actual: null``, if a
    side's file goes after the request is resolved; one already missing, like a
    deleted request-level map, is a request error instead).
    One without it, against a request that names a request-level file, is
    ``drifted`` (``expected: null``): every run that read an ``fsm_encoding``
    map recorded the digest, so this one proved without it. One that predates
    it, against a request whose *sides* declare an aux file, gets a ``skipped``
    entry -- partial verification, not drift. With no aux file and no field,
    nothing is contributed. ``request`` is ``(document, directory)``."""
    fsm_encoding_digest = None
    if request is not None:
        request_doc, request_dir = request
        encoding = resolve_fsm_encoding(
            request_doc, request_dir, request_doc.get("engine", "yosys")
        )
        if encoding is not None:
            fsm_encoding_digest = encoding.digest
    committed_input = get_path(committed, ("provenance", "input"))
    if isinstance(committed_input, Mapping) and _AUX_HASH_KEY in committed_input:
        actual = _equiv_aux_hash(gold, gate, fsm_encoding_digest)
        return [
            hash_check(_AUX_HASH_FIELD, committed_input[_AUX_HASH_KEY], actual)
        ], None
    if fsm_encoding_digest is not None:
        actual = _equiv_aux_hash(gold, gate, fsm_encoding_digest)
        return [hash_check(_AUX_HASH_FIELD, None, actual)], None
    if _equiv_aux_files(gold, gate):
        return [], [{"field": _AUX_HASH_FIELD, "reason": _AUX_UNRECORDED_REASON}]
    return [], None
