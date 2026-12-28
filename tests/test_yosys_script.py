"""File names as Yosys script tokens (issue #10258): ``klayout_tools._yosys_script``.

Yosys splits a script line on whitespace, ends a command at ``;`` and
starts a comment at ``#``; its frontends strip a file name's double quotes,
but expand the name as a shell pattern first, and ``equiv_make`` opens its
option files with the quotes still on.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from klayout_tools import _yosys_script
from klayout_tools._yosys_script import (
    require_literal_path,
    yosys_path_needs_quoting,
    yosys_path_token,
)


class _Refused(Exception):
    pass


def _touch(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "path", ["/pdk/sky130A/cells.v", "a/b.v", "a(b)v", "a'b", "a[1]b", "a{b}c", "a!b"]
)
def test_ordinary_path_is_its_own_token(path):
    assert yosys_path_token(path) == path
    assert not yosys_path_needs_quoting(path)


@pytest.mark.parametrize(
    ("path", "token"),
    [
        ("/req dir/gate.v", '"/req dir/gate.v"'),
        ("/req  dir/gate.v", '"/req  dir/gate.v"'),
        ("/req\tdir/gate.v", '"/req\tdir/gate.v"'),
        ("/req;dir/gate.v", '"/req;dir/gate.v"'),
        ("/req#dir/gate.v", '"/req#dir/gate.v"'),
        ("/req dir/x; log y", '"/req dir/x; log y"'),
        ("/pdk/a;b/cells.lib", '"/pdk/a;b/cells.lib"'),
        ("/pdk/a#b/cells.lib", '"/pdk/a#b/cells.lib"'),
    ],
)
def test_path_with_a_token_delimiter_is_double_quoted(path, token):
    assert yosys_path_needs_quoting(path)
    assert yosys_path_token(path) == token


def test_a_path_object_is_rendered_from_its_text():
    assert yosys_path_token(Path("/req dir/gate.v")) == '"/req dir/gate.v"'


def test_refusal_names_the_field_the_path_and_the_character():
    for char, name in (
        ('"', "a double quote"),
        ("\n", "a line feed"),
        ("\r", "a carriage return"),
        ("\\", "a backslash"),
    ):
        path = f"/pdk/a{char}b/cells.lib"
        with pytest.raises(_Refused) as refused:
            require_literal_path(path, "request.gate.liberty", _Refused)
        message = str(refused.value)
        assert message.startswith("request.gate.liberty '/pdk/a")
        assert path in message and name in message
        assert "rename the file or directory" in message


def test_a_plain_path_needs_no_file_to_exist():
    require_literal_path("/no/such/dir/cells.lib", "field", _Refused)


@pytest.mark.parametrize(
    "pattern", ["PDK[1]/cells.lib", "PDK?/cells.lib", "a*.v", "a[.]v"]
)
def test_a_pattern_matching_only_its_own_file_is_read_as_written(tmp_path, pattern):
    _touch(tmp_path / pattern)

    require_literal_path(str(tmp_path / pattern), "field", _Refused)


def test_a_pattern_nothing_matches_keeps_the_written_name(tmp_path):
    # `[!]` matches any one character, so this name does not match itself.
    _touch(tmp_path / "a[!]x.v")

    require_literal_path(str(tmp_path / "a[!]x.v"), "field", _Refused)


@pytest.mark.parametrize(
    ("pattern", "other"),
    [
        ("PDK[1]/cells.lib", "PDK1/cells.lib"),
        ("src[1]/a[0].v", "src1/a0.v"),
        ("PDK[0-9]/cells.lib", "PDK2/cells.lib"),
        ("a[1].v", "a1.v"),
        ("a*.v", "ab.v"),
        ("a?.v", "ab.v"),
        ("[x.]v", ".v"),
    ],
)
def test_a_pattern_matching_another_file_is_refused_naming_it(tmp_path, pattern, other):
    intended = _touch(tmp_path / pattern)
    _touch(tmp_path / other)

    with pytest.raises(_Refused) as refused:
        require_literal_path(str(intended), "request.gate.liberty", _Refused)

    message = str(refused.value)
    assert message.startswith("request.gate.liberty '")
    assert str(intended) in message
    assert f"also matches '{tmp_path / other}'" in message
    assert "rename the file or directory" in message


def test_every_other_match_is_counted(tmp_path):
    intended = _touch(tmp_path / "a*.v")
    _touch(tmp_path / "ab.v")
    _touch(tmp_path / "ac.v")

    with pytest.raises(_Refused, match=r"matches '.*/ab\.v' and 1 more"):
        require_literal_path(str(intended), "field", _Refused)


def test_a_pattern_component_that_also_matches_a_file_selects_nothing_under_it(
    tmp_path,
):
    """``a1`` is a file, so no ``x.v`` can sit under it: Yosys cannot read
    anything from that branch of the pattern."""
    _touch(tmp_path / "a[1]" / "x.v")
    _touch(tmp_path / "a1")

    require_literal_path(str(tmp_path / "a[1]" / "x.v"), "field", _Refused)


def test_a_directory_that_cannot_be_listed_is_refused(tmp_path, monkeypatch):
    _touch(tmp_path / "pdk[1]" / "cells.lib")

    def unlistable(directory):
        raise PermissionError(13, "Permission denied", directory)

    monkeypatch.setattr(_yosys_script.os, "listdir", unlistable)
    with pytest.raises(_Refused, match="cannot be listed") as refused:
        require_literal_path(str(tmp_path / "pdk[1]" / "cells.lib"), "field", _Refused)
    assert "pdk[1]" in str(refused.value)


def test_an_unreadable_component_short_of_the_pattern_is_not_listed(
    tmp_path, monkeypatch
):
    """Only a pattern component's own directory is listed."""
    _touch(tmp_path / "plain" / "a[1].v")
    listed = []
    real_listdir = os.listdir

    def listing(directory):
        listed.append(directory)
        return real_listdir(directory)

    monkeypatch.setattr(_yosys_script.os, "listdir", listing)
    require_literal_path(str(tmp_path / "plain" / "a[1].v"), "field", _Refused)

    assert listed == [str(tmp_path / "plain")]
