"""``klt extract`` / ``klt pex --extract-only``: a ``-o`` path holding control
characters, as the failed write's error shows it (issue #10481).

``-o`` comes from the caller, and in an agent pipeline often from an
untrusted request file. A path with an ESC and a newline in it, used where a
directory or a writable file is needed, made the ``--format text`` error line
carry both raw: the ESC drove the terminal and the newline split the line.
The error now names the path it interpolated (``OutputPathError``, whose
``carried`` is that path), the text renderer shows each of its control
characters as an escape, and the JSON envelope keeps the message as composed.
``klt pex`` re-raises the extraction failure inside a ``PexError``, so its
renderer reads the path through the exception chain.

KLayout's writer can respell the path in its own message -- absolute, the last
separator doubled -- which the ``-o`` string does not hold, so a writer's
failure carries that message beside the path.

The layout is ``test_extract``'s synthetic sky130 inverter (that file is at
its size ceiling, so these cases live here).
"""

from __future__ import annotations

import json
import os
import sys

import pytest

from klayout_tools.cli import main
from klayout_tools.cli._stdout_encoding import escaped_within
from klayout_tools.extract_netlist_target import (
    OutputPathError,
    resolve_netlist_target,
)
from klayout_tools.extract_runset_spice import _write_netlist
from test_extract import _make_inverter_layout, _write_gds
from test_extract_batch import fake as fake
from test_extract_batch import repo as repo
from test_extract_nc_net_label import _top_circuit_with_nets

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="a POSIX file name may hold ESC and newline"
)

#: A file name holding an ANSI colour (C0 ESC) and a newline.
_HOSTILE = "f\x1b[31mRED\nINJ"
#: The same name as the text line shows it.
_SHOWN = "f\\x1b[31mRED\\nINJ"

#: The prose each command adds ahead of the extraction's own message:
#: ``klt pex`` re-raises the failure inside a ``PexError``.
_WRAPPED = {"extract": "", "pex": "extraction failed: "}

#: A directory's mode stops no write of root's, so nothing fails to report.
_unprivileged = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root writes through directory permissions",
)


@pytest.fixture
def layout(tmp_path):
    return _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")


@pytest.fixture
def hostile_file(tmp_path):
    """A regular file with the hostile name: a directory component that is
    not a directory, so ``-o``'s parent directory cannot be created."""
    path = tmp_path / _HOSTILE
    path.write_text("")
    return path


@pytest.fixture
def hostile_dir(tmp_path):
    """A directory with the hostile name: ``-o``'s parent exists, so the
    writer itself is the one that fails."""
    path = tmp_path / _HOSTILE
    path.mkdir()
    return path


@pytest.fixture
def unwritable_dir(tmp_path):
    """A directory with the hostile name that exists and refuses a new file:
    the writer fails to open ``-o``, and KLayout's message respells the path."""
    path = tmp_path / _HOSTILE
    path.mkdir()
    path.chmod(0o555)
    yield path
    path.chmod(0o755)


def _run(verb: str, layout: str, output: str, tmp_path, format: str = "text"):
    args = [verb, layout, "--deck", "sky130", "-o", output]
    if verb == "pex":
        args += ["--extract-only", "--outdir", str(tmp_path / "artifacts")]
    if format == "json":
        args += ["--format", "json"]
    return main(args)


def _json_error(verb: str, layout: str, output: str, tmp_path, capsys) -> dict:
    assert _run(verb, layout, output, tmp_path, "json") == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    return json.loads(captured.err)


def _no_control_characters(text: str) -> bool:
    """True when ``text`` holds no C0, DEL or C1 character but its newlines."""
    return all(c == "\n" or ord(c) >= 0x20 and not 0x7F <= ord(c) < 0xA0 for c in text)


@pytest.mark.parametrize("verb", sorted(_WRAPPED))
def test_text_shows_the_output_directory_path_escaped_on_one_line(
    verb, layout, hostile_file, tmp_path, capsys
):
    """The issue's reproducer: ``-o`` through a regular file. Before the fix
    the line carried the raw ESC and was split by the raw newline. The
    OSError's own copy of the path it shows ``repr``-escaped already."""
    shown = f"{tmp_path}/{_SHOWN}/sub"

    assert _run(verb, layout, f"{hostile_file}/sub/x.spice", tmp_path) == 1

    err = capsys.readouterr().err
    assert err == (
        f"klt {verb}: {_WRAPPED[verb]}cannot create output directory {shown}: "
        f"[Errno 20] Not a directory: '{shown}'\n"
    )
    assert _no_control_characters(err)
    assert f"{tmp_path}/{_HOSTILE}/sub" not in err


