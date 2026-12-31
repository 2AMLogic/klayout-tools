"""Shared opt-in fixtures for tests that stub external engines.

It also hosts a session-scoped dirty-tree tripwire (issue #3204): the set of
untracked, non-ignored paths in the checkout is snapshotted at session start
and compared at session finish. A test that leaks a file into the repo (a
stray ``cwd``-relative write) fails the run and the new paths are listed.
Files that were already untracked before the session do not count.

Environment:
    KLT_TESTS_ALLOW_DIRTY_TREE=1  disable the tripwire.
    KLT_TEST_SHARD=k/N            run one shard of the suite (``_sharding.py``).
    KLT_TEST_RUNNING_DIR=DIR      record the running tests into DIR
                                  (``_running_tests.py``; CI's deadline reads them).

The check is skipped outside a git checkout and, under pytest-xdist, runs on
the controller only.

A second tripwire (issue #8502) fails the session at startup unless the
``klayout_tools`` that this conftest imported came from this checkout's
``src/``: an interpreter whose editable install points at another checkout
(the primary ``.venv`` run from a worktree) would otherwise test that other
checkout's source and report it as this one's result. The check is skipped
when the checkout has no ``src/klayout_tools`` (a copied conftest) and, under
pytest-xdist, runs on the controller only.
"""

import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import klayout_tools
from klayout_tools import (
    _openroad_io,
    _version_scheme,
    drc_klayout_launch,
    equiv_transition_budget,
    sim_batch_headroom,
    sim_batch_image,
    sim_batch_launch,
    sim_batch_runner_version,
    sim_batch_submit_dispatch,
    yield_campaign,
)
from klayout_tools import _paths as paths_module

# Rewrite asserts in this support module like a test module's, so a failed
# `assert` in its helpers keeps the introspected values (issue #10063 split).
pytest.register_assert_rewrite("_pdk_stackup_support")

_REAL_SUBPROCESS_RUN = subprocess.run


@pytest.fixture(autouse=True)
def stubbed_run_covers_deck_launches(monkeypatch):
    """A test that stubs ``subprocess.run`` stubs the native DRC deck launch.

    The launch watches its process as it runs (issue #12373), so it uses
    ``Popen``, which such a stub would not intercept: a real ``klayout`` would
    start under a test that meant to fake it. Unstubbed, nothing changes.
    """
    real_launch = drc_klayout_launch._run_deck

    def launch(cmd, raw_log_dir, timeout_s, watch):
        if subprocess.run is _REAL_SUBPROCESS_RUN:
            return real_launch(cmd, raw_log_dir, timeout_s, watch)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)

    monkeypatch.setattr(drc_klayout_launch, "_run_deck", launch)


