"""Private engine workspaces and the published artifacts under `.klt/equiv/`."""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .equiv_errors import EquivError
from .output_lock import CODE_LOCKED, OutputLockError, hold_output_dir

LOCK_WAIT_S = 600.0
LOCK_POLL_S = 0.05

_STAGE1_EVIDENCE = (
    "equiv_seq_stage1.ys",
    "equiv_seq_stage1.log",
    "equiv_seq_netlist.v",
    "equiv_seq_blacklist.txt",
)
_RECORD = "stage1.commit.json"


class ProofWorkspace:
    """Engines see only a unique physical path, even if their CLI is killed.

    The public names are relative links so saved reports keep their historical
    paths and a directory copied back from a remote worker stays resumable.
    """

    def __init__(self, root: Path, engine: str) -> None:
        self.root = root
        self.sequential = engine == "yosys-sequential"
        runs = root / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        self.path = Path(tempfile.mkdtemp(prefix="run-", dir=runs))
        self.current = root / f"current-{engine}"
        self._active = False

    def _expose(self, name: str) -> None:
        """Publish a flat compatibility name through the engine's current pointer."""
        public = self.root / name
        target = Path(self.current.name) / name
        if public.is_symlink() and public.readlink() == target:
            return
        link = self.path / ".publish-link"
        link.symlink_to(target)
        link.replace(public)

    def activate(self, *, reuse: bool = False) -> None:
        """Publish a fresh attempt with one rename, including its stage-1 evidence."""
        try:
            if self.sequential:
                self._prepare_stage1(reuse)
            else:
                for name in ("equiv.ys", "equiv_netlist.v", "equiv.log"):
                    self._expose(name)
            link = self.path / ".publish-link"
            link.symlink_to(self.path.relative_to(self.root))
            link.replace(self.current)
            self._active = True
        except OSError as exc:
            raise EquivError(
                f"could not activate proof artifacts in '{self.root}': {exc}"
            ) from exc

    def _prepare_stage1(self, reuse: bool) -> None:
        names = (*_STAGE1_EVIDENCE, _RECORD)
        if reuse:
            for name in names:
                public = self.root / name
                if public.is_file():
                    shutil.copyfile(public, self.path / name)

        # Migrate a flat legacy checkpoint. Remove its record before changing
        # any companion name, then expose the new record last. On subsequent
        # runs all five aliases already follow the single atomic pointer.
        record = self.root / _RECORD
        if (
            not record.is_symlink()
            or record.readlink() != Path(self.current.name) / _RECORD
        ):
            record.unlink(missing_ok=True)
        for name in names:
            self._expose(name)

    def publish_files(self) -> None:
        """Expose the files produced, including logs from a failed proof."""
        # A preparation error leaves the previous public snapshot alone.
        if not self._active:
            return
        try:
            # Keep compiler scratch files and other engines' reserved names private.
            for entry in self.path.glob("equiv*"):
                if (
                    entry.name.startswith("equiv_seq_") == self.sequential
                    and entry.is_file()
                ):
                    self._expose(entry.name)
            for public in self.root.iterdir():
                if (
                    public.is_symlink()
                    and public.readlink().parent == Path(self.current.name)
                    and not public.exists()
                ):
                    public.unlink()
        except OSError as exc:
            raise EquivError(
                f"could not publish proof artifacts in '{self.root}': {exc}"
            ) from exc

    def report(self, report: dict[str, Any]) -> dict[str, Any]:
        """Use the published names in paths and in tool diagnostics about them."""
        private = str(self.path) + os.sep
        public = str(self.root) + os.sep
        for name, value in report["artifacts"].items():
            if value is not None:
                report["artifacts"][name] = value.replace(private, public)
        for diagnostic in report["diagnostics"]:
            diagnostic["message"] = diagnostic["message"].replace(private, public)
        transition = report.get("transition_check")
        if transition and transition["reason"]:
            transition["reason"] = transition["reason"].replace(private, public)
        return report


@contextlib.contextmanager
def _hold_writer(root: Path) -> Iterator[None]:
    """Wait for the root, including sibling writers under the same PEX lock."""
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        with contextlib.ExitStack() as held:
            try:
                held.enter_context(hold_output_dir(root, independent_writer=True))
            except OutputLockError as exc:
                if exc.code != CODE_LOCKED:
                    raise EquivError(str(exc), code=exc.code) from exc
                if time.monotonic() >= deadline:
                    raise EquivError(
                        f"{exc} (klt equiv already waited {LOCK_WAIT_S:g} s for it)",
                        code=exc.code,
                    ) from exc
            else:
                yield
                return
        time.sleep(LOCK_POLL_S)


@contextlib.contextmanager
def artifact_workspace(request_dir: str, engine: str) -> Iterator[ProofWorkspace]:
    root = Path(request_dir) / ".klt" / "equiv"
    with _hold_writer(root):
        try:
            workspace = ProofWorkspace(root, engine)
        except OSError as exc:
            raise EquivError(
                f"could not create output directory '{root}': {exc}"
            ) from exc
        try:
            yield workspace
        finally:
            workspace.publish_files()