@pytest.mark.parametrize("verb", sorted(_WRAPPED))
def test_json_keeps_the_output_directory_path_verbatim(
    verb, layout, hostile_file, tmp_path, capsys
):
    error = _json_error(verb, layout, f"{hostile_file}/sub/x.spice", tmp_path, capsys)

    assert error == {
        "schema_version": 1,
        "error": {
            "command": verb,
            "message": (
                f"{_WRAPPED[verb]}cannot create output directory "
                f"{tmp_path}/{_HOSTILE}/sub: "
                f"[Errno 20] Not a directory: '{tmp_path}/{_SHOWN}/sub'"
            ),
        },
    }


@pytest.mark.parametrize("verb", sorted(_WRAPPED))
def test_text_shows_the_writer_failure_path_escaped_on_one_line(
    verb, layout, hostile_dir, tmp_path, capsys
):
    """``-o`` at a directory: the parent is created, the writer fails, and
    KLayout's own message echoes the path a second time."""
    assert _run(verb, layout, str(hostile_dir), tmp_path) == 1

    shown = f"{tmp_path}/{_SHOWN}"
    err = capsys.readouterr().err
    assert err == (
        f"klt {verb}: {_WRAPPED[verb]}could not write netlist '{shown}': "
        f"Path exists and is a directory: '{shown}' in Netlist.write\n"
    )
    assert _no_control_characters(err)


@pytest.mark.parametrize("verb", sorted(_WRAPPED))
def test_json_keeps_the_writer_failure_path_verbatim(
    verb, layout, hostile_dir, tmp_path, capsys
):
    error = _json_error(verb, layout, str(hostile_dir), tmp_path, capsys)

    assert error == {
        "schema_version": 1,
        "error": {
            "command": verb,
            "message": (
                f"{_WRAPPED[verb]}could not write netlist '{hostile_dir}': "
                f"Path exists and is a directory: '{hostile_dir}' in Netlist.write"
            ),
        },
    }


@_unprivileged
@pytest.mark.parametrize("verb", sorted(_WRAPPED))
def test_text_shows_the_writers_respelling_of_the_path_escaped_on_one_line(
    verb, layout, unwritable_dir, tmp_path, capsys
):
    """``-o`` in an unwritable directory: KLayout's message names the path with
    its last separator doubled, a spelling the ``-o`` string does not hold.
    Before the fix that copy kept its raw ESC and its newline split the line."""
    assert _run(verb, layout, f"{unwritable_dir}/x.spice", tmp_path) == 1

    shown = f"{tmp_path}/{_SHOWN}"
    err = capsys.readouterr().err
    assert err == (
        f"klt {verb}: {_WRAPPED[verb]}could not write netlist '{shown}/x.spice': "
        f"Unable to open file: {shown}//x.spice (errno=13) in Netlist.write\n"
    )
    assert _no_control_characters(err)


@_unprivileged
@pytest.mark.parametrize("verb", sorted(_WRAPPED))
def test_json_keeps_the_writers_respelling_of_the_path_verbatim(
    verb, layout, unwritable_dir, tmp_path, capsys
):
    output = f"{unwritable_dir}/x.spice"

    error = _json_error(verb, layout, output, tmp_path, capsys)

    assert error == {
        "schema_version": 1,
        "error": {
            "command": verb,
            "message": (
                f"{_WRAPPED[verb]}could not write netlist '{output}': Unable to "
                f"open file: {unwritable_dir}//x.spice (errno=13) in Netlist.write"
            ),
        },
    }


@_unprivileged
@pytest.mark.parametrize("verb", sorted(_WRAPPED))
def test_text_shows_a_relative_output_path_and_its_respelling_escaped(
    verb, layout, unwritable_dir, tmp_path, capsys, monkeypatch
):
    """A bare ``-o`` name in an unwritable working directory: KLayout's message
    holds the ``-o`` string as spelled and, ahead of it, the directory's name.
    Fitting the ``-o`` string alone leaves the directory's ESC and newline
    raw; fitting it first must not hide the message from its own fitting."""
    monkeypatch.chdir(unwritable_dir)

    assert _run(verb, layout, "g\x07.spice", tmp_path) == 1

    err = capsys.readouterr().err
    assert err == (
        f"klt {verb}: {_WRAPPED[verb]}could not write netlist 'g\\x07.spice': "
        f"Unable to open file: {tmp_path}/{_SHOWN}/g\\x07.spice (errno=13) "
        "in Netlist.write\n"
    )
    assert _no_control_characters(err)


