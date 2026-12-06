"""The batch instance-memory assessment (issue #8457): demand vs. admitted
types, mode mapping, the opt-in rule and the two reads' shape.

Every test injects the fake command runner from ``test_sim_batch.py``: no
test here runs the real ``aws`` CLI or 2am's provision script, nothing is
uploaded or launched, and no network is touched. Failing open lives in
``test_sim_batch_memory_unavailable.py``; the entry paths in
``test_sim_batch_memory_paths.py``.
"""

from __future__ import annotations

import pytest

from helpers import batch_memory_fakes as fakes
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_memory as memory
from klayout_tools.sim_batch_plan import plan_batch_job
from test_sim_batch import _batch_request, _config, _FakeRunner

_fleet, _read_kinds, _s3_calls = fakes.fleet, fakes.read_kinds, fakes.s3_calls
MEMORY, TYPES, OBSERVED_AT = fakes.MEMORY, fakes.TYPES, fakes.OBSERVED_AT
DEMAND_40960, DEMAND_70000, DEMAND_70000_LOWER_BOUND, DEMAND_80000 = (
    fakes.DEMAND_40960,
    fakes.DEMAND_70000,
    fakes.DEMAND_70000_LOWER_BOUND,
    fakes.DEMAND_80000,
)
ADMITTED_SIX = fakes.ADMITTED_SIX

#: Leaves an option out of the planned request.
UNSET = object()


@pytest.fixture(autouse=True)
def _fresh_read_cache():
    memory._ADMISSION_CACHE.clear()
    yield
    memory._ADMISSION_CACHE.clear()


@pytest.fixture(autouse=True)
def _no_ambient_batch_env(monkeypatch):
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)


def _plan(tmp_path, runner, *, check="warn", mem=5120, workers=8, **fields):
    """Plan one job for a request declaring ``mem`` and ``workers`` (either
    ``UNSET`` leaves the option out of the request)."""
    options = {}
    if mem is not UNSET:
        options["mem_per_worker_mb"] = mem
    if workers is not UNSET:
        options["max_workers"] = workers
    config = _config(tmp_path, job_ceiling_check=check, **fields)
    request = {"options": options}
    return plan_batch_job(
        config, unit_count=1, timeout_s=60.0, runner=runner, request=request
    )[0]


# --------------------------------------------------------------------------- #
# The maintainer's evidence: 8 x 5,120 MiB fits four of six, 70,000 fits none
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("check", ["warn", "enforce", "split"])
def test_fits_some_warns_in_every_mode_and_never_refuses(tmp_path, capsys, check):
    runner = _FakeRunner()
    _fleet(runner)

    ceiling = _plan(tmp_path, runner, check=check)

    assessed = ceiling["instance_memory"]
    assert set(assessed) == {
        "assessed",
        "basis",
        "check",
        "mem_per_worker_mb",
        "pool",
        "pool_basis",
        "required_mib",
        "candidates",
        "fits",
        "observed_at",
        "warning",
    }
    assert assessed["assessed"] is True
    assert assessed["basis"] == "installed_memory"
    assert assessed["check"] == check
    assert assessed["mem_per_worker_mb"] == 5120
    assert assessed["pool"] == 8
    assert assessed["pool_basis"] == "options.max_workers"
    assert assessed["required_mib"] == 40960
    assert assessed["candidates"] == [
        {"type": t, "memory_mib": m, "fits": m >= 40960} for t, m in MEMORY.items()
    ]
    assert assessed["fits"] == "some"
    assert assessed["observed_at"] == OBSERVED_AT
    warning = assessed["warning"]
    assert warning.startswith(DEMAND_40960 + " ")
    assert f"exceeds the installed memory of 2 of the {ADMITTED_SIX}" in warning
    assert (
        "the job may receive an undersized instance that the requested pool "
        "does not fit" in warning
    )
    assert "OOM-kill" not in warning
    assert "at query time, not a reservation" in warning
    assert "klt sim: warning: batch memory demand 40960 MiB" in capsys.readouterr().err
    # The ceiling's own fields are untouched beside the nested assessment.
    assert ceiling["check"] == check
    assert ceiling["exceeds_ceiling"] is False
    assert "warning" not in ceiling
    assert _read_kinds(runner) == ["admission", "ec2"]


