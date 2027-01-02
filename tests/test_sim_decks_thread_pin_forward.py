"""Issue #11748: a batch deck list on a runner predating the implicit thread
pin (#9908, klt 0.10.8) is pinned by the job command, or says it was not.

The end-to-end tests run the real job command in ``bash`` with a fake runner
``klt`` that reports the chosen version and otherwise runs this checkout's CLI
over a stub engine, then collect its outputs through the client. No test here
touches AWS, SSH or S3.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from helpers.batch_memory_fakes import install_fake_batch
from klayout_tools import _deck_thread_pin_program as program
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks_thread_pin as pin
from test_sim_decks import (
    _FakeFleet,
    _publish_runner,
    batch_deck_request,
    run_local,
)

PIN = "set num_threads=1"
OLD = "0.10.0"
NEW = "0.10.8"
CLIENT = "0.10.13"
#: A development build that may or may not include #9908 (a149544b5 does).
DEV = "0.10.6.dev84+gabc"
READS_ONLY = "set previous_threads=$num_threads"


def _publish(monkeypatch, *runners) -> None:
    """Pin the client and publish ``runners`` (``None``: identity unknown)."""
    monkeypatch.setattr(sb._provenance, "klt_version", lambda: CLIENT)
    _publish_runner(monkeypatch, *runners)


def _warn(request: dict) -> dict:
    request["batch"]["runner_version_check"] = "warn"
    return request


def _staged(tmp_path: Path, *lines: str, units: int = 2) -> dict:
    """A deck list whose first ``units`` decks stage their own ``.spiceinit``."""
    request = batch_deck_request(tmp_path)
    (tmp_path / "own.spiceinit").write_text(
        "".join(f"{line}\n" for line in lines), encoding="utf-8"
    )
    for deck in request["decks"][:units]:
        deck["inputs"] = [{"path": "own.spiceinit", "name": ".spiceinit"}]
    return request


class _JobFleet(_FakeFleet):
    """Runs each submitted job command as the instance would: ``klt
    --version`` answers ``runner``, anything else is this checkout's CLI,
    without its implicit thread pin unless ``native_pin``."""

    def __init__(self, tmp_path: Path, runner: str, native_pin: bool):
        super().__init__({})
        self.unpin = (
            ""
            if native_pin
            else (
                "from klayout_tools import sim_decks_launch as launch; "
                "launch.default_threads_per_worker = lambda *_: None; "
            )
        )
        self.root = tmp_path / "instance"
        self.runner = runner
        self.ran: subprocess.CompletedProcess | None = None

    def poll(self, config, job_id, **kwargs):
        bash = shutil.which("bash")
        if bash is None:
            pytest.skip("bash not available")
        inputs, self.outputs, bin_dir = (
            self.root / "in",
            self.root / "out",
            self.root / "bin",
        )
        for directory in (inputs, self.outputs, bin_dir):
            directory.mkdir(parents=True)
        for item in self.specs[job_id].inputs:
            if item.local_path is not None:
                shutil.copyfile(item.local_path, inputs / item.name)
            else:
                (inputs / item.name).write_text(item.content, encoding="utf-8")
        klt = bin_dir / "klt"
        klt.write_text(
            "#!/bin/sh\n"
            f'if [ "$1" = "--version" ]; then echo "klt {self.runner}"; exit 0; fi\n'
            f"exec '{sys.executable}' -c "
            f"'{self.unpin}from klayout_tools.cli import main; "
            'raise SystemExit(main())\' "$@"\n',
            encoding="utf-8",
        )
        klt.chmod(0o755)
        self.ran = subprocess.run(
            [bash, "-c", self.specs[job_id].cmd],
            env={
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "HOME": str(self.root),
                # The worker probe runs its stub engine from mktemp's directory.
                # Keep it beside the fake klt even on hosts with a noexec /tmp.
                "TMPDIR": str(self.root),
                "EDA_OUTPUT_DIR": str(self.outputs),
                "EDA_INPUT_DIR": str(inputs),
            },
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        code = self.ran.returncode
        return {"state": "failed" if code == 87 else "done", "exit_code": str(code)}

    def collect(self, config, job_id, local_dir, **kwargs):
        shutil.copytree(self.outputs, local_dir, dirs_exist_ok=True)

    def executed_request(self) -> dict:
        return json.loads((self.root / "in" / "request.json").read_text("utf-8"))


def _run_job(
    tmp_path, monkeypatch, request, runner, *, published=None, native_pin=False
):
    """Submit ``request``, run its job command on ``runner``, collect."""
    _publish(monkeypatch, published)
    fleet = install_fake_batch(monkeypatch, _JobFleet(tmp_path, runner, native_pin))
    report = run_local(tmp_path, request, outdir="out")
    return report, fleet


def _unit_init(fleet: _JobFleet, unit_id: str) -> list[str]:
    path = fleet.outputs / sb.BATCH_ARTIFACTS_DIRNAME / unit_id / ".spiceinit"
    return path.read_text("utf-8").splitlines() if path.exists() else []


@pytest.mark.parametrize(
    ("lines", "sets"),
    [
        (["set num_threads=1"], True),
        (["  SET  NUM_THREADS = 4"], True),
        (["set numdgt=12 num_threads=2"], True),
        (["* set num_threads=1"], False),
        (["unset num_threads"], False),
        (["set my_num_threads=1"], False),
        ([], False),
        # Each as ngspice 47 reads the line in a ``.spiceinit``.
        ([READS_ONLY], False),
        (["set previous = $num_threads"], False),
        (['set label="num_threads=4"'], False),
        (['set label="a ; set num_threads=3"'], False),
        (["set names = ( num_threads 6 )"], False),
        (["* note ; set num_threads=3"], False),
        ([f"{READS_ONLY} num_threads=2"], True),
        (["set numdgt=12;set num_threads=2"], True),
        (['set "num_threads"=4'], True),
        (["set numdgt=12 $ num_threads=7"], True),
    ],
)
def test_which_init_lines_set_the_thread_count(lines, sets):
    assert program.sets_num_threads(lines) is sets


@pytest.mark.parametrize(
    ("options", "units", "scoped"),
    [
        ({}, 2, True),
        ({"max_workers": 4, "ngspice_init": ["set numdgt=12"]}, 2, True),
        ({}, 1, False),
        ({"max_workers": 1}, 8, False),
        ({"threads_per_worker": 2}, 8, False),
        ({"ngspice_init": ["set num_threads=2"]}, 8, False),
    ],
)
def test_the_scope_of_the_implicit_pin(options, units, scoped):
    assert pin.in_scope(options, units) is scoped
    worker = {"decks": [{}] * units, "options": options}
    assert bool(pin.job_step(worker, "enforce")) is scoped


def test_another_engine_gets_no_step():
    worker = {"decks": [{}, {}], "engine": "xyce", "options": {}}
    assert pin.job_step(worker, "enforce") == ""


class TestProgram:
    """The on-instance program's arguments, rewritten request and output files."""

    def _run(
        self,
        tmp_path,
        *,
        mode="enforce",
        release=OLD,
        supports_init="1",
        own=None,
        closed_stderr=False,
    ):
        unit = {"deck": {"staged": "d", "name": "a.sp"}, "inputs": [], "includes": []}
        if own is not None:
            (tmp_path / "init").write_text(own, encoding="utf-8")
            unit["inputs"] = [{"staged": "init", "name": ".spiceinit"}]
        request = tmp_path / "request.json"
        request.write_text(json.dumps({"decks": [unit, unit]}), encoding="utf-8")
        marker, report = tmp_path / "marker.json", tmp_path / "report.json"
        paths = [str(path) for path in (request, marker, report)]
        args = [mode, release, supports_init, *paths, "some_code", "87"]
        if closed_stderr:
            reader, writer = os.pipe()
            os.close(reader)
            with os.fdopen(writer, "wb") as stderr:
                code = subprocess.run(
                    [sys.executable, "-I", str(program.__file__), *args],
                    stderr=stderr,
                    check=False,
                    timeout=10,
                ).returncode
        else:
            code = program.main(args)

        def read(path):
            return json.loads(path.read_text("utf-8")) if path.exists() else None

        options = read(request).get("options", {})
        return code, options.get("ngspice_init"), read(marker), read(report)

    def test_forwards(self, tmp_path):
        code, init, marker, report = self._run(tmp_path)
        assert (code, init, report) == (0, [PIN], None)
        assert marker == {"status": "forwarded", "reason": None}

    @pytest.mark.parametrize("closed_stderr", [False, True], ids=["open", "closed"])
    def test_refuses_under_enforce(self, tmp_path, closed_stderr):
        code, init, marker, report = self._run(
            tmp_path, own="set numdgt=12\n", closed_stderr=closed_stderr
        )
        assert (code, init) == (87, None)
        assert marker == {"status": "refused", "reason": "staged_spiceinit"}
        assert report["error"]["code"] == "some_code"
        assert "was not run" in report["error"]["message"]

    def test_records_under_warn(self, tmp_path):
        code, init, marker, report = self._run(
            tmp_path, mode="warn", release="0.9", supports_init="0"
        )
        assert (code, init, report) == (0, None, None)
        assert marker == {
            "status": "unpinned",
            "reason": "runner_lacks_ngspice_init",
        }

    def test_leaves_self_pinned_units_alone(self, tmp_path):
        assert self._run(tmp_path, own=f"{PIN}\n") == (0, None, None, None)


