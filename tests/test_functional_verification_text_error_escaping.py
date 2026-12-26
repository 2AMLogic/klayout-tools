"""The ``--format text`` error line of ``klt functional-verification`` shows
the caller's strings a message names as escapes, on one line (issues #10824,
#10926).

A request that cannot run ends in an error whose message names a string the
caller gave or the request holds: the ``request``, ``--check``, ``--mutations``,
``--base-dir``, ``--outdir`` and ``--pdk-root`` paths, the ``--pdk`` variant,
an RTL source, an engine, a testbench module, a Verilog top, the
``options.initial_state`` netlist and the state elements of the netlist it
names, or the working directory and inputs of a ``testbench.command``.
Printed raw, an escape code in one reached the terminal, and a line break --
in a path, an engine, a module or a top -- added a line that read as a
``[passed]`` or a ``status: pass`` row. The CLI now hands the paths it was
given, and the request values the error carries
(``FunctionalVerificationError.carried``, as ``klt extract`` does), to
``emit_error`` as ``carried``: each of their control characters shows as an
escape on the one line. A message quotes ``--outdir`` and ``--pdk-root``
resolved and a request ``--base-dir`` as the request's absolute directory, so
those cases spell the path with a trailing slash, which resolution drops: the
form the message interpolates is the one carried. The JSON ``error.message``
is the message as composed.

The request path is quoted through ``inline_excerpt``, so a path longer
than that excerpt shows is carried as the excerpt too; the loader is shared
with other verbs, whose output does not change.

Hermetic: no simulator is reached -- each request fails while it is
validated, or while the initial-state shim reads its netlist, ahead of the
first build -- and the host's ``$PDK`` selects no variant for the PDK
lookup, whose search the ``--pdk-root`` cases pin. The hostile values and
the control-character check are ``test_functional_verification_text_escaping.py``'s.
"""

from __future__ import annotations

import json
import os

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

#: A hostile instance name of a gate-level netlist, and a hostile module name
#: of one that does not parse, with the spelling the text line gives them.
#: Neither holds a line break or a carriage return: each ends a Verilog
#: escaped identifier.
_NAME = "u\x1b[31mA\x07B\x7fC\x9bD"
_NAME_SHOWN = "u\\x1b[31mA\\x07B\\x7fC\\x9bD"

_MODELS = "module cell (a, b);\n  input a; output b;\nendmodule\n"
_NETLISTS = {
    "cannot drive": (
        f"module gcd (a, b);\n  input a; output b;\n"
        f"  hardmacro \\{_NAME} (.A(a), .Q(b));\nendmodule\n"
    ),
    "netlist parse error": f"module \\{_NAME} (a;\nendmodule\n",
}
_PDK_BLOCK = {"cell_library": "sky130_fd_sc_hd"}
_REQUESTS = {
    "unknown engine": {"engine": _TOP},
    "unknown module": {"testbench": {"module": _TOP}},
    "unknown verilog top": {"testbench": {"verilog_top": _TOP}},
    "--pdk": {"pdk": _PDK_BLOCK},
    "--pdk-root": {"pdk": _PDK_BLOCK},
    "initial_state netlist not found": {
        "options": {"initial_state": {"mode": "x", "netlist": _RAW + ".v"}}
    },
    "command cwd is not a directory": {
        "testbench": {"command": {"argv": ["true"], "inputs": ["gcd.v"], "cwd": _RAW}}
    },
    "command input not found": {
        "testbench": {"command": {"argv": ["true"], "inputs": [_RAW + ".v"]}}
    },
    **{
        name: {
            "sources": ["models.v", "net.v"],
            "options": {"initial_state": {"mode": "x", "netlist": "net.v"}},
        }
        for name in _NETLISTS
    },
}

#: The errors raised while the initial-state shim reads the request's netlist.
_INITIAL_STATE_CASES = tuple(_NETLISTS)

_REQUEST_CASES = (
    "missing request",
    "long missing request",
    "missing --check file",
    "missing source",
    "unknown engine",
    "unknown module",
    "unknown verilog top",
    "initial_state netlist not found",
    "command cwd is not a directory",
    "command input not found",
    *_INITIAL_STATE_CASES,
)
_OPTION_CASES = (
    "missing --mutations file",
    "--mutations is a directory",
    "--base-dir is not a directory",
    "--base-dir module not found",
    "--outdir under a file",
    "--pdk",
    "--pdk-root",
)
_CASES = _REQUEST_CASES + _OPTION_CASES

#: The request values each request-file error interpolates, as its error
#: carries them; ``{tmp}`` is the request's directory, for the one the
#: message names resolved.
_CARRIED = {
    "missing source": (_RAW + ".v",),
    "unknown engine": (_TOP,),
    "unknown module": (_TOP,),
    "unknown verilog top": (_TOP,),
    "command cwd is not a directory": ("{tmp}/" + _RAW,),
    "command input not found": (_RAW + ".v",),
}

