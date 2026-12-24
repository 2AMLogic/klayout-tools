"""Regressions for `klt` verbs' JSON input loading (issues #5485, #5540).

A family of hand-rolled "open a JSON file, `json.load` it, wrap the failure"
readers kept drifting from the shared `_paths.load_request_json` by dropping
one of its `except` clauses -- usually `UnicodeDecodeError`, which is a
`ValueError` but neither an `OSError` nor a `json.JSONDecodeError`, so
`except (OSError, json.JSONDecodeError)` lets it through. A non-UTF-8 input
file then escaped as a raw `UnicodeDecodeError` traceback, breaking the rule
in `docs/json-contract.md` that every verb reports through the shared error
envelope. #5485 fixed the two `eval`/`yield-sensitivity` copies; #5540
routed the remaining readers onto the shared loader (or, where a
flag-specific message or a path-or-inline shape matters, widened their
`except` in place).

These tests pin the envelope, not the message wording -- `error.message` is
not a contracted field. They assert what the contract does promise: the
caller's own error class from the library surface, and exit 1 plus a
parseable envelope naming the command from the CLI surface.
"""

from __future__ import annotations

import io
import json
import os
import sys

import pytest

from klayout_tools import (
    _report_verify,
    arith_gen,
    draw,
    env_provenance,
    gen,
    gen_compose,
    socket_check,
    tap_distance,
)
from klayout_tools._paths import load_spec_json
from klayout_tools.cli import main
from klayout_tools.cli._parsing import load_json_path_or_inline
from klayout_tools.cli._request_file import RequestFileError, load_request_file
from klayout_tools.erc_spec import ErcError
from klayout_tools.eval import EvalError, run_eval
from klayout_tools.mom import MomError
from klayout_tools.power import PowerError
from klayout_tools.yield_sensitivity import SensitivityError, run_sensitivity

#: `\xff\xfe` is a UTF-16 BOM: valid JSON once decoded as UTF-16, and not
#: decodable as UTF-8 at all -- so it reaches the decode error rather than
#: the JSON parse error.
_NON_UTF8 = b'\xff\xfe{"gates":[]}'

_MINIMAL_DESCRIPTOR = {
    "gates": [{"check": "drc", "args": {"file": "${layout}", "deck": "sky130"}}],
    "objective": {
        "check": "layout-metrics",
        "metric": "cell_count",
        "polarity": "minimize",
        "args": {"block": "${block}"},
    },
}

_skip_as_root = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root reads unreadable files",
)


def _error_envelope(capsys) -> dict:
    """Parse the JSON error envelope the CLI writes to stderr."""
    return json.loads(capsys.readouterr().err)


@pytest.fixture(scope="module")
def deeply_nested_request():
    # Decoder depth limits vary by Python version and available stack space.
    document = "[" * 1_000_000 + "]" * 1_000_000
    with pytest.raises(RecursionError):
        json.loads(document)
    return document


@pytest.mark.parametrize(
    ("argv", "source"),
    [
        pytest.param(["route"], "file", id="route-file"),
        pytest.param(["gen-compose"], "file", id="gen-compose-file"),
        pytest.param(["layout-plan", "execute"], "file", id="layout-plan-execute-file"),
        pytest.param(["eval"], "file", id="eval-file"),
        pytest.param(["formal"], "stdin", id="formal-stdin"),
        pytest.param(["formal"], "inline", id="formal-inline"),
    ],
)
def test_cli_deeply_nested_request_emits_an_error_envelope(
    argv, source, deeply_nested_request, tmp_path, monkeypatch, capsys
):
    request_arg = deeply_nested_request
    if source == "file":
        path = tmp_path / "deep.json"
        path.write_text(deeply_nested_request, encoding="utf-8")
        request_arg = str(path)
    elif source == "stdin":
        monkeypatch.setattr(sys, "stdin", io.StringIO(deeply_nested_request))
        request_arg = "-"

    assert main([*argv, request_arg, "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["command"] == argv[0]


# --------------------------------------------------------------------------- #
# klt eval -- descriptor and --candidate both resolve through one loader
# --------------------------------------------------------------------------- #


def test_eval_non_utf8_descriptor_raises_evalerror(tmp_path):
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)
    with pytest.raises(EvalError, match="could not read"):
        run_eval(str(path))


@_skip_as_root
def test_eval_unreadable_descriptor_raises_evalerror(tmp_path):
    path = tmp_path / "noread.json"
    path.write_text(json.dumps(_MINIMAL_DESCRIPTOR), encoding="utf-8")
    path.chmod(0o000)
    with pytest.raises(EvalError, match="could not read"):
        run_eval(str(path))


def test_eval_non_utf8_candidate_raises_evalerror(tmp_path):
    """`--candidate` goes through the same loader, so it gains the same
    coverage -- it used to traceback identically."""
    descriptor = tmp_path / "descriptor.json"
    descriptor.write_text(json.dumps(_MINIMAL_DESCRIPTOR), encoding="utf-8")
    candidate = tmp_path / "bad_candidate.json"
    candidate.write_bytes(b'\xff\xfe{"layout":"x.gds"}')
    with pytest.raises(EvalError, match="could not read"):
        run_eval(str(descriptor), str(candidate))


def test_eval_cli_non_utf8_descriptor_emits_an_error_envelope(tmp_path, capsys):
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)

    exit_code = main(["eval", str(path), "--format", "json"])

    assert exit_code == 1
    error = _error_envelope(capsys)["error"]
    assert error["command"] == "eval"
    assert "could not read" in error["message"]


