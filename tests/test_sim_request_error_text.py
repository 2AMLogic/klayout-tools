"""A request's values stay on their one line in ``klt sim`` text (issues
#10741, #10770).

``netlist not found`` and ``unsupported engine`` name a value read from the
request file, and so does every other error a request raises: a
measurement's name, a model-library ref, ``models.pdk``. A request file is
not the tool's own: printed raw, an escape code in a value drove the terminal
and a line break in it added a stderr line. The text line now shows each
control character of such a value as an escape -- the ones the error carries
itself and the ones kept from the request as the loader read it -- and treats
a value the invocation passes directly the same way: the request's own path,
``--report-out``. The JSON envelope keeps the message as
composed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from klayout_tools import sim, sim_batch
from klayout_tools.cli import main
from klayout_tools.cli.sim_error import _carried
from klayout_tools.sim_errors import (
    SimError,
    keeping_request_strings,
    kept_request_strings,
    note_request,
)
from test_sim_batch import _batch_request, _write_body

#: What a value can hold that a terminal acts on, each as the text line
#: shows it: a line break followed by text a reader would take for a report
#: row, and an escape code that erases the line.
_HOSTILE = {
    "line break": ("x\nstatus: pass", "x\\nstatus: pass"),
    "escape code": ("x\x1b[2K", "x\\x1b[2K"),
}

#: Ordinary values: nothing to fit. The second already reads as an escape
#: does, and must not be fitted again.
_ORDINARY = ["café", "x\\x1b[2K\\nstatus: pass"]

_SEARCH_KEYS = "['lo', 'hi', 'tol', 'max_iter', 'analysis', 'predicate']"


def _request(tmp_path: Path, **overrides) -> str:
    """A request beside the netlist it names, with ``overrides`` applied."""
    _write_body(tmp_path)
    path = tmp_path / "request.json"
    path.write_text(json.dumps({**_batch_request(tmp_path), **overrides}))
    return str(path)


def _local(*argv: str) -> list[str]:
    return [*argv, "--backend", "local"]


def _corner_sections(value: str) -> dict:
    return {
        "process": [
            {"name": "tt", "sections": [{"lib": f"{value}.lib", "section": "tt"}]}
        ]
    }


@dataclass(frozen=True)
class _Case:
    """One error: the ``klt sim`` arguments that raise it with ``value``
    where it names one, and the message around ``{value}`` (``{dir}`` is the
    request's directory). ``expand_pdk_root`` sets ``$PDK_ROOT`` to it."""

    argv: Callable[[Path, str], list[str]]
    message: str
    expand_pdk_root: bool = False


_CASES: dict[str, _Case] = {
    "netlist": _Case(
        lambda tmp_path, value: _local(_request(tmp_path, netlist=value)),
        "netlist not found: {dir}/{value}",
    ),
    "engine": _Case(
        lambda tmp_path, value: _local(_request(tmp_path, engine=value)),
        "unsupported engine '{value}' (supported: "
        + ", ".join(sim.SUPPORTED_ENGINES)
        + "); to run a non-SPICE simulator (e.g. iverilog) use a `commands` "
        "request (docs/cli/sim.md)",
    ),
    "measurement name": _Case(
        lambda tmp_path, value: _local(
            _request(tmp_path, measurements=[{"name": value, "search": {}}])
        ),
        "measurement '{value}': search requires "
        + _SEARCH_KEYS
        + "; missing "
        + _SEARCH_KEYS,
    ),
    "non-finite supply": _Case(
        lambda tmp_path, value: _local(
            _request(tmp_path, corners={"supply_v": {value: [float("nan")]}})
        ),
        "corners.supply_v.{value}[0] must be finite (got nan)",
    ),
    "model library": _Case(
        lambda tmp_path, value: _local(
            _request(
                tmp_path, corners={"process": ["tt"]}, models={"lib": f"{value}.spice"}
            )
        ),
        "model library not found: {dir}/{value}.spice",
    ),
    "expanded model library": _Case(
        lambda tmp_path, value: _local(
            _request(
                tmp_path,
                corners={"process": ["tt"]},
                models={"lib": f"$PDK_ROOT/{value}.spice"},
            )
        ),
        "model library not found: {dir}/{value}.spice",
        expand_pdk_root=True,
    ),
    "corner section library": _Case(
        lambda tmp_path, value: _local(
            _request(tmp_path, corners=_corner_sections(value), models={})
        ),
        "corner section library not found: {dir}/{value}.lib",
    ),
    "batch PDK": _Case(
        lambda tmp_path, value: [
            _request(tmp_path, models={"pdk": value}),
            "--backend",
            "batch",
        ],
        "unsupported PDK '{value}' for the batch backend (supported: "
        + ", ".join(sim_batch.BATCH_PUBLISHED_PDKS)
        + "). `models.pdk` carries the local variant name and is reduced to "
        "its family (e.g. 'gf180mcuC' -> 'gf180mcu'), so a variant whose "
        "family the batch runner image does not bake is unsupported even when "
        "it resolves locally.",
    ),
    "request file": _Case(
        lambda tmp_path, value: _local(str(tmp_path / f"{value}.json")),
        "file not found: {dir}/{value}.json",
    ),
    "report path": _Case(
        # A dry run writes its plan to --report-out; no PDK is named, so the
        # host's own installs are not consulted.
        lambda tmp_path, value: [
            _request(tmp_path, models={}),
            "--backend",
            "batch",
            "--dry-run",
            "--report-out",
            str(tmp_path / "missing" / f"{value}.json"),
        ],
        "could not write report to '{dir}/missing/{value}.json': "
        "[Errno 2] No such file or directory",
    ),
}

#: The errors ``--regrade`` meets as well: it re-runs the request through the
#: same ``run_sim``, so an error a request's own fields raises before its
#: corner selection is checked is reached the same way.
_REGRADED = ["netlist", "engine", "measurement name"]

_CASES_PARAM = pytest.mark.parametrize("case", sorted(_CASES))
_HOSTILE_PARAM = pytest.mark.parametrize("hostile", sorted(_HOSTILE))


@pytest.fixture(autouse=True)
def _nothing_launched(monkeypatch):
    """A batch case is refused before any launch, and a dry run plans only:
    neither may reach the fleet, so a change in the order of the checks can
    never submit a job from this suite."""

    def forbid(*args: object, **kwargs: object) -> None:
        raise AssertionError("nothing may be launched or run")

    monkeypatch.setattr(sim_batch, "launch_job", forbid)
    monkeypatch.setattr(sim_batch, "_run_subprocess", forbid)


def _error(
    tmp_path: Path, capsys, monkeypatch, case: _Case, value: str, format: str
) -> str:
    """Run ``case`` with ``value``; return what stderr got."""
    if case.expand_pdk_root:
        monkeypatch.setenv("PDK_ROOT", str(tmp_path))
    code = main(["sim", *case.argv(tmp_path, value), "--format", format])

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    return captured.err


@_HOSTILE_PARAM
@_CASES_PARAM
def test_text_shows_the_value_on_the_one_error_line(
    tmp_path, capsys, monkeypatch, case, hostile
):
    value, shown = _HOSTILE[hostile]
    message = _CASES[case].message.format(dir=tmp_path, value=shown)

    assert _error(tmp_path, capsys, monkeypatch, _CASES[case], value, "text") == (
        f"klt sim: {message}\n"
    )


@pytest.mark.parametrize("value", _ORDINARY)
@_CASES_PARAM
def test_text_for_an_ordinary_value_is_unchanged(
    tmp_path, capsys, monkeypatch, case, value
):
    """Nothing to fit: the line is as it was, printable non-ASCII as spelled,
    and text that already reads as an escape not fitted again."""
    message = _CASES[case].message.format(dir=tmp_path, value=value)

    assert _error(tmp_path, capsys, monkeypatch, _CASES[case], value, "text") == (
        f"klt sim: {message}\n"
    )


@_HOSTILE_PARAM
@_CASES_PARAM
def test_json_keeps_the_message_as_composed(
    tmp_path, capsys, monkeypatch, case, hostile
):
    """The JSON is the contract: ``error.message`` holds the value as the
    request gave it, and the envelope gains no field."""
    value, _ = _HOSTILE[hostile]
    message = _CASES[case].message.format(dir=tmp_path, value=value)
    envelope = {"schema_version": 1, "error": {"command": "sim", "message": message}}

    assert _error(tmp_path, capsys, monkeypatch, _CASES[case], value, "json") == (
        json.dumps(envelope, indent=2) + "\n"
    )


@_HOSTILE_PARAM
@pytest.mark.parametrize("case", _REGRADED)
def test_a_regrade_shows_the_value_on_the_one_error_line(
    tmp_path, capsys, monkeypatch, case, hostile
):
    """``--regrade`` re-runs the request through the same ``run_sim``, so it
    meets the same errors and shows the value the same way."""
    value, shown = _HOSTILE[hostile]
    spec = _CASES[case]
    request = Path(spec.argv(tmp_path, value)[0])
    tightened = {"options": {"tightened_rerun": {"tmax": "25p"}}}
    analysis = {"analysis": {"kind": "tran", "args": "1n 1u"}}
    request.write_text(
        json.dumps({**json.loads(request.read_text()), **tightened, **analysis})
    )
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"corners": [{"corner_id": "c0"}]}))

    code = main(
        ["sim", str(request), "--regrade", str(report), "--check-id", "chk",
         "--corner", "c0", "--backend", "local", "--format", "text"]
    )  # fmt: skip

    captured = capsys.readouterr()
    message = spec.message.format(dir=tmp_path, value=shown)
    assert (code, captured.out) == (1, "")
    assert captured.err == f"klt sim: {message}\n"


