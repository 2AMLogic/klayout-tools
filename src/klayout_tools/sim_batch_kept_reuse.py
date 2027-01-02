"""Keep a resumed shard's kept files where its first collection put them
(issue #12551).

A split ``batch`` request installs each job's kept ``artifacts/`` tree in that
job's own directory, ``<artifacts_dir>/<job_id>/`` (:func:`shard_dir`). A run
that ends partial writes no checkpoint, so ``--resume`` collects an already
collected shard again to read its results. That second collection used to
install the tree at ``<artifacts_dir>/`` itself: the job's outputs were
downloaded twice, two copies of its files stayed on disk, and the resumed
report named paths that no longer carried the job directory.

The harvest now collects into the shard's own directory, and a file already
there is not fetched again when it can be shown to be the job's:

* :func:`verified_files` reads the object listing of the job's
  ``outputs/artifacts/`` -- keys, sizes and ETags, so metadata only -- and
  hashes the files already in the directory. A file is reused when its size and
  hash equal the stored object's.
* :func:`exclude_filters` turns the reused files into ``aws s3 cp`` filters,
  so the collection that follows transfers everything else: the job's report,
  and each file that is missing, changed or could not be verified.
* :func:`collect_with_reuse` checks the excluded files again after the
  transfer, before a report or timeout record can rely on them.

The hash is the store's own: an ETag that is the object's MD5, or for a
multipart upload the MD5 of its parts' MD5s, recomputed here for the part
sizes that give the stored part count. An ETag that is neither (an object
encrypted with a KMS key has one) matches no file and so verifies nothing,
and neither does an unreadable listing: the files are then collected as
before. A deck the installer pointed at the local netlist no longer matches
the job's copy, so it is fetched and localized again.

Reuse never weakens what the installer refuses: a file reached through a
symlink, or with more than one hard link, is not verified here and meets the
installer's own refusal. Nor does it follow the job's directory itself when that
is a link: only the output directory above it is the user's to point elsewhere
(:func:`job_root`).
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import stat
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePath, PurePosixPath
from typing import TYPE_CHECKING, Any, NamedTuple

from .sim_batch_contract import (
    BATCH_ARTIFACTS_DIRNAME,
    BATCH_REPORT_FILENAME,
    BatchClientInterrupted,
    BatchError,
)

if TYPE_CHECKING:
    from .remote_transport import CommandRunner
    from .sim_batch import BatchConfig

#: The listing is one metadata call; a slow one is given up on, not waited out.
_LIST_TIMEOUT_S = 120.0

#: Files reused per collection: each is one ``--exclude`` on the command line.
MAX_REUSED = 2000

_MIB = 1 << 20
_BLOCK = _MIB

#: Multipart part sizes tried for a stored part count: the ``aws`` CLI's 8 MiB
#: default first, then the other sizes transfer configurations commonly set.
_PART_SIZES = tuple(
    n * _MIB for n in (8, 16, 32, 64, 128, 256, 512, 1024, 5, 10, 25, 50, 100)
)

_MD5 = re.compile(r"[0-9a-f]{32}")
_MULTIPART = re.compile(r"(?P<md5>[0-9a-f]{32})-(?P<parts>[1-9][0-9]*)")


def job_root(kept_dir: str) -> Path:
    """Where a job's own directory (:func:`shard_dir`) really is: directly below
    the output directory the user chose, which may be a symlink and is resolved.

    The job's directory is generated, and the run's lock covers the output
    directory only. A link in its place leads to files this run does not own,
    so it is refused, like a link anywhere below it."""
    path = Path(kept_dir)
    root = path.parent.resolve() / path.name
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        raise BatchError(
            f"{path.name}/ in the output directory is a symlink or not a directory; "
            "move it away and re-run to collect the job's files there"
        )
    return root


class JobDir(str):
    """A job's own directory. The type tells the installer that klt generated
    this path, so that a symlink there is refused. It follows one at an output
    directory the user chose, which is a plain ``str``."""


def shard_dir(artifacts_dir: str, job_id: str, keep_artifacts: bool = True) -> str:
    """Where one job of a split request keeps its files: its own directory
    under ``artifacts_dir``, which maps back to that job's S3 prefix. A run
    that keeps nothing has no such directory and uses ``artifacts_dir``.
    Raises ``BatchError`` when a link is in its place (:func:`job_root`)."""
    if not keep_artifacts:
        return artifacts_dir
    own = JobDir(os.path.join(artifacts_dir, job_id))
    job_root(own)
    return own


def _stored_objects(
    config: Any, job_id: str, run: Any
) -> Iterator[tuple[str, int, str]]:
    """``(relative path, size, ETag)`` of each object under the job's
    ``outputs/artifacts/``. Nothing when the listing cannot be read: an
    unverifiable file is collected, so this never fails a collection."""
    from . import sim_batch  # deferred: sim_batch imports this module

    prefix = f"{config.jobs_prefix}/{job_id}/outputs/{BATCH_ARTIFACTS_DIRNAME}/"
    argv = sim_batch._aws_argv(
        config,
        *("--output", "json", "s3api", "list-objects-v2"),
        *("--bucket", config.bucket, "--prefix", prefix),
    )
    try:
        result = (run or sim_batch._run_subprocess)(argv, _LIST_TIMEOUT_S)
        listed = json.loads(result.stdout or "{}") if result.returncode == 0 else {}
        rows = listed.get("Contents") or []
    except BatchClientInterrupted:
        raise
    except Exception:  # an unreadable listing verifies nothing
        return
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        key, size, etag = row.get("Key"), row.get("Size"), row.get("ETag")
        if (
            isinstance(key, str)
            and key.startswith(prefix)
            and type(size) is int
            and isinstance(etag, str)
        ):
            yield key[len(prefix) :], size, etag.strip('"')


def _installable(name: str) -> PurePosixPath | None:
    """``name`` as a path below the kept directory, or ``None`` for a key the
    installer would not place there: a directory marker, a path that steps
    out of the tree, or the worker's own report at the root (#11407)."""
    path = PurePosixPath(name)
    if (
        not name
        or str(path) != name
        or path.is_absolute()
        or ".." in path.parts
        or path.parts == (BATCH_REPORT_FILENAME,)
    ):
        return None
    return path


