"""Wasm-trap hint tests for the shared yosys error formatters (issue #5804),
plus the linked-input sandbox hint `equiv` appends (issue #10195).

Moved out of ``test_equiv.py``/``test_provenance.py``/
``test_synthesize.py`` because those files are under the per-file size
ratchet; the formatters themselves now live in
``klayout_tools._yosys_error_messages``.
"""

from __future__ import annotations

import os

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import synthesize
from klayout_tools._yosys_error_messages import (
    wasm_trap_hint_if_applicable,
    yosys_error_message,
)
from klayout_tools.synthesize import SynthesizeError, run_synthesize
from test_synthesize import _ABC_HELP_WITH_DONT_USE, _setup_success_env

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


# --------------------------------------------------------------------------- #
# wasm_trap_hint_if_applicable (issue #5804)
# --------------------------------------------------------------------------- #
#
# A WASI/wasm yosys build (e.g. yowasp-yosys) runs inside a wasm32 guest
# whose linear memory is capped at ~4 GiB; a heavy `sat -seq <depth>` query
# over a large flattened netlist can exceed that ceiling and die as a bare
# wasmtime trap -- no yosys `ERROR:` line anywhere. The helper is a pure
# string test over the captured output, like the WASI-sandbox hint.
# Precedence between the trap hint and a yosys `ERROR:` line lives at the
# call sites (both formatters consult this helper only in their
# no-`ERROR:` tail branch), so the helper itself is signature-only by
# design: a trap co-occurring with an `ERROR:` line still matches here.

_WASM_TRAP_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/usr/local/bin/yowasp-yosys", line 8, in <module>\n'
    "    sys.exit(main())\n"
    "wasmtime._trap.Trap: unreachable\n"
    "\n"
    "Caused by:\n"
    "    thrown Wasm exception\n"
)


@pytest.mark.parametrize(
    ("output", "expect_hint"),
    [
        (_WASM_TRAP_TRACEBACK, True),
        (_WASM_TRAP_TRACEBACK + "ERROR: Prove terminated abnormally.\n", True),
        ("wasmtime._trap.Trap: unreachable\n", True),
        ("Caused by:\n    thrown Wasm exception\n", True),
        ("ERROR: Prove terminated abnormally.\n", False),
        ("warning: Dumping selected design.\n", False),
        ("", False),
    ],
    ids=[
        "trap_traceback",
        "trap_plus_error_line_is_signature_only",
        "trap_class_alone",
        "caused_by_line_alone",
        "error_line_only",
        "unrelated_stderr",
        "empty",
    ],
)
def test_wasm_trap_hint_if_applicable(output, expect_hint):
    hint = wasm_trap_hint_if_applicable(output)
    if expect_hint:
        assert hint
        assert "wasm" in hint.lower()
        assert "4 GiB" in hint
        assert "request.yosys_binary" in hint
        assert "KLT_YOSYS_BINARY" in hint
    else:
        assert hint == ""


# --------------------------------------------------------------------------- #
# equiv's yosys_error_message (issue #5804)
# --------------------------------------------------------------------------- #


def test_yosys_error_message_wasm_trap_hint():
    """A trap traceback with no yosys ``ERROR:`` line gets the wasm memory
    ceiling hint naming the native-build remedy -- issue #5804."""
    message = yosys_error_message("", _WASM_TRAP_TRACEBACK, 1)

    assert message.startswith("yosys exited with code 1:")
    assert "wasm" in message.lower()
    assert "4 GiB" in message
    assert "request.yosys_binary" in message
    assert "KLT_YOSYS_BINARY" in message


def test_yosys_error_message_wasm_trap_on_stdout_hint():
    """The trap signature on stdout (not stderr) is still recognised."""
    message = yosys_error_message(_WASM_TRAP_TRACEBACK, "", 1)

    assert message.startswith("yosys exited with code 1:")
    assert "4 GiB" in message
    assert "KLT_YOSYS_BINARY" in message


def test_yosys_error_message_error_line_still_wins_over_trap():
    """A run carrying both a trap traceback and a yosys ``ERROR:`` line
    keeps today's ``ERROR:``-line message -- no trap hint appended."""
    stderr = _WASM_TRAP_TRACEBACK + "ERROR: Prove terminated abnormally.\n"

    message = yosys_error_message("", stderr, 1)

    assert message == (
        "yosys equivalence check failed: ERROR: Prove terminated abnormally."
    )
    assert "4 GiB" not in message


def test_yosys_error_message_unrelated_tail_unchanged():
    """Output with neither a trap signature nor an ``ERROR:`` line keeps
    today's tail-of-output message verbatim."""
    stderr = "warning: Dumping selected design.\nsecond line\nthird line\n"

    message = yosys_error_message("", stderr, 2)

    assert message == (
        "yosys exited with code 2: warning: Dumping selected design."
        " second line third line"
    )


