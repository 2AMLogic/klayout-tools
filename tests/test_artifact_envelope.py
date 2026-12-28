"""Hashed artifact envelopes (issues #4931, #5784, #11483)."""

from __future__ import annotations

import hashlib
import ntpath
import shutil
from types import SimpleNamespace

import pytest

from klayout_tools import _artifact_envelope
from klayout_tools._artifact_envelope import (
    hashed_output_envelope,
    hashed_path_envelope,
    source_defines_envelope,
)
from klayout_tools.env_provenance_repo import find_checkout_root
from test_sim_relocated_checkout import _repo


def test_sha256_matches_file_bytes(tmp_path):
    f = tmp_path / "a.log"
    f.write_bytes(b"hello\n")
    expected = "sha256:" + hashlib.sha256(b"hello\n").hexdigest()
    assert hashed_path_envelope(str(f))["sha256"] == expected


def test_absent_path_has_null_digest():
    assert hashed_path_envelope(None) == {
        "path": None,
        "scope": "absent",
        "sha256": None,
    }


def test_missing_file_has_null_digest(tmp_path):
    assert hashed_path_envelope(str(tmp_path / "nope"))["sha256"] is None


@pytest.mark.skipif(shutil.which("git") is None, reason="requires git")
@pytest.mark.parametrize(
    ("windows_output", "expected"),
    [
        (r"C:\repo\scratch\out\results.xml", "out/results.xml"),
        (r"C:\repo\out\results.xml", None),
        (r"D:\out\results.xml", None),
        (r"\\server\share\out\results.xml", None),
    ],
)
def test_windows_output_locator_preserves_the_envelope(
    tmp_path, monkeypatch, windows_output, expected
):
    repo = _repo(tmp_path / "repo", gitignore="scratch/\n")
    anchor = repo / "scratch"
    anchor.mkdir()
    out = tmp_path / "results.xml"
    out.write_bytes(b"<testsuites/>\n")
    checkout = find_checkout_root(anchor)
    assert checkout is not None

    # Use Windows path arithmetic even on Linux, while Git and the digest
    # still operate on real files in the host filesystem.
    resolved_paths = {checkout.anchor: r"C:\repo\scratch", str(out): windows_output}
    monkeypatch.setattr(
        _artifact_envelope,
        "os",
        SimpleNamespace(
            path=SimpleNamespace(
                realpath=resolved_paths.__getitem__, relpath=ntpath.relpath
            ),
            curdir=ntpath.curdir,
            pardir=ntpath.pardir,
            sep=ntpath.sep,
        ),
    )

    assert hashed_output_envelope(str(out), checkout=checkout) == {
        "path": None,
        "scope": "external",
        "sha256": "sha256:" + hashlib.sha256(out.read_bytes()).hexdigest(),
        "request_dir_path": expected,
    }


def test_source_defines_mapping_becomes_a_list_of_envelopes(tmp_path):
    """Issue #5784: a path-keyed mapping cannot carry envelopes in its keys,
    and an external source has no path at all -- so the echo is a list, each
    entry pinning its source by `{path, scope, sha256}`."""
    outside = tmp_path / "macro.v"
    outside.write_bytes(b"module m; endmodule\n")
    resolved = {str(outside): {"FUNCTIONAL": None}, "/no/such/file.v": {"K": "1"}}

    echo = source_defines_envelope(resolved)

    assert echo == [
        {
            "source": {
                "path": None,
                "scope": "external",
                "sha256": "sha256:" + hashlib.sha256(outside.read_bytes()).hexdigest(),
            },
            "defines": {"FUNCTIONAL": None},
        },
        {
            "source": {"path": None, "scope": "external", "sha256": None},
            "defines": {"K": "1"},
        },
    ]


def test_source_defines_empty_mapping_echoes_empty_list():
    assert source_defines_envelope({}) == []