def test_fits_none_under_enforce_refuses_before_any_s3_write(tmp_path, capsys):
    runner = _FakeRunner()
    _fleet(runner)

    with pytest.raises(sim.SimError) as excinfo:
        _plan(tmp_path, runner, check="enforce", mem=70000, workers=1)

    assert excinfo.value.code == memory.BATCH_INSTANCE_MEMORY_CODE
    assert excinfo.value.code == "batch_instance_memory_exceeded"
    message = str(excinfo.value)
    assert message.startswith(
        "backend 'batch' refused before submission: " + DEMAND_70000 + " "
    )
    assert f"exceeds the installed memory of every one of the {ADMITTED_SIX}" in message
    # One worker alone exceeds the largest type: the one certain kill.
    assert (
        "even one worker (70000 MiB) exceeds the largest, so the job would be "
        "OOM-killed after launch at any pool width" in message
    )
    assert (
        "lower options.mem_per_worker_mb or ask for a memory-rich instance pool"
        in message
    )
    assert "however narrow" not in message
    assert message.endswith(
        ' (or set request.batch.job_ceiling_check to "warn" to submit anyway)'
    )
    # Exactly the two read-only calls: no upload, no launch.
    assert _s3_calls(runner) == []
    assert _read_kinds(runner) == ["admission", "ec2"]
    assert len(runner.calls) == 2
    assert "klt sim: warning" not in capsys.readouterr().err


@pytest.mark.parametrize("check", ["warn", "enforce", "split"])
def test_requested_width_that_fits_none_describes_that_width(tmp_path, check):
    """4 x 20,000 MiB = 80,000 exceeds the largest type (65,536 MiB), but one
    worker fits and the instance's worker can narrow the pool (#8348): the
    refusal at the *requested* width stands (#8457), and the message says it
    is the requested width, never that every narrower job is OOM-killed."""
    runner = _FakeRunner()
    _fleet(runner)

    if check == "enforce":
        with pytest.raises(sim.SimError) as excinfo:
            _plan(tmp_path, runner, check=check, mem=20000, workers=4)
        assert excinfo.value.code == memory.BATCH_INSTANCE_MEMORY_CODE
        message = str(excinfo.value)
    else:
        assessed = _plan(tmp_path, runner, check=check, mem=20000, workers=4)[
            "instance_memory"
        ]
        assert assessed["fits"] == "none"
        assert assessed["required_mib"] == 80000
        message = assessed["warning"]

    assert DEMAND_80000 in message
    assert f"exceeds the installed memory of every one of the {ADMITTED_SIX}" in message
    assert (
        "the requested pool of 4 workers fits none of them, though one worker "
        "does and the instance may run a narrower pool than requested" in message
    )
    assert (
        "lower options.max_workers or options.mem_per_worker_mb so the "
        "requested width fits" in message
    )
    for overstated in ("however narrow", "at any pool width", "OOM-killed"):
        assert overstated not in message


@pytest.mark.parametrize(
    ("mem", "workers", "certain_kill"),
    [
        # One worker exactly the largest type's memory fits; two do not.
        (65536, 2, False),
        # One MiB over the largest: even a single worker cannot fit.
        (65537, 2, True),
        (65537, 1, True),
    ],
)
def test_a_certain_kill_is_only_a_single_worker_no_type_holds(
    tmp_path, mem, workers, certain_kill
):
    runner = _FakeRunner()
    _fleet(runner)

    assessed = _plan(tmp_path, runner, mem=mem, workers=workers)["instance_memory"]

    assert assessed["fits"] == "none"
    warning = assessed["warning"]
    assert ("even one worker" in warning) is certain_kill
    assert ("at any pool width" in warning) is certain_kill
    assert (f"the requested pool of {workers} workers" in warning) is not certain_kill


@pytest.mark.parametrize("check", ["warn", "split"])
def test_fits_none_under_warn_and_split_warns_and_proceeds(tmp_path, capsys, check):
    runner = _FakeRunner()
    _fleet(runner)

    assessed = _plan(tmp_path, runner, check=check, mem=70000, workers=1)[
        "instance_memory"
    ]

    assert assessed["fits"] == "none"
    assert assessed["check"] == check
    assert [c["fits"] for c in assessed["candidates"]] == [False] * 6
    assert "klt sim: warning: batch memory demand 70000 MiB" in capsys.readouterr().err


def test_fits_all_is_silent(tmp_path, capsys):
    runner = _FakeRunner()
    _fleet(runner)

    ceiling = _plan(tmp_path, runner, mem=4000, workers=8)

    assessed = ceiling["instance_memory"]
    assert assessed["fits"] == "all"
    assert assessed["required_mib"] == 32000
    assert all(c["fits"] for c in assessed["candidates"])
    assert "warning" not in assessed
    assert "warning" not in capsys.readouterr().err


def test_required_equal_to_a_candidates_memory_fits(tmp_path):
    runner = _FakeRunner()
    _fleet(runner)
    equal = _plan(tmp_path, runner, mem=32768, workers=1)["instance_memory"]
    assert equal["fits"] == "all"
    assert [c["fits"] for c in equal["candidates"]] == [True] * 6

    memory._ADMISSION_CACHE.clear()
    _fleet(runner)
    over = _plan(tmp_path, runner, mem=32769, workers=1)["instance_memory"]
    assert over["fits"] == "some"
    assert [c["fits"] for c in over["candidates"]] == [
        m > 32769 for m in MEMORY.values()
    ]


