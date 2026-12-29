"""Shared `subprocess.CompletedProcess` test double (issue #831).

`fake_completed()` stands in for the stdlib's `subprocess.CompletedProcess`
wherever a test stubs out `subprocess.run`/`subprocess.Popen` and only needs
`returncode`/`stdout`/`stderr` back. It replaces a dozen near-identical local
`class _FakeCompleted:` / `_FakeCompletedProcess` / `_FakeNetgenCompleted`
definitions that had drifted across the test suite -- most byte-identical,
a few dropping a default or a field.

Parameter order is `(stdout, returncode, stderr)` -- `stdout` first, *not*
`returncode` first -- to match the several call sites inherited from the old
`_FakeCompleted`/`_FakeNetgenCompleted` classes that pass a single positional
string argument (e.g. `_FakeCompleted("** ngspice-99\\n")`). Putting
`returncode` first would silently rebind that positional string to
`returncode` instead of `stdout`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from klayout_tools import (
    _openroad_engine,
    remote_launcher,
    sim,
    sim_batch,
    sim_batch_launch_process,
    synthesize,
)
from klayout_tools.sim_batch_image import PointerRead


def fake_completed(
    stdout: str = "",
    returncode: int = 0,
    stderr: str = "",
) -> subprocess.CompletedProcess:
    """Build a stand-in `subprocess.CompletedProcess` for mocked subprocess calls."""
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


def measure_pool_overlap(monkeypatch, module, width):
    """Hold engine calls until a full pool has reached the measurement point."""
    make_pool = module.ThreadPoolExecutor

    def checked_pool(*, max_workers):
        # A wider pool can still schedule only the expected number at a time.
        assert max_workers == width, "unexpected executor width"
        return make_pool(max_workers=max_workers)

    monkeypatch.setattr(module, "ThreadPoolExecutor", checked_pool)
    lock = threading.Lock()
    ready = threading.Event()
    state = {"now": 0, "peak": 0}

    @contextmanager
    def running():
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
            if state["now"] == width:
                ready.set()
        try:
            if not ready.wait(timeout=20):
                ready.set()  # Release peers and later tasks on failure.
                raise AssertionError(f"expected {width} simultaneous engine calls")
            yield
        finally:
            with lock:
                state["now"] -= 1

    return state, running


def read_job_contract(argv, specs):
    """Serve a stored job.json, or an uncapped contract for a pre-existing job.

    A read of a stored job's ``inputs/request.json`` (a deck ``--attach``
    confirming which decks the job was submitted with) is answered with the
    uploaded document; with no stored spec the object is absent, as the real
    CLI reports a 404.
    """
    uri, destination = argv[-2:]
    if uri.endswith("/request.json"):
        assert destination == "-"
        spec = specs.get(uri.split("/")[-3])
        content = spec and next(
            (item.content for item in spec.inputs if item.name == "request.json"),
            None,
        )
        if content is None:
            return fake_completed(
                returncode=1,
                stderr=(
                    f"download failed: {uri} to [0-1] An error occurred (404) "
                    "when calling the HeadObject operation: Not Found"
                ),
            )
        return fake_completed(content)
    assert uri.endswith("/job.json") and destination == "-"
    spec = specs.get(uri.split("/")[-2])
    # A submitted job always states its bound; the smallest fits any assessment.
    stored = spec.to_job_json() if spec else {"cmd": "true", "timeout_seconds": 1}
    return fake_completed(json.dumps(stored))


class FakePopen:
    """Completed OpenROAD invocation with the engine's Popen interface."""

    pid = (1 << 31) - 1  # representable as pid_t, above the kernel PID limit

    def __init__(self, completed: subprocess.CompletedProcess) -> None:
        self._completed = completed
        self.returncode = None

    def poll(self):
        # Report the process as already exited: the engine's launch-time
        # container-id poll gives up immediately rather than waiting out
        # its full bound in every stubbed test (a real child would be
        # running here and report None).
        return self._completed.returncode

    def communicate(self, timeout=None):
        self.returncode = self._completed.returncode
        return self._completed.stdout, self._completed.stderr

    def wait(self, timeout=None):
        return self.returncode


