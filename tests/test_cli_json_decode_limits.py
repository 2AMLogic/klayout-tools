"""Regressions for JSON decoder limits in the CLI readers outside the shared
request loaders (issue #10483).

CPython's JSON decoder fails in two ways that are not a
``json.JSONDecodeError``: a document nested past the interpreter's recursion
budget raises ``RecursionError``, and an integer literal longer than
``sys.get_int_max_str_digits()`` (4300 by default) raises a plain
``ValueError``. #6233 and #10451 closed both for the shared ``_paths``
loaders. Four readers decode with their own ``json.load``/``json.loads`` and
caught only ``JSONDecodeError``: ``cli/_parsing.load_json_path_or_inline``
and ``load_region`` (the path-or-inline and region flags of ``klt precheck``,
``klt clip`` and their siblings; the region parser is implemented in
``_region_box`` alongside the grid conversion), ``report._read_envelope`` and
``_report_verify.load_committed_report`` (every verb's ``--check``). Either
document escaped them as a traceback instead of the error envelope
``docs/json-contract.md`` promises.

The outer ``keepout-check --allow`` object reader had the same decoder-limit
gap before handing its bbox to ``load_region`` (issue #11240).

Like ``test_request_loading_errors.py``, these pin the envelope and the
caller's own error class, not the message wording. Where the criteria ask
that the message identify its flag or input source, only that phrase is
asserted. An ordinary syntax error runs as a control through the same
parametrisations: the widened handler must keep the wording it always got.
"""

from __future__ import annotations

import functools
import io
import json
import os
import sys

import klayout.db as kdb
import pytest

from klayout_tools import report
from klayout_tools._report_verify import load_committed_report
from klayout_tools.cli import main
from klayout_tools.cli._parsing import load_json_path_or_inline, load_region

_DEPTH = 1_000_000

#: ``\xff\xfe`` is a UTF-16 BOM: valid JSON once decoded as UTF-16, and not
#: decodable as UTF-8 at all -- so it reaches the read error, never the
#: JSON parse error.
_NON_UTF8 = b'\xff\xfe{"x": []}'

_skip_as_root = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root reads unreadable files",
)


class _LoaderError(Exception):
    """Stand-in for a caller's own error class (``PrecheckError`` et al.)."""


@pytest.fixture(scope="module")
def too_deep():
    """``{"x": [[[...]]]}`` nested 1,000,000 levels. The depth a decoder
    tolerates varies with the Python version and the stack it has left, so
    the fixture checks this one really is past it."""
    document = '{"x": ' + "[" * _DEPTH + "]" * _DEPTH + "}"
    with pytest.raises(RecursionError):
        json.loads(document)
    return document


@pytest.fixture(scope="module")
def long_int():
    """A bbox with an edge one digit past the limit: valid JSON syntax that
    ``json`` still refuses, with a ``ValueError`` that is not a
    ``JSONDecodeError``."""
    if not hasattr(sys, "get_int_max_str_digits") or not sys.get_int_max_str_digits():
        pytest.skip("this Python has no active integer string conversion limit")
    edge = "9" * (sys.get_int_max_str_digits() + 1)
    document = f'{{"bbox": [0, 0, {edge}, 1]}}'
    with pytest.raises(ValueError) as excinfo:
        json.loads(document)
    assert not isinstance(excinfo.value, json.JSONDecodeError)
    return document


@pytest.fixture(scope="module")
def malformed():
    """The control: an ordinary syntax error, a ``JSONDecodeError``."""
    return "{not json"


@pytest.fixture(params=["too_deep", "long_int", "malformed"])
def rejected(request):
    """Each document the decoder refuses: the two without a
    ``JSONDecodeError``, and the control."""
    return request.getfixturevalue(request.param)


def _empty_gds(tmp_path) -> str:
    """A layout for ``klt precheck``/``klt clip`` to be pointed at. Both
    commands resolve their JSON flag before opening it, so its content never
    matters here."""
    layout = kdb.Layout()
    layout.create_cell("TOP")
    path = tmp_path / "top.gds"
    layout.write(str(path))
    return str(path)


