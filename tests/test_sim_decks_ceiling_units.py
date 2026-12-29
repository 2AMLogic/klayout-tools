"""A deck-list ``job_ceiling`` block describes the units its job holds
(issue #11342).

``sim_batch_plan.plan_deck_job`` still decides on the one-synthetic-unit
model -- the bound, the verdict, ``recommended_hosts``, ``split`` /
``effective_hosts``, the warnings and the refusals -- because the split
planner reads the assessment while deck slicing is
``sim_decks_batch.balanced_slices``'. Only ``unit_count``, ``job_unit_count``,
``per_unit_timeout_s`` and ``max_units_per_job`` change, to the corner
meaning. Lives in its own module beside ``tests/test_sim_decks_batch_ceiling.py``,
which sits at its file-size ceiling. Same fake fleet as
``tests/test_sim_decks.py``: nothing here touches AWS or S3.
"""

from __future__ import annotations

import json
import re

import pytest

import test_sim_decks_batch_split as split_tests
from klayout_tools import sim, sim_batch, sim_batch_plan, sim_decks_batch
from klayout_tools.sim import SimError
from test_sim_decks import TestBatchAsync as _BatchAsync
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    run_local,
    write_request,
)

_CEILING_S = 3600.0  # the default max_job_seconds on a host with no fleet config
_OVERHEAD_S = 120
_DONE = {"state": "done", "exit_code": "0"}
#: What changes: the fields that describe the units. Everything else in a
#: deck job's block is the one-unit assessment the policy was decided on.
_DESCRIPTION = (
    "unit_count",
    "job_unit_count",
    "per_unit_timeout_s",
    "max_units_per_job",
)


