"""``klt artifact put --name-prefix``: many files, chosen names, one process
(issue #9047), the writer-side twin of ``get --all`` (#9017).

``--name`` names one file, so a manifest whose entries must be named
``<collection>/<id>/corners/<name>.log`` took one ``put`` -- one interpreter
start -- per object. ``--name-prefix PREFIX`` stores every file in one run,
each named ``PREFIX/<path relative to --name-root>``, and refuses, as a usage
error (exit ``2``) and before the broker is asked anything, a file outside the
root, two files that would share a name, or a flag combination that names a
file two ways.

The broker fixtures come from ``test_artifact_store`` (a top-level module:
``tests/`` has no ``__init__.py``), which sits at its file-size ceiling and
so cannot take these cases itself.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import artifact_objects as store
from test_artifact_store import REPO, _key, _run, _sha

# Fixtures pytest must find in *this* module's namespace: `broker` is requested
# by name below, `no_url_leak` is autouse (the secret-leak guard every
# artifact test runs under).
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak

RUN = "coll/run-1"
FILES = {
    "corners/typ.log": b"typ: pass\n",
    "corners/ss.log": b"ss: pass\n",
    "summary.json": b'{"worst": -86.4}\n',
}


def _stage(root: Path, files: dict[str, bytes] = FILES) -> dict[str, Path]:
    """Write ``files`` under ``root`` (created if absent); their paths."""
    root.mkdir(parents=True, exist_ok=True)
    paths = {name: root / name for name in files}
    for name, path in paths.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(files[name])
    return paths


def _put(manifest: Path, capsys, *argv: str, fmt: str = "json") -> tuple[int, str, str]:
    """A ``put`` of ``argv`` into ``manifest``: ``(exit, stdout, stderr)``."""
    return _run(
        [
            "artifact",
            "put",
            *argv,
            "--manifest",
            str(manifest),
            "--repo",
            REPO,
            "--commit",
            "c0ffee",
            "--format",
            fmt,
        ],
        capsys,
    )


def _names(payload: dict) -> list[str | None]:
    return [entry["name"] for entry in payload["entries"]]


def _error(err: str) -> dict:
    return json.loads(err)["error"]


def test_name_prefix_stores_every_file_in_one_run_under_its_relative_path(
    broker, tmp_path, capsys, monkeypatch
):
    paths = _stage(tmp_path / "staged")
    clients = []
    real_init = store.BrokerClient.__init__

    def counting(self, *args, **kwargs):
        clients.append(self)
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(store.BrokerClient, "__init__", counting)
    manifest = tmp_path / "artifacts.manifest.json"

    code, out, _ = _put(
        manifest,
        capsys,
        *map(str, paths.values()),
        "--name-prefix",
        f"{RUN}/",
        "--name-root",
        str(tmp_path / "staged"),
    )

    assert code == 0
    payload = json.loads(out)
    assert _names(payload) == [f"{RUN}/{name}" for name in FILES]
    assert [(e["sha256"], e["size"]) for e in payload["entries"]] == [
        (_sha(data), len(data)) for data in FILES.values()
    ]
    assert all(store.entry_problems(entry) == [] for entry in payload["entries"])
    assert json.loads(manifest.read_text()) == {
        "schema_version": 1,
        "entries": payload["entries"],
    }
    assert broker.objects == {_key(REPO, _sha(data)): data for data in FILES.values()}
    assert len(clients) == 1  # one process, one broker client, every file
    assert sum(1 for method, _, _ in broker.requests if method == "PUT") == len(FILES)


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [(f"{RUN}/", f"{RUN}/a.log"), (RUN, f"{RUN}/a.log"), ("", "a.log")],
)
def test_the_prefix_and_the_path_are_joined_by_exactly_one_slash(
    broker, tmp_path, capsys, prefix, expected
):
    """A trailing slash on the prefix is optional, and an empty prefix names
    by the relative path alone: never ``PREFIXpath``, never a leading slash."""
    paths = _stage(tmp_path / "staged", {"a.log": b"a\n"})

    code, out, _ = _put(
        tmp_path / "m.json",
        capsys,
        str(paths["a.log"]),
        "--name-prefix",
        prefix,
        "--name-root",
        str(tmp_path / "staged"),
    )

    assert code == 0 and _names(json.loads(out)) == [expected]


def test_the_root_defaults_to_the_current_directory(
    broker, tmp_path, capsys, monkeypatch
):
    """Relative paths resolve against it, so a run staged under the working
    directory names its files by the same paths the caller typed."""
    _stage(tmp_path / "staged", {"a.log": b"a\n", "b/c.log": b"c\n"})
    monkeypatch.chdir(tmp_path)

    code, out, _ = _put(
        tmp_path / "m.json",
        capsys,
        "staged/a.log",
        "staged/b/c.log",
        "--name-prefix",
        "coll/",
    )

    assert code == 0
    assert _names(json.loads(out)) == ["coll/staged/a.log", "coll/staged/b/c.log"]


def test_a_stored_collection_restores_at_the_names_a_consumer_selects(
    broker, tmp_path, capsys
):
    """The writer-side twin of ``get --all``: what ``--name-prefix`` wrote
    comes back at ``DIR/<name>``, and ``get MANIFEST#NAME`` selects one."""
    paths = _stage(tmp_path / "staged")
    manifest = tmp_path / "artifacts.manifest.json"
    assert (
        _put(
            manifest,
            capsys,
            *map(str, paths.values()),
            "--name-prefix",
            f"{RUN}/",
            "--name-root",
            str(tmp_path / "staged"),
        )[0]
        == 0
    )
    restored = tmp_path / "restored"

    code, _, _ = _run(
        [
            "artifact",
            "get",
            str(manifest),
            "--all",
            "-o",
            str(restored),
            "--format",
            "json",
        ],
        capsys,
    )

    assert code == 0
    assert {name: (restored / RUN / name).read_bytes() for name in FILES} == FILES
    one = tmp_path / "one.log"
    code, _, _ = _run(
        ["artifact", "get", f"{manifest}#{RUN}/corners/ss.log", "-o", str(one)], capsys
    )
    assert code == 0 and one.read_bytes() == FILES["corners/ss.log"]