@_skip_as_root
def test_eval_cli_unreadable_descriptor_emits_an_error_envelope(tmp_path, capsys):
    path = tmp_path / "noread.json"
    path.write_text(json.dumps(_MINIMAL_DESCRIPTOR), encoding="utf-8")
    path.chmod(0o000)

    exit_code = main(["eval", str(path), "--format", "json"])

    assert exit_code == 1
    error = _error_envelope(capsys)["error"]
    assert error["command"] == "eval"
    assert "could not read" in error["message"]


# --------------------------------------------------------------------------- #
# klt yield-sensitivity -- the samples document
# --------------------------------------------------------------------------- #


def test_yield_sensitivity_non_utf8_samples_raises_sensitivityerror(tmp_path):
    path = tmp_path / "bad.json"
    path.write_bytes(b'\xff\xfe{"measurements":[]}')
    with pytest.raises(SensitivityError, match="could not read"):
        run_sensitivity(str(path))


@_skip_as_root
def test_yield_sensitivity_unreadable_samples_raises_sensitivityerror(tmp_path):
    """Already an error before issue #5485 (the copy did catch `OSError`) --
    pinned here so routing through the shared loader cannot regress it."""
    path = tmp_path / "noread.json"
    path.write_text(json.dumps({"measurements": []}), encoding="utf-8")
    path.chmod(0o000)
    with pytest.raises(SensitivityError, match="could not read"):
        run_sensitivity(str(path))


def test_yield_sensitivity_cli_non_utf8_samples_emits_an_error_envelope(
    tmp_path, capsys
):
    path = tmp_path / "bad.json"
    path.write_bytes(b'\xff\xfe{"measurements":[]}')

    exit_code = main(["yield-sensitivity", str(path), "--format", "json"])

    assert exit_code == 1
    error = _error_envelope(capsys)["error"]
    assert error["command"] == "yield-sensitivity"
    assert "could not read" in error["message"]


def test_yield_sensitivity_still_names_a_missing_samples_file(tmp_path):
    """The verb-specific "samples file not found" wording is kept locally --
    the shared loader's own message does not name the document."""
    with pytest.raises(SensitivityError, match="samples file not found"):
        run_sensitivity(str(tmp_path / "nope.json"))


# --------------------------------------------------------------------------- #
# issue #5540 -- every remaining reader resolves a non-UTF-8 file into the
# caller's own error class instead of a UnicodeDecodeError traceback
# --------------------------------------------------------------------------- #


def test_load_spec_json_non_utf8_raises_the_callers_error(tmp_path):
    """`klt erc`/`power`/`mom` read their spec through `load_spec_json` --
    the one shared helper that still opened without `encoding=` and caught
    only `(OSError, json.JSONDecodeError)`."""
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)
    with pytest.raises(ValueError, match="could not read spec"):
        load_spec_json(str(path), ValueError)


def test_load_spec_json_malformed_json_raises_the_callers_error(tmp_path):
    """The malformed-JSON direction of the same reader: the except tuple
    must keep the `json.JSONDecodeError` arm alongside the
    `UnicodeDecodeError` one. Dropping it (replacing instead of widening)
    moved the raw traceback from non-UTF-8 input to invalid-JSON input --
    the far more common case, and what CI caught first."""
    path = tmp_path / "bad.json"
    path.write_text("{not json")
    for error_cls in (ErcError, MomError, PowerError):
        with pytest.raises(error_cls, match="is not valid JSON"):
            load_spec_json(str(path), error_cls)


@pytest.mark.parametrize("verb", ["mom", "power"], ids=["mom", "power"])
def test_cli_mom_power_malformed_spec_emits_an_error_envelope(verb, tmp_path, capsys):
    """`klt mom`/`klt power` read their positional spec through the same
    helper before touching the layout file, so a malformed spec is an error
    envelope -- no real layout needed to pin it."""
    path = tmp_path / "bad.json"
    path.write_text("{not json")

    exit_code = main([verb, "whatever.gds", str(path), "--format", "json"])

    assert exit_code == 1
    error = _error_envelope(capsys)["error"]
    assert error["command"] == verb
    assert "not valid JSON" in error["message"]


def test_load_json_path_or_inline_non_utf8_raises_the_callers_error(tmp_path):
    """Shared `--layers`/`--conductors`/... reader for the flag-taking verbs
    (`klt components`, `ring-check`, `keepout-check`, `array-check`, ...)."""
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)
    with pytest.raises(ValueError, match="could not read"):
        load_json_path_or_inline(str(path), "--layers", ValueError)


