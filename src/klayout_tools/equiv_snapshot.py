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

Leaf module of the ``equiv`` group: it imports only ``_verilog_params`` and
``equiv_errors``.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import weakref
from collections.abc import Callable, Iterable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from ._verilog_params import yosys_filename
from .equiv_errors import EquivError


def _check_representable(path: str) -> None:
    """Refuse a path a Yosys script line cannot name literally."""
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        representable = False
    else:
        representable = not set('"\r\n') & set(path)
    if not representable:
        raise EquivError(
            f"equivalence input {path!r} cannot be passed to Yosys literally "
            "(a double quote, line break or undecodable byte in its path)"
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
        guard: Callable[[Callable[[], list[str]]], list[str]] | None = None,
    ) -> None:
        files = list(dict.fromkeys(os.path.abspath(path) for path in paths))
        for path in files:
            _check_representable(path)
        try:
            created = tempfile.mkdtemp(prefix="klt-equiv-inputs-", dir=parent)
            self.root = os.path.realpath(created)
            weakref.finalize(self, shutil.rmtree, self.root, True)
            copy = partial(self._copy_files, files)
            copies = guard(copy) if guard else copy()
            directories = {parent for path in copies for parent in Path(path).parents}
            for directory in directories:
                self._link_entries(str(directory))
        except OSError as exc:
            raise EquivError(f"could not copy equivalence inputs: {exc}") from exc

    def _copy_files(self, files: list[str]) -> list[str]:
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
            shutil.copyfile(original, destination)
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

    def restore(self, text: str) -> str:
        """``text`` naming the original files instead of the mirror's."""
        escaped = yosys_filename(self.root).strip('"')
        return text.replace(escaped, "").replace(self.root, "")

    def _restore_files(self, directory: str) -> None:
        """Rewrite the run's own artifacts (script, netlist, RTLIL) that name
        the mirror, which does not outlive the run."""
        marker = os.fsencode(self.root)
        escaped = os.fsencode(yosys_filename(self.root).strip('"'))
        with os.scandir(directory) as entries:
            artifacts = [e.path for e in entries if e.is_file(follow_symlinks=False)]
        for artifact in artifacts:
            with open(artifact, "rb") as handle:
                data = handle.read()
            if marker in data or escaped in data:
                with open(artifact, "wb") as handle:
                    handle.write(data.replace(escaped, b"").replace(marker, b""))

    def runner(self, run_yosys: Callable[..., Any]) -> Callable[..., Any]:
        """``run_yosys`` with its output and artifacts restored."""

        def run(
            script_path: str, timeout_s: float, yosys_binary: str, *deps: str
        ) -> Any:
            result = run_yosys(script_path, timeout_s, yosys_binary, *deps)
            self._restore_files(os.path.dirname(script_path))
            return replace(
                result,
                stdout=self.restore(result.stdout),
                stderr=self.restore(result.stderr),
            )

        return run
