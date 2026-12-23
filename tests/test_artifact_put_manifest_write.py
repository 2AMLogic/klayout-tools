"""``klt artifact put --manifest``: a manifest that cannot be written is the
``put`` error envelope, not an ``OSError`` traceback (issue #10432).

``put`` stores every file first and merges the manifest last, so a manifest
whose directory refused the write used to leave the objects stored and end
the run with a ``PermissionError`` traceback: exit ``1``, but an empty stdout
and, for a JSON caller, no envelope to parse. ``artifact_objects.add_entries``
now reports either write failure -- creating the temporary file beside the
manifest, or replacing the manifest with it -- as ``ArtifactError`` code
``write_failed``, the code ``get --all`` already uses for an output it cannot
write; the manifest is left as it was and the temporary file is removed.

The failures are injected at ``tempfile.mkstemp`` and ``os.replace``, not a
mode-``0555`` directory: a worker whose user can write to such a directory
anyway (root, an ACL, some filesystems) would see these pass or fail by
accident. The broker fixtures come from ``test_artifact_store``, which sits
at its file-size ceiling.
"""

from __future__ import annotations

import errno
import json
import os
import tempfile
from pathlib import Path
from typing import Any

import pytest

from test_artifact_store import REPO, _key, _run, _sha
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak
from test_artifact_store import report as report


def _committed_manifest(tmp_path: Path) -> Path:
    """A valid manifest in a directory of its own, which a failed ``put``
    must leave byte for byte."""
    directory = tmp_path / "manifests"
    directory.mkdir()
    manifest = directory / "m.json"
    manifest.write_text('{"schema_version": 1, "entries": []}\n')
    return manifest


def _refuse_temporary_file(
    monkeypatch: pytest.MonkeyPatch, directory: Path
) -> list[str]:
    """Make every temporary file asked for in ``directory`` fail to be
    created; the directories refused so far."""
    real = tempfile.mkstemp
    refused: list[str] = []

    def mkstemp(*args: Any, dir: str | None = None, **kwargs: Any) -> tuple[int, str]:
        if dir is not None and os.path.abspath(dir) == str(directory):
            refused.append(dir)
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(*args, dir=dir, **kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", mkstemp)
    return refused


def _refuse_replace(
    monkeypatch: pytest.MonkeyPatch, manifest: Path
) -> list[tuple[Path, bool]]:
    """Make every move of a file over ``manifest`` fail; each ``(temporary
    file, whether it existed when the move was refused)``."""
    real = os.replace
    refused: list[tuple[Path, bool]] = []

    def replace(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if os.fspath(dst) == str(manifest):
            refused.append((Path(src), os.path.exists(src)))
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    return refused


def _put(path: Path, manifest: Path, capsys, fmt: str) -> tuple[int, str, str]:
    return _run(
        [
            "artifact",
            "put",
            str(path),
            "--manifest",
            str(manifest),
            "--repo",
            REPO,
            "--format",
            fmt,
        ],
        capsys,
    )


def _assert_write_failed(err: str, fmt: str, manifest: Path) -> None:
    """stderr is the one ``write_failed`` diagnostic: in JSON the error
    envelope, in text one ``klt artifact put:`` line. Both name the manifest
    as it was given on the command line, and the OS reason."""
    if fmt == "json":
        envelope = json.loads(err)
        assert set(envelope) == {"schema_version", "error"}
        assert envelope["schema_version"] == 1
        error = envelope["error"]
        assert error["command"] == "artifact put"
        assert error["code"] == "write_failed"
        message = error["message"]
    else:
        (line,) = err.splitlines()
        assert line.startswith("klt artifact put: ")
        message = line.removeprefix("klt artifact put: ")
    assert str(manifest) in message
    assert "Permission denied" in message


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_a_manifest_directory_refusing_the_temporary_file_is_write_failed(
    broker, report, tmp_path, capsys, monkeypatch, fmt
):
    """The temporary file cannot be created: nothing is written beside the
    manifest, which is left as it was."""
    manifest = _committed_manifest(tmp_path)
    original = manifest.read_bytes()
    refused = _refuse_temporary_file(monkeypatch, manifest.parent)

    code, out, err = _put(report, manifest, capsys, fmt)

    assert code == 1 and out == ""
    assert refused  # the write was attempted, and refused
    assert manifest.read_bytes() == original
    assert os.listdir(manifest.parent) == ["m.json"]
    _assert_write_failed(err, fmt, manifest)


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_a_manifest_that_cannot_be_replaced_is_write_failed(
    broker, report, tmp_path, capsys, monkeypatch, fmt
):
    """The temporary file exists and holds the merged manifest when the move
    over the manifest is refused: it is removed, and the manifest is left as
    it was."""
    manifest = _committed_manifest(tmp_path)
    original = manifest.read_bytes()
    refused = _refuse_replace(monkeypatch, manifest)

    code, out, err = _put(report, manifest, capsys, fmt)

    assert code == 1 and out == ""
    [(tmp, existed)] = refused
    assert existed and tmp.parent == manifest.parent
    assert tmp.name.startswith(".manifest-") and tmp.name.endswith(".tmp")
    assert not tmp.exists()
    assert manifest.read_bytes() == original
    assert os.listdir(manifest.parent) == ["m.json"]
    _assert_write_failed(err, fmt, manifest)


def test_an_os_error_without_an_errno_still_names_its_reason(
    broker, report, tmp_path, capsys, monkeypatch
):
    """An ``OSError`` built from a bare message has no ``strerror``: the
    diagnostic carries that message, not ``None``."""
    manifest = _committed_manifest(tmp_path)

    def replace(*args: Any, **kwargs: Any) -> None:
        raise OSError("volume went away")

    monkeypatch.setattr(os, "replace", replace)

    code, out, err = _put(report, manifest, capsys, "text")

    assert code == 1 and out == ""
    assert err == (
        f"klt artifact put: cannot write manifest {manifest}: volume went away\n"
    )


def test_the_files_are_stored_before_the_manifest_write_is_attempted(
    broker, report, tmp_path, capsys
):
    """The files are stored first, so a manifest that cannot be written
    leaves them in the store: once it can be, the same ``put`` records them
    without sending them again."""
    manifest = _committed_manifest(tmp_path)
    with pytest.MonkeyPatch.context() as refused_by:
        _refuse_temporary_file(refused_by, manifest.parent)
        code, _, _ = _put(report, manifest, capsys, "json")

    assert code == 1
    assert broker.objects == {
        _key(REPO, _sha(report.read_bytes())): report.read_bytes()
    }
    uploads = sum(1 for method, _, _ in broker.requests if method == "PUT")

    code, out, _ = _put(report, manifest, capsys, "json")

    assert code == 0
    payload = json.loads(out)
    assert [obj["uploaded"] for obj in payload["objects"]] == [False]
    assert json.loads(manifest.read_text())["entries"] == payload["entries"]
    assert sum(1 for method, _, _ in broker.requests if method == "PUT") == uploads
