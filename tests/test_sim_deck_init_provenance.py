"""The deck-list ``options.ngspice_init`` recording gap on a batch runner
(issue #11353, `src/klayout_tools/sim_deck_init_provenance.py`).

A runner from 0.10.0 (the application floor, #9024) up to 0.10.8 (the
recording floor, #9908) applies the init lines on a deck list but records no
``environment.ngspice_init``, and the runner gate reports a match. The gap
is warned about before launch, named on the collected report, and never a
refusal. The fake fleets are `test_sim_decks._FakeFleet` behind the same
transport names: no test here touches AWS, SSH or S3.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.batch_memory_fakes import install_fake_batch
from klayout_tools import sim, sim_batch_launch_fields, sim_decks_pool
from klayout_tools import sim_batch as sb
from klayout_tools import sim_deck_init_provenance as gap
from klayout_tools.sim import SimError
from test_sim_decks import (
    TestBatchAsync,
    _FakeFleet,
    _publish_runner,
    batch_deck_request,
    run_local,
    write_request,
)
from test_sim_decks_batch_split import _MultiFleet, _request, _run, _staged_ids
from test_sim_decks_split_submit import (
    _no_host_fleet_config,  # noqa: F401  (pytest fixture, requested by pytestmark)
)

_CLIENT = "0.10.13.dev160"
#: The stderr wording of the gap, pinned once.
_IN_THE_GAP = (
    "klt 0.10.0) applies options.ngspice_init on a deck list but predates klt 0.10.8"
)

pytestmark = pytest.mark.usefixtures("_no_host_fleet_config")


@pytest.fixture(autouse=True)
def _unwarned():
    gap._WARNED.clear()
    gap._client_version.cache_clear()
    yield
    gap._client_version.cache_clear()


class _RunnerFleet(_FakeFleet):
    """A done-job fake fleet whose worker behaves like one ``klt`` build: the
    identity file the preflight leaves names ``runner`` (``None``: the file
    is absent), and unless ``records`` the deck report carries neither of
    the launch fields #9908 added."""

    def __init__(self, runner: str | None, *, records: bool = False):
        super().__init__({"state": "done", "exit_code": "0"})
        self.runner = runner
        self.records = records

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        self._emulate(local_dir)

    def _emulate(self, local_dir: str) -> None:
        if not self.records:
            path = Path(local_dir, sb.BATCH_REPORT_FILENAME)
            report = json.loads(path.read_text(encoding="utf-8"))
            for key in ("ngspice_init", "threads_per_worker"):
                report["environment"].pop(key, None)
            path.write_text(json.dumps(report), encoding="utf-8")
        if self.runner is not None:
            Path(local_dir, sb.BATCH_RUNNER_IDENTITY_FILENAME).write_text(
                json.dumps({"runner_klt_version": self.runner}), encoding="utf-8"
            )


class _RunnerMultiFleet(_MultiFleet):
    """``_MultiFleet`` over workers behaving like ``runners``, by deck id."""

    def __init__(self, runners: dict[str, str | None]):
        super().__init__()
        self.runners = runners

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        deck = _staged_ids(self.specs[job_id])[0]
        worker = _RunnerFleet(self.runners[deck])
        worker._emulate(local_dir)


def _deck_init_request(tmp_path, **overrides) -> dict:
    request = batch_deck_request(tmp_path)
    request["options"]["ngspice_init"] = ["set ngbehavior=hsa"]
    request.update(overrides)
    return request


def _publish(monkeypatch, *runners) -> None:
    monkeypatch.setattr(sb._provenance, "klt_version", lambda: _CLIENT)
    _publish_runner(monkeypatch, *runners)


def _install(monkeypatch, fleet) -> None:
    install_fake_batch(monkeypatch, fleet)
    monkeypatch.setattr(sb, "job_exists", lambda config, job_id: True)


def _codes(report: dict) -> list[str]:
    return [d["code"] for d in report.get("diagnostics") or []]