@pytest.fixture(autouse=True)
def _no_host_fleet_config(monkeypatch):
    """Every batch knob comes from the request, none from this host."""
    for name in (
        sim_batch.MAX_JOB_SECONDS_ENV,
        sim_batch.PROVISION_SCRIPT_ENV,
        sim_batch.BUCKET_ENV,
        sim.BACKEND_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


def _fleet(monkeypatch) -> _FakeFleet:
    fleet = _FakeFleet(dict(_DONE))
    _BatchAsync.install(monkeypatch, fleet)
    return fleet


def _timed(tmp_path, timeouts: list[float], **batch) -> dict:
    """A batch deck list of one stub deck per timeout, ids ``d0 .. dN-1``."""
    request = batch_deck_request(tmp_path)
    base = request["decks"][0]
    request["decks"] = [
        {"id": f"d{i}", "deck": base["deck"], "outputs": [], "timeout_s": timeout_s}
        for i, timeout_s in enumerate(timeouts)
    ]
    request["batch"].update(batch)
    return request


def _dry_run(tmp_path, request: dict) -> dict:
    return sim.run_sim(
        str(write_request(tmp_path, request)), backend="batch", dry_run=True
    )


def _submit_only(tmp_path, request: dict) -> dict:
    return _BatchAsync.run(
        tmp_path, request, submit_only=True, artifacts_dir=str(tmp_path / "out")
    )


def _config(request: dict, timeouts: list[float]) -> sim_batch.BatchConfig:
    return sim_batch.resolve_batch_config(
        request, corner_count=1, timeout_s=sum(timeouts), check_runner=False
    )


def _assessed_timeouts(request: dict, timeouts: list[float]) -> list[float]:
    """The timeouts of the job a dry run assesses: the planned slice with
    the greatest serial bound, as ``assess_deck_list`` picks it."""
    units = [{"id": f"d{i}", "timeout_s": t} for i, t in enumerate(timeouts)]
    config = _config(request, timeouts)
    slices = sim_decks_batch.balanced_slices(config, units)
    largest = (
        slices[0]
        if config.job_timeout_s is not None
        else max(
            slices,
            key=lambda chunk: sum(unit["timeout_s"] for unit in chunk) + _OVERHEAD_S,
        )
    )
    return [unit["timeout_s"] for unit in largest]


# --------------------------------------------------------------------------- #
# The issue's list: 45 decks at 60 s, no cap
# --------------------------------------------------------------------------- #

_ISSUE_BLOCK = {
    "basis": "conservative_serial_bound",
    "unit_count": 45,
    "job_unit_count": 45,
    "per_unit_timeout_s": 60.0,
    "overhead_s": 120.0,
    "job_bound_s": 2820.0,
    "max_job_seconds": 3600.0,
    "max_job_seconds_source": "default",
    "exceeds_ceiling": False,
    "check": "warn",
    "max_units_per_job": 58,
    "recommended_hosts": 1,
    "image_profile": "sim",
}


def test_dry_run_describes_the_list_at_its_own_timeout(tmp_path, monkeypatch):
    _fleet(monkeypatch)

    report = _dry_run(tmp_path, _timed(tmp_path, [60] * 45))

    assert report["status"] == "valid"
    assert report["unit_count"] == 45
    assert report["job_ceiling"] == _ISSUE_BLOCK


def test_every_report_of_the_job_carries_the_same_description(tmp_path, monkeypatch):
    """The ``--batch-set`` preflight, the ``--submit-only`` payload and the
    blocking report's ``environment.remote.job_ceiling`` describe the job as
    the dry run does."""
    fleet = _fleet(monkeypatch)
    request = _timed(tmp_path, [60] * 45)

    preflight = sim_batch_plan.preflight_batch_request(
        str(write_request(tmp_path, request))
    )
    submitted = _submit_only(tmp_path, request)
    report = run_local(tmp_path, request, outdir="blocking")

    assert preflight == _ISSUE_BLOCK
    assert submitted["job_ceiling"] == _ISSUE_BLOCK
    assert submitted["unit_count"] == 45
    assert report["environment"]["remote"]["job_ceiling"] == _ISSUE_BLOCK
    # The job's wall is the list's serial bound, as before.
    assert fleet.spec.timeout_seconds == 45 * 60 + _OVERHEAD_S


def test_an_over_ceiling_list_keeps_its_verdict_and_remedy(tmp_path, monkeypatch):
    _fleet(monkeypatch)
    ceiling = _dry_run(tmp_path, _timed(tmp_path, [100] * 45))["job_ceiling"]

    assert ceiling["job_bound_s"] == 4620.0
    assert ceiling["exceeds_ceiling"] is True
    assert ceiling["recommended_hosts"] is None
    assert ceiling["warning"].startswith(
        "batch job bound 4620s (serial upper bound: sum of decks[].timeout_s "
        "4500s + 120s startup) exceeds the fleet's whole-job ceiling of 3600s"
    )
    assert "lower the sum of decks[].timeout_s to at most 3480s" in ceiling["warning"]
    # The units are described all the same: 34 decks a job would have fit.
    assert (ceiling["unit_count"], ceiling["job_unit_count"]) == (45, 45)
    assert (ceiling["per_unit_timeout_s"], ceiling["max_units_per_job"]) == (100.0, 34)


# --------------------------------------------------------------------------- #
# The over-ceiling text names batch.job_timeout_s (issue #11898)
# --------------------------------------------------------------------------- #


def _stated_bound_remedy(ceiling_s: int) -> str:
    return (
        "state a realistic whole-job bound, startup included, as "
        f"batch.job_timeout_s (at most {ceiling_s}s; it does not make the job "
        "finish sooner, and a job still running at that bound is killed)"
    )


@pytest.mark.parametrize(
    "batch",
    [
        pytest.param({"max_units_per_job": 8}, id="cap"),
        pytest.param({"job_ceiling_check": "split"}, id="split"),
        pytest.param({"job_ceiling_check": "enforce"}, id="enforce"),
    ],
)
def test_the_refusal_names_the_stated_bound_remedy(tmp_path, monkeypatch, batch):
    fleet = _fleet(monkeypatch)
    # "split" slices to one deck a job, so only a deck over the ceiling alone
    # refuses it.
    timeout_s = 3600 if batch.get("job_ceiling_check") == "split" else 3300

    with pytest.raises(SimError) as err:
        _dry_run(tmp_path, _timed(tmp_path, [timeout_s] * 8, **batch))

    assert err.value.code == sim_batch.BATCH_JOB_CEILING_CODE
    message = str(err.value)
    assert "lower the sum of decks[].timeout_s to at most 3480s, or " in message
    assert _stated_bound_remedy(3600) in message
    assert fleet.specs == {}
    # Taking the remedy gets the same list accepted.
    stated = _timed(tmp_path, [timeout_s] * 8, job_timeout_s=3420, **batch)
    assert _dry_run(tmp_path, stated)["job_ceiling"]["exceeds_ceiling"] is False


def test_the_warning_names_the_stated_bound_remedy(tmp_path, monkeypatch, capsys):
    _fleet(monkeypatch)

    ceiling = _dry_run(tmp_path, _timed(tmp_path, [3300] * 8))["job_ceiling"]

    assert ceiling["warning"].endswith(
        "lower the sum of decks[].timeout_s to at most 3480s, or "
        + _stated_bound_remedy(3600)
    )
    assert f"klt sim: warning: {ceiling['warning']}" in capsys.readouterr().err


def test_the_remedy_survives_a_ceiling_below_the_overhead(tmp_path, monkeypatch):
    """No sum of deck timeouts fits, but a stated bound, which carries no added
    overhead, still can."""
    _fleet(monkeypatch)
    request = _timed(tmp_path, [60], max_job_seconds=100)

    warning = _dry_run(tmp_path, request)["job_ceiling"]["warning"]

    assert warning.endswith(
        "leaves no time for decks[].timeout_s; " + _stated_bound_remedy(100)
    )
    request["batch"]["job_timeout_s"] = 100
    assert _dry_run(tmp_path, request)["job_ceiling"]["exceeds_ceiling"] is False


def test_the_displayed_maxima_are_accepted_when_copied_back(tmp_path, monkeypatch):
    """Six significant digits would print both limits of a 3599.999s ceiling
    rounded up, to values that are refused again."""
    _fleet(monkeypatch)
    batch = {"job_ceiling_check": "split", "max_job_seconds": 3599.999}

    with pytest.raises(SimError) as err:
        _dry_run(tmp_path, _timed(tmp_path, [3600], **batch))

    message = str(err.value)
    stated = re.search(r"batch\.job_timeout_s \(at most ([\d.]+)s", message)
    summed = re.search(r"decks\[\]\.timeout_s to at most ([\d.]+)s", message)
    assert stated and summed
    for request in (
        _timed(tmp_path, [3600], job_timeout_s=float(stated[1]), **batch),
        _timed(tmp_path, [float(summed[1])], **batch),
    ):
        assert _dry_run(tmp_path, request)["job_ceiling"]["exceeds_ceiling"] is False


# --------------------------------------------------------------------------- #
# A stated batch.job_timeout_s
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("bound_s", "fits"), [(3400, True), (4000, False)], ids=["fits", "exceeds"]
)
def test_a_stated_bound_describes_the_units_too(tmp_path, monkeypatch, bound_s, fits):
    _fleet(monkeypatch)
    request = _timed(tmp_path, [60] * 45, job_timeout_s=bound_s)
    submitted = _submit_only(tmp_path, request)
    report = run_local(tmp_path, request, outdir="blocking")

    blocks = (submitted["job_ceiling"], report["environment"]["remote"]["job_ceiling"])
    for ceiling in blocks:
        assert ceiling["basis"] == "caller_job_timeout"
        assert ceiling["unit_count"] == 45
        assert ceiling["per_unit_timeout_s"] == 60.0
        assert ceiling["max_units_per_job"] == (45 if fits else 0)
        assert ceiling["exceeds_ceiling"] is (not fits)
        # As for a corner request: no unit count behind a unit-independent bound.
        assert "job_unit_count" not in ceiling


