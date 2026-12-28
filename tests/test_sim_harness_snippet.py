"""The reference submit of ``docs/cli/sim.md``'s "Driving ``klt sim`` from a
block harness" section (issue #9930) is run as documented: the fenced block
is read out of the guide and executed, with ``klt`` standing for this
checkout's own CLI on a stub fleet. So the contract the section states --
stdout carries a report on exit ``0``/``3``/``4``, stderr carries the error
envelope as its last document on exit ``1`` (the batch backend's progress
lines come first), argparse owns exit ``2`` -- is what the code does,
through the snippet a harness copies.

Fakes come from ``test_sim_batch`` and ``test_sim_batch_capacity_provenance``.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_batch_knobs import CAPACITY_WAIT_ENV
from test_sim_batch import (
    _SET_MEASUREMENT,
    _batch_request,
    _FakeRunner,
    _graded_report_document,
    _sim_report,
    _write_body,
    _write_request,
)
from test_sim_batch_capacity_provenance import _done

_GUIDE = Path(__file__).resolve().parent.parent / "docs" / "cli" / "sim.md"
_SECTION = "## Driving `klt sim` from a block harness"


def _snippet() -> dict:
    """The namespace the section's first ``python`` block defines."""
    text = _GUIDE.read_text(encoding="utf-8")
    section = re.search(
        rf"^{re.escape(_SECTION)}[ \t]*\n(.*?)(?=^#{{1,2}} |\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert section is not None, f"{_GUIDE}: missing {_SECTION!r}"
    block = re.search(
        r"^```python[ \t]*\n(.*?)^```[ \t]*$",
        section[1],
        flags=re.MULTILINE | re.DOTALL,
    )
    assert block is not None, f"{_GUIDE}: {_SECTION!r} has no python block"
    namespace: dict = {"__name__": "harness_reference_submit"}
    exec(compile(block[1], str(_GUIDE), "exec"), namespace)  # noqa: S102
    return namespace


def _harness(
    monkeypatch, runner: _FakeRunner, extra: tuple[str, ...] = ()
) -> tuple[dict, list[subprocess.CompletedProcess]]:
    """The snippet's namespace with ``subprocess.run`` standing in for a
    ``klt`` that is this checkout's CLI, the fleet faked by ``runner``: the
    real argument parsing, exit codes and envelopes, each completed process
    kept in the returned list as a subprocess would return it. ``extra`` is
    appended to the CLI's argv, for a harness flag this ``klt`` does not
    know."""
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    seen: list[subprocess.CompletedProcess] = []

    def run(argv, *, capture_output, text, check):
        assert argv[0] == "klt", "the snippet's default `klt` is on PATH"
        assert capture_output and text and check is False
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main([*argv[1:], *extra])
            except SystemExit as exc:  # argparse's own exit
                code = exc.code
        seen.append(
            subprocess.CompletedProcess(argv, code, out.getvalue(), err.getvalue())
        )
        return seen[-1]

    namespace = _snippet()
    namespace["subprocess"] = SimpleNamespace(run=run)
    return namespace, seen


def _request(tmp_path) -> str:
    """One corner with one limit-checked measurement, so a clean sweep
    grades `pass` rather than `not_checked` (nothing measured)."""
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [27]},
        measurements=[_SET_MEASUREMENT],
    )
    return str(_write_request(tmp_path, request))


def _worker_report(status: str, value: float) -> str:
    """The worker's report for that corner: `vout` at `value`, graded
    `status` against its limit."""
    report = _graded_report_document(json.loads(_sim_report()))
    (corner,) = report["corners"]
    corner["status"] = status
    corner["measurements"][0].update(status=status, value=value)
    report.update(
        status=status, passed=int(status == "pass"), failed=int(status != "pass")
    )
    return json.dumps(report)


# --------------------------------------------------------------------------- #
# A report on stdout: exit 0, and the nonzero report exit 3
# --------------------------------------------------------------------------- #


def test_a_passing_run_comes_back_as_its_report(tmp_path, monkeypatch):
    monkeypatch.setenv(CAPACITY_WAIT_ENV, "600")
    runner = _done(_FakeRunner())
    runner.outputs = {"report.json": _worker_report("pass", 1.0)}

    namespace, seen = _harness(monkeypatch, runner)

    transcript = io.StringIO()
    report = namespace["run_klt_sim"](_request(tmp_path), on_stderr=transcript.write)

    assert seen[0].returncode == 0
    assert report["status"] == "pass"
    assert transcript.getvalue() == seen[0].stderr
    assert "klt sim: batch job" in transcript.getvalue()
    # The environment's capacity wait reaches the fleet launch unchanged.
    assert report["environment"]["remote"]["capacity_wait"] == {
        "requested_s": 600.0,
        "source": "env",
        "waited_s": 0.0,
        "attempts": 0,
    }


def test_a_failed_limit_is_a_report_too_not_an_error(tmp_path, monkeypatch):
    runner = _done(_FakeRunner())
    runner.outputs = {"report.json": _worker_report("fail", -1.0)}

    namespace, seen = _harness(monkeypatch, runner)

    transcript: list[str] = []
    report = namespace["run_klt_sim"](_request(tmp_path), on_stderr=transcript.append)

    assert seen[0].returncode == 3
    assert report["status"] == "fail"
    assert report["corners"][0]["status"] == "fail"
    assert transcript == [seen[0].stderr]
    assert "klt sim: batch job" in transcript[0]


