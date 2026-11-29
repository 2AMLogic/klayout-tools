"""Retain raw native DRC outputs from the execution that supplied the verdict."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ._digest import content_hash_required
from .drc import DrcError
from .output_lock import OutputLockError, hold_output_dir

STDOUT = "deck-stdout.log"
STDERR = "deck-stderr.log"
REPORT = "report.lyrdb"


def check_deck_artifact_paths(directory: str | None, *paths: str | None) -> None:
    """Keep an input or the JSON report from occupying a reserved artifact name."""
    if directory is None:
        return
    names = {(Path(directory) / name).resolve() for name in (STDOUT, STDERR, REPORT)}
    for path in paths:
        if path and Path(path).resolve() in names:
            raise DrcError(f"'{path}' conflicts with a retained deck artifact")


def run_with_raw_logs(
    cmd: list[str], directory: Path, timeout_s: float
) -> subprocess.CompletedProcess[str]:
    """Keep original bytes on disk and give the verdict parser its usual text view."""
    stdout, stderr = directory / STDOUT, directory / STDERR
    with stdout.open("wb") as out, stderr.open("wb") as err:
        completed = subprocess.run(cmd, stdout=out, stderr=err, timeout=timeout_s)
    return subprocess.CompletedProcess(
        cmd,
        completed.returncode,
        stdout.read_text(errors="replace"),
        stderr.read_text(errors="replace"),
    )


def _publish(stage: Path, target: Path, report: Path) -> dict[str, Any]:
    if report.is_file():
        shutil.copyfile(report, stage / REPORT)
    files = {
        path.name: {
            "sha256": content_hash_required(str(path)),
            "bytes": path.stat().st_size,
        }
        for path in stage.iterdir()
    }
    for name in (STDOUT, STDERR, REPORT):
        dest = target / name
        if name in files:
            (stage / name).replace(dest)
        else:
            # A previous run may have produced a report before this deck aborted.
            dest.unlink(missing_ok=True)
    return files


@contextmanager
def retained_deck_artifacts(
    directory: str | None, report_path: str
) -> Iterator[tuple[Path | None, dict[str, Any]]]:
    """Stage the raw outputs while the deck runs and publish them even on failure."""
    evidence: dict[str, Any] = {}
    if directory is None:
        yield None, evidence
        return

    target = Path(directory)
    try:
        with hold_output_dir(target):
            target.mkdir(parents=True, exist_ok=True)
            for name in (STDOUT, STDERR, REPORT):
                if (target / name).is_dir():
                    raise DrcError(f"deck artifact '{target / name}' is a directory")
            with tempfile.TemporaryDirectory(dir=target) as temporary:
                stage = Path(temporary)
                try:
                    yield stage, evidence
                finally:
                    files = _publish(stage, target, Path(report_path))
                    evidence["deck_artifacts"] = {"dir": directory, "files": files}
    except OutputLockError as exc:
        raise DrcError(str(exc), code=exc.code) from exc
    except OSError as exc:
        raise DrcError(
            f"could not retain deck artifacts in '{directory}': {exc}"
        ) from exc