def _plain_file(root: Path, relative: PurePosixPath) -> Path | None:
    """The regular, singly linked file at ``root / relative``, reached through
    no symlink below ``root`` -- what the installer would overwrite."""
    path = root
    for part in relative.parts:
        path = path / part
        if path.is_symlink():
            return None
    try:
        status = path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(status.st_mode) or status.st_nlink > 1:
        return None
    return path


def _part_digests(path: Path, part_size: int) -> list[bytes]:
    """The MD5 of each ``part_size`` slice of the file, in order."""
    digests: list[bytes] = []
    with open(path, "rb") as handle:
        while True:
            part = hashlib.md5(usedforsecurity=False)
            remaining = part_size
            while remaining and (block := handle.read(min(_BLOCK, remaining))):
                part.update(block)
                remaining -= len(block)
            if remaining == part_size:
                return digests
            digests.append(part.digest())


def _md5_hex(digests: list[bytes], *, whole: bool = False) -> str:
    """The hex MD5 a store reports for these part digests: of the parts'
    digests joined, or with ``whole`` the one digest of an object uploaded in
    a single request (an empty object has no part, and the empty MD5)."""
    if whole and len(digests) == 1:
        return digests[0].hex()
    return hashlib.md5(b"".join(digests), usedforsecurity=False).hexdigest()


