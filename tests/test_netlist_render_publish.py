"""What ``klt netlist --render`` lets replace its destination, and how.

The companion of ``test_netlist_render.py`` (issue #11345), with the same stub
xschem contract: an image is published only when it is an SVG document drawn
from a fully loaded sheet, publishing it does not change who can read an
existing drawing, and no failure path -- a bad timeout, a helper that outlives
the renderer -- leaves a traceback or a process behind.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from klayout_tools.cli import main
from klayout_tools.cli.output import report_destination
from klayout_tools.netlist import NetlistError
from klayout_tools.netlist_render import run_render
from test_netlist import (  # noqa: F401  (fixtures and helpers from the sibling module)
    _write_schematic,
    _write_stub,
    argv_log,
)
from test_netlist_render import (
    _DRAW_NONZERO_EXIT,
    _STUB_DRAWS_NONZERO_EXIT,
    _STUB_PREAMBLE,
    _SVG_BYTES,
    KNOWN_BYTES,
    _assert_gone,
    _destination,
    _error,
    _hung_pids,
)

# ruff: noqa: F811  (argv_log is a fixture imported from the sibling module)

#: Draws whatever document the test put at ``$IMAGE_SOURCE``.
_STUB_DRAWS_GIVEN_FILE = (
    _STUB_PREAMBLE
    + """
cp "$IMAGE_SOURCE" "$plotfile"
exit 0
"""
)

#: Draws a sheet, but says it could not read the whole input, as xschem 3.4.7
#: does: the diagnostic on stderr, and no failing exit status of its own.
_STUB_DRAWS_PARTIAL_LOAD = (
    _STUB_PREAMBLE
    + """
echo "$LOAD_DIAGNOSTIC" >&2
"""
    + _DRAW_NONZERO_EXIT
)

#: Hangs with a helper that ignores SIGTERM while the renderer itself exits on
#: it: only judging the whole group finds the helper.
_STUB_HANGS_WITH_STUBBORN_HELPER = (
    _STUB_PREAMBLE
    + r"""
echo $$ > "$RENDERER_PID_FILE"
sh -c 'trap "" TERM; echo $$ > "$GRANDCHILD_PID_FILE"
while : ; do sleep 0.05; done' >/dev/null 2>&1 &
while : ; do sleep 0.05; done
"""
)

_DTD_DOCUMENT = (
    '<!DOCTYPE svg [<!ENTITY x "y">]><svg xmlns="http://www.w3.org/2000/svg">&x;</svg>'
)


@pytest.mark.parametrize(
    ("document", "message"),
    [
        (b'<svg xmlns="urn:example:not-svg"/>', "in the SVG namespace"),
        (b"<svg/>", "in the SVG namespace"),
        (
            ('<?xml version="1.0" encoding="UTF-16"?>' + _DTD_DOCUMENT).encode(
                "utf-16"
            ),
            "document type or entity",
        ),
        (b'<?xml version="1.0" encoding="nope"?><svg/>', "not well-formed XML"),
    ],
    ids=["foreign-namespace", "no-namespace", "utf16-doctype", "unknown-encoding"],
)
def test_a_document_that_is_not_plain_svg_is_not_published(
    tmp_path, argv_log, monkeypatch, document, message
):
    source = tmp_path / "source.xml"
    source.write_bytes(document)
    monkeypatch.setenv("IMAGE_SOURCE", str(source))
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_GIVEN_FILE)
    image = _destination(tmp_path)

    with pytest.raises(NetlistError, match=message):
        run_render(schematic, str(image), xschem_binary=binary)

    assert image.read_bytes() == KNOWN_BYTES


@pytest.mark.parametrize(
    "diagnostic",
    [
        "EOF reached, malformed {...} string input, missing close brace",
        "WARNING:  missing fields for WIRE object, ignoring",
        "WARNING: missing fields for INSTANCE object, ignoring.",
        "premature end of ascii block",
        "SKIP RECORD",
    ],
)
def test_an_incompletely_loaded_file_is_not_published(
    tmp_path, argv_log, monkeypatch, diagnostic
):
    """xschem draws what it could read and says what it could not; that
    picture must not replace a good one."""
    monkeypatch.setenv("LOAD_DIAGNOSTIC", diagnostic)
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_PARTIAL_LOAD)
    image = _destination(tmp_path)

    with pytest.raises(NetlistError, match="could not read all") as excinfo:
        run_render(schematic, str(image), xschem_binary=binary)

    assert diagnostic in str(excinfo.value)
    assert image.read_bytes() == KNOWN_BYTES


@pytest.mark.parametrize("linked", [False, True], ids=["plain", "symlink"])
def test_a_replaced_image_keeps_its_access_bits(tmp_path, argv_log, linked):
    """Publishing must not widen who can read an existing drawing; a new one
    gets the caller's umask."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)
    target = _destination(tmp_path, "private.svg")
    target.chmod(0o600)
    output = target
    if linked:
        output = tmp_path / "link.svg"
        output.symlink_to(target)
    fresh = tmp_path / "fresh.svg"

    previous = os.umask(0o022)
    try:
        run_render(schematic, str(output), xschem_binary=binary)
        run_render(schematic, str(fresh), xschem_binary=binary)
    finally:
        os.umask(previous)

    assert target.read_bytes() == _SVG_BYTES
    assert target.stat().st_mode & 0o777 == 0o600
    assert fresh.stat().st_mode & 0o777 == 0o644


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root can write a read-only file",
)
def test_a_read_only_destination_is_refused_and_kept(tmp_path, argv_log):
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)
    image = _destination(tmp_path)
    image.chmod(0o400)

    with pytest.raises(NetlistError, match="could not write image"):
        run_render(schematic, str(image), xschem_binary=binary)

    assert image.read_bytes() == KNOWN_BYTES
    assert not list(tmp_path.glob(".klt-*"))


