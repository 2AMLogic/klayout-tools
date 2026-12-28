"""File names as Yosys script tokens (issue #10258): ``klayout_tools._yosys_script``.

Yosys splits a script line on whitespace, ends a command at ``;`` and
starts a comment at ``#``; its frontends strip a file name's double quotes,
but expand the name as a shell pattern first, and ``equiv_make`` opens its
option files with the quotes still on.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools._yosys_script import (
    require_literal_path,
    yosys_path_needs_quoting,
    yosys_path_token,
)


class _Refused(Exception):
    pass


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
    "pattern",
    ["PDK[1]/cells.lib", "PDK?/cells.lib", "a*.v", "a[.]v", "a[[:digit:]].v"],
)
def test_pattern_paths_are_refused_regardless_of_directory_contents(pattern):
    path = f"/pdk/{pattern}"

    with pytest.raises(_Refused, match="Yosys filename pattern character") as refused:
        require_literal_path(path, "request.gate.liberty", _Refused)

    assert path in str(refused.value)


def test_path_with_undecodable_filesystem_bytes_is_refused():
    with pytest.raises(_Refused, match="cannot be written to a UTF-8 script"):
        require_literal_path("/pdk/\udcb5.lib", "field", _Refused)
