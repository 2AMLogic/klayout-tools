"""`klt sim` deck path: `options.ngspice_init` (issues #5738, #9024).

Split out of `tests/test_sim_decks.py` when that file reached its per-file
size ceiling (scripts/check_file_size_baseline.py, issue #2766); the
materialize-per-unit, pre-run validation, staged-`.spiceinit` collision,
worker-request forwarding, and runner-feature-gate coverage live here. The
shared deck fixtures come from `test_sim_decks`.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks as sd
from klayout_tools.sim import SimError
from test_sim_decks import (
    _FakeFleet,
    _publish_runner,
    batch_deck_request,
    deck_request,
    install_fake_batch,
    run_local,
    write_request,
)

#: The deck-list-scoped registry row (issue #9024): `decks[]` honours
#: `options.ngspice_init` only from klt 0.10.0 (#5738 first shipped there).
_DECK_INIT = "decks[] options.ngspice_init"
_INIT = ["set ngbehavior=hsa"]


def _deck_init_request(tmp_path, **overrides) -> dict:
    """A local deck list carrying `options.ngspice_init`."""
    request = deck_request(tmp_path)
    request["options"]["ngspice_init"] = list(_INIT)
    request.update(overrides)
    return request


def _deck_init_batch_request(tmp_path, **overrides) -> dict:
    """A batch deck list carrying `options.ngspice_init`."""
    request = batch_deck_request(tmp_path)
    request["options"]["ngspice_init"] = list(_INIT)
    request.update(overrides)
    return request


def _pin_job_runner(tmp_path, monkeypatch, client, runner) -> None:
    """Pin the client version and leave a job identity file naming `runner`."""
    monkeypatch.setattr(sb._provenance, "klt_version", lambda: client)
    if runner is not None:
        (tmp_path / sb.BATCH_RUNNER_IDENTITY_FILENAME).write_text(
            json.dumps({"runner_klt_version": runner}), encoding="utf-8"
        )


def _deck_identity(tmp_path, monkeypatch, client, runner, request):
    """`environment.remote` of a deck job, read from its worker request."""
    _pin_job_runner(tmp_path, monkeypatch, client, runner)
    _, worker_request = sd.stage_deck_job(request, request_dir=str(tmp_path))
    return sb.read_runner_identity(str(tmp_path), worker_request)


class TestNgspiceInit:
    """`options.ngspice_init` honoured on the deck path (issue #5738):
    materialized per unit, validated pre-run, forwarded off-host, and
    refused by name when a unit stages its own `.spiceinit`."""

    def test_local_run_writes_requested_lines_in_every_unit(self, tmp_path):
        request = deck_request(tmp_path)
        request["options"]["ngspice_init"] = ["set ngbehavior=hsa", "set numdgt=12"]
        report = run_local(tmp_path, request)
        assert report["status"] == "pass"
        for unit_id in ("tt_27c", "ss_125c"):
            assert (tmp_path / "out" / unit_id / ".spiceinit").read_text(
                encoding="utf-8"
            ) == "set ngbehavior=hsa\nset numdgt=12\n"

    def test_engine_sees_spiceinit_in_cwd(self, tmp_path):
        # Pins the write-before-spawn ordering: the stub reads .spiceinit
        # from its cwd *while the engine runs*, so a declared output
        # copied from it proves the file existed at spawn time -- not
        # merely that its contents are right after the run (issue #6154).
        request = deck_request(
            tmp_path,
            decks=[
                {
                    "id": "u0",
                    "deck": "deck.spice",
                    "outputs": ["seen.spiceinit"],
                }
            ],
        )
        (tmp_path / "deck.spice").write_text(
            "* caller-composed deck\n* stub-copy-input: .spiceinit seen.spiceinit\n",
            encoding="utf-8",
        )
        request["options"]["ngspice_init"] = ["set ngbehavior=hsa"]
        report = run_local(tmp_path, request)
        assert report["status"] == "pass", report["units"]
        assert (tmp_path / "out" / "u0" / "seen.spiceinit").read_text(
            encoding="utf-8"
        ) == "set ngbehavior=hsa\n"

    def test_absent_option_writes_no_file(self, tmp_path):
        report = run_local(tmp_path, deck_request(tmp_path))
        assert report["status"] == "pass"
        assert not list((tmp_path / "out").rglob(".spiceinit"))

    def test_empty_array_is_treated_as_unset(self, tmp_path):
        request = deck_request(tmp_path)
        request["options"]["ngspice_init"] = []
        report = run_local(tmp_path, request)
        assert report["status"] == "pass"
        assert not list((tmp_path / "out").rglob(".spiceinit"))

    @pytest.mark.parametrize("bad", ["set ngbehavior=hsa", 42, [42], [""], [None]])
    def test_malformed_values_rejected_before_anything_runs(self, tmp_path, bad):
        request = deck_request(tmp_path)
        request["options"]["ngspice_init"] = bad
        with pytest.raises(sim.SimError, match="ngspice_init"):
            run_local(tmp_path, request)
        assert not (tmp_path / "out").exists()

    def test_staged_spiceinit_input_colliding_with_option_refused(self, tmp_path):
        (tmp_path / "spiceinit.in").write_text("set ngbehavior=hsa\n", encoding="utf-8")
        request = deck_request(tmp_path)
        request["decks"][0]["inputs"].append(
            {"path": "spiceinit.in", "name": ".spiceinit"}
        )
        request["options"]["ngspice_init"] = ["set ngbehavior=hsa"]
        with pytest.raises(sim.SimError, match=r"'.spiceinit'"):
            run_local(tmp_path, request)
        assert not (tmp_path / "out").exists()

    def test_staged_spiceinit_refused_before_offhost_staging(self, tmp_path):
        (tmp_path / "spiceinit.in").write_text("set ngbehavior=hsa\n", encoding="utf-8")
        request = deck_request(tmp_path)
        request["decks"][0]["inputs"].append(
            {"path": "spiceinit.in", "name": ".spiceinit"}
        )
        request["options"]["ngspice_init"] = ["set ngbehavior=hsa"]
        with pytest.raises(sim.SimError, match="options.ngspice_init"):
            sd.stage_deck_job(request, request_dir=str(tmp_path))

    def test_staged_spiceinit_still_works_without_the_option(self, tmp_path):
        # The documented pre-#5738 workaround keeps working when the option
        # is unset: the staged file lands where the engine reads it.
        (tmp_path / "spiceinit.in").write_text("set ngbehavior=hsa\n", encoding="utf-8")
        request = deck_request(tmp_path, decks=[{"id": "u0", "deck": "deck.spice"}])
        request["decks"][0]["inputs"] = [{"path": "spiceinit.in", "name": ".spiceinit"}]
        report = run_local(tmp_path, request)
        assert report["status"] == "pass"
        assert (tmp_path / "out" / "u0" / ".spiceinit").read_text(
            encoding="utf-8"
        ) == "set ngbehavior=hsa\n"

    def test_local_parallel_each_unit_gets_its_own_file(self, tmp_path, monkeypatch):
        monkeypatch.delenv("KLT_SIM_MAX_WORKERS", raising=False)
        request = deck_request(tmp_path)
        request["backend"] = "local-parallel"
        request["options"]["max_workers"] = 2
        request["options"]["ngspice_init"] = ["set ngbehavior=hsa"]
        report = run_local(tmp_path, request)
        assert report["status"] == "pass"
        # Issue #9908: two workers sharing the host pin each unit first;
        # the declared line follows and can override the pin.
        for unit_id in ("tt_27c", "ss_125c"):
            assert (tmp_path / "out" / unit_id / ".spiceinit").read_text(
                encoding="utf-8"
            ) == "set num_threads=1\nset ngbehavior=hsa\n"

    def test_forwarded_in_worker_request(self, tmp_path):
        request = deck_request(tmp_path)
        request["options"]["ngspice_init"] = ["set ngbehavior=hsa"]
        _, worker_request = sd.stage_deck_job(request, request_dir=str(tmp_path))
        assert worker_request["options"]["ngspice_init"] == ["set ngbehavior=hsa"]

    def test_not_forwarded_when_unset(self, tmp_path):
        _, worker_request = sd.stage_deck_job(
            deck_request(tmp_path), request_dir=str(tmp_path)
        )
        assert "ngspice_init" not in worker_request["options"]

    def test_runner_feature_gate_fires_on_forwarded_worker_request(
        self, tmp_path, monkeypatch
    ):
        # Once the option ships in the worker request (the document the
        # batch collector hands _read_job_identity), the min-runner registry
        # entries gate a deck job too -- neither fired before issue #5738.
        fields = _deck_identity(
            tmp_path, monkeypatch, "0.9.0", "0.6.0", _deck_init_request(tmp_path)
        )
        features = fields["runner_request_features"]
        assert features["required"] == ["options.ngspice_init", _DECK_INIT, "decks"]
        assert "options.ngspice_init" in features["missing"]
        assert _DECK_INIT in features["missing"]
        assert features["status"] == "unsupported"

    @pytest.mark.parametrize("runner", ["0.10.0", "0.10.0.dev5+gabc", "0.10.1"])
    def test_runner_feature_gate_passes_on_supporting_runner(
        self, tmp_path, monkeypatch, runner
    ):
        fields = _deck_identity(
            tmp_path, monkeypatch, "0.10.0", runner, _deck_init_request(tmp_path)
        )
        assert fields["runner_request_features"] == {
            "required": ["options.ngspice_init", _DECK_INIT, "decks"],
            "missing": [],
            "status": "supported",
        }
        assert "runner_compatibility_warning" not in fields


def test_detector_needs_both_a_deck_list_and_the_option():
    """The row is a use only when the request is a deck list that sets the option."""
    deck = {"decks": [{"id": "u"}], "options": {"ngspice_init": ["set x=1"]}}
    assert sb._request_features(deck) == ["options.ngspice_init", _DECK_INIT]
    assert sb._request_features({**deck, "decks": []}) == ["options.ngspice_init"]
    assert sb._request_features({**deck, "options": {"ngspice_init": []}}) == []
    assert sb._request_features({**deck, "options": {}}) == []
    assert sb.REQUEST_FEATURE_MIN_RUNNER_VERSION[_DECK_INIT] == "0.10.0"


class TestDeckInitRunnerFloor:
    """The deck-list-scoped `options.ngspice_init` floor (issue #9024). A
    0.7.0-0.9.x runner honours the corner-path option and knows `decks[]`,
    so before the scoped row nothing named what the deck job lost."""

    @pytest.mark.parametrize("runner", ["0.9.0", "0.9.2", "0.9.3.dev370+gabc"])
    def test_pre_0_10_runner_is_unsupported_on_the_matching_minor(
        self, tmp_path, monkeypatch, runner
    ):
        fields = _deck_identity(
            tmp_path, monkeypatch, "0.9.2", runner, _deck_init_request(tmp_path)
        )
        assert fields["runner_compatibility"] == "match"
        assert fields["runner_request_features"] == {
            "required": ["options.ngspice_init", _DECK_INIT, "decks"],
            "missing": [_DECK_INIT],
            "status": "unsupported",
        }
        assert _DECK_INIT in fields["runner_compatibility_warning"]
        assert fields["request_feature_diagnostic"]["features"] == [_DECK_INIT]
        assert fields["request_feature_diagnostic"]["source"] == "runner"

    def test_deck_list_without_the_option_needs_only_decks(self, tmp_path, monkeypatch):
        fields = _deck_identity(
            tmp_path, monkeypatch, "0.9.0", "0.9.0", deck_request(tmp_path)
        )
        assert fields["runner_request_features"] == {
            "required": ["decks"],
            "missing": [],
            "status": "supported",
        }

    def test_empty_option_is_not_a_use(self, tmp_path, monkeypatch):
        request = deck_request(tmp_path)
        request["options"]["ngspice_init"] = []
        fields = _deck_identity(tmp_path, monkeypatch, "0.9.0", "0.9.0", request)
        assert fields["runner_request_features"]["required"] == ["decks"]

    @pytest.mark.parametrize("runner", ["0.7.0", "0.8.0", "0.9.2"])
    def test_corner_request_keeps_the_0_7_0_floor(self, tmp_path, monkeypatch, runner):
        request = {"options": {"ngspice_init": list(_INIT)}}
        _pin_job_runner(tmp_path, monkeypatch, "0.7.0", runner)
        features = sb.read_runner_identity(str(tmp_path), request)[
            "runner_request_features"
        ]
        assert features == {
            "required": ["options.ngspice_init"],
            "missing": [],
            "status": "supported",
        }

    @pytest.mark.parametrize("runner", [None, "dirty"])
    def test_unreadable_runner_version_stays_unknown(
        self, tmp_path, monkeypatch, runner
    ):
        fields = _deck_identity(
            tmp_path, monkeypatch, "0.9.2", runner, _deck_init_request(tmp_path)
        )
        features = fields["runner_request_features"]
        assert features["required"] == ["options.ngspice_init", _DECK_INIT, "decks"]
        assert features["missing"] is None
        assert features["status"] == "unknown"


def _fake_fleet(monkeypatch, client, *runners):
    """Pin the client, publish `runners` and install a done-job fake fleet."""
    monkeypatch.setattr(sb._provenance, "klt_version", lambda: client)
    _publish_runner(monkeypatch, *runners)
    return install_fake_batch(
        monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"})
    )


class TestDeckInitPreflight:
    """A deck list carrying `options.ngspice_init` is refused before any
    upload or launch when every published runner image predates #5738
    (issue #9024) -- the same pre-launch path as the other registry rows."""

    @pytest.mark.parametrize("runner", ["0.9.0", "0.9.2"])
    def test_predated_image_is_refused_before_submission(
        self, tmp_path, monkeypatch, runner
    ):
        fleet = _fake_fleet(monkeypatch, "0.9.2", runner)
        with pytest.raises(SimError) as raised:
            run_local(tmp_path, _deck_init_batch_request(tmp_path), outdir="out")
        assert raised.value.code == sb.BATCH_RUNNER_FEATURE_CODE
        assert _DECK_INIT in str(raised.value)
        assert fleet.spec is None

    def test_dry_run_refuses_what_the_submit_refuses(self, tmp_path, monkeypatch):
        _fake_fleet(monkeypatch, "0.9.0", "0.9.0")
        path = str(write_request(tmp_path, _deck_init_batch_request(tmp_path)))
        with pytest.raises(SimError) as raised:
            sim.run_sim(path, backend="batch", dry_run=True)
        assert raised.value.code == sb.BATCH_RUNNER_FEATURE_CODE
        assert _DECK_INIT in str(raised.value)

    def test_supporting_image_submits_and_requires_the_row(self, tmp_path, monkeypatch):
        fleet = _fake_fleet(monkeypatch, "0.10.0", "0.10.0")
        report = run_local(tmp_path, _deck_init_batch_request(tmp_path), outdir="out")
        assert report["status"] == "pass"
        assert fleet.spec is not None
        features = report["environment"]["remote"]["runner_request_features"]
        assert features["required"] == ["options.ngspice_init", _DECK_INIT, "decks"]

    def test_deck_list_without_the_option_still_reaches_a_0_9_image(
        self, tmp_path, monkeypatch
    ):
        fleet = _fake_fleet(monkeypatch, "0.9.0", "0.9.0")
        report = run_local(tmp_path, batch_deck_request(tmp_path), outdir="out")
        assert report["status"] == "pass"
        assert fleet.spec is not None

    def test_warn_mode_still_submits(self, tmp_path, monkeypatch):
        fleet = _fake_fleet(monkeypatch, "0.9.2", "0.9.0")
        request = _deck_init_batch_request(tmp_path)
        request["batch"]["runner_version_check"] = "warn"
        report = run_local(tmp_path, request, outdir="out")
        assert report["status"] == "pass"
        assert fleet.spec is not None


@pytest.mark.parametrize(
    ("client", "runner", "reaches_klt_sim"),
    [("0.9.2", "0.9.0", False), ("0.10.0", "0.10.0", True)],
)
def test_runner_shell_gate_carries_the_deck_scoped_name(
    tmp_path, client, runner, reaches_klt_sim
):
    """The row's name holds `[`, `]` and a space: embedded in the runner
    preflight's double-quoted shell strings it must reach the job's error
    envelope as data, never as a glob or a second word."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    klt = bin_dir / "klt"
    klt.write_text(f"#!/bin/sh\necho 'klt {runner}'\n", encoding="utf-8")
    klt.chmod(0o755)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    script = sb.runner_preflight_script(
        client, enforce=True, required_features=(_DECK_INIT,)
    )
    proc = subprocess.run(
        ["bash", "-c", script + "echo reached-klt-sim\n"],
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "EDA_OUTPUT_DIR": str(out_dir),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert ("reached-klt-sim" in proc.stdout) is reaches_klt_sim
    if reaches_klt_sim:
        assert proc.returncode == 0, proc.stderr
        return
    assert proc.returncode == sb._BATCH_PREFLIGHT_REJECT_EXIT
    error = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))["error"]
    assert error["code"] == sb.BATCH_RUNNER_FEATURE_CODE
    assert _DECK_INIT in error["message"]
