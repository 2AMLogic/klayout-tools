"""``netlist not found`` and ``unsupported engine`` keep the request's value
on their one line in ``klt sim`` text (issue #10741).

Both messages name a value read from the request file -- its ``netlist``, its
``engine`` -- and a request file is not the tool's own: printed raw, an escape
code in the value drove the terminal and a line break in it added a stderr
line. The text line now shows each control character of that value as an
escape; the JSON envelope keeps the message as composed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools.cli import main
from test_sim_batch import _batch_request, _write_body

#: An escape code that erases the line, a line break, then text a reader
#: would take for a report row.
_PAYLOAD = "x\x1b[2K\nstatus: pass"
_SHOWN = "x\\x1b[2K\\nstatus: pass"

#: Each message as ``klt sim`` composes it, around the value it names.
_MESSAGES = {
    "netlist": "netlist not found: {dir}/{value}",
    "engine": (
        "unsupported engine '{value}' (supported: "
        + ", ".join(sim.SUPPORTED_ENGINES)
        + "); to run a non-SPICE simulator (e.g. iverilog) use a `commands` "
        "request (docs/cli/sim.md)"
    ),
}
_FIELDS = pytest.mark.parametrize("field", sorted(_MESSAGES))


def _error(tmp_path: Path, capsys, field: str, value: str, format: str) -> str:
    """Run a request whose ``field`` is ``value``; return what stderr got."""
    _write_body(tmp_path)
    request = tmp_path / "request.json"
    request.write_text(json.dumps({**_batch_request(tmp_path), field: value}))

    code = main(["sim", str(request), "--backend", "local", "--format", format])

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    return captured.err


@_FIELDS
def test_text_shows_the_value_on_the_one_error_line(tmp_path, capsys, field):
    message = _MESSAGES[field].format(dir=tmp_path, value=_SHOWN)

    assert _error(tmp_path, capsys, field, _PAYLOAD, "text") == f"klt sim: {message}\n"


@_FIELDS
def test_text_for_an_ordinary_value_is_unchanged(tmp_path, capsys, field):
    """Nothing to fit: the line is as it was, printable non-ASCII as spelled."""
    message = _MESSAGES[field].format(dir=tmp_path, value="café")

    assert _error(tmp_path, capsys, field, "café", "text") == f"klt sim: {message}\n"


@_FIELDS
def test_json_keeps_the_message_as_composed(tmp_path, capsys, field):
    """The JSON is the contract: ``error.message`` holds the value as the
    request gave it, and the envelope gains no field."""
    message = _MESSAGES[field].format(dir=tmp_path, value=_PAYLOAD)
    envelope = {"schema_version": 1, "error": {"command": "sim", "message": message}}

    assert _error(tmp_path, capsys, field, _PAYLOAD, "json") == (
        json.dumps(envelope, indent=2) + "\n"
    )


@_FIELDS
def test_a_regrade_shows_the_value_on_the_one_error_line(tmp_path, capsys, field):
    """``--regrade`` re-runs the request through the same ``run_sim``, so it
    meets the same two errors and shows the value the same way."""
    _write_body(tmp_path)
    request = tmp_path / "request.json"
    tightened = {"options": {"tightened_rerun": {"tmax": "25p"}}}
    analysis = {"analysis": {"kind": "tran", "args": "1n 1u"}}
    request.write_text(
        json.dumps(
            {**_batch_request(tmp_path), **tightened, **analysis, field: _PAYLOAD}
        )
    )
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"corners": [{"corner_id": "c0"}]}))

    code = main(
        ["sim", str(request), "--regrade", str(report), "--check-id", "chk",
         "--corner", "c0", "--backend", "local", "--format", "text"]
    )  # fmt: skip

    captured = capsys.readouterr()
    message = _MESSAGES[field].format(dir=tmp_path, value=_SHOWN)
    assert (code, captured.out) == (1, "")
    assert captured.err == f"klt sim: {message}\n"