@pytest.mark.parametrize("timeout", ["nan", "inf", "-inf", "1e10", "-1"])
def test_an_unusable_timeout_is_an_error_envelope_before_launching(
    tmp_path, argv_log, capsys, timeout
):
    """``nan``, ``inf`` and huge values break the OS wait with a traceback,
    outside the cleanup that stops xschem."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)

    code = main(
        [
            "netlist",
            schematic,
            "--render",
            str(tmp_path / "block.svg"),
            f"--timeout-s={timeout}",
            "--xschem-binary",
            binary,
            "--format",
            "json",
        ]
    )

    assert code == 1
    assert "--timeout-s must be positive and finite" in _error(capsys)["message"]
    assert not argv_log.exists()


def test_a_helper_that_outlives_the_renderer_is_killed(tmp_path, argv_log, monkeypatch):
    """The renderer exits on SIGTERM; a helper in its group ignores it and
    holds none of its pipes. "Nothing was left running" must still be true."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_HANGS_WITH_STUBBORN_HELPER)
    image = _destination(tmp_path)
    renderer, helper = _hung_pids(tmp_path, monkeypatch)

    with pytest.raises(NetlistError, match="SIGKILLed"):
        run_render(schematic, str(image), xschem_binary=binary, timeout_s=0.5)

    assert image.read_bytes() == KNOWN_BYTES
    _assert_gone(renderer, "renderer")
    _assert_gone(helper, "helper")


#: Draws a sheet after failing to execute the project's rc file, with the
#: report xschem 3.4.7 prints before carrying on.
_STUB_DRAWS_WITHOUT_ITS_RCFILE = (
    _STUB_PREAMBLE
    + """
printf '%s\\n' 'Tcl_AppInit() error: can not execute project/xschemrc, please fix:' \\
  'couldn'\\''t read file "lib.tcl": no such file or directory' 'Line No: 1' >&2
"""
    + _DRAW_NONZERO_EXIT
)

#: Draws a sheet but never writes the report: the drawing script stopped.
_STUB_DRAWS_WITHOUT_A_REPORT = (
    _STUB_PREAMBLE
    + """
rm "$KLT_RENDER_REPORT"
"""
    + _DRAW_NONZERO_EXIT
)


