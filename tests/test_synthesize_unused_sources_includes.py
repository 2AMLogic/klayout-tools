"""A named source another one reads through `` `include `` is never called
unused (issue #10945).

`hierarchy` can remove every module a file defines while its macros still
reach the elaboration through the preprocessor. The diagnostic in
`synthesize_unused_sources` therefore follows the include graph of the other
named sources before claiming anything; this module covers that guard.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from test_synthesize import _GCD_RTL
from test_synthesize_unused_sources import (
    _PAD,
    _frontend,
    _hierarchy,
    _listed,
    _log,
    _run,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture
def repo_path(tmp_path: Path) -> Path:
    """`tests/test_synthesize.py`'s own `tmp_path` override (which seeds a
    `.git` marker, issue #1844) is module-local; this reproduces it, so path
    fields report `scope: "repo"` and the script carries relative paths."""
    (tmp_path / ".git").mkdir()
    return tmp_path


@pytest.mark.parametrize(
    ("files", "listed"),
    [
        pytest.param({"pad.v": _PAD}, True, id="nothing-includes-it"),
        pytest.param(
            {"pad.v": _PAD, "gcd.v": _GCD_RTL + '`include "pad.v"\n'},
            False,
            id="directly",
        ),
        pytest.param(
            {
                "pad.v": _PAD,
                "gcd.v": _GCD_RTL + '`include "hdr.vh"\n',
                "hdr.vh": '`include "pad.v"\n',
            },
            False,
            id="through-an-unnamed-header",
        ),
        pytest.param(
            {"pad.v": _PAD, "gcd.v": _GCD_RTL + "`include <pad.v>\n"},
            False,
            id="angle-form",
        ),
        pytest.param(
            {"pad.v": _PAD, "gcd.v": _GCD_RTL + '`include "./pad.v"\n'},
            False,
            id="another-spelling-of-the-path",
        ),
        pytest.param(
            {
                "pad.v": _PAD,
                "gcd.v": _GCD_RTL + '`ifdef SIM\n`include "missing.vh"\n`endif\n',
            },
            True,
            id="an-include-that-resolves-nowhere-is-a-dead-branch",
        ),
        pytest.param(
            {"pad.v": _PAD, "gcd.v": _GCD_RTL + "`include `CONFIG_HEADER\n"},
            False,
            id="a-name-built-from-a-macro-cannot-be-followed",
        ),
    ],
)
def test_a_source_another_one_includes_is_not_claimed(
    repo_path, monkeypatch, files, listed
):
    """Only a file no other source reads can be called unused: one that is
    `` `include ``d may feed the elaboration through the preprocessor while
    every module of its own is removed. An include whose target cannot be
    read as a literal file name hides the whole graph, so nothing is claimed."""
    log = _log(_frontend(1, "pad.v", "pad"), _hierarchy(4, "gcd", removed=["pad"]))

    report = _run(repo_path, monkeypatch, ["pad.v", "gcd.v"], log, files)

    assert _listed(report) == (["pad.v"] if listed else [])


def test_an_include_from_another_unused_source_changes_nothing(repo_path, monkeypatch):
    log = _log(
        _frontend(1, "pad.v", "pad"),
        _frontend(2, "gcd.v", "gcd"),
        _frontend(3, "extra.v", "extra"),
        _hierarchy(5, "gcd", removed=["pad", "extra"]),
    )

    report = _run(
        repo_path,
        monkeypatch,
        ["pad.v", "gcd.v", "extra.v"],
        log,
        {"pad.v": '`include "extra.v"\n' + _PAD},
    )

    assert _listed(report) == ["pad.v", "extra.v"]
