"""`klt eval`'s per-check invoke adapters and argument resolution (issue #8265).

The pure grading half of `klt eval` lives in `klayout_tools.eval_status`;
what stays in `klayout_tools.eval` is the half that resolves a descriptor
entry's `args` and dispatches to a verb's runner. These are the error-contract
pins for that half -- each `EvalError` is asserted verbatim, because an
optimizer reads exit-1 text to tell a malformed descriptor from a real
`valid: false` score. Every verb runner is stubbed, so no EDA tool is needed.

A sibling of `tests/test_eval.py` rather than an addition to it: that file
sits at its per-file size ratchet ceiling (`file-size-baseline.json`).
"""

from __future__ import annotations

import io
import json
import sys

import pytest

import klayout_tools.eval as eval_module
from klayout_tools.eval import EvalError, run_eval

_OBJECTIVE = {"check": "layout-metrics", "metric": "cell_count", "args": {"block": "b"}}


@pytest.fixture(autouse=True)
def _stubbed_objective(monkeypatch):
    """Every descriptor here reads its objective off a stubbed
    `layout-metrics` report, so only the gate under test needs a real shape."""
    monkeypatch.setattr(
        eval_module, "layout_metrics_report", lambda block, deck=None: {"cell_count": 1}
    )


def _descriptor(tmp_path, gate) -> str:
    path = tmp_path / "descriptor.json"
    path.write_text(json.dumps({"gates": [gate], "objective": _OBJECTIVE}))
    return str(path)


def _gate_error(tmp_path, gate) -> str:
    with pytest.raises(EvalError) as excinfo:
        run_eval(_descriptor(tmp_path, gate))
    return str(excinfo.value)


@pytest.mark.parametrize(
    ("gate", "message"),
    [
        (
            {"check": "drc", "args": {"deck": "sky130"}},
            "'drc' check args require 'file' and 'deck'",
        ),
        ({"check": "lvs", "args": {}}, "'lvs' check args require 'request'"),
        ({"check": "sim", "args": {}}, "'sim' check args require 'request'"),
        (
            {"check": "op-sanity", "args": {}},
            "'op-sanity' check args require 'request'",
        ),
        (
            {"check": "layout-metrics", "args": {"deck": "sky130"}},
            "'layout-metrics' check args require 'block'",
        ),
        (
            {"check": "functional-verification", "args": {}},
            "'functional-verification' check args require 'request'",
        ),
        # An omitted `args` is an empty one.
        ({"check": "drc"}, "'drc' check args require 'file' and 'deck'"),
    ],
)
def test_adapter_names_the_args_it_requires(tmp_path, gate, message):
    """Each adapter validates its own required keys before any path is
    resolved, and the message names the check -- never the runner. The
    error is raised at the gate, before the objective runs."""
    assert _gate_error(tmp_path, gate) == message


def test_args_must_be_an_object(tmp_path):
    assert _gate_error(tmp_path, {"check": "drc", "args": "layout.gds"}) == (
        "gates[0]: 'args' must be an object"
    )


@pytest.mark.parametrize(
    ("check", "args", "message"),
    [
        ("drc", {"file": 5, "deck": "sky130"}, "'file' must be a string, got int"),
        (
            "op-sanity",
            {"request": ["req.json"]},
            "'request' must be a string, got list",
        ),
        ("layout-metrics", {"block": None}, "'block' must be a string, got NoneType"),
    ],
)
def test_path_args_must_be_strings(tmp_path, check, args, message):
    """`file`/`block` and the file-path-only `request` of `op-sanity` (like
    `synthesize`/`place-and-route`, covered in `tests/test_eval.py`) resolve
    through `_resolve_path`, which rejects every non-string."""
    assert _gate_error(tmp_path, {"check": check, "args": args}) == message


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (5, "'request' must be a string or object, got int"),
        (["req.json"], "'request' must be a string or object, got list"),
    ],
)
def test_request_arg_must_be_a_string_or_object(tmp_path, value, message):
    """A `lvs`/`sim`/`functional-verification` `request` accepts the three
    `klt lvs` request forms and nothing else."""
    assert (
        _gate_error(tmp_path, {"check": "lvs", "args": {"request": value}}) == message
    )


@pytest.mark.parametrize("request_arg", [{"inline": True}, '{"inline": true}', "-"])
def test_request_arg_inline_forms_reach_the_runner(tmp_path, monkeypatch, request_arg):
    """An inline object is serialised to JSON text; inline JSON text and
    `-` (read stdin) pass through unchanged -- `run_lvs` owns those forms."""
    seen = []

    def _fake_run_lvs(resolved):
        seen.append(resolved)
        return {"status": "match"}

    monkeypatch.setattr(eval_module, "run_lvs", _fake_run_lvs)

    report = run_eval(
        _descriptor(tmp_path, {"check": "lvs", "args": {"request": request_arg}})
    )

    assert report["valid"] is True
    assert seen == [
        request_arg if isinstance(request_arg, str) else json.dumps(request_arg)
    ]


def test_request_arg_path_resolves_against_the_descriptor(tmp_path, monkeypatch):
    """A `request` that is neither `-` nor inline JSON is a file path,
    resolved against the descriptor's own directory like `file`/`block`."""
    seen = []

    def _fake_run_lvs(resolved):
        seen.append(resolved)
        return {"status": "match"}

    monkeypatch.setattr(eval_module, "run_lvs", _fake_run_lvs)

    run_eval(_descriptor(tmp_path, {"check": "lvs", "args": {"request": "req.json"}}))

    assert seen == [str(tmp_path / "req.json")]


def test_stdin_descriptor(monkeypatch):
    """`-` reads the descriptor from stdin, and the full envelope of a
    threshold-graded gate is unchanged: `name` defaults to the check,
    `exit_code` is 0 and `count` echoes the threshold's metric value."""
    descriptor = {
        "gates": [
            {
                "check": "layout-metrics",
                "args": {"block": "${block}"},
                "threshold": {"metric": "cell_count", "max": 5},
            }
        ],
        "objective": _OBJECTIVE,
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(descriptor)))

    report = run_eval("-", json.dumps({"block": "anywhere"}))

    assert report == {
        "schema_version": 1,
        "valid": True,
        "gates": [
            {
                "check": "layout-metrics",
                "name": "layout-metrics",
                "status": "pass",
                "exit_code": 0,
                "count": 1,
            }
        ],
        "objective": {"name": "cell_count", "value": 1, "polarity": "minimize"},
        "metrics": {},
    }


def test_stdin_descriptor_must_be_json(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("{not json"))

    with pytest.raises(EvalError, match="stdin descriptor is not valid JSON"):
        run_eval("-")


def test_directory_descriptor_is_rejected(tmp_path):
    with pytest.raises(EvalError) as excinfo:
        run_eval(str(tmp_path))

    assert str(excinfo.value) == f"descriptor '{tmp_path}' is a directory, not a file"


def test_substitution_descends_into_lists():
    """`${name}` substitution walks list elements as well as dict values."""
    substituted = eval_module._substitute(["${a}", 1, {"k": "${a}"}], {"a": "x"})

    assert substituted == ["x", 1, {"k": "x"}]