def test_a_value_the_error_already_carries_is_shown_once(tmp_path, capsys):
    """``netlist not found`` carries its path itself, and the request file
    holds the same string: the line shows the value's line break as one
    escape, not an escape of that escape."""
    value = f"{tmp_path}/x\x1b[2K\nstatus: pass.spice"
    request = _request(tmp_path, netlist=value)

    code = main(["sim", request, "--backend", "local"])

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    assert captured.err == (
        f"klt sim: netlist not found: {tmp_path}/x\\x1b[2K\\nstatus: pass.spice\n"
    )


def test_a_value_inside_a_longer_one_is_shown_once(tmp_path, capsys):
    """Two strings of the request, one the beginning of the other, and the
    message names the longer: the longer is fitted whole. Fitted the shorter
    first, the longer would no longer match and its line break would stay
    raw, adding the very row the value spells."""
    request = _request(
        tmp_path,
        measurements=[
            {"name": "x\x1b[2K\nstatus: pass", "search": {}},
            {"name": "x\x1b[2K", "expr": "v(out)"},
        ],
    )

    code = main(["sim", request, "--backend", "local", "--format", "text"])

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    assert captured.err == (
        "klt sim: measurement 'x\\x1b[2K\\nstatus: pass': search requires "
        f"{_SEARCH_KEYS}; missing {_SEARCH_KEYS}\n"
    )