class TestTheGap:
    @pytest.mark.parametrize(
        "version",
        ["0.10.0", "0.10.5", "0.10.7", "0.10.7.dev300+gabc", "0.10"],
    )
    def test_applies_without_recording(self, version):
        assert gap.unrecorded(version) is True

    @pytest.mark.parametrize(
        "version",
        [
            "0.10.8",
            "0.10.8.dev40+gabc",
            "0.10.13.dev160",
            "0.9.3",
            "0.9.3.dev500+gabc",
            "0.7.0",
        ],
    )
    def test_outside_the_gap_is_false_however_old(self, version):
        assert gap.unrecorded(version) is False

    @pytest.mark.parametrize("version", [None, "", "dirty", "klt 0.10.0"])
    def test_unreadable_is_unknown(self, version):
        assert gap.unrecorded(version) is None

    def test_an_unreadable_floor_fails_loudly(self):
        with pytest.raises(ValueError, match="not a release version"):
            gap._floor_key("dirty")

    def test_bounds_come_from_the_two_floors(self):
        row = gap.FEATURE
        assert sb.REQUEST_FEATURE_MIN_RUNNER_VERSION[row] == "0.10.0"
        assert gap.RECORDING_MIN_RUNNER_VERSION == "0.10.8"
        # A registry row would refuse under `enforce`; the gap must not: the
        # lines alone clear the registry on a gap runner. (The explicit thread
        # pin has its own row at the recording floor, #11400: a gap runner
        # drops that pin, where it applies the lines.)
        assert row not in sb._MANDATORY_RUNNER_FEATURES
        lines = {"decks": [{"id": "u"}], "options": {"ngspice_init": ["set x=1"]}}
        assert sb._missing_runner_features(sb._request_features(lines), "0.10.5") == []

    def test_code_is_a_selectable_no_op_like_its_report_level_siblings(self):
        # Report-level: it never sits on a corner, so fail_on_diagnostic can
        # never match it -- accepted as a standing policy, as its siblings are.
        assert gap.CODE in sim.DIAGNOSTIC_CODES
        assert gap.CODE not in sim._GRADING_MARKER_CODES

    def test_declared_needs_a_deck_list_and_lines(self):
        request = {"decks": [{"id": "u"}], "options": {"ngspice_init": ["set x=1"]}}
        assert gap.declared(request) is True
        assert gap.declared({**request, "decks": []}) is False
        assert gap.declared({**request, "options": {"ngspice_init": []}}) is False
        assert gap.declared({**request, "options": {}}) is False
        assert gap.declared({k: v for k, v in request.items() if k != "decks"}) is False
        assert gap.declared(None) is False


class TestClientVersionProbe:
    """The probe shells out to git and sits on the submit path, between a
    launch and its first poll among other places."""

    _DECK = {
        "decks": [{"id": "u"}],
        "options": {"ngspice_init": ["set ngbehavior=hsa"]},
    }

    def _count(self, monkeypatch) -> list[str]:
        probes: list[str] = []

        def probe() -> str:
            probes.append(_CLIENT)
            return _CLIENT

        monkeypatch.setattr(sb._provenance, "klt_version", probe)
        return probes

    @pytest.mark.parametrize(
        ("options", "images"),
        [
            ({}, [{"klt_version": "0.10.0"}]),
            ({"ngspice_init": []}, [{"klt_version": "0.10.0"}]),
            (_DECK["options"], None),
            (_DECK["options"], []),
            (_DECK["options"], [{"klt_version": "0.10.8"}]),
            (_DECK["options"], [{"klt_version": None}]),
            (_DECK["options"], [{}]),
        ],
    )
    def test_no_finding_never_probes(self, monkeypatch, options, images):
        probes = self._count(monkeypatch)
        request = {**self._DECK, "options": options}
        assert gap.assess(request, images) is None
        assert probes == []

    def test_findings_share_one_probe(self, monkeypatch):
        probes = self._count(monkeypatch)
        images = [{"klt_version": "0.10.0"}]
        findings = [gap.assess(self._DECK, images) for _ in range(4)]
        assert {f["client_klt_version"] for f in findings} == {_CLIENT}
        assert probes == [_CLIENT]


