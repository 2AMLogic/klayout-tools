"""The leads ``klt functional-verification`` quotes when a run leaves no
``results.xml`` (issues #11266 and #12482).

cocotb's GPI logs an error when the dynamic loader refuses a library inside
the simulator -- a system ``libpython`` that an OSS CAD Suite ``vvp`` wrapper
points at an older ``libexpat``, for one. Embedded Python never starts, so no
test runs and no results file is written. The error for the missing file
keeps its own text and quotes those lines as the lead, ahead of the benign
``Unexpected sys.executable`` banner the same wrapper prints. These tests
drive the real ``run_functional_verification`` entry point with cocotb's
runner faked and the Python runtime probe inconclusive, as on such a host.
No OSS CAD Suite is needed.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from klayout_tools import functional_verification_python_runtime as rt
from klayout_tools.cli import main
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from klayout_tools.functional_verification_missing_results import (
    LIBRARY_LOAD_FAILURE_QUOTE_LIMIT,
    _library_load_failure_hint,
    _missing_results_hint,
    _scan_library_load_failures,
)
from test_functional_verification_python_runtime import (
    BANNER,
    ProbingRunner,
    _stage,
    _stub_runner,
)

#: cocotb's GPI giving up on a system libpython: the ``utils_dyn_open`` line
#: names the library *and* the unresolved symbol, the ``gpi_load_users`` line
#: the library alone.
LIBPYTHON = "/usr/lib/x86_64-linux-gnu/libpython3.12.so.1.0"
LOADER_LINES = (
    "ERROR gpi  dynload.cpp:42  in utils_dyn_open   Unable to open lib "
    f"'{LIBPYTHON}': {LIBPYTHON}: undefined symbol: XML_SetHashSalt16Bytes\n",
    "ERROR gpi  GpiCommon.cpp:218 in gpi_load_users  Error loading library "
    f"'{LIBPYTHON}'\n",
)
#: What OSS CAD Suite's ``vvp`` prints first on a run that then fails to load.
BENIGN_BANNER = (
    "ERROR gpi ... Unexpected sys.executable value (expected "
    "'<venv>/bin/python', got '.../vvp')\n"
)
LOADER_TRANSCRIPT = BANNER + BENIGN_BANNER + "".join(LOADER_LINES)

# cocotb 2.0.1 names the embed function even on a healthy startup. On a
# discovery failure it also logs a second traceback during cleanup.
OLD_BANNER = BANNER.replace("in initialize", "in _embed_init_python")
HANDLED = (
    "Traceback (most recent call last):\n"
    '  File "tb.py", line 4, in <module>\n'
    "    import optional_renderer\n"
    "ModuleNotFoundError: No module named 'optional_renderer'\n"
)
DISCOVERY = (
    "Traceback (most recent call last):\n"
    '  File "cocotb/regression.py", line 255, in discover_tests\n'
    "    mod = import_module(module_name)\n"
    "          ^^^^^^^^^^^^^^^^^^^^^^^^^^\n"
    '  File "tb.py", line 2, in <module>\n'
)
IMPORT_ERROR = (
    "ImportError: cannot import name 'MISSING_NAME' from 'helpers' (/tb/helpers.py)"
)
MISSING_MODULE = "ModuleNotFoundError: No module named 'missing_12482_dependency'"
CLEANUP = (
    "Traceback (most recent call last):\n"
    '  File "cocotb/_init.py", line 117, in _sim_event\n'
    "    cocotb._regression_manager._fail_simulation(msg)\n"
    "AttributeError: 'RegressionManager' object has no attribute '_running_test'\n"
)
# A libpython from another minor release breaks Python before cocotb discovery.
STARTUP = (
    "Traceback (most recent call last):\n"
    '  File "/venv/site-packages/pygpi/entry.py", line 5, in <module>\n'
    "    from typing import Callable\n"
    '  File "/usr/lib/python3.12/typing.py", line 2740\n'
    "    class SupportsAbs[T](Protocol):\n"
    "SyntaxError: invalid syntax\n"
)


def test_missing_results_module_imports_first():
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import klayout_tools.functional_verification_missing_results",
        ],
        check=True,
    )


def _quoted(*lines: str) -> list[str]:
    return [line.strip() for line in lines]


def _log(tmp_path, name: str, text: str) -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def _stage_over_transcript(tmp_path, monkeypatch, runner, **overrides) -> str:
    """A request over ``runner`` with the probe inconclusive, so the ordinary
    run's own post-run diagnostics are what is under test."""
    request = _stage(tmp_path, **overrides)
    _stub_runner(monkeypatch, runner)
    monkeypatch.setattr(
        rt, "_measure_vvp_python", lambda **kwargs: rt._inconclusive("x")
    )
    return request


