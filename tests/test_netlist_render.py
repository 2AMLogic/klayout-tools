"""``klt netlist --render`` against a stub xschem (issue #11345).

``--render PATH`` draws a schematic to an SVG image with no display, through
the same owned xschem invocation as the export: a forced flag set, the rcfile
passed through verbatim, a private temp directory, and a wall-clock bound
that escalates SIGTERM to SIGKILL across the renderer's whole process group.

The stubs here extend ``test_netlist.py``'s stub-xschem contract (see its
module docstring) to draw where the render's environment names. Each
reproduces one way a render can go wrong, which are the ways the export's
stubs already cover for a netlist: drawing nothing (measured on xschem 3.4.7
for ``--png`` with no X server: exit 0, no file), drawing something that is
not an image, and hanging -- after a partial write, ignoring SIGTERM, with a
background grandchild an un-grouped kill would orphan. In every case the
destination must end exactly as it began.

The CLI surface and the units are in ``test_netlist_render_cli.py``; what may
replace the destination, and how, in ``test_netlist_render_publish.py``; the
live cases against real xschem in ``test_netlist_render_real_xschem.py``.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError
from klayout_tools.netlist_render import RENDER_XSCHEM_FLAGS, run_render
from klayout_tools.netlist_render_sheet import RENDER_TCL
from klayout_tools.netlist_xschem import SIGTERM_GRACE_S, STOCK_LIBRARY_TCL
from test_netlist import (  # noqa: F401  (fixtures and helpers from the sibling module)
    _STUB_VERSION_ANSWER,
    _pid_alive,
    _write_schematic,
    _write_stub,
    argv_log,
)

# ruff: noqa: F811  (argv_log is a fixture imported from the sibling module)

# --------------------------------------------------------------------------- #
# xschem stubs
# --------------------------------------------------------------------------- #

#: A well-formed drawing, shaped like xschem's own ``--svg`` output.
_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="700" version="1.1">\n'
    '<rect class="l0" x="0" y="0" width="1000" height="700"/>\n'
    '<path class="l1" d="M100 0L200 0"/>\n'
    '<text fill="#00ccee" xml:space="preserve" font-size="10" '
    'transform="translate(1, 2)" >A</text>\n'
    "</svg>\n"
)

#: Shared prologue: answer ``--version`` silently, record the full argv, take
#: the image path from the environment the drawing script reads, and report no
#: unresolved instance.
_STUB_PREAMBLE = (
    _STUB_VERSION_ANSWER
    + r"""printf '%s\n' "$@" > "$ARGV_LOG"
plotfile="$KLT_RENDER_PLOTFILE"
: > "$KLT_RENDER_REPORT"
"""
)

#: What a successful drawing does after the prologue: write the image, then
#: exit non-zero like a real batch xschem. Shared by the stubs that need to
#: record something first.
_DRAW_NONZERO_EXIT = f"""
cat > "$plotfile" <<'KLT_SVG'
{_SVG}KLT_SVG
exit 10
"""

#: The normal case, and issue #55's first sharp edge: a drawing that exits
#: non-zero. If `--render` ever regresses to trusting `$?`, this stub fails it.
_STUB_DRAWS_NONZERO_EXIT = _STUB_PREAMBLE + _DRAW_NONZERO_EXIT

#: Exits 0 and draws nothing: what xschem 3.4.7 does for ``--png`` with no X
#: server. A zero exit status is not success either.
_STUB_DRAWS_NOTHING = (
    _STUB_PREAMBLE
    + """
echo "xschem: can not do a png export if no X11 present" >&2
exit 0
"""
)

#: Draws a file that is not an image at all.
_STUB_DRAWS_GARBAGE = (
    _STUB_PREAMBLE
    + """
printf 'not an image\\n' > "$plotfile"
exit 0
"""
)

#: Draws well-formed XML whose root is not ``<svg>``.
_STUB_DRAWS_OTHER_ROOT = (
    _STUB_PREAMBLE
    + """
printf '<html><body>schematic</body></html>\\n' > "$plotfile"
exit 0
"""
)

#: Draws well-formed XML that opens with a document type declaration.
_STUB_DRAWS_DOCTYPE = (
    _STUB_PREAMBLE
    + """
printf '%s\\n' '<?xml version="1.0"?>' \\
  '<!DOCTYPE svg [<!ENTITY x "expanding">]>' \\
  '<svg xmlns="http://www.w3.org/2000/svg">&x;</svg>' > "$plotfile"
