"""``klt extract --spef`` / ``--subcircuit-output`` and ``klt pex
--envelope-out``: a path holding control characters, as the failed write's
error shows it (issue #10533).

The same defect ``test_extract_output_path_text_error`` covers for ``-o``
(issue #10481), on the three other output paths a caller supplies: an ESC in
the path drove the terminal and a newline split the ``--format text`` error
line. Each error now names the path it interpolated, the text renderer shows
the path's control characters as escapes, and the JSON envelope keeps the
message as composed.

``--spef`` and ``--subcircuit-output`` each fail in two places: the parent
directory cannot be created, or the file itself cannot be written.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

from klayout_tools.cli import main
from test_extract import (
    _make_inverter_layout,
    _make_subcircuit_slice_layout,
    _write_gds,
)
from test_extract_output_path_text_error import (
    _HOSTILE,
    _SHOWN,
    _no_control_characters,
    _unprivileged,
)
from test_extract_output_path_text_error import hostile_dir as hostile_dir
from test_extract_output_path_text_error import hostile_file as hostile_file
from test_extract_output_path_text_error import unwritable_dir as unwritable_dir

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="a POSIX file name may hold ESC and newline"
)


def _spef_args(tmp_path: Path, path: str) -> list[str]:
    gds = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    return ["extract", gds, "--parasitics", "--spef", path]


def _subcircuit_args(tmp_path: Path, path: str) -> list[str]:
    gds = _write_gds(_make_subcircuit_slice_layout(), tmp_path / "sub.gds")
    slice_flags = ["--top-cell-pins", "--subcircuit", "STAGE"]
    return ["extract", gds, *slice_flags, "--subcircuit-output", path]


def _envelope_args(tmp_path: Path, path: str) -> list[str]:
    gds = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    outdir = str(tmp_path / "artifacts")
    return ["pex", gds, "--extract-only", "--outdir", outdir, "--envelope-out", path]


class _Site(NamedTuple):
    """One failing write: the command, and its message for a path under the
    directory entry ``parent`` (raw) that the text line shows as ``shown``."""

    args: Callable[[Path, str], list[str]]
    #: The path under ``parent`` the flag is given.
    leaf: str
    #: ``parent`` as the message interpolates it, ``shown`` as Python's own
    #: ``OSError`` text spells it (through ``repr``) whatever the format is.
    message: Callable[[str, str], str]


def _uncreatable(parent: str, shown: str) -> str:
    return (
        f"cannot create output directory {parent}/sub: "
        f"[Errno 20] Not a directory: '{shown}/sub'"
    )


#: ``parent`` is a regular file, so nothing can be created below it.
_UNDER_A_FILE = {
    "spef": _Site(_spef_args, "sub/x.spef", _uncreatable),
    "subcircuit": _Site(_subcircuit_args, "sub/x.spice", _uncreatable),
    "envelope": _Site(
        _envelope_args,
        "sub/env.json",
        lambda parent, shown: (
            f"cannot write --envelope-out '{parent}/sub/env.json': "
            "[Errno 20] Not a directory"
        ),
    ),
}

#: ``parent`` is a directory and ``leaf`` a directory in it, so the parent is
#: there and the write itself fails. KLayout's writer echoes the path raw.
_AT_A_DIRECTORY = {
    "spef": _Site(
        _spef_args,
        "x.spef",
        lambda parent, shown: (
            f"could not write SPEF '{parent}/x.spef': "
            f"[Errno 21] Is a directory: '{shown}/x.spef'"
        ),
    ),
    "subcircuit": _Site(
        _subcircuit_args,
        "x.spice",
        lambda parent, shown: (
            f"could not write sub-circuit netlist '{parent}/x.spice': "
            f"Path exists and is a directory: '{parent}/x.spice' in Netlist.write"
        ),
    ),
}


def _error(site: _Site, parent: Path, format: str, capsys) -> str:
    """The stderr of ``site``'s command given its path under ``parent``. The
    netlist itself goes to a printable path, so only the flag's write fails."""
    args = site.args(parent.parent, f"{parent}/{site.leaf}")
    args += ["--deck", "sky130", "-o", str(parent.parent / "out.spice")]
    assert main([*args, "--format", format]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err


def _json_message(site: _Site, parent: Path, capsys) -> str:
    return json.loads(_error(site, parent, "json", capsys))["error"]["message"]


def _verb(site: _Site) -> str:
    return "pex" if site.args is _envelope_args else "extract"


def _assert_escaped_in_text_verbatim_in_json(site: _Site, parent: Path, capsys):
    raw, shown = f"{parent.parent}/{_HOSTILE}", f"{parent.parent}/{_SHOWN}"

    text = _error(site, parent, "text", capsys)

    assert text == f"klt {_verb(site)}: {site.message(shown, shown)}\n"
    assert _no_control_characters(text)
    assert _json_message(site, parent, capsys) == site.message(raw, shown)


@pytest.mark.parametrize("flag", sorted(_UNDER_A_FILE))
def test_a_path_under_a_regular_file_is_escaped_in_the_text_error(
    flag, hostile_file, capsys
):
    """The issue's reproducer. Before the fix the text line carried the raw
    ESC and was split by the raw newline."""
    _assert_escaped_in_text_verbatim_in_json(_UNDER_A_FILE[flag], hostile_file, capsys)


@pytest.mark.parametrize("flag", sorted(_AT_A_DIRECTORY))
def test_a_path_at_a_directory_is_escaped_in_the_text_error(flag, hostile_dir, capsys):
    """The parent directory exists and the writer is the one that fails."""
    site = _AT_A_DIRECTORY[flag]
    (hostile_dir / site.leaf).mkdir()

    _assert_escaped_in_text_verbatim_in_json(site, hostile_dir, capsys)


@_unprivileged
def test_the_writers_respelling_of_the_subcircuit_path_is_escaped(
    unwritable_dir, capsys
):
    """KLayout names a file it cannot open with the last separator doubled, a
    spelling the ``--subcircuit-output`` string does not hold."""
    site = _Site(
        _subcircuit_args,
        "x.spice",
        lambda parent, shown: (
            f"could not write sub-circuit netlist '{parent}/x.spice': Unable to "
            f"open file: {parent}//x.spice (errno=13) in Netlist.write"
        ),
    )

    _assert_escaped_in_text_verbatim_in_json(site, unwritable_dir, capsys)


@pytest.mark.parametrize("flag", sorted(_UNDER_A_FILE))
def test_a_printable_path_under_a_regular_file_keeps_its_spelling(
    flag, tmp_path, capsys
):
    site, plain = _UNDER_A_FILE[flag], tmp_path / "plain"
    plain.write_text("")

    message = site.message(str(plain), str(plain))
    assert _json_message(site, plain, capsys) == message
    assert _error(site, plain, "text", capsys) == f"klt {_verb(site)}: {message}\n"


@pytest.mark.parametrize("flag", sorted(_AT_A_DIRECTORY))
def test_a_printable_path_at_a_directory_keeps_its_spelling(flag, tmp_path, capsys):
    site, plain = _AT_A_DIRECTORY[flag], tmp_path / "plain"
    (plain / site.leaf).mkdir(parents=True)

    message = site.message(str(plain), str(plain))
    assert _json_message(site, plain, capsys) == message
    assert _error(site, plain, "text", capsys) == f"klt {_verb(site)}: {message}\n"