def test_yosys_error_message_empty_output_unchanged():
    """Empty captured output keeps the ``no output captured`` path, and no
    hint is appended (the trap signature cannot be present)."""
    message = yosys_error_message("", "", 1)

    assert message == "yosys exited with code 1: no output captured"


# --------------------------------------------------------------------------- #
# equiv's yosys_error_message: a linked input under a sandboxed build (#10195)
# --------------------------------------------------------------------------- #
#
# A WASI-sandboxed yosys (e.g. yowasp-yosys) preopens each top-level host
# directory and does not follow a link with an absolute target, so it reports
# an input the host reads fine as `File `<path>' not found or is a directory`.
# Like the WASI-sandbox script hint, this one needs no engine probe: it fires
# on that line only when `<path>` is a regular file on the host whose
# realpath differs from its abspath -- a native build follows the link, so a
# run reporting this shape for such a path is the sandbox's.


def _file_not_found_line(path) -> str:
    return f"ERROR: File `{path}' not found or is a directory\n"


def _stage_linked_file(tmp_path, layout: str):
    """A readable ``cells.lib`` named through a link with an absolute target:
    the file itself (``file_link``) or a directory above it (``directory_link``)."""
    real_dir = tmp_path / "pdk"
    real_dir.mkdir()
    (real_dir / "cells.lib").write_text("library (mini) {};\n", encoding="utf-8")
    if layout == "file_link":
        link = tmp_path / "cells.lib"
        link.symlink_to(real_dir / "cells.lib")
    else:
        linked_dir = tmp_path / "linked"
        linked_dir.symlink_to(real_dir)
        link = linked_dir / "cells.lib"
    assert os.path.isfile(link)
    assert os.path.realpath(str(link)) != os.path.abspath(str(link))
    return link


@pytest.mark.parametrize("layout", ["file_link", "directory_link"])
def test_yosys_error_message_linked_input_sandbox_hint(tmp_path, layout):
    """``File `<path>' not found or is a directory`` for a file the host can
    read through a link appends the hint: it names the path, blames a
    sandboxed build that does not follow the link, and gives both remedies."""
    link = _stage_linked_file(tmp_path, layout)

    message = yosys_error_message("", _file_not_found_line(link), 1)

    bare = (
        f"yosys equivalence check failed: ERROR: File `{link}' not found or is "
        "a directory"
    )
    assert message.startswith(bare + "; ")
    hint = message[len(bare) + 2 :]
    assert str(link) in hint
    assert "WASI-sandboxed build" in hint
    assert "yowasp-yosys" in hint
    assert "symbolic link" in hint
    assert "copy" in hint
    assert "request.yosys_binary" in hint
    assert "KLT_YOSYS_BINARY" in hint
    assert "native" in hint


def test_yosys_error_message_linked_input_hint_qualifies_relative_target(tmp_path):
    """A relative-target link is not a general workaround (it fails once it
    leaves its top-level directory), so the hint may name it only together
    with that condition."""
    link = _stage_linked_file(tmp_path, "file_link")

    message = yosys_error_message("", _file_not_found_line(link), 1)

    if "relative" in message:
        assert "top-level directory" in message


def test_yosys_error_message_missing_input_file_no_hint(tmp_path):
    """The same line for a path that genuinely does not exist is a different
    failure and is left unchanged."""
    missing = tmp_path / "nope" / "cells.lib"

    message = yosys_error_message("", _file_not_found_line(missing), 1)

    assert message == (
        "yosys equivalence check failed: ERROR: File `"
        f"{missing}' not found or is a directory"
    )


def test_yosys_error_message_unlinked_input_file_no_hint(tmp_path):
    """An existing file with no link in its path gets no hint: a sandboxed
    build reads it, so the engine's own message stands."""
    plain = tmp_path / "cells.lib"
    plain.write_text("library (mini) {};\n", encoding="utf-8")
    assert os.path.realpath(str(plain)) == os.path.abspath(str(plain))

    message = yosys_error_message("", _file_not_found_line(plain), 1)

    assert message == (
        f"yosys equivalence check failed: ERROR: File `{plain}' not found or is "
        "a directory"
    )


def test_yosys_error_message_linked_directory_no_hint(tmp_path):
    """A path that resolves to a directory is not a regular file: no hint."""
    real_dir = tmp_path / "pdk"
    real_dir.mkdir()
    link = tmp_path / "linked"
    link.symlink_to(real_dir)

    message = yosys_error_message("", _file_not_found_line(link), 1)

    assert message == (
        f"yosys equivalence check failed: ERROR: File `{link}' not found or is "
        "a directory"
    )