# --------------------------------------------------------------------------- #
# Mixed timeouts
# --------------------------------------------------------------------------- #


def test_mixed_timeouts_report_the_largest_never_the_sum(tmp_path, monkeypatch):
    """The units are described at the largest ``timeout_s`` among them, and
    ``max_units_per_job`` is how many of those fit the ceiling: a count that
    holds whichever decks a job of that size is given. The bound stays the
    sum, so it can sit below ``units x per_unit_timeout_s``."""
    timeouts = [30, 300, 60, 120, 45]
    _fleet(monkeypatch)
    submitted = _submit_only(tmp_path, _timed(tmp_path, timeouts))
    report = run_local(tmp_path, _timed(tmp_path, timeouts), outdir="blocking")

    blocks = (submitted["job_ceiling"], report["environment"]["remote"]["job_ceiling"])
    for ceiling in blocks:
        assert ceiling["unit_count"] == ceiling["job_unit_count"] == 5
        assert ceiling["per_unit_timeout_s"] == 300
        assert ceiling["max_units_per_job"] == 11
        assert ceiling["job_bound_s"] == sum(timeouts) + _OVERHEAD_S
        assert ceiling["exceeds_ceiling"] is False


# --------------------------------------------------------------------------- #
# Every split shard describes its own slice
# --------------------------------------------------------------------------- #


