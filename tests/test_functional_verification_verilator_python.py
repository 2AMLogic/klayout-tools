"""The Verilator build-time interpreter pin (issue #11192), stubbed tier.

cocotb exports klt's ``sys.path`` as ``PYTHONPATH`` to the ``make`` a
Verilator build ends with, and ``verilated.mk`` runs ``verilator_includer``
under whatever ``python3`` is first on ``PATH`` -- a build-time interpreter
that must be klt's own. These tests drive the real ``run_functional_verification``
entry point with cocotb's runner faked; what the fake records is the process
environment cocotb copies into ``make``, i.e. ``os.environ`` while ``build()``
runs. The real-Verilator tier lives in
``test_functional_verification_verilator_python_live.py``.
"""

from __future__ import annotations

import json
import os
import sys
import types
from pathlib import Path

import pytest

from helpers.cocotb_fakes import FakeCocotbRunner
from klayout_tools import functional_verification as fv
from klayout_tools import functional_verification_python_runtime as rt
from klayout_tools import functional_verification_verilator_python as vp
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)

PASSING = (
    '<testsuites name="results"><testsuite name="all">'
    '<testcase name="test_passes" classname="tb" time="0.001" />'
    "</testsuite></testsuites>"
)
KLT_PYTHON = "/opt/venvs/klt/bin/python"
LINK_FAILURE = "undefined reference to `Vtop::Vtop(char const*)'"


@pytest.fixture(autouse=True)
def _no_callers_makeflags(monkeypatch):
    """A ``MAKEFLAGS`` the host exported would read as the caller's own."""
    monkeypatch.delenv("MAKEFLAGS", raising=False)


class RecordingRunner(FakeCocotbRunner):
    """``FakeCocotbRunner`` whose ``build()`` records the ``MAKEFLAGS`` and
    the whole process environment it is called under."""

    def __init__(self, **kwargs):
        super().__init__(PASSING, **kwargs)
        self.makeflags_seen: str | None = "build() was never called"
        self.environment_seen: dict[str, str] = {}

    def build(self, **kwargs):
        self.makeflags_seen = os.environ.get("MAKEFLAGS")
        self.environment_seen = dict(os.environ)
        super().build(**kwargs)


class MakeLikeRunner(RecordingRunner):
    """``RecordingRunner`` whose ``build()`` also stands in for ``make``
    after a leftover unity source: a ``Vtop__ALL.cpp`` still there is up to
    date as far as ``make`` can tell, so the link fails; otherwise the
    includer's output is written, as a fresh build writes it."""

    def build(self, **kwargs):
        super().build(**kwargs)
        unity = Path(kwargs["build_dir"]) / vp.VERILATOR_UNITY_SOURCE
        if unity.exists():
            raise RuntimeError(LINK_FAILURE)
        unity.write_text('#include "Vtop.cpp"\n', encoding="utf-8")


def _stage(tmp_path: Path, **overrides) -> str:
    (tmp_path / "dut.v").write_text("module dut(input a, output y); endmodule\n")
    (tmp_path / "tb.py").write_text("# stub testbench -- never imported\n")
    request = {
        "engine": "verilator",
        "sources": ["dut.v"],
        "hdl_toplevel": "dut",
        "testbench": {"module": "tb", "testcase": None},
    }
    request.update(overrides)
    (tmp_path / "request.json").write_text(json.dumps(request))
    return str(tmp_path / "request.json")


def _stub_runner(monkeypatch, runner: FakeCocotbRunner):
    monkeypatch.setattr(
        fv, "_import_runner", lambda: types.SimpleNamespace(get_runner=lambda n: runner)
    )
    monkeypatch.setattr(fv, "_engine_version", lambda engine: "5.050")
    monkeypatch.setattr(fv, "_cocotb_version", lambda: "2.1.0")
    # The Icarus runtime probe has its own tier (test_functional_verification_
    # python_runtime*.py); here it must neither fork nor build.
    monkeypatch.setattr(
        rt, "_measure_vvp_python", lambda **kwargs: rt._inconclusive("stubbed")
    )


# -- the MAKEFLAGS word ------------------------------------------------------


def test_definition_pins_the_interpreter_verbatim():
    assert vp.python3_make_definition(KLT_PYTHON) == f"PYTHON3={KLT_PYTHON}"


@pytest.mark.parametrize(
    "python",
    [
        "/opt/venv with space/bin/python",
        "/Users/me/my venvs/klt venv/bin/python3",
    ],
)
def test_definition_escapes_each_space_as_make_does(python):
    assert vp.python3_make_definition(python) == "PYTHON3=" + python.replace(" ", "\\ ")


@pytest.mark.parametrize(
    "python",
    [
        "",
        "/opt/$USER/venv/bin/python",
        "/opt/it's/venv/bin/python",
        '/opt/it"s/venv/bin/python',
        "/opt/a\\b/venv/bin/python",
        "/opt/a\tb/venv/bin/python",
        "/opt/a;rm -rf x/venv/bin/python",
        "/opt/(x)/venv/bin/python",
        "/opt/*/bin/python",
    ],
)
def test_definition_is_none_for_a_path_the_word_cannot_carry(python):
    assert vp.python3_make_definition(python) is None