class TestPrelaunch:
    def test_warns_then_submits_under_enforce(self, tmp_path, monkeypatch, capfd):
        _publish(monkeypatch, "0.10.0")
        fleet = _RunnerFleet("0.10.0")
        _install(monkeypatch, fleet)
        request = _deck_init_request(tmp_path)
        assert "runner_version_check" not in request["batch"]
        report = run_local(tmp_path, request, outdir="out")
        assert report["status"] == "pass", report["units"]
        assert fleet.spec is not None
        assert _IN_THE_GAP in capfd.readouterr().err
        remote = report["environment"]["remote"]
        assert remote["runner_compatibility"] == "match"
        assert remote["runner_request_features"]["status"] == "supported"
        assert remote["worker_environment"]["ngspice_init"] is None
        (diagnostic,) = report["diagnostics"]
        assert diagnostic["code"] == gap.CODE
        assert diagnostic["severity"] == "warning"
        assert diagnostic["runner_klt_version"] == "0.10.0"
        assert diagnostic["client_klt_version"] == _CLIENT
        assert diagnostic["recording_min_runner_version"] == "0.10.8"
        assert diagnostic["feature"] == "decks[] options.ngspice_init"
        assert "jobs" not in diagnostic

    def test_dry_run_carries_the_manifest_finding(self, tmp_path, monkeypatch):
        _publish(monkeypatch, "0.10.5")
        path = str(write_request(tmp_path, _deck_init_request(tmp_path)))
        report = sim.run_sim(path, backend="batch", dry_run=True)
        assert report["status"] == "valid"
        (diagnostic,) = report["diagnostics"]
        assert diagnostic["code"] == gap.CODE
        assert diagnostic["source"] == "manifest"
        assert diagnostic["runner_klt_version"] == "0.10.5"
        assert "will be null" in diagnostic["message"]

    def test_submit_only_payload_carries_the_manifest_finding(
        self, tmp_path, monkeypatch
    ):
        _publish(monkeypatch, "0.10.5")
        TestBatchAsync.install(monkeypatch, _RunnerFleet("0.10.5"))
        write_request(tmp_path, _deck_init_request(tmp_path))
        payload = sim.run_sim(
            str(tmp_path / "request.json"),
            backend="batch",
            submit_only=True,
            artifacts_dir=str(tmp_path / "out"),
        )
        assert payload["status"] == "submitted"
        (diagnostic,) = payload["diagnostics"]
        assert (diagnostic["code"], diagnostic["source"]) == (gap.CODE, "manifest")

    @pytest.mark.parametrize("runner", ["0.10.8", "0.10.8.dev40+gabc", None, "dirty"])
    def test_recording_or_unreadable_image_is_quiet(
        self, tmp_path, monkeypatch, capfd, runner
    ):
        _publish(monkeypatch, runner)
        _install(monkeypatch, _RunnerFleet(runner, records=True))
        report = run_local(tmp_path, _deck_init_request(tmp_path), outdir="out")
        assert report["status"] == "pass", report["units"]
        assert "diagnostics" not in report
        assert gap.CODE not in capfd.readouterr().err

    def test_one_recording_image_defers_to_the_instance(
        self, tmp_path, monkeypatch, capfd
    ):
        _publish(monkeypatch, "0.10.0", "0.10.8")
        _install(monkeypatch, _RunnerFleet("0.10.0"))
        report = run_local(tmp_path, _deck_init_request(tmp_path), outdir="out")
        assert "applies options.ngspice_init" not in capfd.readouterr().err
        (diagnostic,) = report["diagnostics"]
        assert diagnostic["source"] == "runner"

    @pytest.mark.parametrize("init", [None, []])
    def test_no_lines_no_signal(self, tmp_path, monkeypatch, capfd, init):
        _publish(monkeypatch, "0.10.0")
        _install(monkeypatch, _RunnerFleet("0.10.0"))
        request = batch_deck_request(tmp_path)
        if init is not None:
            request["options"]["ngspice_init"] = init
        report = run_local(tmp_path, request, outdir="out")
        assert report["status"] == "pass", report["units"]
        assert "diagnostics" not in report
        assert "applies options.ngspice_init" not in capfd.readouterr().err

    @pytest.mark.parametrize("policy", ["enforce", "warn"])
    def test_runner_below_the_application_floor_is_unchanged(
        self, tmp_path, monkeypatch, capfd, policy
    ):
        # Same minor, so the major.minor gate is a match and the registry
        # row is what answers -- as before #11353.
        monkeypatch.setattr(sb._provenance, "klt_version", lambda: "0.9.3")
        _publish_runner(monkeypatch, "0.9.3")
        fleet = _RunnerFleet("0.9.3")
        _install(monkeypatch, fleet)
        request = _deck_init_request(tmp_path)
        request["batch"]["runner_version_check"] = policy
        if policy == "enforce":
            with pytest.raises(SimError) as raised:
                run_local(tmp_path, request, outdir="out")
            assert raised.value.code == sb.BATCH_RUNNER_FEATURE_CODE
            assert "applies options.ngspice_init" not in str(raised.value)
            assert fleet.spec is None
        else:
            report = run_local(tmp_path, request, outdir="out")
            assert _codes(report) == ["batch_runner_request_feature_predated"]
        assert "applies options.ngspice_init" not in capfd.readouterr().err