exit 0
"""
)

#: Draws two instances as placeholder boxes, as the editor does, and reports
#: them unresolved, as the drawing script does.
_STUB_DRAWS_MISSING_SYMBOL = (
    _STUB_PREAMBLE
    + """
printf '%s\\n' '<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="700">' \\
  '<text fill="#cccccc">---MISSING SYMBOL---</text>' \\
  '<text fill="#cccccc">---MISSING SYMBOL---</text></svg>' > "$plotfile"
printf 'badge.sym\\0badge.sym\\0' > "$KLT_RENDER_REPORT"
echo "l_s_d(): Symbol not found: badge.sym" >&2
exit 0
"""
)

#: Issue #55's fifth, silent sharp edge: writes part of an image, then hangs
#: forever and **ignores SIGTERM**, after spawning a grandchild. Only the
#: group-wide SIGKILL stops it, and nothing it wrote may reach the caller.
#: Both pids are recorded so a test can check that neither is left running.
_STUB_HANGS_AFTER_PARTIAL_IMAGE = (
    _STUB_PREAMBLE
    + r"""
printf '<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="700">' \
  > "$plotfile"
echo $$ > "$RENDERER_PID_FILE"
sh -c 'while : ; do sleep 0.05; done' &
echo "$!" > "$GRANDCHILD_PID_FILE"
trap '' TERM
echo "initialising GUI" >&2
while : ; do sleep 0.05; done
"""
)

#: Bytes a caller already has at the destination. Every failing run must
#: leave exactly these behind, and none may mistake them for its own output.
KNOWN_BYTES = b"an image from an earlier run\x00\xff"

_SVG_BYTES = _SVG.encode("utf-8")


def _destination(tmp_path: Path, name: str = "block.svg") -> Path:
    """A destination that already holds a file, so a run can be judged by
    what it did to it."""
    path = tmp_path / name
    path.write_bytes(KNOWN_BYTES)
    return path


def _error(capsys) -> dict:
    """The JSON error envelope of a failed ``--format json`` run."""
    captured = capsys.readouterr()
    assert captured.out == ""
    return json.loads(captured.err)["error"]


def _recorded_argv(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines()


def _hung_pids(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    """Where the hanging stub records its own pid and its grandchild's."""
    renderer = tmp_path / "renderer.pid"
    grandchild = tmp_path / "grandchild.pid"
    monkeypatch.setenv("RENDERER_PID_FILE", str(renderer))
    monkeypatch.setenv("GRANDCHILD_PID_FILE", str(grandchild))
    return renderer, grandchild


def _assert_gone(pid_file: Path, what: str) -> None:
    """SIGKILL delivery is asynchronous; poll briefly rather than race it."""
    pid = int(pid_file.read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 5
    while _pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _pid_alive(pid), f"{what} {pid} was left running"


# --------------------------------------------------------------------------- #
# (1) The wrapper owns the invocation; the verdict is the image
# --------------------------------------------------------------------------- #


def test_render_flags_are_always_passed_and_the_image_is_drawn_in_private(
    tmp_path, argv_log, monkeypatch
):
    """``-x`` cannot be dropped by a copy-paste here any more than for a
    netlist, and xschem never draws where the caller can read it: the image
    reaches ``--render``'s path only after klt has judged it."""
    plotfile_log = tmp_path / "plotfile.log"
    monkeypatch.setenv("PLOTFILE_LOG", str(plotfile_log))
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(
        tmp_path,
        _STUB_PREAMBLE
        + 'printf \'%s\' "$plotfile" > "$PLOTFILE_LOG"\n'
        + _DRAW_NONZERO_EXIT,
    )
    image = _destination(tmp_path)

    report = run_render(schematic, str(image), xschem_binary=binary)

    argv = _recorded_argv(argv_log)
    # The stub records its arguments, not ``argv[0]``.
    assert argv[:3] == list(RENDER_XSCHEM_FLAGS)
    assert argv[3:5] == ["--tcl", STOCK_LIBRARY_TCL]
    assert argv[5:] == ["--command", RENDER_TCL, schematic]
    plotfile = plotfile_log.read_text(encoding="utf-8")
    assert report["xschem"]["argv"] == [binary, *argv]
    assert not os.path.exists(os.path.dirname(plotfile))
    assert os.path.abspath(plotfile) != str(image)
    assert image.read_bytes() == _SVG_BYTES
    # Nothing staged was left next to the image either.
    assert sorted(os.listdir(tmp_path)) == [
        "argv.log",
        "block.sch",
        "block.svg",
        "plotfile.log",
        "xschem",
    ]


def test_a_nonzero_exit_with_a_fresh_image_is_success(tmp_path, argv_log):
    """The exit status is recorded, not trusted: xschem's status is not the
    verdict, a fresh well-formed image is."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)

    report = run_render(schematic, str(tmp_path / "block.svg"), xschem_binary=binary)

    assert report["status"] == "rendered"
    assert report["mode"] == "render"
    assert report["xschem"]["exit_status"] == 10
    assert report["xschem"]["exit_status_trusted"] is False
    assert report["xschem"]["forced_flags"] == list(RENDER_XSCHEM_FLAGS)
    image = report["image"]
    assert image["path"] == str(tmp_path / "block.svg")
    assert image["format"] == "svg"
    assert image["bytes"] == len(_SVG_BYTES)
    assert (image["width"], image["height"]) == (1000, 700)
    assert image["content_hash"].startswith("sha256:")
    assert "warnings" not in report
    assert "pdk" not in report
    assert report["diagnostics"]["stderr"] == ""


def test_a_relative_rcfile_is_passed_through_verbatim(tmp_path, argv_log, monkeypatch):
    """Both entry points hand xschem the same ``--rcfile`` string and share
    xschem's working directory, so a relative path means the same thing for
    an image as for a netlist."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "xschemrc").write_text(
        "# project-local rc\n", encoding="utf-8"
    )
    _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)

    run_render("block.sch", "block.svg", rcfile="proj/xschemrc", xschem_binary=binary)

    argv = _recorded_argv(argv_log)
    assert argv[argv.index("--rcfile") + 1] == "proj/xschemrc"
    assert argv[-1] == "block.sch"
    assert (tmp_path / "block.svg").read_bytes() == _SVG_BYTES