def test_definition_keeps_the_punctuation_of_ordinary_install_paths():
    python = "/home/me/.local/share/uv/python/cpython-3.13.17+x86_64/bin/python3.13"
    assert vp.python3_make_definition(python) == f"PYTHON3={python}"


# -- the entry point ---------------------------------------------------------


def test_verilator_build_sees_the_pin_and_the_environment_is_restored(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "executable", KLT_PYTHON)
    runner = MakeLikeRunner()
    _stub_runner(monkeypatch, runner)
    before = dict(os.environ)

    report = run_functional_verification(_stage(tmp_path))

    assert report["status"] == "pass"
    assert runner.makeflags_seen == f"PYTHON3={KLT_PYTHON}"
    assert runner.environment_seen["MAKEFLAGS"] == f"PYTHON3={KLT_PYTHON}"
    assert dict(os.environ) == before
    assert "MAKEFLAGS" not in os.environ


def test_icarus_build_sees_no_pin(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "executable", KLT_PYTHON)
    runner = RecordingRunner()
    _stub_runner(monkeypatch, runner)

    report = run_functional_verification(_stage(tmp_path, engine="icarus"))

    assert report["status"] == "pass"
    assert runner.makeflags_seen is None
    assert "MAKEFLAGS" not in os.environ


def test_callers_makeflags_is_kept_ahead_of_the_pin_and_restored(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "executable", KLT_PYTHON)
    monkeypatch.setenv("MAKEFLAGS", "-j2 CC=icc")
    runner = MakeLikeRunner()
    _stub_runner(monkeypatch, runner)

    run_functional_verification(_stage(tmp_path))

    assert runner.makeflags_seen == f"-j2 CC=icc PYTHON3={KLT_PYTHON}"
    assert os.environ["MAKEFLAGS"] == "-j2 CC=icc"


def test_a_python3_the_caller_pinned_yields_to_klt_interpreter(tmp_path, monkeypatch):
    """The pin exists to match the ``PYTHONPATH`` cocotb exports, so it
    comes last: the definition ``make`` applies."""
    monkeypatch.setattr(sys, "executable", KLT_PYTHON)
    monkeypatch.setenv("MAKEFLAGS", "PYTHON3=/other/python")
    runner = MakeLikeRunner()
    _stub_runner(monkeypatch, runner)

    run_functional_verification(_stage(tmp_path))

    assert runner.makeflags_seen == f"PYTHON3=/other/python PYTHON3={KLT_PYTHON}"
    assert os.environ["MAKEFLAGS"] == "PYTHON3=/other/python"


def test_an_empty_callers_makeflags_is_restored_as_it_was(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "executable", KLT_PYTHON)
    monkeypatch.setenv("MAKEFLAGS", "")
    runner = MakeLikeRunner()
    _stub_runner(monkeypatch, runner)

    run_functional_verification(_stage(tmp_path))

    assert runner.makeflags_seen == f" PYTHON3={KLT_PYTHON}"
    assert os.environ["MAKEFLAGS"] == ""


def test_a_space_in_the_interpreter_path_reaches_make_escaped(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "executable", "/opt/venv with space/bin/python")
    runner = MakeLikeRunner()
    _stub_runner(monkeypatch, runner)

    report = run_functional_verification(_stage(tmp_path))

    assert report["status"] == "pass"
    assert runner.makeflags_seen == "PYTHON3=/opt/venv\\ with\\ space/bin/python"


@pytest.mark.parametrize("makeflags", [None, "-j2"])
def test_a_path_that_cannot_be_carried_pins_nothing(tmp_path, monkeypatch, makeflags):
    """The build then runs exactly as before the pin existed."""
    if makeflags is not None:
        monkeypatch.setenv("MAKEFLAGS", makeflags)
    monkeypatch.setattr(sys, "executable", "/opt/$HOME/venv/bin/python")
    runner = RecordingRunner()
    _stub_runner(monkeypatch, runner)

    report = run_functional_verification(_stage(tmp_path))

    assert report["status"] == "pass"
    assert runner.makeflags_seen == makeflags
    assert os.environ.get("MAKEFLAGS") == makeflags


@pytest.mark.parametrize("engine", ["verilator", "icarus"])
@pytest.mark.parametrize("makeflags", [None, "-j2 PYTHON3=/other/python"])
def test_the_whole_environment_is_restored_when_the_build_fails(
    tmp_path, monkeypatch, engine, makeflags
):
    if makeflags is not None:
        monkeypatch.setenv("MAKEFLAGS", makeflags)
    monkeypatch.setattr(sys, "executable", KLT_PYTHON)
    runner = RecordingRunner(
        build_exc=RuntimeError("Command failed with return code: 2")
    )
    _stub_runner(monkeypatch, runner)
    before = dict(os.environ)

    with pytest.raises(FunctionalVerificationError, match="build/elaboration failed"):
        run_functional_verification(_stage(tmp_path, engine=engine))

    assert dict(os.environ) == before
    if engine == "verilator":
        assert runner.makeflags_seen == (
            f"PYTHON3={KLT_PYTHON}"
            if makeflags is None
            else f"{makeflags} PYTHON3={KLT_PYTHON}"
        )
    else:
        assert runner.makeflags_seen == makeflags