def test_each_shard_describes_its_own_slice(tmp_path, monkeypatch):
    """Three slices of a five-deck list under a cap of two: each shard's
    block -- in the shard map, in the merged report and behind the
    ``--submit-only`` receipt -- names its own decks at its own largest
    timeout. The receipt's own ``job_ceiling`` is the greatest-bound
    slice's, as before."""
    fleet = split_tests._MultiFleet()
    split_tests._install(monkeypatch, fleet)
    request = _timed(tmp_path, [30, 300, 60, 120, 45], max_units_per_job=2)

    submitted = _submit_only(tmp_path, request)
    report = run_local(tmp_path, request, outdir="blocking")

    # (slice, serial bound of its decks, largest timeout, units that fit)
    expected = [
        (["d0", "d1"], 330, 300, 11),
        (["d2", "d3"], 180, 120, 29),
        (["d4"], 45, 45, 77),
    ]
    path = tmp_path / "blocking" / sim_batch.BATCH_SHARDS_FILENAME
    shard_map = json.loads(path.read_text())
    assert shard_map["deck_slices"] == [ids for ids, *_ in expected]
    shards = report["environment"]["remote"]["shards"]
    assert [shard["unit_ids"] for shard in shards] == [ids for ids, *_ in expected]
    for (ids, serial, largest, per_job), entry, shard in zip(
        expected, shard_map["shards"], shards, strict=True
    ):
        for ceiling in (entry["job_ceiling"], shard["remote"]["job_ceiling"]):
            assert ceiling["unit_count"] == ceiling["job_unit_count"] == len(ids)
            assert ceiling["per_unit_timeout_s"] == largest
            assert ceiling["max_units_per_job"] == per_job
            assert ceiling["job_bound_s"] == serial + _OVERHEAD_S
            assert (ceiling["split"], ceiling["effective_hosts"]) == (False, 1)
        assert fleet.specs[entry["job_id"]].timeout_seconds == serial + _OVERHEAD_S
    assert submitted["shards"][0]["unit_count"] == 2
    assert submitted["job_ceiling"] == shard_map["shards"][0]["job_ceiling"]


@pytest.mark.parametrize(
    ("timeouts", "batch", "bounds", "selected_index"),
    [
        pytest.param([11.2, 22.4, 33.6], {}, [153.6, 153.6], 0, id="rounded-tie"),
        pytest.param([11.2, 22.4, 33.7], {}, [153.6, 153.7], 1, id="later-greatest"),
        pytest.param(
            [11.2, 22.4, 44], {"job_timeout_s": 180}, [180, 180], 0, id="stated-tie"
        ),
    ],
)
def test_split_reports_use_the_same_greatest_bound(
    tmp_path, monkeypatch, timeouts, batch, bounds, selected_index
):
    split_tests._install(monkeypatch, split_tests._MultiFleet())
    request = _timed(tmp_path, timeouts, max_units_per_job=2, **batch)

    dry_run = _dry_run(tmp_path, request)
    preflight = sim_batch_plan.preflight_batch_request(
        str(write_request(tmp_path, request))
    )
    submitted = _submit_only(tmp_path, request)

    path = tmp_path / "out" / sim_batch.BATCH_SHARDS_FILENAME
    shard_map = json.loads(path.read_text())
    assert shard_map["deck_slices"] == [["d0", "d1"], ["d2"]]
    ceilings = [entry["job_ceiling"] for entry in shard_map["shards"]]
    assert [ceiling["job_bound_s"] for ceiling in ceilings] == bounds
    expected = ceilings[selected_index]
    assert submitted["job_ceiling"] == expected
    assert dry_run["job_ceiling"] == expected
    assert preflight == expected


