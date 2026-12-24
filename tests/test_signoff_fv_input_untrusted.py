"""The inputs of a ``klt functional-verification`` citation are not the
grader's own text or files (issue #10460, review of PR #10473).

A source's ``path`` is copied from the cited report's
``environment.sources[]``, a committed file, so the text report shows each
control character in it as an escape instead of writing it to the terminal.

A request the manifest names is a path the manifest chose. It is read only
when it is a regular file, only up to a fixed size, and a document that
cannot be parsed is not compared: ``/dev/zero`` never ends, opening a FIFO
never returns, and a deeply nested document exhausts the parser's stack.
Each of those grades ``unverifiable_provenance``, as a missing request does.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

import pytest

from klayout_tools import signoff_digital_inputs
from klayout_tools.cli import main
from klayout_tools.cli.signoff_tier_text import print_unverified_graded_citations
from klayout_tools.signoff_digital_inputs import request_sha256
from test_signoff_digital_input_drift import (
    FV,
    REQUEST,
    REQUEST_DOC,
    SOURCES,
    _append,
    _checkout,
    _fv_envelope,
    _grade,
    _manifest,
)
from test_signoff_input_index_basis import _git

#: A source name that clears the screen, starts a row that reads as a met
#: item and returns the cursor to column zero, if it is written as it is.
HOSTILE = "rtl/x\x1b[2J\n    5. [MET] forged\r.v"
HOSTILE_SHOWN = "rtl/x\\x1b[2J\\n    5. [MET] forged\\r.v"

#: Every control character except the line breaks ``klt`` itself writes.
_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")

_ZERO = "/dev/zero"
_needs_zero = pytest.mark.skipif(
    not (os.path.exists(_ZERO) and stat.S_ISCHR(os.stat(_ZERO).st_mode)),
    reason="requires the /dev/zero character device",
)
_needs_fifo = pytest.mark.skipif(
    not hasattr(os, "mkfifo"), reason="requires POSIX FIFOs"
)


# --------------------------------------------------------------------------- #
# The text report escapes what the report and the manifest wrote.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("how", "said"), [("changed", "CHANGED"), ("missing", "NOT COMPARED")]
)
def test_text_report_escapes_a_source_path(tmp_path, capsys, how, said):
    """An ESC and a line break in a source path print as ``\\x1b`` and
    ``\\n`` on the input's own line, whether the source changed or could not
    be compared."""
    repo = _checkout(tmp_path)
    (repo / HOSTILE).write_bytes(b"module x; endmodule\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a source named to drive a terminal")
    envelope = _fv_envelope(repo, sources=(*SOURCES, HOSTILE))
    (repo / FV).write_text(json.dumps(envelope))
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(_manifest(repo)))
    if how == "changed":
        _append(repo, HOSTILE)
    else:
        (repo / HOSTILE).unlink()
        _append(repo, SOURCES[0])

    main(["signoff", "--manifest", str(manifest), "--format", "text"])
    out = capsys.readouterr().out

    assert f"        input {said} (source): {HOSTILE_SHOWN} -- " in out
    assert not _CONTROL.search(out)
    assert not any(line.startswith("    5. [MET]") for line in out.splitlines())


def test_text_report_escapes_a_named_request_path(tmp_path, capsys):
    """The ``request`` value is the manifest's own text, printed on the same
    line as a source path."""
    repo = _checkout(tmp_path)
    named = str(repo / "evidence" / "gone\x1b[31m\n.json")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(_manifest(repo, request=named)))

    main(["signoff", "--manifest", str(manifest), "--format", "text"])
    out = capsys.readouterr().out

    shown = str(repo / "evidence" / "gone\\x1b[31m\\n.json")
    assert f"        input NOT COMPARED (request): {shown} -- " in out
    assert not _CONTROL.search(out)


def test_input_line_escapes_the_role_too(capsys):
    """The grader writes ``role``, but the line is fitted whole: a report
    that reaches the renderer by another route gets the same treatment."""
    entry = {"role": "sou\x1brce", "path": "rtl/a\tb.v", "status": "stale"}

    print_unverified_graded_citations({"detail": {"fv_inputs": [entry]}})

    assert capsys.readouterr().out == (
        "        input CHANGED (sou\\x1brce): rtl/a\\tb.v"
        " -- recorded hash no longer matches\n"
    )


# --------------------------------------------------------------------------- #
# A named request is read only as a bounded regular file.
# --------------------------------------------------------------------------- #


def _not_compared(repo: Path, named: str) -> None:
    """``named`` grades as a request that could not be compared."""
    _, item = _grade(repo, request=named)

    assert (item["status"], item["reason"]) == ("unmet", "unverifiable_provenance")
    assert item["detail"]["fv_inputs"][-1] == {
        "role": "request",
        "path": named,
        "sha256": request_sha256(REQUEST_DOC),
        "status": "unverifiable",
    }


@pytest.fixture
def never_opened(monkeypatch):
    """Fail the test, rather than fill memory or block it, if the grader
    opens the named request: a read of ``/dev/zero`` never ends and an open
    of a FIFO with no writer never returns. The module's ``open`` is the
    builtin, looked up through its globals."""

    def refuse(path, *args, **kwargs):
        raise AssertionError(f"opened a request that is not a regular file: {path}")

    monkeypatch.setattr(signoff_digital_inputs, "open", refuse, raising=False)


@_needs_zero
def test_device_named_as_the_request_is_not_read(tmp_path, never_opened):
    _not_compared(_checkout(tmp_path), _ZERO)


@_needs_zero
def test_tracked_symlink_to_a_device_is_not_read(tmp_path, never_opened):
    """The git index tracks the link, so the index filter keeps it."""
    repo = _checkout(tmp_path)
    link = repo / "evidence" / "zero.json"
    link.symlink_to(_ZERO)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a request that is a link to a device")

    _not_compared(repo, str(link))


@_needs_fifo
def test_fifo_named_as_the_request_is_not_read(tmp_path, never_opened):
    """Outside the checkout, where the index filter does not apply."""
    repo = _checkout(tmp_path)
    fifo = tmp_path / "request.fifo"
    os.mkfifo(fifo)

    _not_compared(repo, str(fifo))


def test_request_over_the_size_bound_is_not_compared(tmp_path, monkeypatch):
    """The digest is of the parsed document, so the read is bounded: a
    request one byte over the bound is not compared, one at it is."""
    repo = _checkout(tmp_path)
    size = (repo / REQUEST).stat().st_size
    monkeypatch.setattr(signoff_digital_inputs, "REQUEST_MAX_BYTES", size)

    assert _grade(repo, request=str(repo / REQUEST))[1]["status"] == "met"

    monkeypatch.setattr(signoff_digital_inputs, "REQUEST_MAX_BYTES", size - 1)

    _not_compared(repo, str(repo / REQUEST))


def test_request_nested_past_the_parser_is_not_compared(tmp_path):
    """A document the JSON parser gives up on raises ``RecursionError``,
    which is not a ``ValueError``; it is still a request that was not read."""
    repo = _checkout(tmp_path)
    (repo / REQUEST).write_text("[" * 200_000 + "]" * 200_000)

    _not_compared(repo, str(repo / REQUEST))


def test_request_that_is_not_utf8_is_not_compared(tmp_path):
    repo = _checkout(tmp_path)
    (repo / REQUEST).write_bytes(json.dumps(REQUEST_DOC).encode("utf-16"))

    _not_compared(repo, str(repo / REQUEST))
