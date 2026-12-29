"""``klt netlist --backend batch`` forwards the runner's ``warnings``
(issue #10788).

The client rebuilds its payload from the runner's ``report.json``, so the
``warnings`` that report carries must reach the caller unchanged, in generate
mode and in ``--check`` mode. The CLI prints a ``klt netlist: warning:``
line for each entry it can render.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test module)

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from test_netlist_batch import (  # noqa: F401  (repo, fake are fixtures)
    _BODY,
    RUNNER_TREE,
    _argv,
    _runner_outputs,
    _status,
    fake,
    repo,
)

_INCLUDE = f"{RUNNER_TREE}/design/amp2.txt"

#: One entry of each kind the runner's ``klt`` adds without failing the run:
#: a split deck ``-o`` omits, and a symbol include xschem could not open
#: (#10785). The paths and the text are the runner's.
_WARNINGS = [
    {
        "code": "split_netlists_omitted",
        "files": [f"{RUNNER_TREE}/design/amp2.spice"],
        "message": (
            f"Omitted split netlists: {RUNNER_TREE}/design/amp2.spice. "
            "Use --output-dir to export them."
        ),
    },
    {
        "code": "include_not_opened",
        "file": _INCLUDE,
        "message": (
            f"xschem could not open {_INCLUDE!r}, which a symbol's "
            "spice_sym_def includes, so it kept the symbol's own pin order."
        ),
    },
]

_ABSENT = object()


def _outputs(warnings: object = _ABSENT) -> dict[str, str]:
    """What a successful runner job leaves under ``$EDA_OUTPUT_DIR``, its
    report carrying ``warnings`` unless ``_ABSENT``."""
    outputs = _runner_outputs(_BODY.format(sch=f"{RUNNER_TREE}/design/block.sch"))
    if warnings is not _ABSENT:
        report = json.loads(outputs["report.json"])
        report["warnings"] = warnings
        outputs["report.json"] = json.dumps(report)
    return outputs


def _warning_lines(err: str) -> list[str]:
    return [
        line for line in err.splitlines() if line.startswith("klt netlist: warning:")
    ]


@pytest.mark.parametrize("check", [False, True], ids=["generate", "check"])
def test_runner_warnings_reach_the_payload_and_stderr(
    repo, fake, tmp_path, capsys, check
):
    fake.statuses = [_status("done")]
    fake.outputs = _outputs(_WARNINGS)
    output = tmp_path / "block.spice"
    output.write_text(_BODY.format(sch="/home/someone/elsewhere/design/block.sch"))

    extra = ["--check"] if check else []
    assert main(_argv(repo, output, "--backend", "batch", *extra)) == 0
    captured = capsys.readouterr()

    payload = json.loads(captured.out)
    assert payload["mode"] == ("check" if check else "generate")
    assert payload["warnings"] == _WARNINGS
    assert _warning_lines(captured.err) == [
        f"klt netlist: warning: {entry['message']}" for entry in _WARNINGS
    ]


def test_text_format_prints_the_warning_lines_too(repo, fake, tmp_path, capsys):
    fake.statuses = [_status("done")]
    fake.outputs = _outputs(_WARNINGS)
    argv = _argv(repo, tmp_path / "block.spice", "--backend", "batch")
    argv[argv.index("--format") + 1] = "text"

    assert main(argv) == 0
    captured = capsys.readouterr()

    assert "status: generated" in captured.out
    assert _warning_lines(captured.err) == [
        f"klt netlist: warning: {entry['message']}" for entry in _WARNINGS
    ]


def test_unfamiliar_runner_warnings_preserve_payload_and_print_available_messages(
    repo, fake, tmp_path, capsys
):
    warnings = [
        {"code": "new_runner_code", "message": "Message from a newer runner"},
        "bare entry",
        {"code": "unevaluated_expr"},
        {"message": "Message without a code"},
        {"code": "include_not_opened", "message": None},
        _WARNINGS[0],
    ]
    fake.statuses = [_status("done")]
    fake.outputs = _outputs(warnings)

    assert main(_argv(repo, tmp_path / "block.spice", "--backend", "batch")) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["status"] == "generated"
    assert payload["warnings"] == warnings
    assert _warning_lines(captured.err) == [
        "klt netlist: warning: Message from a newer runner",
        "klt netlist: warning: Message without a code",
        f"klt netlist: warning: {_WARNINGS[0]['message']}",
    ]


@pytest.mark.parametrize(
    "value",
    [_ABSENT, None, "a string", {"code": "include_not_opened"}],
    ids=["absent", "none", "str", "dict"],
)
def test_without_a_warnings_list_the_payload_has_no_key(
    repo, fake, tmp_path, capsys, value
):
    fake.statuses = [_status("done")]
    fake.outputs = _outputs(value)
    output = tmp_path / "block.spice"
    output.write_text(_BODY.format(sch="/home/someone/elsewhere/design/block.sch"))

    for extra in ([], ["--check"]):
        assert main(_argv(repo, output, "--backend", "batch", *extra)) == 0
        captured = capsys.readouterr()

        assert "warnings" not in json.loads(captured.out)
        assert _warning_lines(captured.err) == []