def test_draw_params_non_utf8_raises_drawerror(tmp_path):
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)
    with pytest.raises(draw.DrawError, match="could not read params file"):
        draw.load_params_arg(str(path))


def test_gen_params_non_utf8_raises_generror(tmp_path):
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)
    with pytest.raises(gen.GenError, match="could not read params file"):
        gen.load_params_arg(str(path))


def test_socket_descriptor_non_utf8_raises_socketcheckerror(tmp_path):
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)
    with pytest.raises(socket_check.SocketCheckError, match="could not read"):
        socket_check.load_socket_descriptor(str(path))


def test_tap_distance_net_spec_non_utf8_raises_tapdistanceerror(tmp_path):
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)
    with pytest.raises(tap_distance.TapDistanceError, match="could not read"):
        tap_distance._load_net_spec(str(path))


def test_arith_gen_cell_map_non_utf8_raises_arithgenerror(tmp_path):
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)
    with pytest.raises(arith_gen.ArithGenError, match="could not read"):
        arith_gen._load_cell_map(str(path))


def test_env_provenance_envelope_non_utf8_raises(tmp_path):
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)
    with pytest.raises(
        env_provenance.EnvironmentProvenanceError, match="could not read"
    ):
        env_provenance._load_json_envelope(str(path))


def test_committed_report_non_utf8_raises_the_callers_error(tmp_path):
    """`klt drc`/`lvs` `--check REPORT` goes through
    `_report_verify.load_committed_report`, which used to catch the two
    exception types in the *wrong* order for this -- either way,
    `UnicodeDecodeError` escaped."""
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)
    with pytest.raises(ValueError, match="could not read"):
        _report_verify.load_committed_report(str(path), ValueError)


def test_generator_report_non_utf8_raises_gencomposeerror(tmp_path):
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)
    with pytest.raises(gen_compose.GenComposeError, match="could not read"):
        gen_compose.load_generator_report_arg(str(path))


def test_cli_load_request_file_non_utf8_raises_requestfileerror(tmp_path):
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)
    with pytest.raises(RequestFileError, match="could not read"):
        load_request_file(str(path))


# --------------------------------------------------------------------------- #
# issue #5540 -- the CLI request reads route through the shared loader, so a
# non-UTF-8 request file is an error envelope, not a traceback. These need no
# layout: the request is read before anything else.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["route"], id="route"),
        pytest.param(["gen-compose"], id="gen-compose"),
        pytest.param(["layout-plan", "execute"], id="layout-plan-execute"),
        pytest.param(
            ["layout-plan", "check", "--layout", "whatever.gds"],
            id="layout-plan-check",
        ),
    ],
)
def test_cli_non_utf8_request_emits_an_error_envelope(argv, tmp_path, capsys):
    path = tmp_path / "bad.json"
    path.write_bytes(_NON_UTF8)

    exit_code = main([*argv, str(path), "--format", "json"])

    assert exit_code == 1
    error = _error_envelope(capsys)["error"]
    assert error["command"] == argv[0]
    assert "could not read" in error["message"]


# --------------------------------------------------------------------------- #
# issue #10428 -- `klt draw`/`klt gen` --params nested deeper than the JSON
# decoder will recurse. The decoder gives up with `RecursionError`, which is a
# `RuntimeError`: no `ValueError` handler catches it, so it used to escape as
# a traceback.
# --------------------------------------------------------------------------- #

#: One million unclosed arrays. Where CPython's decoder gives up depends on the
#: interpreter: about 1,000 levels on 3.11, 10,000 on 3.12 and 3.13, and on
#: 3.14 it follows the stack size (65,000 levels at 8 MB, 524,000 at 64 MB).
#: A shallower document than that is a plain `JSONDecodeError`, which was
#: always handled.
_TOO_DEEP = "[" * 1_000_000


def test_too_deep_document_makes_the_decoder_raise_recursionerror():
    """Fixture guard. If this fails, `_TOO_DEEP` no longer reaches the
    decoder's recursion limit on this interpreter, and the envelope test below
    passes without exercising the `RecursionError` handlers."""
    with pytest.raises(RecursionError):
        json.loads(_TOO_DEEP)


@pytest.mark.parametrize("form", ["file", "inline"])
@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["draw"], id="draw"),
        pytest.param(["gen", "mos_array"], id="gen"),
        pytest.param(["gen", "--pdk-pcell", "whatever"], id="gen-pdk-pcell"),
    ],
)
def test_cli_too_deep_params_emits_an_error_envelope(argv, form, tmp_path, capsys):
    """Every caller of the two `load_params_arg` loaders, through both of
    their branches: a params file and an inline `--params` value. The params
    are read before anything else, so no PDK is needed."""
    value = _TOO_DEEP
    if form == "file":
        path = tmp_path / "deep.json"
        path.write_text(_TOO_DEEP, encoding="utf-8")
        value = str(path)
    output = tmp_path / "out.gds"

    exit_code = main([*argv, "--params", value, "-o", str(output), "--format", "json"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["command"] == argv[0]
    assert not output.exists()
