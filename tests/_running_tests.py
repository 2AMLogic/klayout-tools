"""Record which test each pytest process is running (issue #11632).

Set ``KLT_TEST_RUNNING_DIR`` to a directory and every pytest process writes its
pid to ``<dir>/<process>.pid`` and, from ``pytest_runtest_logstart`` to
``pytest_runtest_logfinish``, the test it is running to ``<dir>/<process>.running``.
``scripts/ci-pytest-memory.sh`` reads them when its deadline fires, so a job
that stalls ends naming the tests that were still running. A ``SIGUSR1`` makes
a process write its threads' tracebacks to ``<dir>/<process>.traceback``, which
shows where a stalled one sits.

The process is ``gw0``, ``gw1``, ... in an xdist worker and ``main`` otherwise;
under xdist ``main`` is the controller, which runs no test of its own.
``tests/conftest.py`` activates this module when the variable is set, or load
it with ``-p _running_tests``. The variable is dropped from the environment of
every process that runs tests, so a pytest that a test starts does not record
into the same directory; the xdist controller keeps it for its workers.
"""

from __future__ import annotations

import faulthandler
import os
import signal
import time
from pathlib import Path

import pytest

ENV = "KLT_TEST_RUNNING_DIR"
DUMP_SIGNAL = signal.SIGUSR1
# Open for the session: faulthandler writes straight to the descriptor.
_open_traceback_files: list = []
# Once per process, whether conftest, `-p` or both asked.
_active = False


def _process() -> str:
    return os.environ.get("PYTEST_XDIST_WORKER", "main")


def _stamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class RunningTests:
    def __init__(self, running_file: Path) -> None:
        self._file = running_file
        self._partial = running_file.with_name(running_file.name + ".partial")

    def pytest_runtest_logstart(self, nodeid, location) -> None:
        # Replaced whole, so a reader never sees half of it.
        self._partial.write_text(f"{_stamp()}\n{nodeid}\n", encoding="utf-8")
        self._partial.replace(self._file)

    def pytest_runtest_logfinish(self, nodeid, location) -> None:
        self._file.unlink(missing_ok=True)


def activate(config: pytest.Config) -> None:
    """Record this process; record its running test if it runs tests."""
    global _active
    if _active or os.environ.get(ENV) is None:
        return
    _active = True
    directory = os.environ[ENV]
    runs_tests = hasattr(config, "workerinput") or not config.getoption(
        "numprocesses", None
    )
    if runs_tests:
        del os.environ[ENV]
    stem = Path(directory) / _process()
    stem.with_name(f"{stem.name}.pid").write_text(f"{os.getpid()}\n")
    dump = stem.with_name(f"{stem.name}.traceback").open("a", encoding="utf-8")
    _open_traceback_files.append(dump)
    faulthandler.register(DUMP_SIGNAL, file=dump, all_threads=True)
    if runs_tests:
        config.pluginmanager.register(
            RunningTests(stem.with_name(f"{stem.name}.running")), "klt-running-tests"
        )


def pytest_configure(config: pytest.Config) -> None:
    activate(config)