def test_the_report_file_is_an_additive_copy_of_stdout(tmp_path, monkeypatch):
    runner = _done(_FakeRunner())
    runner.outputs = {"report.json": _worker_report("pass", 1.0)}
    report_out = tmp_path / "evidence" / "sweep.report.json"
    report_out.parent.mkdir()

    report = _harness(monkeypatch, runner)[0]["run_klt_sim"](
        _request(tmp_path), report_out=str(report_out)
    )

    assert json.loads(report_out.read_text()) == report


# --------------------------------------------------------------------------- #
# No report: exit 1 and exit 2
# --------------------------------------------------------------------------- #


def test_an_exhausted_capacity_wait_is_the_exit_1_envelope(tmp_path, monkeypatch):
    # No budget from any source: the one refused launch is the whole run.
    runner = _done(_FakeRunner(), refusals=1)
    harness, seen = _harness(monkeypatch, runner)

    transcript: list[str] = []
    with pytest.raises(harness["KltSimError"]) as excinfo:
        harness["run_klt_sim"](_request(tmp_path), on_stderr=transcript.append)

    error = excinfo.value
    assert seen[0].returncode == 1
    assert seen[0].stdout == ""
    assert error.code == 1
    assert error.envelope["error"]["code"] == "batch_no_capacity"
    assert error.envelope["error"]["command"] == "sim"
    assert transcript == [error.stderr]
    # The backend's progress line came first; the envelope still parses.
    assert "klt sim: batch job" in error.stderr


def test_a_malformed_capacity_wait_default_is_the_exit_1_envelope(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(CAPACITY_WAIT_ENV, "six hundred")
    runner = _done(_FakeRunner())
    harness, _ = _harness(monkeypatch, runner)

    with pytest.raises(harness["KltSimError"]) as excinfo:
        harness["run_klt_sim"](_request(tmp_path))

    error = excinfo.value
    assert error.code == 1
    assert error.envelope["error"]["message"] == (
        "$KLT_BATCH_CAPACITY_WAIT_S must be a non-negative number of seconds "
        "(got 'six hundred')"
    )
    assert not runner.calls  # refused before any upload or launch


def test_an_unwritable_report_path_loses_the_report_to_the_envelope(
    tmp_path, monkeypatch
):
    # The file is written before stdout: the sweep ran, yet nothing is
    # reported on stdout -- the harness reads the envelope.
    runner = _done(_FakeRunner())
    runner.outputs = {"report.json": _worker_report("pass", 1.0)}
    harness, seen = _harness(monkeypatch, runner)
    report_out = tmp_path / "no-such-dir" / "sweep.report.json"

    with pytest.raises(harness["KltSimError"]) as excinfo:
        harness["run_klt_sim"](_request(tmp_path), report_out=str(report_out))

    error = excinfo.value
    assert len(runner.argvs_matching("launch")) == 1
    assert seen[0].returncode == 1
    assert seen[0].stdout == ""
    assert "could not write report" in error.envelope["error"]["message"]


def test_a_usage_error_is_argparse_exit_2_with_no_envelope(tmp_path, monkeypatch):
    harness, _ = _harness(monkeypatch, _done(_FakeRunner()), extra=("--no-such-flag",))

    with pytest.raises(harness["KltSimError"]) as excinfo:
        harness["run_klt_sim"](_request(tmp_path))

    error = excinfo.value
    assert error.code == 2
    assert error.envelope is None
    assert "usage:" in error.stderr


_HARNESS_BLOCK = 'BLOCK = "harness"\n'
_LATER_BLOCK = 'BLOCK = "later"\n'


def _guide_with_a_later_block(
    tmp_path, monkeypatch, heading: str, fence: str | None
) -> None:
    """A guide standing in for ``_GUIDE``: the harness section, whose
    ``###`` subsection holds the ``python`` fence ``fence`` -- or nothing,
    when ``fence`` is ``None`` -- then a ``heading`` (``#`` or ``##``) and a
    later section with a ``python`` block of its own."""
    harness = "" if fence is None else f"```python\n{fence}```\n\n"
    guide = tmp_path / "sim.md"
    guide.write_text(
        f"# `klt sim`\n\n{_SECTION}\n\nText.\n\n### The reference submit\n\n"
        f"{harness}{heading} Later\n\n```python\n{_LATER_BLOCK}```\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys.modules[__name__], "_GUIDE", guide)


@pytest.mark.parametrize("heading", ["##", "#"])
def test_a_later_python_block_leaves_the_harness_block_the_one_run(
    tmp_path, monkeypatch, heading
):
    _guide_with_a_later_block(tmp_path, monkeypatch, heading, _HARNESS_BLOCK)

    assert _snippet()["BLOCK"] == "harness"


@pytest.mark.parametrize("heading", ["##", "#"])
def test_a_section_without_a_fence_asserts_even_with_a_later_block_to_run(
    tmp_path, monkeypatch, heading
):
    _guide_with_a_later_block(tmp_path, monkeypatch, heading, None)

    with pytest.raises(AssertionError, match="has no python block"):
        _snippet()