class TestInstance:
    """The runner's version is learned on the instance."""

    @pytest.mark.parametrize("runner", [OLD, "0.10", "0.10.7.dev300+gabc"])
    def test_a_runner_predating_the_pin_is_handed_it(
        self, tmp_path, monkeypatch, runner
    ):
        report, fleet = _run_job(
            tmp_path, monkeypatch, batch_deck_request(tmp_path), runner
        )
        assert fleet.ran.returncode == 0, fleet.ran.stderr
        assert report["status"] == "pass", report["units"]
        assert fleet.executed_request()["options"]["ngspice_init"] == [PIN]
        for unit in ("tt_27c", "ss_125c"):
            assert PIN in _unit_init(fleet, unit)
        remote = report["environment"]["remote"]
        assert remote["deck_thread_pin"] == {"status": "forwarded", "reason": None}
        assert remote["runner_request_features"]["status"] == "supported"
        assert "diagnostics" not in report

    def test_the_pin_goes_ahead_of_the_declared_lines(self, tmp_path, monkeypatch):
        request = batch_deck_request(tmp_path)
        request["options"]["ngspice_init"] = ["set numdgt=12"]
        _, fleet = _run_job(tmp_path, monkeypatch, request, OLD)
        assert fleet.executed_request()["options"]["ngspice_init"] == [
            PIN,
            "set numdgt=12",
        ]

    @pytest.mark.parametrize("runner", [NEW, "0.10.9.dev2+gabc"])
    def test_a_runner_with_the_pin_is_left_alone(self, tmp_path, monkeypatch, runner):
        report, fleet = _run_job(
            tmp_path, monkeypatch, batch_deck_request(tmp_path), runner
        )
        assert report["status"] == "pass", report["units"]
        assert "ngspice_init" not in fleet.executed_request()["options"]
        assert not (fleet.outputs / pin.MARKER_FILENAME).exists()
        assert "deck_thread_pin" not in report["environment"]["remote"]
        assert "diagnostics" not in report

    def test_an_unreadable_release_under_warn_is_left_alone(
        self, tmp_path, monkeypatch
    ):
        # The deck capability gate can read 0.10, but the version preflight
        # discards the malformed release, leaving rfull empty.
        request = _warn(batch_deck_request(tmp_path))
        report, fleet = _run_job(tmp_path, monkeypatch, request, "0.10..")
        assert fleet.ran.returncode == 0, fleet.ran.stderr
        assert report["status"] == "pass", report["units"]
        assert "ngspice_init" not in fleet.executed_request()["options"]
        assert not (fleet.outputs / pin.MARKER_FILENAME).exists()
        remote = report["environment"]["remote"]
        assert "deck_thread_pin" not in remote
        assert remote["runner_request_features"]["status"] == "unknown"

    def test_reading_the_thread_count_does_not_set_it(self, tmp_path, monkeypatch):
        request = batch_deck_request(tmp_path)
        request["options"]["ngspice_init"] = [READS_ONLY]
        report, fleet = _run_job(tmp_path, monkeypatch, request, OLD)
        assert fleet.executed_request()["options"]["ngspice_init"] == [PIN, READS_ONLY]
        remote = report["environment"]["remote"]
        assert remote["deck_thread_pin"] == {"status": "forwarded", "reason": None}

    @pytest.mark.parametrize("line", ["x", READS_ONLY])
    def test_enforce_refuses_units_that_cannot_be_pinned(
        self, tmp_path, monkeypatch, line
    ):
        report, fleet = _run_job(tmp_path, monkeypatch, _staged(tmp_path, line), OLD)
        assert fleet.ran.returncode == sb._BATCH_PREFLIGHT_REJECT_EXIT
        assert not (fleet.outputs / sb.BATCH_ARTIFACTS_DIRNAME).exists()
        error = json.loads((fleet.outputs / sb.BATCH_REPORT_FILENAME).read_text())
        assert error["error"]["code"] == sb.BATCH_RUNNER_FEATURE_CODE
        assert report["status"] == "error"
        remote = report["environment"]["remote"]
        assert remote["deck_thread_pin"] == {
            "status": "refused",
            "reason": "staged_spiceinit",
        }
        assert remote["runner_request_features"]["status"] == "unsupported"
        (diagnostic,) = report["diagnostics"]
        assert "the request was not run" in diagnostic["message"]

    @pytest.mark.parametrize("units", [1, 2])
    def test_warn_runs_them_and_reports_unpinned(self, tmp_path, monkeypatch, units):
        request = _warn(_staged(tmp_path, "set numdgt=12", units=units))
        report, fleet = _run_job(tmp_path, monkeypatch, request, OLD)
        assert report["status"] == "pass", report["units"]
        assert "ngspice_init" not in fleet.executed_request()["options"]
        remote = report["environment"]["remote"]
        assert remote["runner_request_features"] == {
            "required": ["decks", pin.FEATURE],
            "missing": [pin.FEATURE],
            "status": "unsupported",
        }
        assert (
            "job-wide pin was not supplied" in (remote["runner_compatibility_warning"])
        )
        (diagnostic,) = report["diagnostics"]
        assert diagnostic["code"] == sb.BATCH_RUNNER_FEATURE_PREDATED_CODE
        assert diagnostic["source"] == "runner"
        assert diagnostic["features"] == [pin.FEATURE]
        assert "a unit without its own num_threads" in diagnostic["message"]

    def test_warn_speaks_only_for_units_without_their_own_setting(
        self, tmp_path, monkeypatch
    ):
        request = _warn(_staged(tmp_path, "set num_threads=2", units=1))
        report, fleet = _run_job(tmp_path, monkeypatch, request, OLD)
        assert _unit_init(fleet, "tt_27c") == ["set num_threads=2"]
        assert _unit_init(fleet, "ss_125c") == []
        (diagnostic,) = report["diagnostics"]
        assert "job-wide pin was not supplied" in diagnostic["message"]
        assert "a unit without its own num_threads" in diagnostic["message"]
        assert "each on ngspice" not in diagnostic["message"]

    @pytest.mark.parametrize("published", [None, DEV], ids=["instance", "image"])
    @pytest.mark.parametrize("staged", [False, True], ids=["plain", "staged"])
    def test_a_development_runner_with_the_pin_is_left_alone(
        self, tmp_path, monkeypatch, published, staged
    ):
        request = (
            _staged(tmp_path, "set numdgt=12")
            if staged
            else batch_deck_request(tmp_path)
        )
        report, fleet = _run_job(
            tmp_path,
            monkeypatch,
            request,
            DEV,
            published=published,
            native_pin=True,
        )
        assert fleet.ran.returncode == 0, fleet.ran.stderr
        assert report["status"] == "pass", report["units"]
        assert "ngspice_init" not in fleet.executed_request()["options"]
        assert not (fleet.outputs / pin.MARKER_FILENAME).exists()
        for unit in ("tt_27c", "ss_125c"):
            assert PIN in _unit_init(fleet, unit)
        assert "deck_thread_pin" not in report["environment"]["remote"]
        assert "diagnostics" not in report

    def test_a_development_runner_without_the_pin_is_refused_on_the_instance(
        self, tmp_path, monkeypatch
    ):
        report, fleet = _run_job(
            tmp_path, monkeypatch, _staged(tmp_path, "x"), DEV, published=DEV
        )
        assert fleet.ran.returncode == sb._BATCH_PREFLIGHT_REJECT_EXIT
        assert report["environment"]["remote"]["deck_thread_pin"]["status"] == (
            "refused"
        )

    def test_units_that_pin_themselves_are_left_alone(self, tmp_path, monkeypatch):
        report, fleet = _run_job(tmp_path, monkeypatch, _staged(tmp_path, PIN), OLD)
        assert fleet.ran.returncode == 0, fleet.ran.stderr
        assert report["status"] == "pass", report["units"]
        assert "deck_thread_pin" not in report["environment"]["remote"]
        assert "diagnostics" not in report

    def test_a_runner_dropping_the_option_is_reported_under_warn(
        self, tmp_path, monkeypatch
    ):
        request = _warn(batch_deck_request(tmp_path))
        report, fleet = _run_job(tmp_path, monkeypatch, request, "0.9.2")
        assert "ngspice_init" not in fleet.executed_request()["options"]
        remote = report["environment"]["remote"]
        assert remote["deck_thread_pin"] == {
            "status": "unpinned",
            "reason": "runner_lacks_ngspice_init",
        }
        assert pin.FEATURE in remote["runner_request_features"]["missing"]
        # The version mismatch's own warning is kept beside the pin's.
        warning = remote["runner_compatibility_warning"]
        assert f"submitting client is {CLIENT}" in warning
        assert "job-wide pin was not supplied" in warning

    def test_a_failed_step_under_warn_is_recorded(self, tmp_path, monkeypatch):
        """The step itself fails: the job still runs, marked unpinned."""
        monkeypatch.setattr(pin, "files", lambda _: tmp_path)
        (tmp_path / "_deck_thread_pin_program.py").write_text(
            "raise SystemExit(1)\n", encoding="utf-8"
        )
        request = _warn(batch_deck_request(tmp_path))
        report, _ = _run_job(tmp_path, monkeypatch, request, OLD)
        assert report["status"] == "pass", report["units"]
        assert report["environment"]["remote"]["deck_thread_pin"] == {
            "status": "unpinned",
            "reason": "pin_step_failed",
        }
