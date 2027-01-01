"""Private engine workspaces and the published artifacts under `.klt/equiv/`."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .equiv_errors import EquivError
from .equiv_opaque_parameters import CUT_FIELD
from .equiv_rtlil_names import resolve_names
from .equiv_stage import write_stage_record
from .equiv_yosys import OPAQUE_CUT_READY
from .output_lock import CODE_LOCKED, OutputLockError, hold_output_dir
from .output_lock_details import lock_details

LOCK_WAIT_S = 600.0
LOCK_POLL_S = 0.05

_STAGE1_EVIDENCE = (
    "equiv_seq_stage1.ys",
    "equiv_seq_stage1.log",
    "equiv_seq_netlist.v",
    "equiv_seq_blacklist.txt",
    "equiv_seq_gate.json",
)
_RECORD = "stage1.commit.json"


def _copy_atomically(source: Path, target: Path) -> None:
    """Replace ``target`` with a copy of ``source``, sharing no inode with it."""
    scratch = target.with_name(f".{target.name}.tmp")
    shutil.copyfile(source, scratch)
    os.replace(scratch, target)


#: Strip directories up to the first basename with a Yosys location suffix
#: (e.g. ``$add$/work$20dir/top.v:6$2``). A dollar within the path can
#: be literal or encode a byte such as a space ($20) or a tab ($09).
_RTLIL_DIR_RE = re.compile(r'(?<=\$)/(?:[^\s/"]*/)*?(?=[^\s/"]*:\d+\$)')
# Flatten preserves the original module and cell locations on $scopeinfo cells.
_RTLIL_LOCATION_RE = re.compile(r"\s*attribute \\(?:src|module_src|cell_src) ")


def publish_cut_design(path: str, output_dir: str, label: str) -> tuple[str, str]:
    """Move a validated design to a name taken from its content, so the proof
    stages and the resume fingerprint refer to exactly this one.

    The digest ignores source-location attributes and source directories: the
    same request checked out elsewhere must still resume. It is taken with any
    name table spelled out, as a directory inside one could not be found.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            lines = resolve_names(handle.read()).split("\n")
        text = "\n".join(
            _RTLIL_DIR_RE.sub("", line)
            for line in lines
            if not _RTLIL_LOCATION_RE.match(line)
        )
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        published = os.path.join(
            output_dir, f"{OPAQUE_CUT_READY}_{label}_{digest[:16]}.il"
        )
        os.replace(path, published)
    except (OSError, ValueError) as exc:
        raise EquivError(
            f"{CUT_FIELD} could not keep the validated {label} design: {exc}"
        ) from exc
    return published, digest


class ProofWorkspace:
    """Engines write only into a unique attempt directory, even if their CLI
    is killed. The flat names are plain files copied out when the run finishes:
    nothing a later request or a consumer reads changes while engines run, and
    a tree copied back from a remote worker holds no links.

    The stage-1 record is authorized by the flat files beside it, except while
    it names an ``evidence_dir``: then by the files in that private directory.
    The flat files are only ever replaced in the second state.
    """

    def __init__(self, root: Path, engine: str) -> None:
        self.root = root
        self.sequential = engine == "yosys-sequential"
        runs = root / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        self.path = Path(tempfile.mkdtemp(prefix="run-", dir=runs))
        self.reference = f"runs/{self.path.name}"
        if self.sequential:
            try:
                self._pin_checkpoint()
            except OSError as exc:
                raise EquivError(
                    f"could not preserve the committed stage in '{root}': {exc}"
                ) from exc

    def _record(self) -> dict[str, Any]:
        try:
            record = json.loads((self.root / _RECORD).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return record if isinstance(record, dict) else {}

    @property
    def checkpoint(self) -> Path:
        """The directory holding the files the stage-1 record describes."""
        name = self._record().get("evidence_dir")
        return self.root / name if isinstance(name, str) else self.root

    def _copy_evidence(self, source: Path, target: Path) -> None:
        for name in _STAGE1_EVIDENCE:
            if (source / name).is_file():
                shutil.copyfile(source / name, target / name)

    def _point_record_at(self, record: dict[str, Any], reference: str) -> None:
        path = self.root / _RECORD
        write_stage_record(str(path), {**record, "evidence_dir": reference})
        # That write is best-effort; a record it did not move must not survive
        # the replacement of the flat files that authorize it.
        if self._record().get("evidence_dir") != reference:
            path.unlink(missing_ok=True)

    def _pin_checkpoint(self) -> None:
        """Move a committed flat checkpoint out of reach of this attempt, so it
        stays resumable until a replacement stage 1 commits."""
        record = self._record()
        if record.get("partial") is not False or "evidence_dir" in record:
            return
        pinned = self.path / "checkpoint"
        pinned.mkdir()
        self._copy_evidence(self.root, pinned)
        self._point_record_at(record, f"{self.reference}/checkpoint")

    def adopt(self, record: dict[str, Any]) -> None:
        """Bring a validated checkpoint into this attempt and commit it here."""
        try:
            self._copy_evidence(self.checkpoint, self.path)
            self._point_record_at(record, self.reference)
        except OSError as exc:
            raise EquivError(
                f"could not reuse the committed stage in '{self.root}': {exc}"
            ) from exc

    def publish_files(self) -> None:
        """Copy this attempt's files, including a failed proof's logs, to the
        flat names; then let those names authorize the record it committed."""
        try:
            produced = set()
            # Keep compiler scratch files and other engines' names private.
            for entry in self.path.glob("equiv*"):
                sequential_file = entry.name.startswith(
                    ("equiv_seq_", "equiv_opaque_cut_ready_")
                )
                if sequential_file == self.sequential and entry.is_file():
                    _copy_atomically(entry, self.root / entry.name)
                    produced.add(entry.name)
            record = self._record()
            if record.get("evidence_dir") == self.reference:
                for name in set(_STAGE1_EVIDENCE) - produced:
                    (self.root / name).unlink(missing_ok=True)
                del record["evidence_dir"]
                write_stage_record(str(self.root / _RECORD), record)
        except OSError as exc:
            raise EquivError(
                f"could not publish proof artifacts in '{self.root}': {exc}"
            ) from exc

    def report(self, report: dict[str, Any]) -> dict[str, Any]:
        """Use the flat names in paths and in tool diagnostics about them, and
        name the attempt directory, which no later run rewrites."""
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
        report["artifacts"]["attempt_dir"] = str(self.path)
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
                        details=lock_details(exc),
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