_PDK_HINT = (
    "Point $PDK_ROOT (or --pdk-root) at an install, or install one, e.g. "
    "`ciel enable --pdk-family sky130 <version>` (or build open_pdks with "
    "`make install`)."
)


def _not_json(value: str) -> str:
    """Why ``value`` is not inline JSON, as the request loader reports it."""
    with pytest.raises(ValueError) as raised:
        json.loads(value)
    return str(raised.value)


def _stage(tmp_path, name: str):
    """The request file for ``name`` and the files around it, so each error is
    the one ``name`` says: its RTL source exists, its testbench module is
    importable, and a netlist, a base directory or a blocked path is where
    the case needs one."""
    (tmp_path / "gcd.v").write_text("module gcd; endmodule\n")
    (tmp_path / "test_gcd.py").write_text("# stub\n")
    (tmp_path / "models.v").write_text(_MODELS)
    if name in _NETLISTS:
        (tmp_path / "net.v").write_text(_NETLISTS[name])
    base = tmp_path / f"base{_TOP}"
    if name == "--base-dir module not found":
        base.mkdir(exist_ok=True)
        (base / "gcd.v").write_text("module gcd; endmodule\n")
    (tmp_path / f"dir{_TOP}").mkdir(exist_ok=True)
    (tmp_path / f"file{_TOP}").write_text("x")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "hdl_toplevel": "gcd",
                "sources": [_RAW + ".v"] if name == "missing source" else ["gcd.v"],
                "testbench": {"module": "test_gcd"},
                **_REQUESTS.get(name, {}),
            }
        )
    )
    return request


def _request_cases(tmp_path, request) -> dict[str, tuple[list[str], str, str]]:
    """``(arguments after the verb, error.message, the text line after ``klt
    functional-verification: ``)`` per request-file error."""
    neither = " is neither an existing file (file not found) nor valid inline JSON: "
    via = "(request.testbench.module names a Python module resolved via next to "
    netlist = tmp_path / "net.v"
    outdir = str(tmp_path / "out")
    statement = _NETLISTS["netlist parse error"].split("\n")[0]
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
        "initial_state netlist not found": (
            [str(request)],
            f"request.options.initial_state.netlist '{tmp_path}/{_RAW}.v' not found",
            f"request.options.initial_state.netlist '{tmp_path}/{_SHOWN}.v' not found",
        ),
        "command cwd is not a directory": (
            [str(request)],
            f"testbench.command.cwd is not a directory: {tmp_path}/{_RAW}",
            f"testbench.command.cwd is not a directory: {tmp_path}/{_SHOWN}",
        ),
        "command input not found": (
            [str(request)],
            f"command input not found: {_RAW}.v",
            f"command input not found: {_SHOWN}.v",
        ),
        "cannot drive": (
            [str(request), "--outdir", outdir],
            f"options.initial_state cannot drive 1 state element(s): "
            f"{_NAME} (hardmacro: hard_macro)",
            f"options.initial_state cannot drive 1 state element(s): "
            f"{_NAME_SHOWN} (hardmacro: hard_macro)",
        ),
        "netlist parse error": (
            [str(request), "--outdir", outdir],
            f"options.initial_state: cannot parse netlist {str(netlist)!r}: "
            f"'module \\{_NAME}' declaration's port list is not closed: "
            f"{statement!r}",
            f"options.initial_state: cannot parse netlist {str(netlist)!r}: "
            f"'module \\{_NAME_SHOWN}' declaration's port list is not closed: "
            f"{statement!r}",
        ),
    }


