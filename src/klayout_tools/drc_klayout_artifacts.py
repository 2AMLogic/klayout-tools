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
from .deck_hash_assertion import assert_deck_hash
from .drc import DrcError
from .drc_klayout_progress import DeckWatch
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
    cmd: list[str], directory: Path, timeout_s: float, watch: DeckWatch
) -> subprocess.CompletedProcess[str]:
    """Keep original bytes on disk and give the verdict parser its usual text view.

    ``watch`` follows the stdout file while the deck runs."""
    stdout, stderr = directory / STDOUT, directory / STDERR
    with stdout.open("wb") as out, stderr.open("wb") as err:
        returncode = watch.run(
            cmd, stdout=out, stderr=err, log=stdout, timeout_s=timeout_s
        )
    return subprocess.CompletedProcess(
        cmd,
        returncode,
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
def hold_deck_artifacts_dir(directory: str | None) -> Iterator[None]:
    """Own the evidence destination until its verdict has been written."""
    if directory is None:
        yield
        return
    try:
        with hold_output_dir(directory):
            yield
    except OutputLockError as exc:
        raise DrcError(str(exc), code=exc.code) from exc


@contextmanager
def retained_deck_artifacts(
    directory: str | None,
    report_path: str,
    expected_hash: str | None,
    *,
    publish_on_success: bool = True,
) -> Iterator[tuple[Path | None, dict[str, Any]]]:
    """Stage raw files while the caller runs the deck and records its provenance.

    Check that recorded deck hash before replacing an accepted bundle. A deck
    abort has no verdict to pin, so publish its partial files on the error path.
    """
    fields: dict[str, Any] = {}
    if directory is None:
        yield None, fields
        assert_deck_hash(fields, expected_hash, DrcError)
        return

    target = Path(directory)
    try:
        with hold_deck_artifacts_dir(directory):
            target.mkdir(parents=True, exist_ok=True)
            for name in (STDOUT, STDERR, REPORT):
                if (target / name).is_dir():
                    raise DrcError(f"deck artifact '{target / name}' is a directory")
            with tempfile.TemporaryDirectory(dir=target) as temporary:
                stage = Path(temporary)
                try:
                    yield stage, fields
                except DrcError:
                    _publish(stage, target, Path(report_path))
                    raise
                assert_deck_hash(fields, expected_hash, DrcError)
                if publish_on_success:
                    files = _publish(stage, target, Path(report_path))
                    fields["deck_artifacts"] = {"dir": directory, "files": files}
    except OSError as exc:
        raise DrcError(
            f"could not retain deck artifacts in '{directory}': {exc}"
        ) from exc
