"""The ``--format text`` error line of ``klt functional-verification`` shows
the caller's strings a message names as escapes, on one line (issue #10824).

A request that cannot run ends in an error whose message names a string the
caller gave or the request holds: the ``request`` or ``--check`` path, an
RTL source, an engine, a testbench module or a Verilog top. Printed raw, an
escape code in one reached the terminal, and a line break -- in a path, an
engine, a module or a top -- added a line that read as a ``[passed]`` or a
``status: pass`` row. The CLI now hands the paths it was given, and the
request values the error carries (``FunctionalVerificationError.carried``,
as ``klt extract`` does), to ``emit_error`` as ``carried``: each of their
control characters shows as an escape on the one line. The JSON
``error.message`` is the message as composed.

The request path is quoted through ``inline_excerpt``, so a path longer
than that excerpt shows is carried as the excerpt too; the loader is shared
with other verbs, whose output does not change.

Hermetic: no simulator is reached -- each request fails while it is
validated. The hostile values and the control-character check are
``test_functional_verification_text_escaping.py``'s.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import functional_verification as fv
from klayout_tools.cli import main
from test_functional_verification_text_escaping import (
    _RAW,
    _SHOWN,
    _TOP,
    _TOP_SHOWN,
    _assert_no_control_characters,
)

#: A missing request path longer than the excerpt of it its error quotes.
_LONG = _RAW + "x" * 220
_LONG_SHOWN = _SHOWN + "x" * (200 - len(_RAW)) + "..."

_CASES = (
    "missing request",
    "long missing request",
    "missing --check file",
    "missing source",
    "unknown engine",
    "unknown module",
    "unknown verilog top",
)
#: The request values each request-file error interpolates, as its error
#: carries them.
_CARRIED = {
    "missing source": (_RAW + ".v",),
    "unknown engine": (_TOP,),
    "unknown module": (_TOP,),
    "unknown verilog top": (_TOP,),
}


def _not_json(value: str) -> str:
    """Why ``value`` is not inline JSON, as the request loader reports it."""
    with pytest.raises(ValueError) as raised:
        json.loads(value)
    return str(raised.value)


def _case(tmp_path, name: str) -> tuple[list[str], str, str]:
    """``(arguments after the verb, error.message, the text line after ``klt
    functional-verification: ``)`` for the error ``name`` names. The request
    file is real and its RTL source exists, so each error is the one ``name``
    says."""
    (tmp_path / "gcd.v").write_text("module gcd; endmodule\n")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "hdl_toplevel": "gcd",
                "sources": [_RAW + ".v" if name == "missing source" else "gcd.v"],
                "testbench": (
                    {"verilog_top": _TOP}
                    if name == "unknown verilog top"
                    else {"module": _TOP if name == "unknown module" else "test_gcd"}
                ),
                **({"engine": _TOP} if name == "unknown engine" else {}),
            }
        )
    )
    neither = " is neither an existing file (file not found) nor valid inline JSON: "
    via = "(request.testbench.module names a Python module resolved via next to "
    return {
        "missing request": (
            [_RAW],
            f"request '{_RAW}'{neither}{_not_json(_RAW)}",
            f"request '{_SHOWN}'{neither}{_not_json(_RAW)}",
        ),
        "long missing request": (
            [_LONG],
            f"request '{_LONG[:200]}...'{neither}{_not_json(_LONG)}",
            f"request '{_LONG_SHOWN}'{neither}{_not_json(_LONG)}",
        ),
        "missing --check file": (
            ["--check", _RAW, str(request)],
            f"file not found: {_RAW}",
            f"file not found: {_SHOWN}",
        ),
        "missing source": (
            [str(request)],
            f"RTL source not found: {_RAW}.v",
            f"RTL source not found: {_SHOWN}.v",
        ),
        "unknown engine": (
            [str(request)],
            f"unsupported engine '{_TOP}' (supported: icarus, verilator)",
            f"unsupported engine '{_TOP_SHOWN}' (supported: icarus, verilator)",
        ),
        "unknown module": (
            [str(request)],
            f"testbench module not found: expected '{tmp_path}/{_TOP}.py' {via}the "
            "request)",
            f"testbench module not found: expected '{tmp_path}/{_TOP_SHOWN}.py' {via}"
            "the request)",
        ),
        "unknown verilog top": (
            [str(request)],
            f"testbench.verilog_top '{_TOP}' is not a module declared in "
            "request.sources",
            f"testbench.verilog_top '{_TOP_SHOWN}' is not a module declared in "
            "request.sources",
        ),
    }[name]


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize("name", _CASES)
def test_error_line_shows_the_callers_strings_escaped(name, fmt, tmp_path, capsys):
    """Each error's message names a string the caller gave or the request
    holds. The ``--format text`` line shows each of its control characters
    as an escape and stays one line; the JSON ``error.message`` is the
    message as composed, and the exit status is the same in either
    format."""
    argv, message, shown = _case(tmp_path, name)

    assert main(["functional-verification", *argv, "--format", fmt]) == 1

    err = capsys.readouterr().err
    _assert_no_control_characters(err)
    if fmt == "json":
        assert json.loads(err) == {
            "schema_version": 1,
            "error": {"command": "functional-verification", "message": message},
        }
    else:
        assert err == f"klt functional-verification: {shown}\n"
        assert message not in err


def test_error_line_keeps_an_ordinary_request_path_as_spelled(tmp_path, capsys):
    """A request path with nothing to escape renders exactly the message the
    JSON envelope carries -- the pre-fix spelling, on one line."""
    missing = tmp_path / "missing.json"
    prefix = f"request '{missing}' is neither an existing file (file not found)"

    assert main(["functional-verification", str(missing), "--format", "json"]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert message.startswith(prefix)

    assert main(["functional-verification", str(missing)]) == 1
    assert capsys.readouterr().err == f"klt functional-verification: {message}\n"


@pytest.mark.parametrize("name", sorted(_CARRIED))
def test_error_carries_the_request_values_its_message_names(name, tmp_path):
    """The library's error names the request values it interpolated, for the
    CLI's ``--format text`` line to fit; its message -- what a library
    caller and the JSON envelope read -- is as before."""
    [request] = _case(tmp_path, name)[0]

    with pytest.raises(fv.FunctionalVerificationError) as raised:
        fv.run_functional_verification(request)

    assert raised.value.carried == _CARRIED[name]
    assert str(raised.value) == _case(tmp_path, name)[1]
