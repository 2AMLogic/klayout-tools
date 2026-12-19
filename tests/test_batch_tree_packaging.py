"""The two packaging steps ``_batch_tree`` took over from the batch verbs
(issue #8550): the input-tree size cap -- ``measure_tree_within_cap``, which
``klt netlist``, ``klt extract`` and ``klt drc`` each used to check in a
copy of their own -- and the ``request.json``-backed tarball
(``write_request_tarball``, which ``klt extract`` and ``klt drc`` each used
to build inline). The check and the bytes are shared; the message is each
verb's, since it is the JSON contract (``docs/json-contract.md``), so every
verb's wording is pinned verbatim. Lives beside ``test_batch_tree.py`` and
shares its ``repo`` fixture, so that file stays under the 500-line ratchet.
"""

from __future__ import annotations

import tarfile
from functools import partial

import pytest

from klayout_tools import _batch_tree
from klayout_tools import drc_batch as db
from klayout_tools import extract_batch as eb
from klayout_tools import netlist_batch as nb
from test_batch_tree import repo as repo


class _CodedBoom(Exception):
    """A caller's error class taking the shared ``code`` keyword, as
    ``DrcBatchError`` / ``ExtractError`` / ``NetlistError`` do."""

    def __init__(self, message: str = "", code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


#: The ``repo`` fixture's tracked, present files: ``design/a.sch`` (4 bytes)
#: and ``README.md`` (1 byte); ``design/b.sym`` is deleted, ``design/sub`` a
#: gitlink, ``design/scratch`` untracked.
SELECTED = ["design/a.sch", "README.md", "design/b.sym", "design/sub"]


def test_measure_tree_within_cap_is_measure_tree_up_to_the_cap(repo):
    root = str(repo.resolve())
    tree = _batch_tree.measure_tree_within_cap(
        root, SELECTED, err_cls=_CodedBoom, max_bytes=5
    )
    assert tree == _batch_tree.measure_tree(root, SELECTED)
    assert tree == _batch_tree.TrackedTree(
        root=root, files=("README.md", "design/a.sch"), total_bytes=5
    )


def test_measure_tree_within_cap_refuses_above_the_cap_as_the_caller(repo):
    root = str(repo.resolve())
    with pytest.raises(_CodedBoom) as err:
        _batch_tree.measure_tree_within_cap(
            root, SELECTED, err_cls=_CodedBoom, max_bytes=4
        )
    assert err.value.code == _batch_tree.BATCH_INPUT_TOO_LARGE_CODE
    assert str(err.value) == (
        f"--backend batch input tree under {root} is 5 bytes uncompressed across 2 "
        "git-tracked files, above the 4-byte cap; pass a narrower --batch-root, or "
        "select the needed files with --batch-include <glob> / --batch-exclude <glob>"
    )


def test_measure_tree_within_cap_defaults_to_the_shared_cap(repo, monkeypatch):
    root = str(repo.resolve())
    within = _batch_tree.measure_tree_within_cap(root, SELECTED, err_cls=_CodedBoom)
    assert within.total_bytes == 5
    monkeypatch.setattr(_batch_tree, "MAX_BATCH_TREE_BYTES", 4)
    with pytest.raises(_CodedBoom, match="above the 4-byte cap"):
        _batch_tree.measure_tree_within_cap(root, SELECTED, err_cls=_CodedBoom)


def test_each_verb_keeps_its_own_too_large_words_on_the_shared_check(repo):
    """``klt drc`` and ``klt extract`` share one wording; ``klt netlist``
    adds its ``--batch-root`` example and names its own files."""
    root = str(repo.resolve())
    prefix = (
        f"--backend batch input tree under {root} is 5 bytes uncompressed across 2 "
        "git-tracked files, above the 0-byte cap; pass a narrower --batch-root"
    )
    suffix = " with --batch-include <glob> / --batch-exclude <glob>"
    package = partial(
        eb.package, {"file": "README.md"}, root, batch_root=None, include=(), exclude=()
    )
    with pytest.raises(db.DrcBatchError) as drc_err:
        db.package(
            {"file": "README.md"},
            root,
            batch_root=None,
            include=(),
            exclude=(),
            max_bytes=0,
        )
    with pytest.raises(eb.ExtractError) as extract_err:
        package(max_bytes=0)
    with pytest.raises(nb.NetlistError) as netlist_err:
        nb.package_tree(
            str(repo / "design" / "a.sch"),
            rcfile=None,
            pdk="sky130A",
            batch_root=None,
            max_bytes=0,
        )
    for err in (drc_err, extract_err, netlist_err):
        assert err.value.code == _batch_tree.BATCH_INPUT_TOO_LARGE_CODE
        assert str(err.value).startswith(prefix)
        assert str(err.value).endswith(suffix)
    for err in (drc_err, extract_err):
        assert str(err.value) == prefix + ", or select the needed files" + suffix
    assert str(netlist_err.value) == (
        prefix + " (e.g. the directory holding the schematics, symbols and xschemrc), "
        "or select just the files the schematic needs" + suffix
    )


def test_write_request_tarball_adds_the_sorted_indented_request_member(repo, tmp_path):
    root = str(repo.resolve())
    tree = _batch_tree.measure_tree(root, ["design/a.sch", "README.md"])
    path = tmp_path / "tree.tar.gz"
    request = {"schema": "klt.drc.request/1", "file": "README.md", "pdk": "sky130A"}
    _batch_tree.write_request_tarball(tree, request, str(path))
    with tarfile.open(path) as archive:
        assert archive.getnames() == ["README.md", "design/a.sch", "request.json"]
        body = archive.extractfile("request.json")
        assert body is not None
        assert body.read() == (
            b'{\n  "file": "README.md",\n  "pdk": "sky130A",\n'
            b'  "schema": "klt.drc.request/1"\n}'
        )
        assert archive.getmember("request.json").mode == 0o644


def test_write_request_tarball_names_the_member_as_the_caller_asked(repo, tmp_path):
    root = str(repo.resolve())
    tree = _batch_tree.measure_tree(root, ["README.md"])
    path = tmp_path / "tree.tar.gz"
    _batch_tree.write_request_tarball(tree, {}, str(path), filename="drc.json")
    with tarfile.open(path) as archive:
        assert archive.getnames() == ["README.md", "drc.json"]
        body = archive.extractfile("drc.json")
        assert body is not None
        assert body.read() == b"{}"


def test_drc_and_extract_tarballs_are_what_the_helper_writes(repo, tmp_path):
    root = str(repo.resolve())
    tree = _batch_tree.measure_tree(root, ["design/a.sch", "README.md"])
    request = {"file": "README.md", "pdk": "sky130A", "progress": True}
    builds = {
        "drc": db.build_tarball,
        "extract": eb.build_tarball,
        "helper": _batch_tree.write_request_tarball,
    }
    members: dict[str, list[tuple[str, bytes]]] = {}
    for label, build in builds.items():
        path = tmp_path / f"{label}.tar.gz"
        build(tree, request, str(path))
        with tarfile.open(path) as archive:
            members[label] = [
                (member.name, archive.extractfile(member).read())
                for member in archive.getmembers()
                if member.isfile()
            ]
    assert members["drc"] == members["extract"] == members["helper"]
    assert [name for name, _ in members["helper"]] == [
        "README.md",
        "design/a.sch",
        "request.json",
    ]