# -- the scan -----------------------------------------------------------------


def test_scan_quotes_each_loader_line_whole(tmp_path):
    """Both of the issue's lines come back, in order and whole: the library
    path from each, the unresolved symbol from the one that carries it."""
    log = _log(tmp_path, "test.log", "fake test log\n" + "".join(LOADER_LINES))

    assert _scan_library_load_failures(log) == _quoted(*LOADER_LINES)


@pytest.mark.parametrize(
    "line",
    [
        "Failed to open using dlopen: /opt/oss-cad-suite/lib/libvvp.so",
        "ERROR: unable to open lib 'libcocotb.so'",
        "error loading library 'x'",
    ],
)
def test_scan_matches_every_marker_ignoring_case(tmp_path, line):
    """The issue's third spelling was never checked against a transcript, so
    no marker relies on case."""
    log = _log(tmp_path, "test.log", f"noise\n{line}\n")

    assert _scan_library_load_failures(log) == [line]


def test_scan_reads_every_log_and_quotes_a_line_once(tmp_path):
    build_log = _log(tmp_path, "build.log", LOADER_LINES[1])
    test_log = _log(tmp_path, "test.log", LOADER_LINES[1] + LOADER_LINES[0])

    assert _scan_library_load_failures(build_log, test_log) == _quoted(
        LOADER_LINES[1], LOADER_LINES[0]
    )


def test_scan_bounds_the_quote(tmp_path):
    """A transcript that repeats the complaint is a lead of a few lines, not
    the transcript."""
    log = _log(
        tmp_path,
        "test.log",
        "".join(f"Error loading library 'lib{i}.so'\n" for i in range(10)),
    )
    assert _scan_library_load_failures(log) == [
        f"Error loading library 'lib{i}.so'"
        for i in range(LIBRARY_LOAD_FAILURE_QUOTE_LIMIT)
    ]


def test_scan_is_empty_without_a_marker(tmp_path):
    """The benign banner is not a loader error, and a log klt cannot read
    contributes nothing."""
    log = _log(tmp_path, "test.log", BANNER + BENIGN_BANNER + "TESTS=0\n")

    assert _scan_library_load_failures(log, str(tmp_path / "nope.log")) == []


def test_missing_or_unreadable_logs_give_no_hint(tmp_path):
    assert (
        _missing_results_hint("icarus", str(tmp_path / "no.log"), str(tmp_path)) is None
    )


def test_traceback_cannot_continue_into_another_log(tmp_path):
    build = _log(tmp_path, "build.log", DISCOVERY)
    test = _log(tmp_path, "test.log", IMPORT_ERROR)
    assert _missing_results_hint("icarus", build, test) is None


def test_interrupted_traceback_does_not_claim_a_later_error(tmp_path):
    log = _log(tmp_path, "test.log", DISCOVERY + "Simulation stopped\n" + IMPORT_ERROR)
    assert _missing_results_hint("icarus", log) is None


