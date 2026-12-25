"""``klt pex`` with two or more ``--top``: a ``-o`` path holding control
characters, as the failed combined write's error shows it (issue #10481).

A multi-top run extracts each top into its own staging file and only then
writes ``-o``, itself, as their concatenation -- so a ``-o`` that cannot be
written fails in ``klt pex``'s own writer, not in ``klt extract``'s, and its
``PexError`` wraps no extraction error to read a path from. That error names
the path it interpolated (``carried``), and the ``--format text`` line shows
each of the path's control characters as an escape, as the single-top line
does (``test_extract_output_path_text_error.py``). The JSON envelope keeps the
message as composed.

The write fails before any simulation, so nothing here needs ngspice.
"""

from __future__ import annotations

import json
import os
import sys

import pytest

from klayout_tools.cli import main
from klayout_tools.pex import PexError
from klayout_tools.pex_multi_top import _concatenate_extractions
from test_pex import _write_gds
from test_pex_multi_top import _make_two_top_resistor_layout, _two_top_request

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="a POSIX file name may hold ESC and newline"
)

#: A file name holding an ANSI colour (C0 ESC) and a newline.
_HOSTILE = "f\x1b[31mRED\nINJ"
#: The same name as the text line shows it.
_SHOWN = "f\\x1b[31mRED\\nINJ"

#: A directory's mode stops no write of root's, so nothing fails to report.
_unprivileged = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root writes through directory permissions",
)


def _at_a_directory(root):
    """``-o`` names a directory: the combined file cannot be opened."""
    (root / _HOSTILE).mkdir()
    return "", "[Errno 21] Is a directory: ", ""


def _through_a_file(root):
    """A component of ``-o`` is a regular file: its parent cannot be made."""
    (root / _HOSTILE).write_text("")
    return "/sub/x.spice", "[Errno 20] Not a directory: ", "/sub"


def _in_an_unwritable_directory(root):
    """``-o``'s directory exists and refuses a new file."""
    (root / _HOSTILE).mkdir()
    (root / _HOSTILE).chmod(0o555)
    return "/x.spice", "[Errno 13] Permission denied: ", "/x.spice"


#: Each way the combined write fails: ``(-o's tail after the hostile name, the
#: OSError's prose, the tail of the path the OSError names)``.
_FAILURES = [
    pytest.param(_at_a_directory, id="at-a-directory"),
    pytest.param(_through_a_file, id="through-a-file"),
    pytest.param(
        _in_an_unwritable_directory, id="unwritable-directory", marks=_unprivileged
    ),
]


@pytest.fixture
def root(tmp_path):
    """Where the hostile name is made, writable again for the cleanup."""
    path = tmp_path / "out"
    path.mkdir()
    yield path
    for entry in path.iterdir():
        if entry.is_dir():
            entry.chmod(0o755)


@pytest.fixture
def bench(tmp_path):
    layout = _write_gds(_make_two_top_resistor_layout(), tmp_path / "two_tops.gds")
    return [
        "pex",
        str(layout),
        str(_two_top_request(tmp_path)),
        "--deck",
        "sky130",
        "--top",
        "RESA",
        "--top",
        "RESB",
        "--outdir",
        str(tmp_path / "artifacts"),
    ]


@pytest.mark.parametrize("failure", _FAILURES)
def test_text_shows_the_combined_netlist_path_escaped_on_one_line(
    failure, bench, root, capsys
):
    """Before the fix the line carried the raw ESC and was split by the raw
    newline. The OSError's own copy of the path is ``repr``-escaped already."""
    tail, prose, named_tail = failure(root)
    shown = f"{root}/{_SHOWN}"

    assert main([*bench, "-o", f"{root}/{_HOSTILE}{tail}"]) == 1

    err = capsys.readouterr().err
    assert err == (
        f"klt pex: cannot write the combined extracted netlist {shown}{tail}: "
        f"{prose}'{shown}{named_tail}'\n"
    )
    assert f"{root}/{_HOSTILE}" not in err


@pytest.mark.parametrize("failure", _FAILURES)
def test_json_keeps_the_combined_netlist_path_verbatim(failure, bench, root, capsys):
    tail, prose, named_tail = failure(root)

    assert main([*bench, "-o", f"{root}/{_HOSTILE}{tail}", "--format", "json"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "schema_version": 1,
        "error": {
            "command": "pex",
            "message": (
                "cannot write the combined extracted netlist "
                f"{root}/{_HOSTILE}{tail}: {prose}'{root}/{_SHOWN}{named_tail}'"
            ),
        },
    }


def test_text_keeps_a_printable_combined_netlist_path_as_spelled(bench, root, capsys):
    """A path with nothing to escape renders exactly the message the JSON
    envelope carries -- the pre-fix spelling."""
    (root / "plain").mkdir()
    args = [*bench, "-o", str(root / "plain")]
    assert main([*args, "--format", "json"]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]

    assert main(args) == 1

    assert capsys.readouterr().err == f"klt pex: {message}\n"


def test_combined_write_error_carries_the_path(root, tmp_path):
    """The library's error names the path it interpolated; its message -- what
    a library caller and the JSON envelope read -- is as before."""
    per_top = tmp_path / "resa.spice"
    per_top.write_text(".SUBCKT RESA RA RB\n.ENDS RESA\n")
    (root / _HOSTILE).mkdir()
    combined = f"{root}/{_HOSTILE}"

    with pytest.raises(PexError) as raised:
        _concatenate_extractions([str(per_top)], ["RESA"], combined)

    assert raised.value.carried == (combined,)
    assert raised.value.code is None
    assert str(raised.value) == (
        f"cannot write the combined extracted netlist {combined}: "
        f"[Errno 21] Is a directory: {combined!r}"
    )


def test_a_pex_error_carries_nothing_unless_told():
    assert PexError("no testbench").carried == ()
    assert PexError("unsupported", code="pex_multi_top_unsupported").carried == ()