def test_a_string_overlapping_the_named_value_keeps_it_fitted(tmp_path, capsys):
    """A second string of the request begins before the named value and ends
    inside it. Rewriting it first would break the value's match and print the
    value's line break raw."""
    value, shown = "x\x1b\nstatus: pass", "x\\x1b\\nstatus: pass"
    request = _request(tmp_path, engine=value, description="unsupported engine 'x\x1b")

    code = main(["sim", request, "--backend", "local"])

    captured = capsys.readouterr()
    message = _CASES["engine"].message.format(value=shown)
    assert (code, captured.out, captured.err) == (1, "", f"klt sim: {message}\n")


def _measurement_document(tmp_path: Path, value: str) -> str:
    """A request whose refused measurement is named ``value`` -- a name the
    error does not carry itself -- its netlist absolute so that it does not
    matter which directory the request is read from."""
    netlist = str(_write_body(tmp_path))
    measurements = [{"name": value, "search": {}}]
    return json.dumps(
        {**_batch_request(tmp_path), "netlist": netlist, "measurements": measurements}
    )


def _klt_in_child(request: str, **kwargs) -> subprocess.CompletedProcess[str]:
    """``klt sim`` on ``request`` in a child, so that a second open of a FIFO
    fails this one test on the timeout instead of hanging the suite."""
    return subprocess.run(
        [sys.executable, "-m", "klayout_tools.cli", "sim", request,
         "--backend", "local"],
        capture_output=True, text=True, timeout=60, check=False, **kwargs,
    )  # fmt: skip


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_request_read_from_a_fifo_is_opened_once(tmp_path):
    value, shown = _HOSTILE["line break"]
    document = _measurement_document(tmp_path, value)
    fifo = tmp_path / "request.fifo"
    os.mkfifo(fifo)
    writer = threading.Thread(target=fifo.write_text, args=(document,), daemon=True)
    writer.start()

    result = _klt_in_child(str(fifo))

    message = _CASES["measurement name"].message.format(value=shown)
    assert (result.returncode, result.stderr) == (1, f"klt sim: {message}\n")