def test_a_missing_rcfile_fails_before_launching(tmp_path, argv_log):
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)

    with pytest.raises(NetlistError, match="xschemrc file not found"):
        run_render(
            schematic,
            str(tmp_path / "block.svg"),
            rcfile=str(tmp_path / "nope_rc"),
            xschem_binary=binary,
        )

    assert not argv_log.exists()


def test_an_uppercase_svg_suffix_is_accepted(tmp_path, argv_log):
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)

    run_render(schematic, str(tmp_path / "BLOCK.SVG"), xschem_binary=binary)

    assert (tmp_path / "BLOCK.SVG").read_bytes() == _SVG_BYTES


@pytest.mark.parametrize(
    ("destination", "schematic", "message"),
    [
        ("block.png", "block.sch", "must end in .svg"),
        ("block", "block.sch", "must end in .svg"),
        ("block.svg", "missing.sch", "schematic not found"),
        ("block.svg", "block.sch", "--timeout-s must be positive"),
    ],
    ids=["png", "no-suffix", "missing-schematic", "timeout"],
)
def test_bad_inputs_fail_before_launching(
    tmp_path, argv_log, destination, schematic, message
):
    """A destination that is not ``.svg`` is refused up front (xschem would
    write SVG bytes under a ``.png`` name), and so is a schematic xschem
    would happily draw as an empty sheet."""
    _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)

    with pytest.raises(NetlistError, match=message):
        run_render(
            str(tmp_path / schematic),
            str(tmp_path / destination),
            xschem_binary=binary,
            timeout_s=0 if message.startswith("--timeout") else 120.0,
        )

    assert not argv_log.exists()


# --------------------------------------------------------------------------- #
# (2) A run that produces no usable image publishes nothing
# --------------------------------------------------------------------------- #


def test_a_renderer_that_draws_nothing_fails_and_keeps_the_destination(
    tmp_path, argv_log
):
    """A pre-existing file at ``--render``'s path is never read as this run's
    output, and the error names the run that produced nothing."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NOTHING)
    image = _destination(tmp_path)

    with pytest.raises(NetlistError) as excinfo:
        run_render(schematic, str(image), xschem_binary=binary)

    message = str(excinfo.value)
    assert "xschem produced no image" in message
    assert "xschem exited 0" in message
    assert "can not do a png export" in message
    assert str(image) in message
    assert image.read_bytes() == KNOWN_BYTES


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (_STUB_DRAWS_GARBAGE, "not well-formed XML"),
        (_STUB_DRAWS_OTHER_ROOT, "root element"),
        (_STUB_DRAWS_DOCTYPE, "document type or entity"),
    ],
    ids=["garbage", "not-svg", "doctype"],
)
def test_a_file_that_is_not_an_svg_image_is_not_published(
    tmp_path, argv_log, body, message
):
    """A fresh file alone is not success: it must parse as XML with an
    ``<svg>`` root and no DTD, or the run fails and a fresh destination
    stays absent."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, body)
    image = tmp_path / "out" / "block.svg"

    with pytest.raises(NetlistError, match=message):
        run_render(schematic, str(image), xschem_binary=binary)

    assert not image.exists()
    assert not image.parent.exists()