# --------------------------------------------------------------------------- #
# The option is opt-in: no footprint, no fleet call
# --------------------------------------------------------------------------- #


def test_unset_footprint_makes_no_fleet_call(tmp_path):
    runner = _FakeRunner()
    config = _config(tmp_path)

    # The option absent from the request, and no request at all (a
    # ceiling-only caller): both plan without asking anything of the fleet.
    for request in ({"options": {"max_workers": 8}}, {"options": {}}, {}, None):
        ceiling, _ = plan_batch_job(
            config, unit_count=1, timeout_s=60.0, runner=runner, request=request
        )
        assert "instance_memory" not in ceiling
    assert runner.calls == []
    assert memory.assess_instance_memory(config, {"options": {}}, runner=runner) is None
    assert memory.assess_instance_memory(config, None, runner=runner) is None


def test_unset_pool_assesses_one_worker_as_a_lower_bound(tmp_path):
    runner = _FakeRunner()
    _fleet(runner)

    assessed = _plan(tmp_path, runner, mem=70000, workers=UNSET)["instance_memory"]

    assert assessed["pool"] == 1
    assert assessed["pool_basis"] == "default_one"
    assert assessed["required_mib"] == 70000
    assert DEMAND_70000_LOWER_BOUND in assessed["warning"]


def test_the_requests_options_drive_the_demand(tmp_path):
    """``options.max_workers`` as the request stages it (a ``--max-workers``
    override already folded in, #8348) times the footprint."""
    runner = _FakeRunner()
    _fleet(runner)
    config = _config(tmp_path)
    request = _batch_request(
        tmp_path, options={"mem_per_worker_mb": 4616, "max_workers": 3}
    )

    ceiling, _ = plan_batch_job(
        config, unit_count=1, timeout_s=60.0, runner=runner, request=request
    )

    assessed = ceiling["instance_memory"]
    assert assessed["required_mib"] == 3 * 4616
    assert assessed["pool"] == 3
    assert assessed["pool_basis"] == "options.max_workers"


@pytest.mark.parametrize("bad", [0, -5, "5120", True, float("nan")])
def test_invalid_footprint_is_refused_by_the_existing_validator(tmp_path, bad):
    runner = _FakeRunner()

    with pytest.raises(
        sim.SimError, match="options.mem_per_worker_mb must be a positive number"
    ):
        _plan(tmp_path, runner, mem=bad)

    assert runner.calls == []


@pytest.mark.parametrize("bad", [0, -1, 2.5, "8"])
def test_invalid_pool_is_refused_before_any_fleet_call(tmp_path, bad):
    runner = _FakeRunner()

    with pytest.raises(
        sim.SimError, match="options.max_workers must be a positive integer"
    ):
        _plan(tmp_path, runner, workers=bad)

    assert runner.calls == []


# --------------------------------------------------------------------------- #
# The two reads' shape
# --------------------------------------------------------------------------- #


def test_admission_and_memory_lookup_argv(tmp_path):
    runner = _FakeRunner()
    _fleet(runner)
    script = str(_config(tmp_path).provision_script)

    _plan(tmp_path, runner, image_profile="simlong")

    admission, lookup = runner.calls
    assert admission == [
        script,
        "admission",
        "--image-profile",
        "simlong",
        "--instances",
        "1",
        "--profile",
        sb.DEFAULT_BATCH_PROFILE,
        "--region",
        "us-east-1",
    ]
    assert "--capacity" not in admission
    assert lookup == [
        "aws",
        "--region",
        "us-east-1",
        "--profile",
        sb.DEFAULT_BATCH_PROFILE,
        "ec2",
        "describe-instance-types",
        "--instance-types",
        *TYPES,
        "--query",
        fakes.MEMORY_QUERY,
        "--output",
        "json",
    ]


def test_admission_defaults_the_image_profile_to_sim_and_omits_no_region(tmp_path):
    runner = _FakeRunner()
    _fleet(runner)

    _plan(tmp_path, runner, region=None)

    assert runner.calls[0][2:4] == ["--image-profile", "sim"]
    assert "--region" not in runner.calls[0]
    assert runner.calls[1][:4] == ["aws", "--profile", sb.DEFAULT_BATCH_PROFILE, "ec2"]


def test_duplicate_admitted_types_are_looked_up_once(tmp_path):
    runner = _FakeRunner()
    _fleet(runner, admission_document=fakes.admission(types=TYPES + ["c7i.4xlarge"]))

    assessed = _plan(tmp_path, runner, mem=70000, workers=1)["instance_memory"]

    assert [c["type"] for c in assessed["candidates"]] == TYPES
    lookup = runner.calls[1]
    assert (
        lookup[lookup.index("--instance-types") + 1 : lookup.index("--query")] == TYPES
    )
