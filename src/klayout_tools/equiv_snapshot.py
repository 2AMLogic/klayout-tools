"""The private copy of a proof's declared inputs (issue #11252).

A report pins each input by digest, so Yosys must read exactly the bytes
that were hashed. Reading the request's own paths cannot promise that: a
directory can be swapped and swapped back around a read without touching
the file itself. So each declared file is read once into a private mirror
of the filesystem, at ``<root><its absolute path>``; the digests are taken
there and Yosys is given those paths. Each ancestor directory links its
remaining entries to the originals, so a source-relative include or memory
file can be found at any depth. Removing the ``<root>`` prefix turns any
mirror path back into the original.

Each file is read through its opened descriptor (:class:`PinnedReads`), so
the copy is checked against the file actually read rather than against the
change times of every ancestor directory, which unrelated writers share.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import weakref
from collections.abc import Callable, Iterable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, BinaryIO

from ._verilog_params import yosys_filename
from ._yosys_script import require_literal_path
from .equiv_errors import EquivError

_RTLIL_STRING_ESCAPES = {ord("\t"): r"\t", ord("\\"): r"\\"}


def file_identity(stat: os.stat_result) -> tuple[int, ...]:
    """What a path and a descriptor opened through it must agree on for the
    path to name the file that was read."""
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


class PinnedReads:
    """The files a guarded read opened, each known by its descriptor.

    A descriptor stays bound to the file it opened while directories are
    renamed around it, so its identity is what was actually read -- which
    the path alone cannot tell once a directory has been swapped away and
    back (#10887). Reading through :meth:`open` records that identity;
    :meth:`named_by` then compares it with what the paths name afterwards.
    """

    def __init__(self) -> None:
        self.files: dict[str, tuple[int, ...]] = {}

    def open(self, path: str) -> BinaryIO:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            identity = file_identity(os.fstat(descriptor))
            handle = os.fdopen(descriptor, "rb")
        except BaseException:
            os.close(descriptor)
            raise
        self.files[str(Path(path).absolute())] = identity
        return handle

    def copy(self, source: str, destination: str) -> None:
        with self.open(source) as src, open(destination, "wb") as dst:
            shutil.copyfileobj(src, dst)

    def digest(self, path: str) -> str | None:
        """``content_hash`` of the file read; ``None`` if it cannot be opened."""
        digest = hashlib.sha256()
        try:
            handle = self.open(path)
        except OSError:
            return None
        with handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        return f"sha256:{digest.hexdigest()}"

    def named_by(self, files: dict[str, tuple[int, ...]]) -> bool:
        """Whether ``files`` -- each path's :func:`file_identity` first, as
        ``equiv_aux._file_state`` records it -- still names every file read."""
        return all(
            files.get(path, ())[: len(identity)] == identity
            for path, identity in self.files.items()
        )


class InputSnapshot:
    """A mirror of ``paths`` under ``parent`` (default: the system temporary
    directory), removed when this object is collected. A run puts it in its
    own output directory, which a sandboxed Yosys that can read the script
    there can read too. ``guard`` runs the file copy, and may run it again."""

    def __init__(
        self,
        paths: Iterable[str],
        parent: str | None = None,
        guard: Callable[[Callable[[PinnedReads], list[str]]], list[str]] | None = None,
    ) -> None:
        files = list(dict.fromkeys(os.path.abspath(path) for path in paths))
        for path in files:
            require_literal_path(
                path, "equivalence input", EquivError, allow_patterns=True
            )
        try:
            created = tempfile.mkdtemp(prefix="klt-equiv-inputs-", dir=parent)
            self.root = os.path.realpath(created)
            weakref.finalize(self, shutil.rmtree, self.root, True)
            require_literal_path(
                self.root, "input snapshot directory", EquivError, allow_patterns=True
            )
            copy = partial(self._copy_files, files)
            copies = guard(copy) if guard else copy(PinnedReads())
            directories = {parent for path in copies for parent in Path(path).parents}
            for directory in directories:
                self._link_entries(str(directory))
        except OSError as exc:
            raise EquivError(f"could not copy equivalence inputs: {exc}") from exc

    def _copy_files(self, files: list[str], pinned: PinnedReads) -> list[str]:
        """Keep directory symlinks inside the mirror so `link/..` stays physical."""
        self._clear()
        copies: dict[str, str] = {}
        aliases: dict[str, str] = {}
        for path in files:
            source = Path(path)
            parent = source.parent
            copies.setdefault(str(parent.resolve() / source.name), path)
            for directory in (parent, *parent.parents):
                if directory.is_symlink():
                    alias = directory.parent.resolve() / directory.name
                    aliases[self.path(str(alias))] = self.path(str(directory.resolve()))

        for physical, original in copies.items():
            destination = self.path(physical)
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            pinned.copy(original, destination)
        for link, target in aliases.items():
            parent_dir = os.path.dirname(link)
            os.makedirs(parent_dir, exist_ok=True)
            os.symlink(os.path.relpath(target, parent_dir), link)
        return list(copies)

    def _clear(self) -> None:
        """Drop an earlier copy. The root stays, so its parent is untouched."""
        with os.scandir(self.root) as entries:
            for entry in list(entries):
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path)
                else:
                    os.unlink(entry.path)

    def _link_entries(self, directory: str) -> None:
        try:
            names = os.listdir(directory)
        except PermissionError:
            return
        for name in names:
            original = os.path.join(directory, name)
            mirror = self.path(original)
            if not os.path.lexists(mirror):
                # Relative: a sandboxed build follows no absolute link target.
                os.symlink(os.path.relpath(original, self.path(directory)), mirror)

    def path(self, original: str) -> str:
        """Where the mirror holds ``original``."""
        return self.root + os.path.abspath(original)

    def _root_spellings(self) -> tuple[str, ...]:
        # Yosys encodes source paths differently in RTLIL identifiers and
        # string attributes. Restore both spellings for stable checks and resumes.
        raw = self.root.encode("utf-8")
        identifier = "".join(
            chr(byte) if 0x21 <= byte <= 0x7E else f"${byte:02x}" for byte in raw
        )
        attribute = "".join(
            _RTLIL_STRING_ESCAPES.get(
                byte, chr(byte) if 0x20 <= byte < 0x80 else f"\\{byte:03o}"
            )
            for byte in raw
        )
        script = yosys_filename(self.root).strip('"')
        return tuple(dict.fromkeys((script, identifier, attribute, self.root)))

    def restore(self, text: str) -> str:
        """``text`` naming the original files instead of the mirror's."""
        for spelling in self._root_spellings():
            text = text.replace(spelling, "")
        return text

    def _restore_files(self, directory: str) -> None:
        """Rewrite the run's own artifacts (script, netlist, RTLIL) that name
        the mirror, which does not outlive the run."""
        markers = tuple(map(os.fsencode, self._root_spellings()))
        with os.scandir(directory) as entries:
            artifacts = [e.path for e in entries if e.is_file(follow_symlinks=False)]
        for artifact in artifacts:
            with open(artifact, "rb") as handle:
                data = handle.read()
            restored = data
            for marker in markers:
                restored = restored.replace(marker, b"")
            if restored != data:
                with open(artifact, "wb") as handle:
                    handle.write(restored)

    def runner(self, run_yosys: Callable[..., Any]) -> Callable[..., Any]:
        """``run_yosys`` with its output and artifacts restored."""

        def run(
            script_path: str,
            timeout_s: float,
            yosys_binary: str,
            *args: str,
            **kwargs: Any,
        ) -> Any:
            result = run_yosys(script_path, timeout_s, yosys_binary, *args, **kwargs)
            self._restore_files(os.path.dirname(script_path))
            return replace(
                result,
                stdout=self.restore(result.stdout),
                stderr=self.restore(result.stderr),
            )

        return run
