"""Issue #10710: a batch deck-list job that omits ``options.max_workers``
asks its worker for the corner job's pool, ``--max-workers
"$EDA_PHYSICAL_CORES"`` -- the pool ``sim.md`` documents for any ``batch``
job -- instead of falling back to ``local-parallel``'s own
``os.cpu_count() // 8`` (two decks at a time on a 16-vCPU instance, where
eight were promised).

The fake fleet here executes the **generated** job command through a real
shell, so the ``${EDA_PHYSICAL_CORES:+...}`` expansion is the one the fleet's
runner performs: a recording ``klt`` answers the preflight and captures the
``klt sim`` argv, then the staged worker request runs through the real
``local-parallel`` worker with the ``--max-workers`` that argv carried. The
host and memory caps stay the worker's, as on the instance. No test invokes
the real ``aws`` CLI, touches S3, or makes a network call.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from klayout_tools import sim, sim_decks_batch
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks as sd
from klayout_tools import sim_decks_pool_width as pw
from klayout_tools import sim_memory_cap as mc
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    install_fake_batch,
    write_request,
)
from test_sim_decks_memory_cap import CONSTRAINED_MB, GIB, _capped_width, _meminfo

_CORES_ENV = "EDA_PHYSICAL_CORES"
_DONE = {"state": "done", "exit_code": "0"}


class _CommandFleet(_FakeFleet):
    """``collect`` runs the job's generated command under ``bash -c`` with a
    recording ``klt`` on ``PATH`` (``cores`` is ``$EDA_PHYSICAL_CORES``:
    ``None`` unsets it), then runs the staged worker request through the real
    ``local-parallel`` worker with the ``--max-workers`` the shell handed
    over -- and the pool record directory it was given -- and publishes that
    report as the job's ``report.json``."""

    def __init__(self, status: dict, job_root: Path, *, cores: str | None = None):
        super().__init__(status)
        self.job_root = job_root
        self.cores = cores
        self.worker_argv: list[str] | None = None
        self.record_dir = ""
        self.output_dir = ""
        self.pool_record: dict | None = None

    def collect(self, config, job_id, local_dir, **kwargs):
        spec = self.specs[job_id]
        in_dir = self.job_root / job_id / "input"
        in_dir.mkdir(parents=True)
        worker = None
        for item in spec.inputs:
            if item.local_path is not None:
                shutil.copyfile(item.local_path, in_dir / item.name)
            else:
                worker = json.loads(item.content)
                (in_dir / item.name).write_text(item.content, encoding="utf-8")
        out_dir = Path(local_dir)
        self._execute(spec, in_dir, out_dir)
        argv = self.worker_argv
        assert argv is not None and argv[0] == "sim"
        flag = (
            argv[argv.index("--max-workers") + 1] if "--max-workers" in argv else None
        )
        self.output_dir = str(out_dir)
        with patch.dict(os.environ, {pw.POOL_RECORD_DIR_ENV: self.record_dir}):
            report = sd.run_deck_request(
                worker,
                request_dir=str(in_dir),
                backend="local-parallel",
                max_workers=int(flag) if flag is not None else None,
                artifacts_dir=str(out_dir / sb.BATCH_ARTIFACTS_DIRNAME),
            )
        record = out_dir / pw.POOL_RECORD_FILENAME
        self.pool_record = json.loads(record.read_text(encoding="utf-8"))
        (out_dir / sb.BATCH_REPORT_FILENAME).write_text(json.dumps(report))

    def _execute(self, spec, in_dir: Path, out_dir: Path) -> None:
        bash = shutil.which("bash")
        if bash is None:
            pytest.skip("bash not available")
        bin_dir = self.job_root / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        record = bin_dir / "klt-sim-argv"
        record.unlink(missing_ok=True)
        record_dir = bin_dir / "klt-sim-pool-dir"
        klt = bin_dir / "klt"
        klt.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "--version" ]; then '
            f'echo "klt {sb._provenance.klt_version()}"; exit 0; fi\n'
            f'printf \'%s\\n\' "$@" > "{record}"\n'
            f'printf \'%s\' "${pw.POOL_RECORD_DIR_ENV}" > "{record_dir}"\n',
            encoding="utf-8",
        )
        klt.chmod(0o755)
        env = {
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "EDA_INPUT_DIR": str(in_dir),
            "EDA_OUTPUT_DIR": str(out_dir),
        }
        if self.cores is not None:
            env[_CORES_ENV] = self.cores
        proc = subprocess.run(
            [bash, "-c", spec.cmd],
            env=env,
            cwd=in_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert record.is_file(), proc.stderr
        self.worker_argv = record.read_text(encoding="utf-8").splitlines()
        self.record_dir = record_dir.read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _worker_host(monkeypatch):
    """The worker sees a 16-vCPU instance (its fallback is 2) and no host cap."""
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    monkeypatch.delenv(sim.MAX_WORKERS_ENV, raising=False)


def _twelve_decks(tmp_path: Path, **options) -> dict:
    """A twelve-deck batch list; ``options`` ride ``options`` verbatim, so a
    case that omits ``max_workers`` really omits it."""
    request = batch_deck_request(tmp_path)
    (tmp_path / "deck.spice").write_text("* caller-composed deck\n", encoding="utf-8")
    request["decks"] = [
        {"id": f"u{i}", "deck": "deck.spice", "outputs": []} for i in range(12)
    ]
    request["options"].update(options)
    return request


def _submit(tmp_path, monkeypatch, request, cores, **kwargs):
    fleet = _CommandFleet(dict(_DONE), tmp_path / "job", cores=cores)
    install_fake_batch(monkeypatch, fleet)
    path = write_request(tmp_path, request)
    with patch.object(sd, "ThreadPoolExecutor", wraps=ThreadPoolExecutor) as pool:
        report = sim.run_sim(str(path), backend="batch", **kwargs)
    return fleet, report, pool


def test_job_command_captures_stderr_from_the_first_line():
    """The command's first line tees stderr into the collected tree (issue
    #5328), so the report redirect appears exactly once, as its marker."""
    cmd = sim_decks_batch._deck_batch_command("enforce", {}, [])
    assert cmd.startswith(sb._job_stderr_capture_prefix())
    assert cmd.count('> "$EDA_OUTPUT_DIR/report.json"') == 1


@pytest.mark.parametrize(
    ("cores", "requested", "flag", "expected"),
    [
        ("8", None, None, 8),
        ("8", 3, None, 3),
        ("8", None, 5, 5),
        (None, None, None, 2),
        ("", None, None, 2),
    ],
    ids=["omitted", "request-wins", "cli-override-wins", "unset", "empty"],
)
def test_generated_worker_command_names_the_pool_the_worker_runs(
    tmp_path, monkeypatch, capsys, cores, requested, flag, expected
):
    """An omitted count asks for ``$EDA_PHYSICAL_CORES`` before any cap; an
    explicit request or CLI override is forwarded with no worker flag; an
    unset or empty harness variable leaves the worker's own fallback."""
    options = {} if requested is None else {"max_workers": requested}
    fleet, report, pool = _submit(
        tmp_path,
        monkeypatch,
        _twelve_decks(tmp_path, **options),
        cores,
        max_workers=flag,
        artifacts_dir=str(tmp_path / "out"),
    )

    argv = fleet.worker_argv
    pinned = requested is not None or flag is not None
    assert ("--max-workers" in argv) is (not pinned and cores not in (None, ""))
    if "--max-workers" in argv:
        assert argv[argv.index("--max-workers") + 1] == cores
    staged = json.loads(
        next(i.content for i in fleet.spec.inputs if i.name == "request.json")
    )
    assert staged["options"].get("max_workers") == (flag or requested)
    assert report["passed"] == 12
    assert report["environment"]["max_workers"] == expected
    pool.assert_called_once_with(max_workers=expected)
    # The record goes to the job's own output root, never under ``--outdir``.
    assert fleet.record_dir == fleet.output_dir
    assert fleet.pool_record["max_workers"] == expected
    assert "klt sim: warning:" not in capsys.readouterr().err


def test_host_cap_still_applies_at_the_worker(tmp_path, monkeypatch, capsys):
    """The command asks for eight; the worker's ``KLT_SIM_MAX_WORKERS`` clamp
    is the pool that runs, and it is that width the report carries."""
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, "2")
    fleet, report, pool = _submit(
        tmp_path,
        monkeypatch,
        _twelve_decks(tmp_path),
        "8",
        artifacts_dir=str(tmp_path / "out"),
    )
    assert fleet.worker_argv[fleet.worker_argv.index("--max-workers") + 1] == "8"
    assert report["environment"]["max_workers"] == 2
    pool.assert_called_once_with(max_workers=2)
    assert "exceeds this host's KLT_SIM_MAX_WORKERS=2 cap" in capsys.readouterr().err


def test_memory_cap_still_applies_at_the_worker(tmp_path, monkeypatch):
    """The command asks for eight; the forwarded ``options.mem_per_worker_mb``
    lowers the pool on the instance's own memory, with the same fields a
    worker report always carries."""
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    fleet, report, pool = _submit(
        tmp_path,
        monkeypatch,
        _twelve_decks(tmp_path, mem_per_worker_mb=CONSTRAINED_MB),
        "8",
        artifacts_dir=str(tmp_path / "out"),
    )
    environment = report["environment"]
    assert fleet.worker_argv[fleet.worker_argv.index("--max-workers") + 1] == "8"
    assert environment["max_workers"] == _capped_width()
    assert environment["memory_cap"] == {
        "workers": _capped_width(),
        "available_bytes": 32 * GIB,
    }
    pool.assert_called_once_with(max_workers=_capped_width())