def test_discovery_outranks_a_traceback_in_the_build_log(tmp_path):
    build = _log(tmp_path, "build.log", HANDLED)
    stack = DISCOVERY.replace("cocotb/", "/venv/site-packages/cocotb/")
    test = _log(tmp_path, "test.log", stack + IMPORT_ERROR)

    hint = _missing_results_hint("icarus", build, test)
    assert repr(IMPORT_ERROR) in hint
    assert "optional_renderer" not in hint


def test_first_traceback_is_the_fallback_without_discovery(tmp_path):
    error = "RuntimeError: simulator failed"
    log = _log(
        tmp_path, "test.log", f"Traceback (most recent call last):\n{error}\n{CLEANUP}"
    )

    hint = _missing_results_hint("icarus", log)
    assert repr(error) in hint
    assert "_running_test" not in hint


@pytest.mark.parametrize(
    ("raised", "quoted"),
    [
        ("ImportError", "ImportError"),
        (
            "ImportError: \nPlease install missing_12482_dependency\nThen rerun",
            "ImportError: Please install missing_12482_dependency",
        ),
        ("ImportError: \n\nPlease install it", "ImportError:"),
        ("ImportError:  ", "ImportError:"),
        ("DeprecationWarning: old API", "DeprecationWarning: old API"),
        ("tb.load.<locals>.MissingTool: x", "tb.load.<locals>.MissingTool: x"),
    ],
    ids=["bare", "next-line", "blank-next-line", "blank", "warning", "custom"],
)
def test_discovery_summary_shapes_outrank_other_tracebacks(tmp_path, raised, quoted):
    """A summary with no inline message, or of a type not named ``*Error``, is
    still the discovery failure. The quote takes at most one more line."""
    log = _log(tmp_path, "test.log", f"{HANDLED}{DISCOVERY}{raised}\n{CLEANUP}")

    assert _missing_results_hint("icarus", log) == (
        f"probable cause: the icarus transcript contains {quoted!r}"
    )


def test_discovery_summary_can_end_the_log(tmp_path):
    log = _log(tmp_path, "test.log", f"{HANDLED}{DISCOVERY}ImportError: ")
    assert "'ImportError:'" in _missing_results_hint("icarus", log)


def test_other_tracebacks_need_an_error_or_exception_type(tmp_path):
    log = _log(tmp_path, "test.log", "Traceback (most recent call last):\nTESTS: 0\n")
    assert _missing_results_hint("icarus", log) is None


# -- the wording --------------------------------------------------------------


@pytest.mark.parametrize("engine", ["icarus", "verilator"])
def test_loader_error_hint_is_worded_for_a_load_failure(engine):
    """Its own wording: the quoted lines between the engine's name and what
    they mean, and the wrapper-launcher cause an ``undefined symbol`` points
    at -- never the interpreter-mismatch hint's."""
    hint = _library_load_failure_hint(engine, _quoted(*LOADER_LINES))

    assert hint.startswith(
        f"probable cause: the {engine} transcript reports a library the "
        "simulator process could not load: "
    )
    assert "; ".join(repr(line) for line in _quoted(*LOADER_LINES)) in hint
    assert (
        "If the simulator failed to load libpython during initialization, "
        "cocotb may have been unable to start."
    ) in hint
    assert "OSS CAD Suite" in hint
    assert "embed layer" not in hint


# -- the entry point ----------------------------------------------------------


@pytest.mark.parametrize("engine", ["icarus", "verilator"])
def test_missing_results_xml_quotes_the_loader_error(tmp_path, monkeypatch, engine):
    """Loader lines alone: the error keeps its "produced no results file"
    text and quotes each line -- the library path, and the symbol from the
    line that has one -- as the lead."""
    runner = ProbingRunner(None, results_xml_text=None)
    runner.extra_test_log = "".join(LOADER_LINES)
    request = _stage_over_transcript(tmp_path, monkeypatch, runner, engine=engine)

    with pytest.raises(FunctionalVerificationError) as excinfo:
        run_functional_verification(request)

    message = str(excinfo.value)
    assert "produced no results file" in message
    assert f"probable cause: the {engine} transcript reports a library" in message
    for quoted in _quoted(*LOADER_LINES):
        assert repr(quoted) in message
    assert LIBPYTHON in message
    assert "XML_SetHashSalt16Bytes" in message