@pytest.mark.parametrize("verb", sorted(_WRAPPED))
def test_text_keeps_a_printable_output_path_as_spelled(verb, layout, tmp_path, capsys):
    """A path with nothing to escape renders exactly the message the JSON
    envelope carries -- the pre-fix spelling."""
    plain = tmp_path / "plain"
    plain.write_text("")
    output = str(plain / "sub" / "x.spice")
    message = _json_error(verb, layout, output, tmp_path, capsys)["error"]["message"]

    assert _run(verb, layout, output, tmp_path) == 1

    assert capsys.readouterr().err == f"klt {verb}: {message}\n"


def test_uncreatable_output_directory_error_carries_the_path(hostile_file):
    """The library's error names the directory it interpolated; its message
    -- what a library caller and the JSON envelope read -- is as before."""
    out_dir = f"{hostile_file}/sub"

    with pytest.raises(OutputPathError) as raised:
        resolve_netlist_target("inv.gds", f"{out_dir}/x.spice", False)

    assert raised.value.carried == (out_dir,)
    assert str(raised.value) == (
        f"cannot create output directory {out_dir}: "
        f"[Errno 20] Not a directory: {out_dir!r}"
    )


def test_runset_writer_error_carries_the_path(hostile_dir):
    netlist, _circuit = _top_circuit_with_nets("a", "vss")

    with pytest.raises(OutputPathError) as raised:
        _write_netlist(
            netlist=netlist,
            path="inv.gds",
            output=str(hostile_dir),
            no_netlist=False,
            deck_basename="deck.lyr",
            models={},
            device_params={},
            uncarried={},
        )

    writer = f"Path exists and is a directory: '{hostile_dir}' in Netlist.write"
    assert raised.value.carried == (str(hostile_dir), writer)
    assert str(raised.value) == f"could not write netlist '{hostile_dir}': {writer}"


@_unprivileged
def test_runset_writer_error_carries_the_writers_respelling(unwritable_dir, tmp_path):
    """The runset engine's writer fails the same way, and its error names
    KLayout's message too: fitted, no control character is left."""
    output = f"{unwritable_dir}/x.spice"
    netlist, _circuit = _top_circuit_with_nets("a", "vss")

    with pytest.raises(OutputPathError) as raised:
        _write_netlist(
            netlist=netlist,
            path="inv.gds",
            output=output,
            no_netlist=False,
            deck_basename="deck.lyr",
            models={},
            device_params={},
            uncarried={},
        )

    writer = (
        f"Unable to open file: {unwritable_dir}//x.spice (errno=13) in Netlist.write"
    )
    assert raised.value.carried == (output, writer)
    assert str(raised.value) == f"could not write netlist '{output}': {writer}"
    shown = f"{tmp_path}/{_SHOWN}"
    assert escaped_within(str(raised.value), raised.value.carried) == (
        f"could not write netlist '{shown}/x.spice': "
        f"Unable to open file: {shown}//x.spice (errno=13) in Netlist.write"
    )


@_unprivileged
@pytest.mark.parametrize("fmt", ["text", "json"])
def test_merged_pex_staging_error_names_output_path(
    layout, unwritable_dir, tmp_path, capsys, fmt
):
    deck = tmp_path / "runset.lvs"
    deck.touch()
    output = unwritable_dir / "x.spice"
    args = [
        "pex",
        layout,
        "--engine",
        "klayout-runset",
        "--deck-file",
        str(deck),
        "--deck",
        "sky130",
        "--extract-only",
        "-o",
        str(output),
        "--outdir",
        str(tmp_path / "artifacts"),
        "--format",
        fmt,
    ]
    assert main(args) == 1
    err = capsys.readouterr().err
    prefix = "extraction failed: cannot write merged netlist"
    if fmt == "json":
        assert json.loads(err)["error"]["message"].startswith(f"{prefix} '{output}': ")
    else:
        assert err.startswith(f"klt pex: {prefix} '{tmp_path}/{_SHOWN}/x.spice': ")
        assert err.endswith("\n") and len(err.splitlines()) == 1
        assert _no_control_characters(err)


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_batch_collection_error_names_output_path(repo, fake, hostile_dir, capsys, fmt):
    args = [
        "extract",
        str(repo / "layout/top.gds"),
        "--backend",
        "batch",
        "--deck",
        "sky130",
        "--pdk",
        "sky130A",
        "-o",
        str(hostile_dir),
        "--format",
        fmt,
    ]
    assert main(args) == 1
    err = capsys.readouterr().err
    reason = f"[Errno 21] Is a directory: {str(hostile_dir)!r}"
    if fmt == "json":
        assert json.loads(err)["error"]["message"] == (
            f"could not write netlist '{hostile_dir}': {reason}"
        )
    else:
        shown = hostile_dir.parent / _SHOWN
        assert err == f"klt extract: could not write netlist '{shown}': {reason}\n"