def test_text_output_shows_each_chosen_name(broker, tmp_path, capsys):
    paths = _stage(tmp_path / "staged", {"a.log": b"a\n"})

    code, out, _ = _put(
        tmp_path / "m.json",
        capsys,
        str(paths["a.log"]),
        "--name-prefix",
        f"{RUN}/",
        "--name-root",
        str(tmp_path / "staged"),
        fmt="text",
    )

    assert code == 0
    assert out.splitlines()[0].endswith(f"  {RUN}/a.log")


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_a_file_outside_the_root_is_a_usage_error_that_stores_nothing(
    broker, tmp_path, capsys, fmt
):
    paths = _stage(tmp_path / "staged", {"in.log": b"in\n"})
    outside = tmp_path / "outside.log"
    outside.write_bytes(b"out\n")
    manifest = tmp_path / "m.json"

    code, out, err = _put(
        manifest,
        capsys,
        str(paths["in.log"]),
        str(outside),
        "--name-prefix",
        "p/",
        "--name-root",
        str(tmp_path / "staged"),
        fmt=fmt,
    )

    assert (code, out) == (2, "")
    assert str(outside) in err and str(tmp_path / "staged") in err
    assert err.startswith("klt artifact put:") == (fmt == "text")
    if fmt == "json":
        assert set(_error(err)) == {"command", "message"}  # the shape --name's uses
        assert _error(err)["command"] == "artifact put"
    assert not manifest.exists() and not broker.requests  # refused before anything


def test_two_files_that_would_share_a_name_are_a_usage_error(
    broker, tmp_path, capsys, monkeypatch
):
    """One file spelled two ways on the command line names one entry twice."""
    _stage(tmp_path / "staged", {"a.log": b"a\n"})
    monkeypatch.chdir(tmp_path)
    manifest = tmp_path / "m.json"

    code, out, err = _put(
        manifest,
        capsys,
        "staged/a.log",
        "./staged/a.log",
        "--name-prefix",
        "p/",
        "--name-root",
        "staged",
    )

    assert (code, out) == (2, "")
    assert "'p/a.log'" in err and "staged/a.log" in err and "./staged/a.log" in err
    assert not manifest.exists() and not broker.requests


@pytest.mark.parametrize(
    ("tail", "problem"),
    [
        (("--name-prefix", "p/", "--name", "one.log"), "takes no --name"),
        (("--name-root", "staged"), "--name-root applies to --name-prefix only"),
        (("--name", "one.log"), "--name applies to a single file"),
    ],
)
def test_flags_that_would_name_a_file_two_ways_are_usage_errors(
    broker, tmp_path, capsys, tail, problem
):
    paths = _stage(tmp_path / "staged", {"a.log": b"a\n", "b.log": b"b\n"})
    manifest = tmp_path / "m.json"

    code, out, err = _put(manifest, capsys, *map(str, paths.values()), *tail)

    assert (code, out) == (2, "") and problem in err
    assert not manifest.exists() and not broker.requests


def test_paths_are_resolved_so_a_symlink_is_followed(broker, tmp_path, capsys):
    """A symlinked root names the files under it; a symlink that leads out of
    the root is a file outside it."""
    _stage(tmp_path / "real", {"a.log": b"a\n"})
    (tmp_path / "elsewhere.log").write_bytes(b"x\n")
    (tmp_path / "real" / "escape.log").symlink_to(tmp_path / "elsewhere.log")
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "real", target_is_directory=True)

    code, out, _ = _put(
        tmp_path / "ok.json",
        capsys,
        str(link / "a.log"),
        "--name-prefix",
        "p/",
        "--name-root",
        str(link),
    )
    assert code == 0 and _names(json.loads(out)) == ["p/a.log"]
    code, out, err = _put(
        tmp_path / "no.json",
        capsys,
        str(link / "escape.log"),
        "--name-prefix",
        "p/",
        "--name-root",
        str(link),
    )
    assert (code, out) == (2, "") and "escape.log" in err


def test_without_name_prefix_a_put_names_as_before(broker, tmp_path, capsys):
    """The default name is still the file's own, and ``--name`` still names
    one file: the new flags change nothing until they are given."""
    paths = _stage(tmp_path / "staged", {"a.log": b"a\n"})

    code, out, _ = _put(tmp_path / "one.json", capsys, str(paths["a.log"]))
    assert code == 0 and _names(json.loads(out)) == ["a.log"]  # outside a checkout
    code, out, _ = _put(
        tmp_path / "two.json", capsys, str(paths["a.log"]), "--name", "chosen/log.txt"
    )
    assert code == 0 and _names(json.loads(out)) == ["chosen/log.txt"]