@pytest.mark.parametrize("existing", [True, False], ids=["existing", "dangling"])
def test_a_symlinked_destination_is_written_through(tmp_path, argv_log, existing):
    """As for ``-o``: the link survives and its target, in another directory,
    receives the image, with nothing staged left beside either."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)
    real = tmp_path / "real"
    real.mkdir()
    target = real / "img.svg"
    if existing:
        target.write_bytes(KNOWN_BYTES)
    link = tmp_path / "link.svg"
    link.symlink_to(target)

    report = run_render(schematic, str(link), xschem_binary=binary)

    assert report["image"]["path"] == str(link)
    assert link.is_symlink()
    assert target.read_bytes() == _SVG_BYTES
    assert os.listdir(real) == ["img.svg"]
    assert not list(tmp_path.glob(".klt-*"))


def test_a_symlink_loop_destination_is_refused_and_kept(tmp_path, argv_log):
    """A link that resolves to no file is not quietly turned into one."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_DRAWS_NONZERO_EXIT)
    first, second = tmp_path / "first.svg", tmp_path / "second.svg"
    first.symlink_to(second)
    second.symlink_to(first)

    with pytest.raises(NetlistError, match="could not write image"):
        run_render(schematic, str(first), xschem_binary=binary)

    assert first.is_symlink()
    assert second.is_symlink()
    assert not list(tmp_path.glob(".klt-*"))


def test_a_hung_renderer_is_stopped_and_publishes_nothing(
    tmp_path, argv_log, monkeypatch
):
    """The partial image xschem wrote before wedging never reaches the
    caller, the renderer and its grandchild are both gone within the bound
    plus a bounded cleanup, and the error names the bound, the escalation
    and the untouched destination."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_HANGS_AFTER_PARTIAL_IMAGE)
    image = _destination(tmp_path)
    renderer, grandchild = _hung_pids(tmp_path, monkeypatch)

    started = time.monotonic()
    with pytest.raises(NetlistError) as excinfo:
        run_render(schematic, str(image), xschem_binary=binary, timeout_s=0.5)
    elapsed = time.monotonic() - started

    message = str(excinfo.value)
    assert "did not complete within 0.5s" in message
    assert "SIGTERM was ignored, so it was SIGKILLed" in message
    assert "whole process group was signalled" in message
    assert " ".join(RENDER_XSCHEM_FLAGS) in message
    assert "initialising GUI" in message
    assert f"No image was written to {image}" in message
    # The bound, plus the cleanup's three bounded waits (the SIGTERM grace,
    # the SIGKILL grace and the final reaping), each allowed twice for a
    # loaded host -- never the hang.
    assert elapsed < 0.5 + 6 * SIGTERM_GRACE_S
    assert image.read_bytes() == KNOWN_BYTES

    _assert_gone(renderer, "renderer")
    _assert_gone(grandchild, "grandchild")


def test_a_timed_out_render_exits_nonzero_with_a_timeout_diagnostic(
    tmp_path, argv_log, monkeypatch, capsys
):
    """The CLI's half of the hang: a nonzero exit and the shared error
    envelope, with nothing on stdout for a JSON reader to mistake for a
    report."""
    schematic = _write_schematic(tmp_path)
    binary = _write_stub(tmp_path, _STUB_HANGS_AFTER_PARTIAL_IMAGE)
    image = _destination(tmp_path)
    renderer, grandchild = _hung_pids(tmp_path, monkeypatch)

    code = main(
        [
            "netlist",
            schematic,
            "--render",
            str(image),
            "--timeout-s",
            "0.5",
            "--xschem-binary",
            binary,
            "--format",
            "json",
        ]
    )

    assert code == 1
    error = _error(capsys)
    assert error["command"] == "netlist"
    assert "did not complete within 0.5s" in error["message"]
    assert "SIGKILLed" in error["message"]
    assert image.read_bytes() == KNOWN_BYTES
    _assert_gone(renderer, "renderer")
    _assert_gone(grandchild, "grandchild")
