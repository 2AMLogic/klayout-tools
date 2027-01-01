"""``--resume`` under a required PDK revision match on batch deck lists (issue
#11978): the worker stamp a collection keeps in each ``unit.json``, and which
units a gated resume reuses. The cases assert on the units the fake fleet
receives, not only on the report's ``resumed`` flags."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import scrub_pdk_search_space
from klayout_tools import sim, sim_decks_record
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_decks import TestBatchAsync, write_request
from test_sim_decks_batch_split import (
    _MultiFleet,
    _request,
    _run,
    _staged_ids,
)
from test_sim_decks_split_capacity import _fleet, _refuse_shard
from test_sim_decks_split_submit import _no_host_fleet_config  # noqa: F401
from test_sim_decks_worker_env import (
    _OTHER_SHA,
    _PDK_SHA,
    _TREE_TEXT,
    _capture,
    _codes,
    _gated_request,
    _local_pdk,
    _pinned_deck_request,
)

pytestmark = pytest.mark.usefixtures("_no_host_fleet_config")


def _write_capture(local_dir, capture):
    """The worker capture of one job: ``None`` writes none, a string is
    written as is."""
    if capture is not None:
        text = capture if isinstance(capture, str) else json.dumps(capture)
        Path(local_dir, sb.BATCH_WORKER_ENVIRONMENT_FILENAME).write_text(text)


class _ResumeFleet(_MultiFleet):
    """The split fake fleet. Each job writes ``capture``; ``killed`` jobs are
    stopped at the ceiling before the report and ``d1``'s completion record.
    :meth:`take` says which units were launched."""

    def __init__(self):
        super().__init__()
        self.capture = _capture()
        self.killed = False
        self.received: list[str] = []

    def launch(self, config, job_id, **kwargs):
        self.received.extend(_staged_ids(self.specs[job_id]))

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        if self.killed:
            Path(local_dir, sb.BATCH_REPORT_FILENAME).unlink()
            artifacts = Path(local_dir, sb.BATCH_ARTIFACTS_DIRNAME)
            (artifacts / "d1" / "unit.json").unlink(missing_ok=True)
        _write_capture(local_dir, self.capture)

    def take(self) -> list[str]:
        """The units received since the last call."""
        units, self.received = sorted(self.received), []
        return units


@pytest.fixture
def fleet(monkeypatch):
    scrub_pdk_search_space(monkeypatch)
    fleet = _ResumeFleet()
    # Both the blocking and the ``--submit-only`` transport names.
    TestBatchAsync.install(monkeypatch, fleet)
    return fleet


def _deck_request(tmp_path, *, count=2, pin=_PDK_SHA, gated=True, **batch):
    request = _request(tmp_path, count=count, **batch)
    if pin is not None:
        request["models"]["pdk_expect"] = {"stamp_sha256": pin}
    request["options"]["require_pdk_match"] = gated
    return request


def _gate(request, enabled=True):
    request["options"]["require_pdk_match"] = enabled
    return request


def _record(tmp_path, unit_id="d0"):
    return json.loads((tmp_path / "out" / unit_id / "unit.json").read_text())


def _rewrite_stamps(tmp_path, change):
    for path in (tmp_path / "out").glob("*/unit.json"):
        record = json.loads(path.read_text())
        change(record)
        path.write_text(json.dumps(record))


def _resumed(report):
    return [unit["resumed"] for unit in report["units"]]


_STAMP = {
    "variant": "sky130A",
    "stamp_scheme": "sources-sha256",
    "stamp_sha256": _PDK_SHA,
}


@pytest.mark.parametrize("via_flag", [True, False])
def test_a_gated_resume_is_accepted_and_reuses_matching_units(
    tmp_path, fleet, capsys, via_flag
):
    request = _deck_request(tmp_path, gated=not via_flag)
    flags = ["--resume", "--require-pdk-match"] if via_flag else []
    if not via_flag:
        request["options"]["resume"] = True
    path = write_request(tmp_path, request)
    argv = ["sim", str(path), "--backend", "batch", "-o", str(tmp_path / "out")]
    argv += [*flags, "--format", "json"]

    assert main(argv) == 0
    assert fleet.take() == ["d0", "d1"]
    assert _record(tmp_path)["worker_pdk"] == _STAMP
    capsys.readouterr()

    assert main(argv) == 0
    assert fleet.take() == []
    assert _resumed(json.loads(capsys.readouterr().out)) == [True, True]


def test_a_pin_reuses_the_units_of_a_store_version_worker(tmp_path, fleet):
    # Issue #12455: the record keeps the worker's own scheme, and the pin --
    # a bare digest -- is compared under it.
    fleet.capture = _capture(stamp_scheme="store-version-sha256")
    request = _deck_request(tmp_path)
    assert _run(tmp_path, request)["status"] == "pass"
    assert fleet.take() == ["d0", "d1"]
    kept = {**_STAMP, "stamp_scheme": "store-version-sha256"}
    assert _record(tmp_path)["worker_pdk"] == kept

    report = _run(tmp_path, request, resume=True)

    assert fleet.take() == []
    assert _resumed(report) == [True, True]
    # Another digest under that scheme is not the pinned revision.
    _rewrite_stamps(
        tmp_path, lambda record: record["worker_pdk"].update(stamp_sha256=_OTHER_SHA)
    )
    _run(tmp_path, request, resume=True)
    assert fleet.take() == ["d0", "d1"]


def test_resume_submits_only_the_units_of_a_lost_shard(tmp_path, monkeypatch):
    scrub_pdk_search_space(monkeypatch)
    # The real launch path, so that the fleet can refuse one shard capacity.
    fleet, _clock = _fleet(monkeypatch)

    def collect(config, job_id, local_dir, **kwargs):
        fleet.collect(config, job_id, local_dir, **kwargs)
        _write_capture(local_dir, _capture())

    monkeypatch.setattr(sb, "collect_outputs", collect)
    fleet.launcher.refuse = _refuse_shard(fleet, ["d2", "d3"])
    request = _deck_request(tmp_path, count=4, max_units_per_job=2, capacity_retries=0)
    first = _run(tmp_path, request)
    assert [u["status"] for u in first["units"]] == ["pass", "pass", "error", "error"]
    before = dict(fleet.launcher.attempts)
    fleet.launcher.refuse = lambda job, attempt: None

    second = _run(tmp_path, request, resume=True)

    launched = [
        _staged_ids(fleet.specs[job])
        for job, attempts in fleet.launcher.attempts.items()
        if attempts != before.get(job)
    ]
    assert launched == [["d2", "d3"]]
    assert _resumed(second) == [True, True, False, False]
    assert second["status"] == "pass"


@pytest.mark.parametrize("count", [2, 4], ids=["one-job", "shard-map"])
def test_a_changed_pin_reruns_the_units(tmp_path, fleet, capsys, count):
    request = _deck_request(tmp_path, count=count, max_units_per_job=2)
    _run(tmp_path, request)
    ids = fleet.take()
    assert len(ids) == count
    request["models"]["pdk_expect"] = {"stamp_sha256": _OTHER_SHA}
    fleet.capture = _capture(_OTHER_SHA)

    report = _run(tmp_path, request, resume=True)

    assert fleet.take() == ids
    assert report["status"] == "pass" and _resumed(report) == [False] * count
    assert f"did not reuse {count} finished deck unit(s)" in capsys.readouterr().err
    _run(tmp_path, request, resume=True)
    assert fleet.take() == []


def test_without_a_pin_the_hosts_own_stamp_is_the_expectation(
    tmp_path, fleet, monkeypatch
):
    _local_pdk(tmp_path, monkeypatch)
    request = _deck_request(tmp_path, pin=None)
    assert _run(tmp_path, request)["status"] == "pass"
    fleet.take()
    _run(tmp_path, request, resume=True)
    assert fleet.take() == []

    sources = tmp_path / "pdkroot" / "sky130A" / "SOURCES"
    sources.write_text(_TREE_TEXT + "another revision\n", encoding="utf-8")
    report = _run(tmp_path, request, resume=True)

    assert fleet.take() == ["d0", "d1"]
    assert _codes(report["units"][0]) == ["pdk_stamp_mismatch"]


@pytest.mark.parametrize(
    "capture",
    [
        None,
        "{not json",
        _capture(None),
        _capture(_PDK_SHA + "ff"),
        _capture(variant=None),
        _capture(stamp_scheme=None),
        _capture(models_staged=True),
    ],
    ids=[
        "absent",
        "malformed",
        "no-digest",
        "overlong-digest",
        "no-variant",
        "no-scheme",
        "models-staged",
    ],
)
def test_a_capture_without_a_usable_stamp_is_rerun(tmp_path, fleet, capture):
    # Collected without the gate, so only the capture decides what is kept.
    fleet.capture = capture
    request = _deck_request(tmp_path, gated=False)
    _run(tmp_path, request)
    fleet.take()
    assert "worker_pdk" not in _record(tmp_path)

    _run(tmp_path, _gate(request), resume=True)

    assert fleet.take() == ["d0", "d1"]


def test_an_image_scoped_stamp_is_not_kept(tmp_path, fleet):
    request = _pinned_deck_request(tmp_path, "* pinned deck\n.include model.lib\n")
    request["models"]["pdk_expect"] = {"stamp_sha256": _PDK_SHA}
    _run(tmp_path, request)
    fleet.take()
    assert "worker_pdk" not in _record(tmp_path, "pinned")

    _run(tmp_path, _gate(request), resume=True)

    assert fleet.take() == ["pinned"]


def test_an_advisory_collection_keeps_a_stamp_the_gate_can_use(tmp_path, fleet):
    request = _deck_request(tmp_path, gated=False)
    _run(tmp_path, request)
    fleet.take()

    report = _run(tmp_path, _gate(request), resume=True)

    assert fleet.take() == []
    assert _resumed(report) == [True, True]


@pytest.mark.parametrize(
    "stamp",
    [
        None,
        "sky130A",
        {**_STAMP, "stamp_sha256": 7},
        {**_STAMP, "stamp_sha256": "abc"},
        {**_STAMP, "variant": "sky130B"},
        {**_STAMP, "stamp_scheme": "other"},
    ],
    ids=["before-11978", "not-an-object", "number", "short", "variant", "scheme"],
)
def test_resume_checks_what_the_record_keeps(tmp_path, fleet, stamp):
    request = _deck_request(tmp_path)
    _run(tmp_path, request)
    fleet.take()

    def change(record):
        del record["worker_pdk"]
        if stamp is not None:
            record["worker_pdk"] = stamp

    _rewrite_stamps(tmp_path, change)
    # Without the gate the record is as good as ever...
    _run(tmp_path, _gate(request, False), resume=True)
    assert fleet.take() == []
    # ...and under it the unit is rerun, not reused.
    _run(tmp_path, _gate(request), resume=True)
    assert fleet.take() == ["d0", "d1"]


@pytest.mark.parametrize(
    ("capture", "code"),
    [
        (_capture(_OTHER_SHA), "pdk_stamp_mismatch"),
        (_capture(models_staged=True), "pdk_stamp_not_comparable"),
    ],
    ids=["mismatch", "not-comparable"],
)
def test_a_unit_the_gate_failed_is_not_reused(tmp_path, fleet, capture, code):
    fleet.capture = capture
    request = _deck_request(tmp_path)
    first = _run(tmp_path, request)
    fleet.take()
    assert _codes(first["units"][0]) == [code]
    record = _record(tmp_path)
    assert record["result"]["status"] == "pass" and "worker_pdk" not in record

    # Even once the expectation names that worker's own revision.
    request["models"]["pdk_expect"] = {"stamp_sha256": _OTHER_SHA}
    fleet.capture = _capture(_OTHER_SHA)
    _run(tmp_path, request, resume=True)

    assert fleet.take() == ["d0", "d1"]


def test_a_later_run_that_replaces_the_record_drops_the_stamp(tmp_path, fleet):
    request = _deck_request(tmp_path)
    _run(tmp_path, request)
    fleet.take()
    path = write_request(tmp_path, _gate(dict(request), False), name="local.json")
    sim.run_sim(str(path), backend="local", artifacts_dir=str(tmp_path / "out"))
    assert "worker_pdk" not in _record(tmp_path)

    _run(tmp_path, _gate(request), resume=True)

    assert fleet.take() == ["d0", "d1"]


@pytest.mark.parametrize("count", [2, 4], ids=["one-job", "shard-map"])
@pytest.mark.parametrize("stamp", [_PDK_SHA, _OTHER_SHA], ids=["match", "other"])
def test_units_collected_by_attach(tmp_path, fleet, count, stamp):
    fleet.capture = _capture(stamp)
    request = _deck_request(tmp_path, count=count, max_units_per_job=2)
    submitted = _run(tmp_path, request, submit_only=True)
    target = submitted.get("manifest_path") or submitted["job_id"]
    ids = fleet.take()
    assert len(ids) == count

    _run(tmp_path, request, attach_job_id=str(target))
    _run(tmp_path, request, resume=True)

    assert fleet.take() == ([] if stamp == _PDK_SHA else ids)


@pytest.mark.parametrize("killed", [True, False], ids=["records", "report"])
@pytest.mark.parametrize("stamp", [_PDK_SHA, _OTHER_SHA], ids=["match", "other"])
def test_units_recovered_from_a_failed_job(tmp_path, fleet, killed, stamp):
    """A job killed at its ceiling keeps the units with completion records
    (``d0`` alone); one that failed but published its report keeps both."""
    fleet.capture = _capture(stamp)
    fleet.killed = killed
    fleet.status = (
        {"state": "timeout", "exit_code": "124"}
        if killed
        else {"state": "failed", "exit_code": "1"}
    )
    request = _deck_request(tmp_path)
    _run(tmp_path, request)
    assert fleet.take() == ["d0", "d1"]
    fleet.capture, fleet.killed = _capture(), False
    fleet.status = {"state": "done", "exit_code": "0"}

    report = _run(tmp_path, request, resume=True)

    reused = [] if stamp != _PDK_SHA else ["d0"] if killed else ["d0", "d1"]
    assert fleet.take() == sorted({"d0", "d1"} - set(reused))
    assert report["status"] == "pass"


@pytest.mark.parametrize(
    "text", [None, "{not json", "[]"], ids=["absent", "malformed", "not-an-object"]
)
def test_an_unreadable_record_gives_and_takes_no_stamp(tmp_path, text):
    path = tmp_path / "unit.json"
    if text is not None:
        path.write_text(text)

    sim_decks_record.set_worker_pdk(str(tmp_path), _STAMP)

    assert sim_decks_record.worker_pdk(str(tmp_path)) is None
    assert (path.read_text() if path.exists() else None) == text


def test_a_reused_unit_still_lists_the_files_only_the_worker_reads(tmp_path, fleet):
    request = _gated_request(tmp_path)
    _run(tmp_path, request)
    fleet.take()

    (unit,) = _run(tmp_path, request, resume=True)["units"]

    assert fleet.take() == []
    assert unit["resumed"] is True and unit["unverified_files"]
