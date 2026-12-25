"""``klt artifact put --manifest``: what a merge does to the entries the
manifest already holds (issue #10416).

A resumed run puts the files of the earlier run again, beside the new ones,
from a later commit. By default an entry with the ``sha256`` and ``name`` of a
stored one replaces it, so its ``producer`` is re-stamped with the resuming
run's and a manifest kept append-only in git shows every old pin as modified.
``--keep-existing-producer`` leaves such an entry exactly as it is, and either
way the run reports how many entries it appended and how many it re-stamped.

The scenario is the issue's: ``old.txt`` stored by producer ``A``, then
``old.txt``, ``new.txt`` and ``alias.txt`` (the bytes of ``old.txt`` under a
new name) put by producer ``B``.

The broker fixtures come from ``test_artifact_store`` (a top-level module:
``tests/`` has no ``__init__.py``), which sits at its file-size ceiling and
so cannot take these cases itself.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from test_artifact_store import REPO, _run, _sha

# Fixtures pytest must find in *this* module's namespace: `broker` is requested
# by name below, `no_url_leak` is autouse (the secret-leak guard every
# artifact test runs under).
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak

OLD = b"old bytes\n"
NEW = b"new bytes\n"
PRODUCER_A = {"version": "1.0", "commit": "a" * 40}
PRODUCER_B = {"version": "2.0", "commit": "b" * 40}
KEEP = "--keep-existing-producer"


def _put(
    manifest: Path | None,
    capsys,
    files: list[Path],
    producer: dict[str, str],
    *extra: str,
    fmt: str = "json",
) -> tuple[int, str, str]:
    """A ``put`` of ``files`` by ``producer``: ``(exit, stdout, stderr)``."""
    return _run(
        [
            "artifact",
            "put",
            *map(str, files),
            *(["--manifest", str(manifest)] if manifest else []),
            "--repo",
            REPO,
            "--name-prefix",
            "run-1",
            "--name-root",
            str(files[0].parent),
            "--producer-version",
            producer["version"],
            "--commit",
            producer["commit"],
            "--format",
            fmt,
            *extra,
        ],
        capsys,
    )


def _entries(manifest: Path) -> list[dict]:
    return json.loads(manifest.read_text())["entries"]


def _stamp(entry: dict) -> dict[str, str]:
    """The two ``producer`` fields a later run stamps differently."""
    return {key: entry["producer"][key] for key in ("version", "commit")}


@pytest.fixture
def resumed(broker, tmp_path, capsys) -> tuple[Path, list[Path], dict]:
    """The manifest after producer ``A`` stored ``old.txt``, the three files a
    resume puts, and the entry ``A`` wrote."""
    staged = tmp_path / "staged"
    staged.mkdir()
    old, new, alias = (staged / name for name in ("old.txt", "new.txt", "alias.txt"))
    old.write_bytes(OLD)
    manifest = tmp_path / "artifacts.manifest.json"
    assert _put(manifest, capsys, [old], PRODUCER_A)[0] == 0
    (original,) = _entries(manifest)
    assert _stamp(original) == PRODUCER_A
    new.write_bytes(NEW)
    alias.write_bytes(OLD)
    return manifest, [old, new, alias], original


def test_keep_existing_producer_leaves_the_stored_entry_and_appends_the_rest(
    resumed, capsys
):
    manifest, files, original = resumed

    code, out, _ = _put(manifest, capsys, files, PRODUCER_B, KEEP)

    assert code == 0
    payload = json.loads(out)
    written = _entries(manifest)
    assert written[0] == original  # every field, and still first
    assert [entry["name"] for entry in written] == [
        "run-1/old.txt",
        "run-1/new.txt",
        "run-1/alias.txt",
    ]
    assert [_stamp(entry) for entry in written[1:]] == [PRODUCER_B, PRODUCER_B]
    # The alias is the old bytes under a new name: the broker holds the
    # object already, and the manifest still gains an entry for it.
    assert written[2]["sha256"] == original["sha256"] == _sha(OLD)
    assert [obj["uploaded"] for obj in payload["objects"]] == [False, True, False]
    assert payload["entries"] == written
    assert payload["merge"] == {"appended": 2, "restamped": 0}

    before = manifest.read_bytes()
    code, out, _ = _put(manifest, capsys, files, PRODUCER_B, KEEP)

    assert code == 0
    assert manifest.read_bytes() == before
    assert json.loads(out)["merge"] == {"appended": 0, "restamped": 0}


def test_default_merge_restamps_the_stored_entry_in_place(resumed, capsys):
    manifest, files, original = resumed

    code, out, _ = _put(manifest, capsys, files, PRODUCER_B)

    assert code == 0
    payload = json.loads(out)
    written = _entries(manifest)
    assert _stamp(written[0]) == PRODUCER_B
    assert written[0] == {
        **original,
        "producer": {**original["producer"], **PRODUCER_B},
    }  # only the stamp moved, and the entry is still first
    assert len(written) == 3
    assert [obj["uploaded"] for obj in payload["objects"]] == [False, True, False]
    assert payload["entries"] == written
    assert payload["merge"] == {"appended": 2, "restamped": 1}

    before = manifest.read_bytes()
    code, out, _ = _put(manifest, capsys, files, PRODUCER_B)

    assert code == 0
    assert manifest.read_bytes() == before
    assert json.loads(out)["merge"] == {"appended": 0, "restamped": 0}


@pytest.mark.parametrize(("flags", "restamped"), [((KEEP,), 0), ((), 1)])
def test_text_output_counts_the_merge_and_keeps_each_upload_status(
    resumed, capsys, flags, restamped
):
    manifest, files, _ = resumed

    code, out, _ = _put(manifest, capsys, files, PRODUCER_B, *flags, fmt="text")

    assert code == 0
    lines = out.splitlines()
    assert [line.split()[0] for line in lines[:3]] == ["present", "stored", "present"]
    assert [line.split()[-1] for line in lines[:3]] == [
        "run-1/old.txt",
        "run-1/new.txt",
        "run-1/alias.txt",
    ]
    assert lines[3:] == [f"manifest: {manifest} (2 appended, {restamped} re-stamped)"]


def test_a_kept_entry_is_verbatim_not_only_its_producer(resumed, capsys):
    """The flag keeps the stored entry object, so a field the resuming run
    would have set differently stays as committed too."""
    manifest, files, original = resumed
    assert original["media_type"] == "text/plain"

    code, out, _ = _put(
        manifest, capsys, files[:1], PRODUCER_B, KEEP, "--media-type", "text/x-log"
    )

    assert code == 0
    assert _entries(manifest) == [original]
    payload = json.loads(out)
    assert payload["entries"] == [original]
    assert payload["merge"] == {"appended": 0, "restamped": 0}


def test_a_put_without_a_manifest_reports_no_merge(resumed, capsys):
    manifest, files, _ = resumed
    before = manifest.read_bytes()

    code, out, _ = _put(None, capsys, files, PRODUCER_B)

    assert code == 0
    payload = json.loads(out)
    assert payload["manifest"] is None
    assert payload["merge"] is None
    assert [_stamp(entry) for entry in payload["entries"]] == [PRODUCER_B] * 3
    assert manifest.read_bytes() == before

    code, out, _ = _put(None, capsys, files, PRODUCER_B, fmt="text")

    assert code == 0
    assert not any(line.startswith("manifest:") for line in out.splitlines())


def test_keep_existing_producer_without_a_manifest_is_a_usage_error(
    resumed, broker, capsys
):
    _, files, _ = resumed
    asked = len(broker.requests)

    code, _, err = _put(None, capsys, files, PRODUCER_B, KEEP)

    assert code == 2
    assert "--keep-existing-producer applies to --manifest only" in err
    assert len(broker.requests) == asked  # refused before the broker is asked