@pytest.mark.skipif(not os.path.exists("/dev/stdin"), reason="needs /dev/stdin")
def test_a_piped_request_is_fitted_from_its_one_read(tmp_path):
    value, shown = _HOSTILE["line break"]

    document = _measurement_document(tmp_path, value)

    result = _klt_in_child("/dev/stdin", input=document)

    message = _CASES["measurement name"].message.format(value=shown)
    assert (result.returncode, result.stderr) == (1, f"klt sim: {message}\n")


def test_every_key_and_string_of_a_request_is_kept():
    """A message names a key of the request as it names a value -- an axis, an
    option -- so a key is kept as a value is, at every depth."""
    document = {"x\ny": 1, "corners": [{"name": "a\nb"}, None, 2.0]}

    with keeping_request_strings():
        assert note_request(document) is document
        assert kept_request_strings() == {"x\ny", "corners", "name", "a\nb"}

    assert kept_request_strings() == frozenset()


def test_a_deeply_nested_request_is_walked_without_recursion():
    document: object = "a\nb"
    for _ in range(100_000):
        document = [document]

    with keeping_request_strings():
        note_request(document)
        assert kept_request_strings() == {"a\nb"}


def test_nothing_is_kept_outside_a_run_that_asks_for_it():
    note_request({"name": "x\ny"})

    with keeping_request_strings():
        assert kept_request_strings() == frozenset()


def test_a_whitespace_only_string_is_left_out():
    """Whitespace alone cannot spell a forged row, and it is also what a
    multi-row message holds between its own rows: it is not carried, so
    those line breaks stay the ones ``klt`` wrote."""
    with keeping_request_strings():
        note_request(["\n  ", "x\ny"])

        assert _carried(SimError("m"), "text", []) == ("x\ny",)


def test_json_is_handed_only_what_the_error_carries():
    """The JSON envelope keeps the message as composed, so under ``--format
    json`` neither a kept string nor a path is added."""
    error = SimError("m", carried=("carried",))

    with keeping_request_strings():
        note_request("x\ny")

        assert _carried(error, "json", ["a\nb"]) == ("carried",)
        assert _carried(error, "text", ["a\nb"]) == ("carried", "a\nb", "x\ny")