# --------------------------------------------------------------------------- #
# synthesize's synthesis_error_message via run_synthesize (issue #5804)
# --------------------------------------------------------------------------- #


def test_run_synthesize_stubbed_wasm_trap_hint(tmp_path, monkeypatch):
    """A trap traceback with no yosys ``ERROR:`` line gets the wasm memory
    ceiling hint naming the native-build remedy -- issue #5804."""
    request_path = _setup_success_env(tmp_path, monkeypatch)

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["yosys", "-p", "help abc"]:
            return fake_completed(stdout=_ABC_HELP_WITH_DONT_USE)
        assert cmd[:2] == ["yosys", "-s"]
        return fake_completed(returncode=1, stderr=_WASM_TRAP_TRACEBACK)

    monkeypatch.setattr(synthesize.subprocess, "run", fake_run)

    with pytest.raises(SynthesizeError) as exc_info:
        run_synthesize(request_path)

    message = str(exc_info.value)
    assert message.startswith("yosys exited with code 1:")
    assert "wasm" in message.lower()
    assert "4 GiB" in message
    assert "request.yosys_binary" in message
    assert "KLT_YOSYS_BINARY" in message


def test_run_synthesize_stubbed_wasm_trap_on_stdout_hint(tmp_path, monkeypatch):
    """The trap signature on stdout (not stderr) is still recognised."""
    request_path = _setup_success_env(tmp_path, monkeypatch)

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["yosys", "-p", "help abc"]:
            return fake_completed(stdout=_ABC_HELP_WITH_DONT_USE)
        assert cmd[:2] == ["yosys", "-s"]
        return fake_completed(returncode=1, stdout=_WASM_TRAP_TRACEBACK)

    monkeypatch.setattr(synthesize.subprocess, "run", fake_run)

    with pytest.raises(SynthesizeError) as exc_info:
        run_synthesize(request_path)

    message = str(exc_info.value)
    assert message.startswith("yosys exited with code 1:")
    assert "4 GiB" in message
    assert "KLT_YOSYS_BINARY" in message


def test_run_synthesize_stubbed_error_line_still_wins_over_trap(tmp_path, monkeypatch):
    """A run carrying both a trap traceback and a yosys ``ERROR:`` line
    keeps today's ``ERROR:``-line message -- no trap hint appended."""
    request_path = _setup_success_env(tmp_path, monkeypatch)

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["yosys", "-p", "help abc"]:
            return fake_completed(stdout=_ABC_HELP_WITH_DONT_USE)
        assert cmd[:2] == ["yosys", "-s"]
        return fake_completed(
            returncode=1,
            stderr=_WASM_TRAP_TRACEBACK + "ERROR: Prove terminated abnormally.\n",
        )

    monkeypatch.setattr(synthesize.subprocess, "run", fake_run)

    with pytest.raises(SynthesizeError) as exc_info:
        run_synthesize(request_path)

    message = str(exc_info.value)
    assert message == ("yosys synthesis failed: ERROR: Prove terminated abnormally.")
    assert "4 GiB" not in message


def test_run_synthesize_stubbed_unrelated_tail_unchanged(tmp_path, monkeypatch):
    """Output with neither a trap signature nor an ``ERROR:`` line keeps
    today's tail-of-output message verbatim."""
    request_path = _setup_success_env(tmp_path, monkeypatch)

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["yosys", "-p", "help abc"]:
            return fake_completed(stdout=_ABC_HELP_WITH_DONT_USE)
        assert cmd[:2] == ["yosys", "-s"]
        return fake_completed(
            returncode=2,
            stderr="warning: Dumping selected design.\nsecond line\nthird line\n",
        )

    monkeypatch.setattr(synthesize.subprocess, "run", fake_run)

    with pytest.raises(SynthesizeError) as exc_info:
        run_synthesize(request_path)

    assert str(exc_info.value) == (
        "yosys exited with code 2: warning: Dumping selected design."
        " second line third line"
    )


def test_run_synthesize_stubbed_empty_output_unchanged(tmp_path, monkeypatch):
    """Empty captured output keeps the ``no output captured`` path, and no
    hint is appended (the trap signature cannot be present)."""
    request_path = _setup_success_env(tmp_path, monkeypatch)

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["yosys", "-p", "help abc"]:
            return fake_completed(stdout=_ABC_HELP_WITH_DONT_USE)
        assert cmd[:2] == ["yosys", "-s"]
        return fake_completed(returncode=1)

    monkeypatch.setattr(synthesize.subprocess, "run", fake_run)

    with pytest.raises(SynthesizeError) as exc_info:
        run_synthesize(request_path)

    assert str(exc_info.value) == "yosys exited with code 1: no output captured"