class TestCollected:
    def test_version_learned_only_from_the_instance(self, tmp_path, monkeypatch, capfd):
        _publish(monkeypatch)  # no manifest: nothing is known before launch
        _install(monkeypatch, _RunnerFleet("0.10.5"))
        report = run_local(tmp_path, _deck_init_request(tmp_path), outdir="out")
        assert "applies options.ngspice_init" not in capfd.readouterr().err
        remote = report["environment"]["remote"]
        # The issue's own shape: every gate says match/supported, yet the
        # worker recorded nothing.
        assert remote["runner_compatibility"] == "match"
        assert remote["runner_request_features"]["status"] == "supported"
        (diagnostic,) = report["diagnostics"]
        assert diagnostic["code"] == gap.CODE
        assert diagnostic["source"] == "runner"
        assert diagnostic["runner_klt_version"] == "0.10.5"
        assert "is null for this job" in diagnostic["message"]

    def test_a_recorded_block_wins_over_the_version(self, tmp_path, monkeypatch, capfd):
        # A post-tag dev build the manifest judges by its release segment.
        _publish(monkeypatch, "0.10.6.dev160")
        _install(monkeypatch, _RunnerFleet("0.10.6.dev160", records=True))
        report = run_local(tmp_path, _deck_init_request(tmp_path), outdir="out")
        assert "diagnostics" not in report
        block = report["environment"]["remote"]["worker_environment"]["ngspice_init"]
        # The #3619 thread pin precedes the declared line on this fake worker.
        assert block["source"] == "request"
        assert block["lines"][-1] == "set ngbehavior=hsa"
        assert (
            "applies options.ngspice_init" in capfd.readouterr().err
        )  # pre-launch only

    @pytest.mark.parametrize("instance", [None, "dirty"])
    def test_unreadable_instance_version_falls_back_to_the_manifest(
        self, tmp_path, monkeypatch, instance
    ):
        _publish(monkeypatch, "0.10.0")
        _install(monkeypatch, _RunnerFleet(instance))
        report = run_local(tmp_path, _deck_init_request(tmp_path), outdir="out")
        assert report["environment"]["remote"]["runner_klt_version"] == instance
        (diagnostic,) = report["diagnostics"]
        assert diagnostic["source"] == "manifest"
        assert diagnostic["runner_klt_version"] == "0.10.0"

    def test_nothing_readable_anywhere_is_silent(self, tmp_path, monkeypatch, capfd):
        _publish(monkeypatch)
        _install(monkeypatch, _RunnerFleet(None))
        report = run_local(tmp_path, _deck_init_request(tmp_path), outdir="out")
        assert report["status"] == "pass", report["units"]
        assert "diagnostics" not in report
        assert "applies options.ngspice_init" not in capfd.readouterr().err

    def test_attach_of_a_submitted_job_judges_the_instance(self, tmp_path, monkeypatch):
        # --submit-only then --attach: the attach has no pre-launch, so the
        # signal comes from the instance's own identity.
        _publish(monkeypatch)
        TestBatchAsync.install(monkeypatch, _RunnerFleet("0.10.4"))
        request = _deck_init_request(tmp_path)
        path = str(write_request(tmp_path, request))
        submitted = sim.run_sim(
            path, backend="batch", submit_only=True, artifacts_dir=str(tmp_path / "out")
        )
        assert "diagnostics" not in submitted
        attached = sim.run_sim(
            path,
            backend="batch",
            attach_job_id=submitted["job_id"],
            artifacts_dir=str(tmp_path / "attached"),
        )
        (diagnostic,) = attached["diagnostics"]
        assert (diagnostic["code"], diagnostic["source"]) == (gap.CODE, "runner")
        assert diagnostic["runner_klt_version"] == "0.10.4"
        remote = attached["environment"]["remote"]
        assert remote["worker_environment"]["ngspice_init"] is None

    def test_corner_request_never_carries_it(self):
        # A corner job on a 0.10.0 runner: the corner path has its own init
        # evidence (batch_ngspice_init_unverified) and the deck-list gap is
        # judged for a deck list only, whatever the block or the manifest say.
        remote = {
            "runner_klt_version": "0.10.0",
            "client_klt_version": _CLIENT,
            "worker_environment": {"ngspice_init": None},
        }
        corner = {"options": {"ngspice_init": ["set ngbehavior=hsa"]}}
        deck = {"decks": [{"id": "u"}], "options": dict(corner["options"])}
        quiet = (
            corner,
            None,
            {"decks": [{"id": "u"}], "options": {}},
            {**deck, "options": {"ngspice_init": []}},
        )
        manifest = gap.assess(deck, [{"klt_version": "0.10.0"}])
        environment = {"remote": remote}
        for request in quiet:
            assert gap.collected(request, environment, manifest) is None
        report = {"units": [], "environment": {"remote": dict(remote)}}
        sim_decks_pool.hoist_batch_diagnostics(report, request=corner)
        assert "diagnostics" not in report
        assert remote["worker_environment"]["ngspice_init"] is None
        assert gap.collected(deck, environment)["source"] == "runner"


