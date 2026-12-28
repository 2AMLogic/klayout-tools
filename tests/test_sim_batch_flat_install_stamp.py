"""Stamp the worker capture from the PDK tree it resolved, flat installs
included (#10102).

The worker's ``pdk`` block takes its ``store-version-sha256`` stamp from the
same marker its ``install`` evidence reads, so a flat install (``PDK_ROOT`` is
itself the variant tree) stamps, compares and reports like any other layout.
The shared fixtures live in ``test_sim_batch_store_evidence``.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import pdk, pdk_store
from test_sim_batch import _worker_env
from test_sim_batch_store_evidence import (
    _FAMILY,
    _INSTALL,
    _MARKER_CASES,
    _MARKER_IDS,
    _NO_FACTS,
    _STORE_REV,
    _capture_request,
    _captured,
    _marked_tree,
    _observed,
    _stamp,
    _store_stamp,
    _store_tree,
)

_FLAT_VERSION = "1.2.3"
_FLAT_INSTALL = _NO_FACTS | {"version": _FLAT_VERSION}


def _flat_root(parent, version=None):
    """A flat install (issue #10102): ``<parent>/sky130A`` is itself the variant
    tree -- ``libs.tech/``, no ``SOURCES`` -- carrying the marker inside it
    when ``version`` is given."""
    root = parent / "sky130A"
    (root / "libs.tech").mkdir(parents=True)
    if version is not None:
        _marker(root, version)
    return root


def _marker(where, version):
    (where / ".pdk-store.json").write_text(json.dumps({"version": version}))


@pytest.mark.parametrize("layout", ["open_pdks", "descriptor", "asap7"])
def test_worker_reads_the_parent_marker_of_a_matching_flat_root(tmp_path, layout):
    root = _store_tree(tmp_path, relative="gf180mcuD") / "gf180mcuD"
    if layout != "open_pdks":
        (root / "libs.tech").rmdir()
    if layout == "descriptor":
        root = root.rename(root.with_name("checkout"))
        (root / "klt-pdk.json").write_text(
            json.dumps({"schema_version": 1, "variant": "gf180mcuD"})
        )
    if layout == "asap7":
        for marker in ("base/setup/klayout", "base/apr", "libs"):
            (root / marker).mkdir(parents=True)

    client = pdk.find_pdk(variant="gf180mcuD", root=str(root))
    worker = _captured(tmp_path, root)["pdk"]

    assert _observed(client) == _observed(worker) == (_INSTALL, "flat")
    # The flat root is the variant tree: its parent's marker stamps it (#10102).
    assert _stamp(worker) == _store_stamp(_STORE_REV)
    assert pdk_store.read_store_version(str(root)) == _STORE_REV


@pytest.mark.parametrize("beside, inside, expected", _MARKER_CASES, ids=_MARKER_IDS)
def test_worker_stamp_fallback_reads_the_marker_version_as_the_library_does(
    tmp_path, beside, inside, expected
):
    """Without ``SOURCES`` the worker's stamp is the client library's own
    ``store_pdk_stamp`` of the same tree: one marker selection, one version
    (#10102)."""
    root = _marked_tree(tmp_path, beside, inside)
    (root / _FAMILY / "SOURCES").unlink()

    client = pdk_store.client_pdk_stamp("gf180mcuD", str(root))
    worker = _captured(tmp_path, root)["pdk"]

    version = (expected or {}).get("version")
    if version is None:
        assert client is None
        assert _stamp(worker) == (None, None, None)
        return
    assert (client["stamp_scheme"], client["stamp_sha256"]) == _store_stamp(version)[:2]
    assert _stamp(worker) == _store_stamp(version)


@pytest.mark.parametrize(
    "where",
    ["inside", "parent", "dangling-child"],
    ids=["inside", "parent", "dangling-child"],
)
def test_flat_install_stamp_reads_the_marker_the_install_evidence_reads(
    tmp_path, where
):
    """A flat root is its own variant tree, so ``$PDK_ROOT/<variant>`` is a
    phantom: the stamp comes from the resolved root's own marker, inside it or
    beside it, whatever sits at the phantom join (#10102)."""
    root = _flat_root(tmp_path, None if where == "parent" else _FLAT_VERSION)
    if where != "inside":
        _marker(tmp_path, _FLAT_VERSION)
    if where == "dangling-child":
        (root / "sky130A").symlink_to(tmp_path / "gone" / "sky130A")

    worker = _captured(tmp_path, root, variant="sky130A")["pdk"]

    assert _observed(worker) == (_FLAT_INSTALL, "flat")
    assert _stamp(worker) == _store_stamp(_FLAT_VERSION)


def test_pinned_flat_root_stamps_without_pdk_root(tmp_path):
    """``models.pdk_root`` alone names the tree: with no ``$PDK_ROOT`` there is
    no ``SOURCES`` probe, and the stamp still comes from the resolved root."""
    root = _flat_root(tmp_path / "pinned", _FLAT_VERSION)
    worker = _capture_request(
        tmp_path, {"HOME": str(tmp_path)}, {"pdk": "sky130A", "pdk_root": str(root)}
    )["pdk"]

    assert worker["root"] is None
    assert _observed(worker) == (_FLAT_INSTALL, "flat")
    assert _stamp(worker) == _store_stamp(_FLAT_VERSION)


def test_unusable_nearer_marker_cannot_stamp_from_the_parent(tmp_path):
    """A malformed marker inside the tree shadows a usable one beside it, for
    the stamp exactly as for the install evidence."""
    root = _flat_root(tmp_path)
    (root / ".pdk-store.json").write_text("{not json", encoding="utf-8")
    _marker(tmp_path, _FLAT_VERSION)

    worker = _captured(tmp_path, root, variant="sky130A")["pdk"]

    assert _observed(worker) == (None, "flat")
    assert _stamp(worker) == (None, None, None)
    assert pdk_store.read_store_version(str(root)) is None
    assert pdk_store.read_store_install(str(root)) is None


def test_store_stamp_hashes_the_full_trimmed_version_before_display_bounds(
    tmp_path,
):
    """``stamp_text`` and ``install.version`` are display-bounded; the digest
    is of the whole trimmed version, so a long version still compares."""
    version = "v" + "0" * 2000
    root = _flat_root(tmp_path)
    (root / ".pdk-store.json").write_text(
        json.dumps({"version": " \t" + version + "\n"})
    )

    worker = _captured(tmp_path, root, variant="sky130A")["pdk"]

    assert worker["install"]["version"] == version[:300]
    assert worker["stamp_text"] == ("store:" + version)[:1000]
    assert (worker["stamp_scheme"], worker["stamp_sha256"]) == _store_stamp(version)[:2]
    assert (
        worker["stamp_sha256"]
        == pdk_store.store_pdk_stamp("sky130A", str(root))["stamp_sha256"]
    )


@pytest.mark.parametrize(
    "client_version, status", [("1.2.3", "match"), ("1.2.4", "mismatch")]
)
def test_flat_install_stamp_compares_with_the_client_store_stamp(
    tmp_path, monkeypatch, client_version, status
):
    """Through a collected report: a flat worker install's stamp now reaches
    ``match``/``mismatch`` against the client's store stamp instead of
    ``worker_stamp_unavailable``."""
    worker = _captured(
        tmp_path / "worker",
        _flat_root(tmp_path / "worker", _FLAT_VERSION),
        variant="sky130A",
    )
    monkeypatch.setenv("PDK_ROOT", str(_flat_root(tmp_path / "client", client_version)))
    files = {"worker_environment.json": json.dumps(worker)}

    env = _worker_env(
        tmp_path,
        monkeypatch,
        files,
        {"netlist": "body.spice", "models": {"pdk": "sky130A"}},
    )["worker_environment"]

    assert _stamp(env["pdk"]) == _store_stamp(_FLAT_VERSION)
    assert env["pdk_stamp_comparison"]["status"] == status