def _square_gds(tmp_path) -> str:
    """A layout for the region flags to be pointed at once their value has
    parsed: KLayout's default 0.001 um dbu, and one 10 um square on 1/0 in
    ``TOP`` -- the placed geometry ``klt keepout-check --cells TOP`` needs
    for a guard before it converts an ``--allow`` box."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 10000, 10000))
    path = tmp_path / "top.gds"
    layout.write(str(path))
    return str(path)


def _write(tmp_path, document: str) -> str:
    path = tmp_path / "document.json"
    path.write_text(document, encoding="utf-8")
    return str(path)


# --------------------------------------------------------------------------- #
# CLI surface: exit 1, one envelope on stderr, nothing on stdout
# --------------------------------------------------------------------------- #

#: ``(argv with ``<doc>`` where the document goes, how the document is
#: passed, the phrases ``error.message`` must contain)``. A ``file`` source
#: additionally expects the message to name the document's path.
_CLI_CASES = [
    pytest.param(
        ["precheck", "<gds>", "--allowed-layers", "<doc>"],
        "file",
        ("--allowed-layers",),
        id="precheck-allowed-layers-file",
    ),
    pytest.param(
        ["precheck", "<gds>", "--allowed-layers", "<doc>"],
        "inline",
        ("--allowed-layers",),
        id="precheck-allowed-layers-inline",
    ),
    pytest.param(
        ["clip", "<gds>", "--region", "<doc>", "-o", "<out>"],
        "inline",
        ("--region",),
        id="clip-region-inline",
    ),
    pytest.param(
        [
            "keepout-check",
            "<gds>",
            "--forbidden",
            "[[2,0]]",
            "--margin",
            "0",
            "--region",
            "[0,0,1,1]",
            "--allow",
            "<doc>",
        ],
        "inline",
        ("--allow",),
        id="keepout-check-allow-inline",
    ),
    pytest.param(["report", "<doc>"], "file", (), id="report-file"),
    pytest.param(["report", "-"], "stdin", ("stdin",), id="report-stdin"),
    pytest.param(["drc", "--check", "<doc>"], "file", (), id="drc-check-file"),
]


@pytest.mark.parametrize(("argv", "source", "phrases"), _CLI_CASES)
def test_cli_rejected_json_emits_one_error_envelope(
    argv, source, phrases, rejected, tmp_path, monkeypatch, capsys
):
    path = tmp_path / "document.json"
    document = rejected
    if source == "file":
        path.write_text(rejected, encoding="utf-8")
        document = str(path)
    elif source == "stdin":
        monkeypatch.setattr(sys, "stdin", io.StringIO(rejected))

    argv = [
        document
        if arg == "<doc>"
        else _empty_gds(tmp_path)
        if arg == "<gds>"
        else str(tmp_path / "out.gds")
        if arg == "<out>"
        else arg
        for arg in argv
    ]
    exit_code = main([*argv, "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    # The whole of stderr is one JSON document: an envelope and no traceback.
    error = json.loads(captured.err)["error"]
    assert error["command"] == argv[0]
    message = error["message"]
    assert len(message) < 1_000
    for phrase in phrases:
        assert phrase in message
    if source == "file":
        assert document in message


#: A box whose right edge is a 350-digit integer: short enough for ``json`` to
#: decode as an ``int``, too large for a ``float`` (issue #10721).
_HUGE_BOX = f"[0, 0, {'9' * 350}, 20]"

#: ``(verb and the other flags it needs to reach its box conversion, the region
#: flag)``, one per ``load_region`` caller.
_REGION_CASES = [
    ("clip -o <out>", "--region"),
    ("cut --remove-layer 1/0 -o <out>", "--remove-box"),
    ("fill --pdk sky130 --layers [[68,20]] --spacing 0.2 -o <out>", "--extent"),
    (
        "fill --pdk sky130 --layers [[68,20]] --spacing 0.2 --extent 0,0,5,5 -o <out>",
        "--exclude",
    ),
    ("inspect", "--window"),
    ("polygons", "--region"),
    ('components --conductors [{"name":"m1","layer":[1,0]}]', "--region"),
    ("keepout-check --forbidden [[1,0]] --margin 1", "--region"),
    ("keepout-check --forbidden [[1,0]] --margin 1 --cells TOP", "--allow"),
    # The fixture has no 2/0: an allowance no checked layer uses is still read.
    ("keepout-check --forbidden [[2,0]] --margin 0 --region [0,0,1,1]", "--allow"),
    ("ring-check --layers [[1,0]]", "--region"),
    ("tap-distance --subject 1/0 --taps 2/0 --max-distance-um 1", "--region"),
]

_REGION_IDS = [f"{command.split()[0]}{flag}" for command, flag in _REGION_CASES]
_REGION_IDS[_REGION_IDS.index("keepout-check--allow") + 1] += "-absent-layer"


def _flag_value(flag: str, box: str) -> str:
    """``box`` as ``flag`` spells it: ``--exclude`` takes an array of boxes
    and ``--allow`` an object with a ``bbox``."""
    if flag == "--exclude":
        return f"[{box}]"
    return f'{{"bbox": {box}}}' if flag == "--allow" else box


@pytest.mark.parametrize(("command", "flag"), _REGION_CASES, ids=_REGION_IDS)
def test_cli_region_edge_too_large_for_a_float_emits_one_error_envelope(
    command, flag, tmp_path, capsys
):
    verb, *rest = command.replace("<out>", str(tmp_path / "out.gds")).split()
    argv = [
        verb,
        _square_gds(tmp_path),
        *rest,
        flag,
        _flag_value(flag, _HUGE_BOX),
        "--format",
        "json",
    ]
    exit_code = main(argv)

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == verb
    assert flag in error["message"]
    assert "too large" in error["message"]
    assert len(error["message"]) < 1_000


#: An edge the 0.001 um fixture grid cannot hold (``1e7`` um is ``1e10`` dbu,
#: past KLayout's 32-bit maximum), and what refuses it.
_GRID_RANGE = [
    pytest.param("NaN", "four finite numbers", id="nan"),
    pytest.param("Infinity", "four finite numbers", id="infinity"),
    pytest.param("-Infinity", "four finite numbers", id="-infinity"),
    pytest.param("1e400", "four finite numbers", id="overflowing-exponent"),
    pytest.param("1e7", "exceeds the layout grid range", id="moderate-overflow"),
    pytest.param("1e300", "exceeds the layout grid range", id="huge-overflow"),
]


@pytest.mark.parametrize(("edge", "phrase"), _GRID_RANGE)
@pytest.mark.parametrize(("command", "flag"), _REGION_CASES, ids=_REGION_IDS)
def test_cli_region_the_layout_cannot_hold_emits_one_error_envelope(
    command, flag, edge, phrase, tmp_path, capsys
):
    """A non-finite edge is refused by ``load_region``; a finite one past the
    layout grid's range is refused where the window becomes a ``kdb.Box``.
    Both used to escape as a traceback (issue #11240), and the verbs that
    write a stream must write none."""
    out = tmp_path / "out.gds"
    verb, *rest = command.replace("<out>", str(out)).split()
    argv = [
        verb,
        _square_gds(tmp_path),
        *rest,
        flag,
        _flag_value(flag, f"[0, 0, {edge}, 1]"),
        "--format",
        "json",
    ]
    exit_code = main(argv)

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == verb
    assert flag in error["message"]
    assert phrase in error["message"]
    assert len(error["message"]) < 1_000
    assert not out.exists()


# --------------------------------------------------------------------------- #
# library surface: the caller's own error class
# --------------------------------------------------------------------------- #


def test_load_json_path_or_inline_file_raises_the_callers_error(rejected, tmp_path):
    """The file form of every path-or-inline flag, ``--allowed-layers`` here."""
    path = _write(tmp_path, rejected)
    with pytest.raises(_LoaderError, match="is not valid JSON") as excinfo:
        load_json_path_or_inline(path, "--allowed-layers", _LoaderError)
    assert "--allowed-layers" in str(excinfo.value)
    assert path in str(excinfo.value)


def test_load_json_path_or_inline_inline_raises_the_callers_error(rejected):
    """The inline form of every path-or-inline flag, ``--allowed-layers`` here.
    The message names the flag and never echoes the value."""
    with pytest.raises(_LoaderError, match="path to a JSON file") as excinfo:
        load_json_path_or_inline(rejected, "--allowed-layers", _LoaderError)
    message = str(excinfo.value)
    assert "--allowed-layers" in message
    assert len(message) < 1_000


def test_load_region_raises_the_callers_error(rejected):
    """The inline form of every region flag, ``--region`` here."""
    with pytest.raises(
        _LoaderError, match="inline JSON array of four numbers"
    ) as excinfo:
        load_region(rejected, _LoaderError)
    message = str(excinfo.value)
    assert "--region" in message
    assert len(message) < 1_000


@pytest.mark.parametrize("sign", ["", "-"])
@pytest.mark.parametrize("digits", [309, 350, 4299])
def test_load_region_edge_too_large_for_a_float_raises_the_callers_error(digits, sign):
    """An integer edge ``json`` decodes but ``float`` cannot hold (#10721)."""
    edge = sign + "9" * digits
    with pytest.raises(_LoaderError, match="too large") as excinfo:
        load_region(f"[0, 0, {edge}, 20]", _LoaderError, "--window")
    message = str(excinfo.value)
    assert "--window" in message
    assert len(message) < 1_000


@pytest.mark.parametrize("edge", ["NaN", "Infinity", "-Infinity", "1e400"])
@pytest.mark.parametrize("position", range(4))
def test_load_region_non_finite_edge_raises_the_callers_error(edge, position):
    """``NaN``, ``Infinity``, ``-Infinity`` and an exponent that overflows to
    infinity, in any of the four positions: ``json`` decodes all four, and
    none can become a database coordinate (issue #11240)."""
    edges = ["0", "0", "20", "20"]
    edges[position] = edge
    with pytest.raises(_LoaderError, match="four finite numbers") as excinfo:
        load_region(f"[{', '.join(edges)}]", _LoaderError, "--window")
    message = str(excinfo.value)
    assert "--window" in message
    assert len(message) < 1_000


@pytest.mark.parametrize("edge", ["NaN", "9" * 350, "1e350"])
def test_load_region_passes_a_non_finite_edge_through_to_whoever_asks(edge):
    """``klt economy --footprint-boundary`` opts out: its engine reports a
    non-finite boundary against the layout's dbu (exit 1), so the parser
    hands one over instead of refusing it as a usage error."""
    box = load_region(
        f"[0, 0, {edge}, 20]",
        _LoaderError,
        "--footprint-boundary",
        parse_int=float,
        require_finite=False,
    )
    assert box is not None
    assert box[:2] == (0.0, 0.0) and box[3] == 20.0
    assert box[2] != box[2] or box[2] == float("inf")


@pytest.mark.parametrize("source", ["file", "stdin"])
def test_build_report_raises_reporterror(rejected, tmp_path, monkeypatch, source):
    if source == "file":
        path = _write(tmp_path, rejected)
        named = path
    else:
        monkeypatch.setattr(sys, "stdin", io.StringIO(rejected))
        path, named = "-", "stdin"
    with pytest.raises(report.ReportError, match="is not valid JSON") as excinfo:
        report.build_report([path])
    assert named in str(excinfo.value)


def test_load_committed_report_raises_the_callers_error(rejected, tmp_path):
    """Every verb's ``--check <report>`` reads its committed report here."""
    path = _write(tmp_path, rejected)
    with pytest.raises(_LoaderError, match="is not valid JSON") as excinfo:
        load_committed_report(path, _LoaderError)
    assert path in str(excinfo.value)


# --------------------------------------------------------------------------- #
# the read-failure messages are unchanged
# --------------------------------------------------------------------------- #

#: Each file-form reader: ``(how to call it with a path, the error it raises,
# what its messages name the input by)``.
_FILE_READERS = [
    pytest.param(
        functools.partial(
            load_json_path_or_inline, flag="--allowed-layers", error_cls=_LoaderError
        ),
        _LoaderError,
        "--allowed-layers",
        id="load_json_path_or_inline",
    ),
    pytest.param(
        lambda path: report.build_report([path]),
        report.ReportError,
        "envelope",
        id="report",
    ),
    pytest.param(
        functools.partial(load_committed_report, error_cls=_LoaderError),
        _LoaderError,
        "request",
        id="load_committed_report",
    ),
]


@pytest.mark.parametrize(("load", "error_cls", "label"), _FILE_READERS)
def test_file_reader_keeps_its_read_failure_message_for_a_non_utf8_file(
    tmp_path, load, error_cls, label
):
    """``UnicodeDecodeError`` is a ``ValueError`` too, so the read-failure
    clause must keep catching it before the widened decode clause does."""
    path = tmp_path / "non-utf8.json"
    path.write_bytes(_NON_UTF8)
    with pytest.raises(error_cls, match="could not read") as excinfo:
        load(str(path))
    assert label in str(excinfo.value)
    assert str(path) in str(excinfo.value)


@_skip_as_root
@pytest.mark.parametrize(("load", "error_cls", "label"), _FILE_READERS)
def test_file_reader_keeps_its_read_failure_message_for_an_unreadable_file(
    tmp_path, load, error_cls, label
):
    path = tmp_path / "noread.json"
    path.write_text("[]", encoding="utf-8")
    path.chmod(0o000)
    with pytest.raises(error_cls, match="could not read") as excinfo:
        load(str(path))
    assert str(path) in str(excinfo.value)