@pytest.mark.parametrize(
    ("stub", "message"),
    [
        (_STUB_DRAWS_WITHOUT_ITS_RCFILE, "could not execute an rc file"),
        (_STUB_DRAWS_WITHOUT_A_REPORT, "produced no image"),
        (
            _STUB_PREAMBLE
            + 'printf truncated > "$KLT_RENDER_REPORT"\n'
            + _DRAW_NONZERO_EXIT,
            "incomplete unresolved-symbol report",
        ),
    ],
    ids=["failed-rcfile", "unfinished-script", "truncated-report"],
)
def test_a_drawing_from_a_broken_run_keeps_the_good_image(
    tmp_path, argv_log, stub, message
):
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, stub)
    image = _destination(tmp_path)

    with pytest.raises(NetlistError, match=message) as excinfo:
        run_render(schematic, str(image), xschem_binary=binary)

    assert image.read_bytes() == KNOWN_BYTES
    if stub is _STUB_DRAWS_WITHOUT_ITS_RCFILE:
        assert "lib.tcl" in str(excinfo.value)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_the_writer_itself_refuses_a_pipe_when_asked_for_a_regular_file(tmp_path):
    """The refusal sits where the writer chooses between atomic replacement
    and streaming, so a destination that turns into a pipe after any earlier
    look cannot block the render."""
    pipe = tmp_path / "pipe.svg"
    os.mkfifo(pipe)

    with pytest.raises(OSError, match="cannot replace non-regular output"):
        with report_destination(str(pipe), regular_only=True):
            pytest.fail("the writer opened the pipe")


def test_an_empty_symbol_reference_keeps_the_previous_image(tmp_path, argv_log, capsys):
    schematic = tmp_path / "empty-ref.sch"
    record = "C {} 170 -70 0 0 {name=U5}"
    schematic.write_text(f"v {{xschem version=3.4.7}}\n{record}\n", encoding="utf-8")
    image = _destination(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)
    code = main(
        [
            "netlist",
            str(schematic),
            "--render",
            str(image),
            "--xschem-binary",
            binary,
            "--format",
            "json",
        ]
    )
    assert code == 1
    error = _error(capsys)
    assert error["code"] == "empty_symbol_reference"
    assert error["empty_symbol_references"] == [
        {"schematic": str(schematic), "line": 2, "record": record}
    ]
    assert image.read_bytes() == KNOWN_BYTES
    assert not argv_log.exists()


def test_an_unreadable_report_keeps_the_previous_image(
    tmp_path, argv_log, monkeypatch, capsys
):
    def fail_read(report):
        raise OSError("injected report read failure")

    monkeypatch.setattr("klayout_tools.netlist_render.read_unresolved", fail_read)
    schematic = _write_schematic(tmp_path)
    image = _destination(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)
    code = main(
        [
            "netlist",
            schematic,
            "--render",
            str(image),
            "--xschem-binary",
            binary,
            "--format",
            "json",
        ]
    )
    assert code == 1
    assert "injected report read failure" in _error(capsys)["message"]
    assert image.read_bytes() == KNOWN_BYTES


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
@pytest.mark.parametrize("symlink", [False, True])
def test_render_refuses_a_fifo_schematic(tmp_path, argv_log, symlink):
    pipe = tmp_path / "pipe.sch"
    os.mkfifo(pipe)
    source = tmp_path / "sheet.sch" if symlink else pipe
    if symlink:
        source.symlink_to(pipe)
    image = _destination(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)
    # Bound the test even if the render regresses to blocking on the FIFO.
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "klayout_tools.cli",
            "netlist",
            str(source),
            "--render",
            str(image),
            "--xschem-binary",
            binary,
            "--format",
            "json",
        ],
        capture_output=True,
        timeout=8,
        check=False,
    )
    assert result.returncode == 1
    assert "not a regular file" in json.loads(result.stderr)["error"]["message"]
    assert not result.stdout and not argv_log.exists()
    assert image.read_bytes() == KNOWN_BYTES