def _git_passes_through(monkeypatch, fake_run: Callable, module) -> Callable:
    """Install ``fake_run`` as ``module.subprocess.run``, answering everything
    except a ``git`` probe -- which goes to the real runner, as
    :func:`_stub_subprocess_run` passes one through. A verb asks git about
    each path once its request sits under a real repository (issues #9454,
    #9510), and an engine fake asserts on every command but its own."""
    real_run = subprocess.run

    def run(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd[:1] == ["git"]:
            return real_run(cmd, *args, **kwargs)
        return fake_run(cmd, *args, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", run)
    return run


def _answering_gap_probe(fake_run: Callable) -> Callable:
    def run(cmd, *args, **kwargs):
        if str(cmd[-1]).endswith("_macro_gaps.tcl"):
            return fake_completed()
        return fake_run(cmd, *args, **kwargs)

    return run


def patch_openroad_run(
    monkeypatch, fake_run: Callable, *, answer_gap_probe: bool = False
) -> None:
    """Share one stub between blocking probes and the isolated OpenROAD launch.

    ``answer_gap_probe`` is for a ``fake_run`` that only knows the stage
    scripts: the macro pin gap probe's own run (issue #11124) then succeeds
    with no output and never reaches it.
    """
    if answer_gap_probe:
        fake_run = _answering_gap_probe(fake_run)

    def popen(argv, **kwargs):
        return FakePopen(subprocess.run(argv, **kwargs))

    _git_passes_through(monkeypatch, fake_run, _openroad_engine)
    monkeypatch.setattr(_openroad_engine, "Popen", popen)


#: The per-root clock inventory a faked OpenROAD stage dump must carry.
#: `ClockPlan.inventory` raises without it for every declared root: hex of the
#: UTF-8 root name (here `clk`) keys the period and clocked-register count.
#: `clock__propagated` is the `cts` stage's own clock mode (issue #10681).
CLOCK_METRICS = {
    "clock__period_ns__636c6b": 1.1,
    "clock__registers__636c6b": 2,
    "clock__propagated": 0,
}


_STUB_VERSION_BANNER = "ngspice-99 : stub banner\n"


def _stub_subprocess_run(
    monkeypatch,
    *,
    log_text: str = "",
    stdout: str = "** ngspice-99\n",
    side_effect=None,
    returncode: int = 0,
):
    """Patch `subprocess.run` so `run_sim` runs without the ngspice binary."""
    real_run = subprocess.run

    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None, **kw):
        if "--version" in cmd:  # the once-per-sweep engine_build probe (#3095)
            return fake_completed(_STUB_VERSION_BANNER)
        if "-o" not in cmd:
            # `subprocess.run` is patched on the shared module object, so calls
            # that are not the ngspice run this stub stands in for land here
            # too -- e.g. `pdk._git_run`'s `git -C <variant> rev-parse` probe
            # of a git-backed PDK variant. ngspice always gets `-o <log>`
            # (issue #5512).
            kw.update(capture_output=capture_output, text=text, timeout=timeout)
            return real_run(cmd, cwd=cwd, env=env, **kw)
        log_path = cmd[cmd.index("-o") + 1]
        if side_effect is not None:
            raise side_effect
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write(log_text)
        return fake_completed(stdout, returncode=returncode)

    monkeypatch.setattr(sim.subprocess, "run", fake_run)


_COVERAGE_SUMMARY = """\
Coverage Summary:
  line      : 100.0% (  6/  6)
  toggle    : 60.0% (102/170)
  branch    : 100.0% (  4/  4)
  expr      : 100.0% (  5/  5)
  fsm_state : 0.0% (  0/  0)
  fsm_arc   : 0.0% (  0/  0)
"""


def _stub_verilator_coverage(monkeypatch, *, summary=_COVERAGE_SUMMARY, returncode=0):
    """Patch `subprocess.run` so a `klt functional-verification` run reads a
    canned `verilator_coverage` summary without the binary.

    Moved verbatim from `test_functional_verification.py` (size-ratchet
    baseline) with one addition (issue #5550): anything that is not
    `verilator_coverage` goes to the real `subprocess.run` untouched, as
    `_stub_subprocess_run` does -- the response's `provenance` block runs a
    build-identity `git` probe on a dev checkout through the same patched
    module attribute.
    """
    real_run = subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd[0] != "verilator_coverage":
            return real_run(cmd, **kwargs)
        if cmd[1] == "--write-info":
            with open(cmd[2], "w", encoding="utf-8") as handle:
                handle.write("TN:verilator_coverage\nSF:gcd.v\nDA:15,538\n")
            return fake_completed(returncode=returncode)
        return fake_completed(returncode=returncode, stdout=summary)

    monkeypatch.setattr(subprocess, "run", fake_run)


def _upload_objects(
    argv: list[str], source: str, destination: str
) -> list[tuple[Path, str]]:
    """Every ``(local file, destination key)`` pair one ``cp`` upload
    ships.

    Since klayout-tools#5539 a job's whole ``inputs/`` tree goes up in a
    **single** recursive copy of a local staging directory, so the fake S3
    transports that were written for one object per call unpack that shape
    here rather than each growing its own copy of the walk.
    """
    if "--recursive" in argv and destination.endswith("/inputs"):
        root = Path(source)
        return [
            (path, f"{destination}/{path.relative_to(root).as_posix()}")
            for path in sorted(root.rglob("*"))
            if path.is_file()
        ]
    return [(Path(source), destination)]


def keep_uploaded(
    argv: list[str], source: str, destination: str, keep_dir: Path
) -> dict[str, Path]:
    """Copy every object one ``cp`` upload ships into ``keep_dir``, keyed
    by basename, and return what was kept -- a fake S3 transport merges the
    result into its own ``uploads`` record (issue #5539)."""
    kept: dict[str, Path] = {}
    for path, key in _upload_objects(argv, source, destination):
        name = key.rsplit("/", 1)[-1]
        target = Path(keep_dir) / name
        shutil.copyfile(path, target)
        kept[name] = target
    return kept


def replay_upload(
    argv: list[str],
    source: str,
    destination: str,
    handle: Callable[[Path, str], None],
) -> None:
    """Call ``handle(local file, destination key)`` for every object one
    ``cp`` upload ships -- :func:`keep_uploaded`'s sibling for a fake that
    records the full key rather than a basename (issue #5539)."""
    for path, key in _upload_objects(argv, source, destination):
        handle(path, key)


#: Joined-argv substring that identifies the **one** ``aws s3 cp
#: --recursive`` call that uploads a job's whole ``inputs/`` tree (issue
#: #5539). Usable as a `_FakeRunner.queue` key / `argvs_matching` needle
#: where the pre-#5539 tests matched a single object's key.
INPUTS_UPLOAD_ARGV = "/inputs --recursive"


def job_upload_of(argv: list[str]) -> tuple[str, str] | None:
    """The local file and remote key for a job.json upload, regardless of metadata."""
    if "cp" not in argv:
        return None
    source, key = argv[argv.index("cp") + 1 : argv.index("cp") + 3]
    if key.startswith("s3://") and key.endswith("/job.json"):
        return source, key
    return None


def inputs_upload_of(argv: list[str]) -> tuple[str, str] | None:
    """``(local staged inputs dir, ``s3://.../inputs`` prefix)`` when
    ``argv`` is a job's recursive ``inputs/`` upload, else ``None``.

    Since #5539 ``submit_job`` ships every input in one call, so a test
    that used to recognise an upload by its own object key (``"inputs/
    request.json" in joined``) recognises this call instead and looks the
    file up inside the staged tree.
    """
    if "cp" not in argv or "--recursive" not in argv:
        return None
    source, destination = argv[argv.index("cp") + 1 : argv.index("cp") + 3]
    if not destination.endswith("/inputs"):
        return None
    return source, destination


def uploaded_input_bytes(argv: list[str]) -> dict[str, bytes] | None:
    """Every staged input's bytes, keyed by its ``inputs/``-relative name,
    for a recursive ``inputs/`` upload ``argv`` -- readable only while that
    call is in flight (the staging directory is a `TemporaryDirectory`)."""
    pair = inputs_upload_of(argv)
    if pair is None:
        return None
    root = pair[0]
    staged: dict[str, bytes] = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            path = os.path.join(dirpath, name)
            staged[os.path.relpath(path, root)] = Path(path).read_bytes()
    return staged


def uploaded_request_of(argv: list[str]) -> tuple[dict, str] | None:
    """``(the uploaded worker request document, that job's id)`` when
    ``argv`` is a job's recursive ``inputs/`` upload carrying a
    ``request.json``, else ``None``."""
    pair = inputs_upload_of(argv)
    if pair is None:
        return None
    source, destination = pair
    document = Path(source, "request.json")
    if not document.is_file():
        return None
    job_id = job_id_of(destination)
    return json.loads(document.read_text()), job_id


def job_id_of(s3_uri: str) -> str:
    """The ``<job-id>`` segment of an ``s3://<bucket>/<jobs>/<job-id>/...``
    key -- how a fake tells one job apart from another's."""
    return s3_uri.partition("/jobs/")[2].split("/")[0]


def pointer_from_manifest(path) -> Callable:
    """A stand-in for ``sim_batch_image.read_batch_runner_pointer`` that
    answers every read with the identities of the AMI manifest at ``path``
    (no read failure, so no ``reason``), whatever PDK, region or budget it is
    asked for -- for gate tests that inject normalized candidates."""
    return lambda *args, **_kw: PointerRead(
        remote_launcher.published_runner_identities(args[0], args[1], path), None
    )


def fail_shard_uploads(
    monkeypatch,
    *,
    fail_units: tuple[int, ...],
    failed_status: str,
    first_units: tuple[int, ...] | None = None,
) -> list[tuple[str, tuple[int, ...]]]:
    """Fail one shard of a concurrent batch-fleet dispatch, identified by its
    units: the job whose upload carries ``fail_units`` (its explicit points'
    temperatures) answers every ``status.json`` read with ``failed_status``
    for the rest of the test, so the run leaves its shard map behind and a
    ``--resume`` finds that same job terminally failed. Never "whichever
    shard uploaded second": that flips with the dispatch schedule (issue
    #10345). Given ``first_units``, that shard uploads first and every other
    shard waits for it, fixing the arrival order while dispatch stays
    concurrent. Returns ``(job id, its units)`` per upload, in arrival order.
    """
    inner = sim_batch._run_subprocess
    uploads: list[tuple[str, tuple[int, ...]]] = []
    failed: list[str] = []
    first_uploaded = threading.Event()

    def failing(argv: list[str], timeout_s: float) -> subprocess.CompletedProcess:
        captured = uploaded_request_of(argv)
        if captured is None:
            if argv[-1] == "-" and argv[-2].endswith("/status.json"):
                if job_id_of(argv[-2]) in failed:
                    return fake_completed(failed_status)
            return inner(argv, timeout_s)
        document, job_id = captured
        points = document["_explicit_points"]
        units = tuple(sorted(int(point["temperature_c"]) for point in points))
        if first_units is not None and units != first_units:
            assert first_uploaded.wait(timeout=20), "the first shard never uploaded"
        uploads.append((job_id, units))
        if units == fail_units:
            failed.append(job_id)
        if units == first_units:
            first_uploaded.set()
        return inner(argv, timeout_s)

    monkeypatch.setattr(sim_batch, "_run_subprocess", failing)
    return uploads


def _patch_yosys_run(monkeypatch, fake) -> None:
    """Install a ``subprocess.run``-shaped fake across the Yosys spawns.

    Every Yosys invocation -- the ``yosys -s`` script run and the ``yosys
    -V`` / ``help abc`` capability probes -- spawns through
    ``_engine_proc.run_in_group``, which delegates to ``subprocess.run``
    (start_new_session + group kill, issue #5871). Patching ``run`` on the
    shared stdlib module intercepts all of them; a mocked ``run`` spawns
    nothing, so ``run_in_group`` records no pid and kills nothing.

    Tests exercising the REAL spawn path (the process-group regression
    tests in ``test_synthesize_timeout.py``) patch nothing and put a stub
    ``yosys`` binary on ``PATH`` instead.
    """
    _git_passes_through(monkeypatch, fake, synthesize)


_STAT_TEE_RE = re.compile(r"^tee -q -o (\S+) stat ")


def write_yosys_stats(
    script_path: str, final: object, pre_map: object = None, *, cwd: str | None = None
) -> None:
    """Write the ``tee -q -o <path> stat`` outputs of a generated Yosys
    script the way a real run would, in script order: the last is the final
    stat and gets ``final``; every earlier one is the pre-``dfflibmap``
    latch stat (issue #10775) and gets ``pre_map``, defaulting to ``final``.
    A relative path resolves against ``cwd``, as ``_run_yosys`` would."""
    with open(script_path, encoding="utf-8") as handle:
        paths = [
            match.group(1)
            for match in (_STAT_TEE_RE.match(line.rstrip("\n")) for line in handle)
            if match
        ]
    assert paths, "generated .ys script has no `tee -q -o ... stat` line"
    for path in paths:
        payload = final if path == paths[-1] or pre_map is None else pre_map
        if not os.path.isabs(path):
            path = os.path.join(cwd or os.getcwd(), path)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)


def stub_subprocess_run(monkeypatch, stub):
    """Fake ``subprocess.run`` for Batch tests, the launcher included.

    A real launch is spawned through a supervisor, not ``subprocess.run``
    (issue #11158), so faking ``subprocess.run`` alone would let the
    launcher start for real.
    """

    def launcher(argv, timeout_s, env):
        return stub(argv, capture_output=True, text=True, timeout=timeout_s, env=env)

    monkeypatch.setattr(subprocess, "run", stub)
    monkeypatch.setattr(sim_batch_launch_process, "_run_launcher", launcher)