@pytest.fixture(scope="session")
def built_wheel(tmp_path_factory):
    """Build the distribution once for tests that exercise its installed layout."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("needs the `uv` CLI to build a wheel")
    out = tmp_path_factory.mktemp("dist")
    build = subprocess.run(
        [uv, "build", "--wheel", "--out-dir", str(out)],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert build.returncode == 0, f"uv build failed:\n{build.stdout}\n{build.stderr}"
    (wheel,) = out.glob("*.whl")
    return wheel


@pytest.fixture
def real_build_identity_git(monkeypatch):
    """Keep source-build Git probes independent of global engine-run stubs.

    Engine tests patch the shared stdlib ``subprocess.run`` module object.
    Provenance now resolves the live build too, so preserve its real runner
    before those patches rather than treating Git as ngspice/Yosys/etc.
    """
    real = SimpleNamespace(
        run=subprocess.run, SubprocessError=subprocess.SubprocessError
    )
    # Every git probe behind the build identity runs in ``_version_scheme``:
    # its own live-checkout version probe for an editable install (issue
    # #2823), and ``build_identity``'s as well, through its ``_git``
    # (issue #9049).
    monkeypatch.setattr(_version_scheme, "subprocess", real)


@pytest.fixture
def skip_yield_preflight(monkeypatch):
    """Let mocked `yield-campaign` tests run without the native extension.

    Only the pre-dispatch check is stubbed; a real `run_yield` still checks.
    """
    monkeypatch.setattr(yield_campaign, "load_yield_native", lambda *a, **k: None)


@pytest.fixture
def bare_name_ngspice_resolution(monkeypatch):
    """Resolve ``ngspice`` to its bare name, without needing a real install.

    ``sim.py`` resolves the binary via
    :func:`klayout_tools._paths.resolve_tool_binary` (``shutil.which``) before
    dispatching any corner (issue #2423), so a mocked-``subprocess.run`` test
    would otherwise fail on a host with no ``ngspice``. Opt in per module with
    ``pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")``.
    Every other name still goes through the real ``which``, so tests gated on
    the shared ngspice probe (``tests/helpers/tool_probes.py``, evaluated at
    import time) are unaffected.
    """
    real_which = shutil.which

    def fake_which(cmd, *args, **kwargs):
        return cmd if cmd == "ngspice" else real_which(cmd, *args, **kwargs)

    monkeypatch.setattr(paths_module.shutil, "which", fake_which)


class _FrozenClock:
    """A ``time.monotonic`` stand-in that moves only when a test says so."""

    def __init__(self) -> None:
        self.now = 0.0

    def advance(self, seconds: float) -> None:
        self.now += seconds

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def frozen_transition_clock(monkeypatch) -> _FrozenClock:
    """Freeze the register-transition check's post-processing clock (#10996).

    ``klt equiv``'s ``"yosys-sequential"`` engine charges the Python work
    between the check's two Yosys runs -- the design JSON load, the register
    map, the comparison circuit -- against the check's own ``timeout_s`` and
    reports it in ``transition_check.elapsed_s``, measured on
    ``equiv_transition_budget._clock``. Frozen, that time is exactly what a
    test advances with :meth:`_FrozenClock.advance`, so a fake Yosys's claimed
    elapsed time is all an exact ``elapsed_s`` shows. Opt in per module with
    ``pytestmark = pytest.mark.usefixtures("frozen_transition_clock")``.
    """

    clock = _FrozenClock()
    monkeypatch.setattr(equiv_transition_budget, "_clock", clock)
    return clock


@pytest.fixture
def stub_sim_build(monkeypatch):
    """Give a simulated executable a stable build identity across resume calls."""
    from klayout_tools import sim_resume_engine

    build = {"binary_sha256": "a" * 64, "version_banner": "ngspice test build"}
    monkeypatch.setattr(sim_resume_engine, "probe_engine_build", lambda binary: build)


@pytest.fixture
def transient_visibility_retry(monkeypatch):
    """The live ingest-canary cases re-read a visibility `gh api` refused
    with a transient failure instead of failing the leg (issues #9723,
    #9728, #10272): ``ingest_canary_helpers.retry_transient_visibility`` wraps
    ``repo_visibility`` -- up to five reads, 0.25 s, 0.5 s, 5 s and 15 s
    apart -- for ``(HTTP 503)`` / ``(HTTP 504)`` and the one recorded exit-1
    decoder failure. ``scripts/ingest-canary.py``'s own gate stays
    single-read: the retry exists only where a test asks for it.

    Opt in per test, by parameter or ``pytest.mark.usefixtures``.
    """
    from ingest_canary_helpers import ic, retry_transient_visibility

    monkeypatch.setattr(
        ic, "repo_visibility", retry_transient_visibility(ic.repo_visibility)
    )


@pytest.fixture
def case_insensitive_fs(tmp_path):
    """``tmp_path`` on a file system that ignores letter case (issue #10764).

    A name in other letter case is the same file only there, so a test of
    that spelling is skipped everywhere else, where it would be testing a
    second, unrelated file. Opt in per test.
    """
    probe = tmp_path / "Case-Probe"
    probe.touch()
    try:
        ignores_case = (tmp_path / "case-probe").exists()
    finally:
        probe.unlink()
    if not ignores_case:
        pytest.skip("needs a file system that ignores letter case")
    return tmp_path


@pytest.fixture(autouse=True)
def _no_host_sim_backend_default(monkeypatch):
    """Keep the suite hermetic on fleet hosts that set ``KLT_SIM_BACKEND``.

    2am#1004 sets ``KLT_SIM_BACKEND=batch`` in the AWS workers' daemon
    environment, which every sweep -- including one running this suite --
    inherits. Tests that rely on the ``local`` default must never pick it up
    and submit a real Spot job; the tests that exercise the host default set
    it themselves.
    """
    # Unit tests resolve fleet configs without accessing a host's live AWS profile.
    monkeypatch.setattr(
        sim_batch_image,
        "read_batch_runner_pointer",
        lambda *args, **kwargs: sim_batch_image.PointerRead([], None),
    )
    # That stand-in publishes no runner image, which under the default
    # `runner_version_check: "enforce"` raises the unknown-runner advisory
    # (issue #9009) in every batch test -- the fixture's artifact, not the
    # host's finding. Mute it suite-wide; tests/test_sim_batch_runner_unknown.py
    # re-arms it for the flows that are about the advisory.
    monkeypatch.setattr(
        sim_batch_runner_version, "warn_unknown_runner", lambda *_: None
    )
    monkeypatch.delenv("KLT_SIM_BACKEND", raising=False)
    # Those hosts also name a real provision script, which a test whose request
    # omits `batch.provision_script_path` would silently fall back to: it would
    # pass there and fail in CI. The tests about the variable set it themselves.
    monkeypatch.delenv("KLT_BATCH_PROVISION_SCRIPT", raising=False)
    # Keep implicit ngspice pins independent of concurrent work on this host.
    monkeypatch.setattr(os, "getloadavg", lambda: (0.0, 0.0, 0.0), raising=False)
    # The same for `klt netlist`'s host default (issue #3182): a host that
    # keeps xschem off itself sets KLT_NETLIST_BACKEND=batch, and a local
    # netlist test must never submit a real batch job.
    monkeypatch.delenv("KLT_NETLIST_BACKEND", raising=False)
    # And for `klt sim`'s capacity-wait default (issue #9930): a fleet host
    # may set KLT_BATCH_CAPACITY_WAIT_S so its harnesses wait out refusals,
    # and a test that counts a refused launch's attempts must not inherit a
    # retry budget. The tests about the variable set it themselves.
    monkeypatch.delenv("KLT_BATCH_CAPACITY_WAIT_S", raising=False)
    # The launch gate is process-wide (issue #11274): a capacity refusal in
    # one test must not serialize the concurrent launches of the next, so every
    # test starts with the gate open. Its launch limit is set above what any
    # test runs at once, so that no test's concurrency depends on the host's
    # CPU count (issue #11975); the limit's own tests set it.
    monkeypatch.setattr(
        sim_batch_launch, "_launch_gate", sim_batch_launch.LaunchGate(limit=64)
    )
    monkeypatch.delenv(sim_batch_launch.MAX_LAUNCHES_ENV, raising=False)
    # A corner `--submit-only` walks its shards on as many threads as the host's
    # launch limit (issue #12300). One here, so which shard a test's fake fleet
    # fails, and the order it launches in, do not depend on the CPU count; the
    # concurrent-submit tests restore it.
    monkeypatch.setattr(sim_batch_submit_dispatch, "dispatch_width", lambda: 1)
    # The headroom readings are process-wide too (issue #11399): a reading one
    # test took must not serve the next, so every test starts with none.
    monkeypatch.setattr(
        sim_batch_headroom, "_readings", sim_batch_headroom.HeadroomReadings()
    )
    # A worker that has its own `openroad` on PATH must not leak its build
    # string into the error text of a failed run (issue #9763): the formatter
    # probes `openroad -version`, so the tests that pin that text would
    # otherwise depend on the host. The tests about the clause set their own.
    monkeypatch.setattr(_openroad_io, "openroad_version", lambda: None)


# --- dirty-tree tripwire (issue #3204) ---------------------------------------

# Other tests monkeypatch the shared ``subprocess.run`` module attribute, so
# keep a reference to the real one taken at import time.
_REAL_RUN = subprocess.run
_REPO_ROOT = Path(__file__).resolve().parent.parent
_ALLOW_ENV = "KLT_TESTS_ALLOW_DIRTY_TREE"
_UNTRACKED_KEY = "_klt_untracked_snapshot"


def _untracked_paths():
    """Untracked non-ignored paths, or ``None`` when not a usable git tree."""
    try:
        proc = _REAL_RUN(
            ["git", "ls-files", "--others", "--exclude-standard", "-z"],
            cwd=_REPO_ROOT,
            capture_output=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return {p for p in proc.stdout.decode(errors="replace").split("\0") if p}


def _tripwire_active(config):
    return not os.environ.get(_ALLOW_ENV) and not hasattr(config, "workerinput")


def pytest_configure(config):
    # Imported on demand: tests copy this conftest alone into scratch checkouts.
    if os.environ.get("KLT_TEST_SHARD"):
        import _sharding

        _sharding.activate(config)
    if os.environ.get("KLT_TEST_RUNNING_DIR"):
        import _running_tests

        _running_tests.activate(config)
    if config.getoption("cov_source", default=None):
        _save_coverage_from_lvs_worker()


def _save_coverage_from_lvs_worker():
    """Keep the coverage of the worker `klt lvs` forks (issue #10590).

    The worker leaves through `os._exit`, which discards what it traced, so
    code reached only through the CLI would read as uncovered. Coverage's own
    settings reach too far: `concurrency = multiprocessing` exports
    COVERAGE_RCFILE to every subprocess, cocotb's user coverage included, and
    `patch = _exit` delays other forked children past their tests' deadlines.
    """
    import coverage

    from klayout_tools import lvs_supervisor

    send_report = lvs_supervisor._send_report

    def send_report_then_save(compute, channel):
        try:
            send_report(compute, channel)
        finally:
            current = coverage.Coverage.current()
            if current is not None:
                current.save()

    lvs_supervisor._send_report = send_report_then_save


def pytest_sessionstart(session):
    _check_import_origin(session.config)
    if not _tripwire_active(session.config):
        return
    snapshot = _untracked_paths()
    if snapshot is not None:
        setattr(session.config, _UNTRACKED_KEY, snapshot)


def pytest_sessionfinish(session, exitstatus):
    if not _tripwire_active(session.config):
        return
    before = getattr(session.config, _UNTRACKED_KEY, None)
    if before is None:
        return
    after = _untracked_paths()
    if after is None:
        return
    new = sorted(after - before)
    if not new:
        return
    lines = "\n".join(f"  {p}" for p in new)
    print(
        "\nERROR: the test session left new untracked files in the repo "
        f"(issue #3204):\n{lines}\n"
        f"Fix the offending test (use tmp_path) or set {_ALLOW_ENV}=1.",
        flush=True,
    )
    if int(session.exitstatus) == 0:
        session.exitstatus = 1


# --- import-origin tripwire (issue #8502) -------------------------------------

_SRC_ROOT = _REPO_ROOT / "src"


def _check_import_origin(config):
    if hasattr(config, "workerinput"):
        return
    expected = _SRC_ROOT.resolve()
    # A conftest copied into a checkout without this layout has nothing to
    # compare against.
    if not (expected / "klayout_tools").is_dir():
        return
    imported = Path(klayout_tools.__file__).resolve()
    if imported.is_relative_to(expected):
        return
    raise pytest.UsageError(
        "klayout_tools was imported from\n"
        f"  {imported}\n"
        "but this checkout's tests exercise\n"
        f"  {expected / 'klayout_tools'}\n"
        "(issue #8502): the run would silently test another checkout's source. "
        'Re-run with PYTHONPATH="$PWD/src" or from an environment installed '
        "for this checkout."
    )