def test_a_failure_cocotb_raises_as_a_runtime_error_names_the_transcript(
    tmp_path, monkeypatch
):
    """cocotb 2.1 reports a failed build command as a ``RuntimeError``, with
    no exit code of its own: the transcript's tail is what names the cause,
    here the interpreter mismatch of issue #11192."""
    runner = RecordingRunner(
        build_exc=RuntimeError("Command failed with return code: 2"),
        extra_build_log=(
            "Fatal Python error: init_import_site: Failed to import the site module\n"
            "AssertionError: SRE module mismatch\n"
        ),
    )
    _stub_runner(monkeypatch, runner)

    with pytest.raises(FunctionalVerificationError) as excinfo:
        run_functional_verification(_stage(tmp_path))

    assert str(excinfo.value) == (
        "verilator build/elaboration failed: Command failed with return code: 2 "
        "(fake build log | ELABORATION DETAIL | Fatal Python error: "
        "init_import_site: Failed to import the site module | AssertionError: "
        "SRE module mismatch)"
    )


# -- the unity source a failed build left behind -----------------------------


def test_an_empty_unity_source_from_a_failed_build_is_discarded(tmp_path, monkeypatch):
    """The directory ``klt`` is handed was poisoned by the failed build of
    issue #11192: an empty ``Vtop__ALL.cpp`` newer than its prerequisites,
    which ``make`` would otherwise treat as up to date."""
    monkeypatch.setattr(sys, "executable", KLT_PYTHON)
    runner = MakeLikeRunner()
    _stub_runner(monkeypatch, runner)
    unity = tmp_path / "out" / "sim_build_verilator" / vp.VERILATOR_UNITY_SOURCE
    unity.parent.mkdir(parents=True)
    unity.write_bytes(b"")

    report = run_functional_verification(_stage(tmp_path), str(tmp_path / "out"))

    assert report["status"] == "pass"
    assert unity.read_text(encoding="utf-8") == '#include "Vtop.cpp"\n'


def test_a_generated_unity_source_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "executable", KLT_PYTHON)
    runner = FakeCocotbRunner(PASSING)
    _stub_runner(monkeypatch, runner)
    unity = tmp_path / "out" / "sim_build_verilator" / vp.VERILATOR_UNITY_SOURCE
    unity.parent.mkdir(parents=True)
    unity.write_text('#include "Vtop___024root.cpp"\n', encoding="utf-8")

    report = run_functional_verification(_stage(tmp_path), str(tmp_path / "out"))

    assert report["status"] == "pass"
    assert unity.read_text(encoding="utf-8") == '#include "Vtop___024root.cpp"\n'


def test_discard_reports_what_it_did(tmp_path):
    build_dir = tmp_path / "sim_build_verilator"
    assert vp.discard_failed_unity_source(str(build_dir)) is False
    build_dir.mkdir()
    unity = build_dir / vp.VERILATOR_UNITY_SOURCE
    assert vp.discard_failed_unity_source(str(build_dir)) is False
    unity.write_bytes(b"")
    assert vp.discard_failed_unity_source(str(build_dir)) is True
    assert not unity.exists()
    unity.write_text('#include "Vtop.cpp"\n', encoding="utf-8")
    assert vp.discard_failed_unity_source(str(build_dir)) is False
    assert unity.exists()


def test_an_unremovable_leftover_costs_nothing(tmp_path, monkeypatch):
    build_dir = tmp_path / "sim_build_verilator"
    build_dir.mkdir()
    (build_dir / vp.VERILATOR_UNITY_SOURCE).write_bytes(b"")

    def refuse(path):
        raise OSError(f"busy: {path}")

    monkeypatch.setattr(os, "remove", refuse)
    assert vp.discard_failed_unity_source(str(build_dir)) is False


def test_other_engines_touch_neither_the_directory_nor_the_environment(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "executable", KLT_PYTHON)
    monkeypatch.setenv("MAKEFLAGS", "-j2")
    unity = tmp_path / "sim_build_icarus" / vp.VERILATOR_UNITY_SOURCE
    unity.parent.mkdir(parents=True)
    unity.write_bytes(b"")
    seen = []

    with vp.verilator_build_python("icarus", str(unity.parent)):
        seen.append(os.environ.get("MAKEFLAGS"))

    assert seen == ["-j2"]
    assert os.environ["MAKEFLAGS"] == "-j2"
    assert unity.read_bytes() == b""