@pytest.mark.parametrize(
    "log_context",
    [
        "Traceback (most recent call last):\n",
        "INFO cocotb.regression running test_reference_model (1/1)\n",
    ],
    ids=["testbench-import", "running-test"],
)
def test_post_start_loader_error_preserves_missing_results(
    tmp_path, monkeypatch, log_context
):
    runner = ProbingRunner(None, results_xml_text=None)
    loader_error = "ImportError: Error loading library: libreference_model_missing.so"
    runner.extra_test_log = (
        f"INFO cocotb Initialized cocotb v2.1.0\n{log_context}{loader_error}\n"
    )
    request = _stage_over_transcript(tmp_path, monkeypatch, runner)

    with pytest.raises(FunctionalVerificationError) as excinfo:
        run_functional_verification(request)

    message = str(excinfo.value)
    assert "produced no results file" in message
    assert repr(loader_error) in message
    assert "libpython" not in message
    assert "OSS CAD Suite" not in message
    assert "Python never started" not in message
    assert "no test ran" not in message


def test_the_benign_banner_is_not_the_lead_over_a_loader_error(tmp_path, monkeypatch):
    """OSS CAD Suite's ``vvp`` prints its benign ``Unexpected sys.executable``
    banner before the loader errors. The loader lines are still the lead;
    the banner, earlier in the transcript, is not what gets quoted."""
    runner = ProbingRunner(None, results_xml_text=None)
    runner.extra_test_log = LOADER_TRANSCRIPT
    request = _stage_over_transcript(tmp_path, monkeypatch, runner)

    with pytest.raises(FunctionalVerificationError) as excinfo:
        run_functional_verification(request)

    message = str(excinfo.value)
    assert "Unable to open lib" in message
    assert "Error loading library" in message
    assert "XML_SetHashSalt16Bytes" in message
    assert "Unexpected sys.executable" not in message


@pytest.mark.parametrize(
    ("prefix", "exception", "suffix"),
    [
        (BANNER, IMPORT_ERROR, ""),
        (BANNER, MISSING_MODULE, ""),
        (OLD_BANNER, IMPORT_ERROR, CLEANUP),
        (BANNER + BENIGN_BANNER + STARTUP, IMPORT_ERROR, ""),
        (OLD_BANNER + HANDLED, IMPORT_ERROR, CLEANUP),
        (BANNER + "Loading helper ... ", IMPORT_ERROR, ""),
        (OLD_BANNER + "   ", IMPORT_ERROR, CLEANUP),
        (BANNER + HANDLED + "Loading helper ... ", MISSING_MODULE, ""),
        (OLD_BANNER + HANDLED, "ImportError", CLEANUP),
    ],
    ids=[
        "import",
        "missing-module",
        "cocotb-2.0.1",
        "interpreter-marker",
        "handled-before-discovery",
        "unfinished-stdout",
        "whitespace-prefix",
        "handled-and-unfinished-stdout",
        "no-message",
    ],
)
def test_missing_results_json_quotes_the_discovery_exception(
    tmp_path, monkeypatch, capsys, prefix, exception, suffix
):
    runner = ProbingRunner(None, results_xml_text=None)
    runner.extra_test_log = f"{prefix}{DISCOVERY}{exception}\n{suffix}"
    request = _stage_over_transcript(tmp_path, monkeypatch, runner)

    assert main(["functional-verification", request, "--format", "json"]) == 1

    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "produced no results file" in message
    assert "results_icarus.xml' -- the regression did not run to completion" in message
    assert repr(exception) in message
    for noise in (
        "Traceback",
        "tb.py",
        "optional_renderer",
        "_running_test",
        "interpreter",
        "sys.executable",
    ):
        assert noise not in message


