"""`klt sim` deck path: the ngspice thread pin (issue #9908).

The deck path pins as the corner path does (#3619): an explicit
`options.threads_per_worker` always, else `set num_threads=1` in every
pending unit's generated `.spiceinit` when the pool the executing host
resolved can run more than one of them at once. The stub engine inspects
the unit init at launch, the fake batch fleet runs the real worker, and both
report shapes -- one job and a split -- carry the worker's evidence.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.batch_memory_fakes import CLIENT_TIMESTAMP_FIELDS, assert_reattached_shards
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks as sd
from klayout_tools import sim_decks_recovery as rec
from klayout_tools import sim_memory_cap as mc
from klayout_tools.sim import SimError
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    deck_request,
    install_fake_batch,
    run_local,
    write_request,
)
from test_sim_decks_batch_split import _install, _MultiFleet, _run
from test_sim_decks_batch_timeout_recovery import _KilledFleet
from test_sim_decks_batch_timeout_recovery import _request as _recovery_request
from test_sim_decks_memory_cap import GIB, _meminfo

_PIN = "set num_threads=1"


@pytest.fixture(autouse=True)
def _uncapped_host(monkeypatch):
    monkeypatch.delenv(sim.MAX_WORKERS_ENV, raising=False)


@pytest.fixture(autouse=True)
def _no_real_fleet(monkeypatch):
    # A batch test that forgets its fake fleet fails here; it never reaches aws.
    def refuse(argv, *_):
        raise AssertionError(f"no fake fleet installed; refusing {argv[0]!r}")

    monkeypatch.setattr(sb, "_run_subprocess", refuse)


def _digest(lines):
    return (
        "sha256:"
        + hashlib.sha256("".join(line + "\n" for line in lines).encode()).hexdigest()
    )


def _decks(tmp_path, count=2, *, batch=False, backend="local", deck=None, **options):
    """`count` passing stub decks with no declared outputs, over `options`."""
    request = (batch_deck_request if batch else deck_request)(tmp_path)
    (tmp_path / "deck.spice").write_text(
        deck or "* caller-composed deck\n", encoding="utf-8"
    )
    request["backend"] = "batch" if batch else backend
    request["decks"] = [
        {"id": f"d{i}", "deck": "deck.spice", "outputs": []} for i in range(count)
    ]
    request["options"].update(options)
    return request


def _init(tmp_path, unit_id) -> str:
    return (tmp_path / "out" / unit_id / ".spiceinit").read_text(encoding="utf-8")


def _spiceinits(tmp_path) -> list[str]:
    return sorted(
        path.read_text(encoding="utf-8")
        for path in (tmp_path / "out").rglob(".spiceinit")
    )


def _worker(report):
    return report["environment"]["remote"]["worker_environment"]


def _done_fleet(monkeypatch):
    """The fake fleet: it runs the staged request through the real worker."""
    install_fake_batch(monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"}))


class TestOption:
    """Validated before submission with the corner error, forwarded, and
    applied to a lone deck."""

    @pytest.mark.parametrize("bad", [0, -1, 1.5, "2", True])
    def test_invalid_is_the_corner_error_before_anything_runs(self, tmp_path, bad):
        request = _decks(tmp_path, threads_per_worker=bad)
        with pytest.raises(SimError) as err:
            run_local(tmp_path, request)
        assert str(err.value) == "options.threads_per_worker must be a positive integer"
        assert not (tmp_path / "out").exists()

    def test_invalid_is_refused_before_offhost_staging(self, tmp_path):
        request = _decks(tmp_path, batch=True, threads_per_worker=0)
        with pytest.raises(SimError, match="options.threads_per_worker"):
            sd.stage_deck_job(request, request_dir=str(tmp_path))
        # The batch preflight stages the same way: a `--dry-run` refuses too.
        path = write_request(tmp_path, request)
        with pytest.raises(SimError, match="options.threads_per_worker"):
            sim.run_sim(str(path), backend="batch", dry_run=True)

    def test_forwarded_in_the_worker_request(self, tmp_path):
        request = _decks(tmp_path, batch=True, threads_per_worker=3)
        _, worker_request = sd.stage_deck_job(request, request_dir=str(tmp_path))
        assert worker_request["options"]["threads_per_worker"] == 3

    def test_not_forwarded_when_unset(self, tmp_path):
        request = _decks(tmp_path, batch=True)
        _, worker_request = sd.stage_deck_job(request, request_dir=str(tmp_path))
        assert "threads_per_worker" not in worker_request["options"]

    def test_applies_to_a_lone_deck(self, tmp_path):
        report = run_local(tmp_path, _decks(tmp_path, count=1, threads_per_worker=4))
        assert report["status"] == "pass"
        assert _init(tmp_path, "d0") == "set num_threads=4\n"
        assert report["environment"]["threads_per_worker"] == 4
        assert report["environment"]["ngspice_init"] == {
            "source": "thread_pin",
            "lines": ["set num_threads=4"],
            "sha256": _digest(["set num_threads=4"]),
        }

    def test_precedes_the_declared_lines(self, tmp_path):
        request = _decks(
            tmp_path,
            count=1,
            threads_per_worker=2,
            ngspice_init=["set num_threads=8"],
        )
        report = run_local(tmp_path, request)
        assert _init(tmp_path, "d0") == "set num_threads=2\nset num_threads=8\n"
        assert report["environment"]["ngspice_init"] == {
            "source": "request",
            "lines": ["set num_threads=2", "set num_threads=8"],
            "sha256": _digest(["set num_threads=2", "set num_threads=8"]),
        }


class TestImplicitPin:
    """Resolved on the executing host, from its pool and the pending units."""

    def test_a_shared_host_pins_every_unit(self, tmp_path):
        request = _decks(tmp_path, backend="local-parallel", max_workers=2)
        report = run_local(tmp_path, request)
        assert report["status"] == "pass"
        assert _spiceinits(tmp_path) == [f"{_PIN}\n", f"{_PIN}\n"]
        assert report["environment"]["threads_per_worker"] == 1
        assert report["environment"]["ngspice_init"] == {
            "source": "thread_pin",
            "lines": [_PIN],
            "sha256": _digest([_PIN]),
        }

    @pytest.mark.parametrize(
        ("backend", "count", "options"),
        [
            ("local", 2, {}),
            ("local-parallel", 2, {"max_workers": 1}),
            ("local-parallel", 1, {"max_workers": 4}),
        ],
        ids=["local", "one-worker-pool", "one-deck"],
    )
    def test_a_lone_worker_keeps_the_ambient_init(
        self, tmp_path, backend, count, options
    ):
        report = run_local(
            tmp_path, _decks(tmp_path, count, backend=backend, **options)
        )
        assert report["status"] == "pass"
        assert _spiceinits(tmp_path) == []
        assert "threads_per_worker" not in report["environment"]
        assert report["environment"]["ngspice_init"] is None

    def test_host_cap_narrows_the_pool_below_the_pin(self, tmp_path, monkeypatch):
        monkeypatch.setenv(sim.MAX_WORKERS_ENV, "1")
        request = _decks(tmp_path, backend="local-parallel", max_workers=4)
        report = run_local(tmp_path, request)
        assert report["environment"]["max_workers"] == 1
        assert _spiceinits(tmp_path) == []
        assert "threads_per_worker" not in report["environment"]

    def test_memory_cap_narrows_the_pool_below_the_pin(self, tmp_path, monkeypatch):
        # One 30 GiB worker fits in 32 GiB less the 2 GiB headroom.
        monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
        request = _decks(
            tmp_path,
            backend="local-parallel",
            max_workers=2,
            mem_per_worker_mb=30 * GIB / mc.MB,
        )
        report = run_local(tmp_path, request)
        assert report["environment"]["memory_cap"]["workers"] == 1
        assert _spiceinits(tmp_path) == []
        assert "threads_per_worker" not in report["environment"]

    def test_engine_sees_the_pin_at_launch(self, tmp_path):
        # The stub copies .spiceinit from its cwd while it runs: a declared
        # output copied from it proves the pin was there at spawn time.
        request = _decks(
            tmp_path,
            backend="local-parallel",
            max_workers=2,
            deck="* stub-copy-input: .spiceinit seen.spiceinit\n",
        )
        for deck in request["decks"]:
            deck["outputs"] = ["seen.spiceinit"]
        report = run_local(tmp_path, request)
        assert report["status"] == "pass", report["units"]
        assert (tmp_path / "out" / "d1" / "seen.spiceinit").read_text() == f"{_PIN}\n"

    def test_nothing_launched_reports_no_launch_configuration(self, tmp_path):
        request = _decks(tmp_path, backend="local-parallel", max_workers=2)
        assert run_local(tmp_path, request)["environment"]["threads_per_worker"] == 1

        request["options"]["resume"] = True
        again = run_local(tmp_path, request)
        assert all(unit["resumed"] for unit in again["units"])
        assert "threads_per_worker" not in again["environment"]
        assert "ngspice_init" not in again["environment"]


class TestAmbientInitWarning:
    """The init klt generates replaces the executing host's `~/.spiceinit`
    exactly as a corner's does (issue #9950): the corner path's warning is
    said once, where `sim_decks_launch.resolve` runs, and only when there
    is an ambient file to displace."""

    def _home(self, tmp_path, monkeypatch, home_init="set ngbehavior=hsa\n"):
        home = tmp_path / "home"
        home.mkdir(exist_ok=True)
        if home_init is not None:
            (home / ".spiceinit").write_text(home_init)
        monkeypatch.setenv("HOME", str(home))

    @pytest.mark.parametrize(
        ("count", "options", "source"),
        [
            (2, {"max_workers": 2}, "thread_pin"),
            (2, {"max_workers": 2, "ngspice_init": ["set numdgt=12"]}, "request"),
            (1, {"threads_per_worker": 2}, "thread_pin"),
            (2, {"max_workers": 1, "ngspice_init": ["set numdgt=12"]}, "request"),
        ],
        ids=["pin", "pin-and-declared", "explicit-pin", "declared-alone"],
    )
    def test_a_generated_init_warns_once_when_it_displaces_the_home_file(
        self, tmp_path, monkeypatch, capsys, count, options, source
    ):
        self._home(tmp_path, monkeypatch)
        report = run_local(
            tmp_path, _decks(tmp_path, count, backend="local-parallel", **options)
        )
        assert report["status"] == "pass"
        assert _spiceinits(tmp_path)  # klt's own file is what displaced it
        assert report["environment"]["ngspice_init"]["source"] == source
        err = capsys.readouterr().err
        assert err.count("klt: warning:") == 1
        assert (
            "replaces (does not merge with) the ambient init file ~/.spiceinit;" in err
        )
        assert str(tmp_path / "home") not in err

    @pytest.mark.parametrize(
        "options",
        [{"threads_per_worker": 2}, {"ngspice_init": ["set numdgt=12"]}],
        ids=["explicit-pin", "declared-alone"],
    )
    def test_a_fully_resumed_run_does_not_warn(
        self, tmp_path, monkeypatch, capsys, options
    ):
        self._home(tmp_path, monkeypatch)
        request = _decks(tmp_path, count=1, backend="local-parallel", **options)
        assert run_local(tmp_path, request)["status"] == "pass"
        assert capsys.readouterr().err.count("klt: warning:") == 1
        init_path = tmp_path / "out" / "d0" / ".spiceinit"
        stamp = init_path.stat().st_mtime_ns

        request["options"]["resume"] = True
        report = run_local(tmp_path, request)
        assert report["status"] == "pass"
        assert report["environment"]["resume"]["resumed_units"] == 1
        assert init_path.stat().st_mtime_ns == stamp
        assert "klt: warning:" not in capsys.readouterr().err

    def test_a_host_without_a_home_file_is_silent(self, tmp_path, monkeypatch, capsys):
        self._home(tmp_path, monkeypatch, home_init=None)
        report = run_local(
            tmp_path, _decks(tmp_path, backend="local-parallel", max_workers=2)
        )
        assert report["status"] == "pass"
        assert _spiceinits(tmp_path) == [f"{_PIN}\n", f"{_PIN}\n"]
        assert "klt: warning:" not in capsys.readouterr().err

    def test_no_generated_init_is_silent_and_reports_none(
        self, tmp_path, monkeypatch, capsys
    ):
        self._home(tmp_path, monkeypatch)
        report = run_local(
            tmp_path, _decks(tmp_path, count=1, backend="local-parallel", max_workers=4)
        )
        assert report["status"] == "pass"
        assert _spiceinits(tmp_path) == []
        assert report["environment"]["ngspice_init"] is None
        assert "klt: warning:" not in capsys.readouterr().err

    def test_the_worker_says_it_once_on_a_batch_run(
        self, tmp_path, monkeypatch, capsys
    ):
        # Only the executing host sees its own `~/.spiceinit`, and the client
        # never resolves the pin: the fake fleet's in-process worker is the
        # one warning, once.
        self._home(tmp_path, monkeypatch)
        _done_fleet(monkeypatch)
        report = _run(tmp_path, _decks(tmp_path, batch=True, max_workers=2))
        assert report["status"] == "pass"
        assert _worker(report)["ngspice_init"]["source"] == "thread_pin"
        err = capsys.readouterr().err
        assert err.count("klt: warning:") == 1
        assert "replaces (does not merge with)" in err


class TestStagedSpiceinit:
    """A `.spiceinit` the unit stages itself is kept, after the pin."""

    _STAGED = b"set num_threads=4\r\n* caf\xc3\xa9 without a final newline"

    def _staged(self, tmp_path, **options) -> dict:
        (tmp_path / "spiceinit.in").write_bytes(self._STAGED)
        request = _decks(tmp_path, backend="local-parallel", **options)
        request["decks"][0]["inputs"] = [{"path": "spiceinit.in", "name": ".spiceinit"}]
        return request

    def test_follows_the_pin_byte_for_byte(self, tmp_path):
        report = run_local(tmp_path, self._staged(tmp_path, max_workers=2))
        assert report["status"] == "pass"
        assert (tmp_path / "out" / "d0" / ".spiceinit").read_bytes() == (
            f"{_PIN}\n".encode() + self._STAGED
        )
        assert _init(tmp_path, "d1") == f"{_PIN}\n"

    def test_follows_an_explicit_pin_on_a_lone_deck(self, tmp_path):
        report = run_local(
            tmp_path, self._staged(tmp_path, count=1, threads_per_worker=2)
        )
        assert report["status"] == "pass"
        assert (tmp_path / "out" / "d0" / ".spiceinit").read_bytes() == (
            b"set num_threads=2\n" + self._STAGED
        )

    def test_stays_untouched_without_a_pin(self, tmp_path):
        report = run_local(tmp_path, self._staged(tmp_path, max_workers=1))
        assert report["status"] == "pass"
        assert (tmp_path / "out" / "d0" / ".spiceinit").read_bytes() == self._STAGED


class _LegacyFleet(_FakeFleet):
    """A runner whose deck report predates the launch fields."""

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        path = Path(local_dir) / sb.BATCH_REPORT_FILENAME
        report = json.loads(path.read_text(encoding="utf-8"))
        for field in ("threads_per_worker", "ngspice_init"):
            report["environment"].pop(field, None)
        path.write_text(json.dumps(report), encoding="utf-8")


class TestBatchReport:
    """One job: the worker's evidence reaches `remote.worker_environment`."""

    def test_exposes_the_workers_implicit_pin(self, tmp_path, monkeypatch):
        _done_fleet(monkeypatch)
        report = _run(tmp_path, _decks(tmp_path, batch=True, max_workers=2))
        assert report["status"] == "pass"
        assert _init(tmp_path, "d1") == f"{_PIN}\n"
        assert report["environment"]["threads_per_worker"] == 1
        assert _worker(report)["threads_per_worker"] == 1
        assert _worker(report)["ngspice_init"] == {
            "source": "thread_pin",
            "lines": [_PIN],
            "sha256": _digest([_PIN]),
        }

    def test_exposes_an_explicit_pin_forwarded_to_a_one_deck_job(
        self, tmp_path, monkeypatch
    ):
        _done_fleet(monkeypatch)
        request = _decks(tmp_path, batch=True, count=1, threads_per_worker=3)
        report = _run(tmp_path, request)
        assert _worker(report)["threads_per_worker"] == 3
        assert _worker(report)["ngspice_init"]["lines"] == ["set num_threads=3"]

    def test_an_unpinned_job_reports_no_pin(self, tmp_path, monkeypatch):
        _done_fleet(monkeypatch)
        report = _run(tmp_path, _decks(tmp_path, batch=True, count=1))
        assert report["status"] == "pass"
        assert _worker(report)["threads_per_worker"] is None
        assert _worker(report)["ngspice_init"] is None

    def test_missing_worker_evidence_stays_unknown(self, tmp_path, monkeypatch):
        # An older runner's report: the client's own option is no fallback.
        install_fake_batch(
            monkeypatch, _LegacyFleet({"state": "done", "exit_code": "0"})
        )
        report = _run(tmp_path, _decks(tmp_path, batch=True, threads_per_worker=2))
        assert report["status"] == "pass"
        assert _worker(report)["threads_per_worker"] is None
        assert _worker(report)["ngspice_init"] is None

    def test_a_failed_job_with_a_usable_report_still_exposes_it(
        self, tmp_path, monkeypatch
    ):
        request = _decks(tmp_path, batch=True, max_workers=2, deck="* stub-exit: 3\n")
        install_fake_batch(
            monkeypatch, _FakeFleet({"state": "failed", "exit_code": "4"})
        )
        report = _run(tmp_path, request)
        assert report["status"] == "error"
        assert _worker(report)["threads_per_worker"] == 1
        assert _worker(report)["ngspice_init"]["lines"] == [_PIN]

    def test_units_from_their_records_with_no_record_keep_the_pin_unknown(
        self, tmp_path, monkeypatch
    ):
        # The worker pinned every unit but wrote no pool record (a serial `local`
        # run); completion records store no pin. A record does (#11552).
        request = _recovery_request(tmp_path)
        request["options"]["threads_per_worker"] = 2
        _install(monkeypatch, _KilledFleet())
        report = _run(tmp_path, request)
        remote = report["environment"]["remote"]
        assert remote[rec.UNIT_RECOVERY_KEY]["recovered_ids"] == ["done", "boom", "cut"]
        assert _worker(report)["threads_per_worker"] is None
        assert _worker(report)["ngspice_init"] is None