def _part_sizes(size: int, parts: int) -> Iterable[int]:
    """The part sizes under which ``size`` bytes upload as ``parts`` parts."""
    if parts == 1:
        return (size,)
    return tuple(p for p in _PART_SIZES if -(-size // p) == parts)


def _matches(path: Path, size: int, etag: str) -> bool:
    """Whether the file has the stored object's size and hash."""
    try:
        if path.stat().st_size != size:
            return False
        if _MD5.fullmatch(etag):
            return _md5_hex(_part_digests(path, max(size, 1)), whole=True) == etag
        multipart = _MULTIPART.fullmatch(etag)
        if multipart is None or not size:
            return False
        for part_size in _part_sizes(size, int(multipart["parts"])):
            if _md5_hex(_part_digests(path, part_size)) == multipart["md5"]:
                return True
    except OSError:
        pass
    return False


class _VerifiedFile(NamedTuple):
    path: Path
    size: int
    etag: str


def verified_files(
    config: BatchConfig,
    job_id: str,
    kept_dir: str | None,
    run: CommandRunner | None = None,
) -> dict[Path, _VerifiedFile]:
    """The job's artifact files already in ``kept_dir``, by the relative path
    the collected tree gives them, each verified against the stored object's
    size and hash. Empty -- and the store is not asked -- when there is no
    such directory yet."""
    if kept_dir is None or not (root := job_root(kept_dir)).is_dir():
        return {}
    verified: dict[Path, _VerifiedFile] = {}
    for name, size, etag in _stored_objects(config, job_id, run):
        relative = _installable(name)
        if relative is None or len(verified) >= MAX_REUSED:
            continue
        local = _plain_file(root, relative)
        if local is not None and _matches(local, size, etag):
            verified[Path(*relative.parts)] = _VerifiedFile(local, size, etag)
    return verified


def exclude_filters(reused: Iterable[os.PathLike[str]]) -> list[str]:
    """``aws s3 cp --recursive`` filters, relative to the job's ``outputs/``,
    that leave each reused file's object untransferred. A name is matched
    literally, whatever pattern characters it holds."""
    filters: list[str] = []
    for relative in reused:
        name = glob.escape(PurePath(relative).as_posix())
        filters += ["--exclude", f"{BATCH_ARTIFACTS_DIRNAME}/{name}"]
    return filters


def _invalidated(
    kept_dir: str, root: Path, files: dict[Path, _VerifiedFile]
) -> set[Path]:
    """Repeat both the path safety checks and the hash against the same listing.
    A directory that is no longer at ``root`` fails the collection: another
    transfer would only install the files wherever it leads now."""
    if job_root(kept_dir) != root:
        raise BatchError(f"{root.name}/ moved to another directory during collection")
    return {
        name
        for name, (path, size, etag) in files.items()
        if _plain_file(root, PurePosixPath(name)) != path
        or not _matches(path, size, etag)
    }


def collect_with_reuse(
    config: BatchConfig,
    job_id: str,
    collected: str,
    runner: CommandRunner | None,
    kept_dir: str | None,
) -> dict[Path, Path]:
    """Collect this job and return only files still verified after the transfer.

    External edits can race a long download. Retry once without excluding
    changed files. If a replacement is missing or another file changed during
    the retry, fail collection before recording any results. ``kept_dir`` itself
    is checked each time, whether or not any file is reused (:func:`job_root`).
    """
    from .sim_batch import collect_outputs

    root = None if kept_dir is None else job_root(kept_dir)
    files = verified_files(config, job_id, kept_dir, runner)
    collect_outputs(config, job_id, collected, runner=runner, reused=files)
    if kept_dir is None or root is None:
        return {}
    changed = _invalidated(kept_dir, root, files)
    if changed:
        for name in changed:
            del files[name]
        collect_outputs(config, job_id, collected, runner=runner, reused=files)
        source = Path(collected, BATCH_ARTIFACTS_DIRNAME)
        if _invalidated(kept_dir, root, files) or any(
            _plain_file(source, PurePosixPath(name)) is None for name in changed
        ):
            raise BatchError(f"kept files for job {job_id} changed during collection")
    return {name: file.path for name, file in files.items()}