@pytest.mark.parametrize("banner", [BANNER, OLD_BANNER])
def test_startup_info_alone_keeps_plain_missing_results(tmp_path, monkeypatch, banner):
    runner = ProbingRunner(None, results_xml_text=None)
    runner.extra_test_log = banner
    request = _stage_over_transcript(tmp_path, monkeypatch, runner)

    with pytest.raises(FunctionalVerificationError) as excinfo:
        run_functional_verification(request)

    assert str(excinfo.value).endswith("the regression did not run to completion")


@pytest.mark.parametrize(
    "marker",
    [
        BENIGN_BANNER,
        "FATAL: _embed_init_python failed\n",
        "ERROR gpi ... in _embed_init_python  Failed to initialize Python\n",
    ],
)
def test_explicit_marker_keeps_the_interpreter_mismatch_hint(
    tmp_path, monkeypatch, marker
):
    """No loader line: the interpreter-mismatch lead (issue #1103) is
    unchanged, in its own wording, and says nothing about a library."""
    runner = ProbingRunner(None, results_xml_text=None)
    runner.extra_test_log = OLD_BANNER + marker
    request = _stage_over_transcript(tmp_path, monkeypatch, runner)

    with pytest.raises(FunctionalVerificationError) as excinfo:
        run_functional_verification(request)

    message = str(excinfo.value)
    assert "produced no results file" in message
    assert marker.strip() in message
    assert "embed layer" in message
    assert "transcript reports a library" not in message


@pytest.mark.parametrize("engine", ["icarus", "verilator"])
def test_explicit_marker_outranks_a_traceback_outside_discovery(
    tmp_path, monkeypatch, engine
):
    """The interpreter is the lead, and the exception is only added to it."""
    runner = ProbingRunner(None, results_xml_text=None)
    runner.extra_test_log = BANNER + BENIGN_BANNER + STARTUP
    request = _stage_over_transcript(tmp_path, monkeypatch, runner, engine=engine)

    with pytest.raises(FunctionalVerificationError) as excinfo:
        run_functional_verification(request)

    message = str(excinfo.value)
    assert "produced no results file" in message
    assert message.endswith(
        rt._interpreter_mismatch_hint(engine, BENIGN_BANNER.strip())
        + " The transcript also contains 'SyntaxError: invalid syntax'."
    )


def test_loader_failure_outranks_a_discovery_traceback(tmp_path, monkeypatch):
    runner = ProbingRunner(None, results_xml_text=None)
    runner.extra_test_log = f"{DISCOVERY}{IMPORT_ERROR}\n{LOADER_TRANSCRIPT}"
    request = _stage_over_transcript(tmp_path, monkeypatch, runner)

    with pytest.raises(FunctionalVerificationError) as excinfo:
        run_functional_verification(request)

    assert "Unable to open lib" in str(excinfo.value)
    assert IMPORT_ERROR not in str(excinfo.value)


def test_malformed_results_xml_keeps_its_parse_error(tmp_path, monkeypatch):
    runner = ProbingRunner(None, results_xml_text="<testsuites")
    runner.extra_test_log = f"{DISCOVERY}{IMPORT_ERROR}\n"
    request = _stage_over_transcript(tmp_path, monkeypatch, runner)

    with pytest.raises(
        FunctionalVerificationError, match="not parseable XML"
    ) as excinfo:
        run_functional_verification(request)

    assert IMPORT_ERROR not in str(excinfo.value)


@pytest.mark.parametrize("transcript", [LOADER_TRANSCRIPT, DISCOVERY + IMPORT_ERROR])
def test_a_valid_results_xml_ignores_transcript_errors(
    tmp_path, monkeypatch, transcript
):
    """A run that wrote results is reported on its own evidence."""
    runner = ProbingRunner(None)
    runner.extra_test_log = transcript
    request = _stage_over_transcript(tmp_path, monkeypatch, runner)

    report = run_functional_verification(request)

    assert report["status"] == "pass"