class TestSplitReport:
    """Each shard keeps its own evidence beside its `unit_ids`, on attach too."""

    def test_each_shard_keeps_its_own_pin(self, tmp_path, monkeypatch):
        _install(monkeypatch, _MultiFleet())
        request = _decks(tmp_path, batch=True, count=3, max_workers=2)
        report = _run(tmp_path, request, max_units_per_job=2)

        first, second = report["environment"]["remote"]["shards"]
        assert [shard["unit_ids"] for shard in (first, second)] == [
            ["d0", "d1"],
            ["d2"],
        ]
        assert first["threads_per_worker"] == 1
        assert first["ngspice_init"]["source"] == "thread_pin"
        assert second["threads_per_worker"] is None  # one deck: nothing to share with
        assert second["ngspice_init"] is None
        for shard in (first, second):
            assert all(
                isinstance(shard["remote"][key], str) for key in CLIENT_TIMESTAMP_FIELDS
            )
        # No single value describes both shards.
        assert "threads_per_worker" not in report["environment"]
        assert "ngspice_init" not in report["environment"]

        attached = _run(
            tmp_path,
            request,
            attach_job_id=str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME),
            max_units_per_job=2,
        )
        assert_reattached_shards(
            [first, second], attached["environment"]["remote"]["shards"]
        )

    def test_a_shard_that_collected_nothing_keeps_none(self, tmp_path, monkeypatch):
        fleet = _MultiFleet()
        fleet.fail_collect = True
        _install(monkeypatch, fleet)
        request = _decks(tmp_path, batch=True, count=4, max_workers=2)
        report = _run(tmp_path, request, max_units_per_job=2)

        shards = report["environment"]["remote"]["shards"]
        assert [shard["state"] for shard in shards] == ["failed", "failed"]
        assert all(
            shard["threads_per_worker"] is None and shard["ngspice_init"] is None
            for shard in shards
        )