def _option_cases(tmp_path, request) -> dict[str, tuple[list[str], str, str]]:
    """The same per CLI-option error. ``--outdir``, ``--pdk-root`` and an
    existing ``--base-dir`` are quoted resolved, so each is spelled with a
    trailing slash that resolution drops; the PDK search is pinned to
    ``--pdk-root``, so no install of the host enters the message."""
    base = tmp_path / f"base{_TOP}"
    out = tmp_path / f"file{_TOP}" / "sub"
    root = tmp_path / f"root{_TOP}"
    with pytest.raises(OSError) as raised:
        os.makedirs(out, exist_ok=True)
    tail = str(raised.value)
    return {
        "missing --mutations file": (
            [str(request), "--mutations", str(tmp_path / f"{_RAW}.json")],
            f"mutation proposals file not found: {tmp_path}/{_RAW}.json",
            f"mutation proposals file not found: {tmp_path}/{_SHOWN}.json",
        ),
        "--mutations is a directory": (
            [str(request), "--mutations", str(tmp_path / f"dir{_TOP}")],
            f"mutation proposals path is not a file: {tmp_path}/dir{_TOP}",
            f"mutation proposals path is not a file: {tmp_path}/dir{_TOP_SHOWN}",
        ),
        "--base-dir is not a directory": (
            [str(request), "--base-dir", str(tmp_path / _RAW)],
            f"base directory '{tmp_path}/{_RAW}' is not a directory",
            f"base directory '{tmp_path}/{_SHOWN}' is not a directory",
        ),
        "--base-dir module not found": (
            [str(request), "--base-dir", f"{base}/"],
            f"testbench module not found: expected '{base}/test_gcd.py' "
            "(request.testbench.module names a Python module resolved via next to "
            "the request)",
            "testbench module not found: expected "
            f"'{tmp_path}/base{_TOP_SHOWN}/test_gcd.py' "
            "(request.testbench.module names a Python module resolved via next to "
            "the request)",
        ),
        "--outdir under a file": (
            [str(request), "--outdir", f"{out}/"],
            f"could not create output directory '{out}': {tail}",
            f"could not create output directory "
            f"'{tmp_path}/file{_TOP_SHOWN}/sub': {tail}",
        ),
        "--pdk": (
            [str(request), "--pdk", _RAW, "--pdk-root", str(tmp_path)],
            "no supported-layout PDK install providing variant "
            f"'{_RAW}' was found. Searched, in order: --pdk-root flag "
            f"({tmp_path}). {_PDK_HINT}",
            "no supported-layout PDK install providing variant "
            f"'{_SHOWN}' was found. Searched, in order: --pdk-root flag "
            f"({tmp_path}). {_PDK_HINT}",
        ),
        "--pdk-root": (
            [str(request), "--pdk-root", f"{root}/"],
            "no supported-layout PDK install (open_pdks, or a flat single-PDK "
            "install like IHP-Open-PDK's SG13G2) was found. Searched, in order: "
            f"--pdk-root flag ({root}). {_PDK_HINT}",
            "no supported-layout PDK install (open_pdks, or a flat single-PDK "
            "install like IHP-Open-PDK's SG13G2) was found. Searched, in order: "
            f"--pdk-root flag ({tmp_path}/root{_TOP_SHOWN}). {_PDK_HINT}",
        ),
    }


def _case(tmp_path, name: str) -> tuple[list[str], str, str]:
    """``(arguments after the verb, error.message, the text line after ``klt
    functional-verification: ``)`` for the error ``name`` names."""
    request = _stage(tmp_path, name)
    cases = _request_cases if name in _REQUEST_CASES else _option_cases
    return cases(tmp_path, request)[name]


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize("name", _CASES)
def test_error_line_shows_the_callers_strings_escaped(
    name, fmt, tmp_path, capsys, monkeypatch
):
    """Each error's message names a string the caller gave or the request
    holds. The ``--format text`` line shows each of its control characters
    as an escape and stays one line; the JSON ``error.message`` is the
    message as composed, and the exit status is the same in either
    format. The host's ``$PDK`` is unset, so it selects no variant for the
    PDK lookup."""
    monkeypatch.delenv("PDK", raising=False)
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

    assert raised.value.carried == tuple(
        value.format(tmp=tmp_path) for value in _CARRIED[name]
    )
    assert str(raised.value) == _case(tmp_path, name)[1]


def test_error_carries_the_mutations_path_its_message_names(tmp_path):
    """A missing ``--mutations`` file is named as it was given, for the
    ``--format text`` line to fit; the message is as before."""
    [request, _, proposals] = _case(tmp_path, "missing --mutations file")[0]

    with pytest.raises(fv.FunctionalVerificationError) as raised:
        fv.run_functional_verification_with_mutations(request, proposals)

    assert raised.value.carried == (proposals,)
    assert str(raised.value) == _case(tmp_path, "missing --mutations file")[1]


@pytest.mark.parametrize("name", _INITIAL_STATE_CASES)
def test_initial_state_error_carries_its_message_whole(name, tmp_path):
    """An ``options.initial_state`` diagnostic may hold a name or a quote read
    from the netlist, so its error carries its message whole: the text line
    escapes every control character in it, and a library caller reads the
    message as composed."""
    [request, _, outdir] = _case(tmp_path, name)[0]

    with pytest.raises(fv._InitialStateError) as raised:
        fv.run_functional_verification(request, output_dir=outdir)

    assert raised.value.carried == (str(raised.value),)
    assert str(raised.value) == _case(tmp_path, name)[1]


def test_no_sequential_cell_error_carries_the_top_it_names(tmp_path, monkeypatch):
    """``netlist module '…' has no sequential cell`` names the request's top,
    and carries its message whole like every initial-state diagnostic. A
    control character cannot reach it through a request -- the netlist parser
    sanitises a module name before the top is compared with it -- so the
    raise site is exercised on its own."""
    monkeypatch.setattr(fv, "sequential_elements", lambda *args, **kwargs: ([], []))
    top = _TOP

    with pytest.raises(fv._InitialStateError) as raised:
        fv._write_initial_state_shim(
            {"netlist": "net.v", "clock": None},
            sources=[],
            hdl_toplevel=top,
            output_dir=str(tmp_path),
            scope="gcd",
            renamed=[],
        )

    assert str(raised.value) == (
        f"options.initial_state: netlist module '{top}' has no sequential cell "
        "(per request.sources' cell models)"
    )
    assert raised.value.carried == (str(raised.value),)