# --------------------------------------------------------------------------- #
# The policy stays the one-unit model's
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("timeouts", "batch"),
    [
        pytest.param([60] * 45, {}, id="uniform"),
        pytest.param([100] * 45, {}, id="over-ceiling"),
        pytest.param([60] * 45, {"max_units_per_job": 2}, id="cap"),
        pytest.param([100] * 45, {"job_ceiling_check": "split"}, id="split"),
        pytest.param([30, 300, 60, 120, 45], {}, id="mixed"),
        pytest.param([60] * 45, {"job_timeout_s": 3400}, id="stated"),
        pytest.param([60] * 45, {"job_timeout_s": 4000}, id="stated-over-ceiling"),
    ],
)
def test_only_the_description_leaves_the_one_unit_model(
    tmp_path, monkeypatch, timeouts, batch
):
    """A deck job's block is the one-unit assessment with exactly the four
    description fields replaced -- so the bound, the verdict,
    ``recommended_hosts``, ``split`` / ``effective_hosts`` and the warning
    are what they were, whatever the deck count."""
    _fleet(monkeypatch)
    request = _timed(tmp_path, timeouts, **batch)
    assessed = _assessed_timeouts(request, timeouts)
    config = _config(request, timeouts)

    ceiling = _dry_run(tmp_path, request)["job_ceiling"]

    one_unit, _hosts = sim_batch_plan.plan_batch_job(
        config,
        unit_count=1,
        timeout_s=sum(assessed),
        deck_list=True,
        request=request,
        quiet=True,
    )
    described = sim_batch.assess_job_ceiling(
        unit_count=len(assessed), per_unit_timeout_s=max(assessed), config=config
    )
    description = {key: described[key] for key in _DESCRIPTION if key in described}
    assert ceiling == one_unit | description
    assert list(ceiling) == list(one_unit)


def test_the_slices_a_split_submits_are_unchanged(tmp_path, monkeypatch):
    """A capped or ``"split"`` list is still cut by ``balanced_slices``, one
    job per slice at the slice's serial bound, and the block still reports
    one job: the deck assessment's ``split`` / ``effective_hosts`` never
    counted the slices."""
    cases = {
        "cap": ({"max_units_per_job": 2}, 23, (2, 320)),
        "split": ({"job_ceiling_check": "split"}, 2, (23, 2420)),
    }
    for name, (batch, slices, largest) in cases.items():
        fleet = split_tests._MultiFleet()
        split_tests._install(monkeypatch, fleet)
        request = _timed(tmp_path, [100] * 45, **batch)

        ceiling = _dry_run(tmp_path, request)["job_ceiling"]
        report = run_local(tmp_path, request, outdir=name)

        assert (ceiling["split"], ceiling["effective_hosts"]) == (False, 1)
        assert (ceiling["unit_count"], ceiling["job_bound_s"]) == largest
        assert report["environment"]["remote"]["shard_count"] == slices
        assert len(fleet.specs) == slices
        assert max(spec.timeout_seconds for spec in fleet.specs.values()) == largest[1]


def test_enforce_still_refuses_what_it_refused(tmp_path, monkeypatch):
    """The verdict is the one-unit model's: 45 decks at 60 s fit, 45 at 100 s
    do not, and the description does not change which is submitted."""
    fleet = _fleet(monkeypatch)
    with pytest.raises(SimError) as err:
        run_local(
            tmp_path,
            _timed(tmp_path, [100] * 45, job_ceiling_check="enforce"),
            outdir="refused",
        )
    assert err.value.code == sim_batch.BATCH_JOB_CEILING_CODE
    assert fleet.specs == {}
    report = run_local(
        tmp_path,
        _timed(tmp_path, [60] * 45, job_ceiling_check="enforce"),
        outdir="submitted",
    )
    assert report["status"] == "pass"
    assert report["environment"]["remote"]["job_ceiling"]["exceeds_ceiling"] is False