class TestSplit:
    def test_merged_report_names_every_affected_shard(
        self, tmp_path, monkeypatch, capfd
    ):
        _publish(monkeypatch, "0.10.5")
        request = _request(tmp_path, count=3, max_units_per_job=1)
        request["options"]["ngspice_init"] = ["set ngbehavior=hsa"]
        _install(monkeypatch, _RunnerMultiFleet({f"d{i}": "0.10.5" for i in range(3)}))
        report = _run(tmp_path, request)
        assert report["status"] == "pass", report["units"]
        shards = report["environment"]["remote"]["shards"]
        assert len(shards) == 3
        (diagnostic,) = report["diagnostics"]
        assert diagnostic["code"] == gap.CODE
        assert [job["shard_index"] for job in diagnostic["jobs"]] == [0, 1, 2]
        assert [job["job_id"] for job in diagnostic["jobs"]] == [
            shard["job_id"] for shard in shards
        ]
        assert {job["runner_klt_version"] for job in diagnostic["jobs"]} == {"0.10.5"}
        assert diagnostic["runner_klt_version"] == "0.10.5"
        assert all(shard["ngspice_init"] is None for shard in shards)
        # Printed once for the run, not once per slice.
        assert capfd.readouterr().err.count("applies options.ngspice_init") == 1

    def test_unaffected_slices_are_not_named(self):
        def slice_report(job_id: str | None, codes: tuple[str, ...]) -> dict:
            return {
                "units": [],
                "environment": {"remote": {"job_id": job_id}},
                "diagnostics": [
                    {
                        "code": code,
                        "source": "runner",
                        "runner_klt_version": "0.10.5",
                        "message": "",
                    }
                    for code in codes
                ],
            }

        affected = (gap.CODE,)
        reports = [
            slice_report("klt-sim-a", ("batch_capacity_not_honoured",)),
            slice_report("klt-sim-b", affected),
            slice_report(None, affected),
        ]
        merged = gap.merged(reports)
        assert [job["shard_index"] for job in merged["jobs"]] == [1, 2]
        assert merged["jobs"][0]["job_id"] == "klt-sim-b"
        assert merged["jobs"][1]["job_id"] is None
        assert (
            "batch job klt-sim-b (shards[1]), batch job None (shards[2])"
            in (merged["message"])
        )
        assert gap.merged(reports[:1]) is None
        lifted = sim_batch_launch_fields.merged_diagnostics(
            [slice_report("klt-sim-a", affected), *reports]
        )
        # The leading gap-only slice does not hide the next slice's own entry.
        assert [d["code"] for d in lifted] == ["batch_capacity_not_honoured", gap.CODE]
        assert len(lifted[1]["jobs"]) == 3
