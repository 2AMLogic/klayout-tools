"""The batch instance-memory assessment fails open (issue #8457).

Whatever goes wrong -- a capacity-refused or unavailable admission preview,
a document that is not the contract, a script error, a spawn failure, a
timeout, a failed or incomplete EC2 lookup -- the submit proceeds, even
under ``enforce``, with ``assessed: false``, a short ``reason`` and one
stderr notice. The read cache that keeps a ``--batch-set`` from repeating
the two AWS reads is covered here too.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from helpers import batch_memory_fakes as fakes
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_memory as memory
from test_sim_batch import _FakeRunner
from test_sim_batch_memory import _plan

_fleet, _read_kinds, _s3_calls = fakes.fleet, fakes.read_kinds, fakes.s3_calls
MEMORY, OBSERVED_AT, BUCKET = fakes.MEMORY, fakes.OBSERVED_AT, fakes.BUCKET


@pytest.fixture(autouse=True)
def _fresh_read_cache():
    memory._ADMISSION_CACHE.clear()
    yield
    memory._ADMISSION_CACHE.clear()


@pytest.fixture(autouse=True)
def _no_ambient_batch_env(monkeypatch):
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)


_UNAVAILABLE = [
    pytest.param(
        dict(
            exit_code=75,
            admission_document=fakes.admission(
                status="capacity_refused", reason=fakes.CAPACITY_REASON, types=[]
            ),
        ),
        "capacity_refused",
        fakes.CAPACITY_REASON,
        id="capacity_refused",
    ),
    pytest.param(
        dict(
            exit_code=1,
            admission_document=fakes.admission(
                status="inventory_unavailable",
                reason="could not read the fleet inventory",
                types=[],
            ),
        ),
        "inventory_unavailable",
        "could not read the fleet inventory",
        id="inventory_unavailable",
    ),
    pytest.param(
        dict(admission_document=""), "admission_invalid", "", id="empty_stdout"
    ),
    pytest.param(
        dict(admission_document="not json"), "admission_invalid", "", id="bad_json"
    ),
    pytest.param(
        dict(admission_document=json.dumps("[]")),
        "admission_invalid",
        "",
        id="not_an_object",
    ),
    pytest.param(
        dict(admission_document=json.dumps({"status": "admitted"})),
        "admission_invalid",
        "",
        id="no_instance_types",
    ),
    pytest.param(
        dict(admission_document=fakes.admission(types=[])),
        "admission_invalid",
        "",
        id="empty_instance_types",
    ),
    pytest.param(
        dict(
            admission_document=json.dumps(
                {
                    "status": "admitted",
                    "instance_types": [{"type": 7}],
                    "observed_at": OBSERVED_AT,
                }
            )
        ),
        "admission_invalid",
        "",
        id="row_without_a_type",
    ),
    pytest.param(
        dict(
            admission_document=json.dumps(
                {
                    "status": "admitted",
                    "instance_types": [{"type": "c7i.4xlarge"}],
                    "observed_at": "",
                }
            )
        ),
        "admission_invalid",
        "",
        id="no_observed_at",
    ),
    pytest.param(
        dict(exit_code=2, admission_document="", stderr="error: aws CLI not on PATH"),
        "admission_failed",
        "error: aws CLI not on PATH",
        id="script_fail_exit_2",
    ),
    pytest.param(
        dict(
            exit_code=0,
            admission_document=fakes.admission(status="capacity_refused", types=[]),
        ),
        "admission_invalid",
        "",
        id="status_disagrees_with_exit_0",
    ),
    pytest.param(
        dict(exit_code=75, admission_document=fakes.ADMITTED_DOCUMENT),
        "admission_invalid",
        "",
        id="status_disagrees_with_exit_75",
    ),
    pytest.param(
        dict(
            rows=fakes.memory_rows(
                {t: m for t, m in MEMORY.items() if t != "m6i.4xlarge"}
            )
        ),
        "memory_lookup_failed",
        "ec2 describe-instance-types omitted an admitted type",
        id="lookup_omits_a_type",
    ),
    pytest.param(
        dict(rows=""), "memory_lookup_failed", fakes.INVALID_LOOKUP, id="lookup_empty"
    ),
    pytest.param(
        dict(rows=json.dumps({"InstanceTypes": []})),
        "memory_lookup_failed",
        fakes.INVALID_LOOKUP,
        id="lookup_not_a_list",
    ),
    pytest.param(
        dict(rows=json.dumps([{"Type": "c7i.4xlarge", "Memory": "32768"}])),
        "memory_lookup_failed",
        fakes.INVALID_LOOKUP,
        id="lookup_string_memory",
    ),
    pytest.param(
        dict(rows=json.dumps([{"Type": "c7i.4xlarge", "Memory": 0}])),
        "memory_lookup_failed",
        fakes.INVALID_LOOKUP,
        id="lookup_zero_memory",
    ),
    pytest.param(
        dict(rows=json.dumps([{"Type": "c7i.4xlarge", "Memory": True}])),
        "memory_lookup_failed",
        fakes.INVALID_LOOKUP,
        id="lookup_bool_memory",
    ),
]


@pytest.mark.parametrize("check", ["warn", "enforce"])
@pytest.mark.parametrize(("answers", "reason", "detail"), _UNAVAILABLE)
def test_unavailable_read_fails_open_with_one_notice(
    tmp_path, capsys, check, answers, reason, detail
):
    runner = _FakeRunner()
    _fleet(runner, **answers)

    ceiling = _plan(tmp_path, runner, check=check, mem=70000, workers=1)

    assessed = ceiling["instance_memory"]
    assert assessed["assessed"] is False
    assert assessed["reason"] == reason
    assert assessed["check"] == check
    assert assessed["required_mib"] == 70000
    for absent in ("candidates", "fits", "observed_at", "warning"):
        assert absent not in assessed
    err = capsys.readouterr().err
    expected = (
        "klt sim: notice: options.mem_per_worker_mb=70000 was not assessed "
        "against the fleet's instances ("
        + reason
        + (f": {detail}" if detail else "")
        + "); submitting without the instance-memory check"
    )
    assert [line for line in err.splitlines() if "instance-memory check" in line] == [
        expected
    ]
    assert "klt sim: warning" not in err
    assert _s3_calls(runner) == []


@pytest.mark.parametrize(
    "exc",
    [
        FileNotFoundError("aws"),
        subprocess.TimeoutExpired(["x"], 90),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad start byte"),
    ],
    ids=["spawn_failed", "timed_out", "undecodable"],
)
def test_an_unraisable_admission_fails_open(tmp_path, capsys, exc):
    runner = _FakeRunner()
    runner.queue("admission", exc)

    assessed = _plan(tmp_path, runner, check="enforce", mem=70000, workers=1)[
        "instance_memory"
    ]

    assert assessed["assessed"] is False
    assert assessed["reason"] == "admission_failed"
    assert "(admission_failed: " in capsys.readouterr().err
    assert len(runner.calls) == 1  # no EC2 lookup without a candidate set


@pytest.mark.parametrize(
    "exc",
    [FileNotFoundError("aws"), subprocess.TimeoutExpired(["x"], 60)],
    ids=["spawn_failed", "timed_out"],
)
def test_an_unraisable_lookup_fails_open(tmp_path, exc):
    runner = _FakeRunner()
    runner.queue("admission", fake_completed(fakes.ADMITTED_DOCUMENT))
    runner.queue("describe-instance-types", exc)

    assessed = _plan(tmp_path, runner, check="enforce", mem=70000, workers=1)[
        "instance_memory"
    ]

    assert assessed["assessed"] is False
    assert assessed["reason"] == "memory_lookup_failed"


def test_failed_lookup_names_the_aws_error(tmp_path, capsys):
    runner = _FakeRunner()
    runner.queue("admission", fake_completed(fakes.ADMITTED_DOCUMENT))
    runner.queue(
        "describe-instance-types",
        fake_completed("", returncode=255, stderr=fakes.AWS_DENIED),
    )

    assessed = _plan(tmp_path, runner, check="enforce", mem=70000, workers=1)[
        "instance_memory"
    ]

    assert assessed["assessed"] is False
    assert assessed["reason"] == "memory_lookup_failed"
    assert f"(memory_lookup_failed: {fakes.AWS_DENIED})" in capsys.readouterr().err


def test_notice_redacts_the_bucket_and_bounds_the_detail(tmp_path, capsys):
    runner = _FakeRunner()
    first_line = f"error: cannot read {BUCKET} " + "x" * 500
    _fleet(
        runner,
        exit_code=2,
        admission_document="",
        stderr=first_line + "\nsecond line is not shown\n",
    )

    _plan(tmp_path, runner, mem=70000, workers=1)

    err = capsys.readouterr().err
    assert BUCKET not in err
    assert "second line" not in err
    (notice,) = [line for line in err.splitlines() if "instance-memory check" in line]
    detail = notice.split("(admission_failed: ", 1)[1].split("); submitting", 1)[0]
    assert detail.startswith("error: cannot read <bucket> ")
    assert len(detail) == 200


def test_capacity_refused_reason_is_bounded_and_redacted(tmp_path, capsys):
    runner = _FakeRunner()
    _fleet(
        runner,
        exit_code=75,
        admission_document=fakes.admission(
            status="capacity_refused", reason=f"pool {BUCKET} " + "y" * 400, types=[]
        ),
    )

    _plan(tmp_path, runner, mem=70000, workers=1)

    err = capsys.readouterr().err
    assert BUCKET not in err
    assert "(capacity_refused: pool <bucket> " in err
    notice = [line for line in err.splitlines() if "instance-memory check" in line][0]
    assert len(notice) < 400


# --------------------------------------------------------------------------- #
# One read per fleet configuration per process
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("check", ["warn", "enforce", "split"])
def test_read_is_made_once_per_fleet_configuration(tmp_path, check):
    runner = _FakeRunner()
    _fleet(runner)

    first = _plan(tmp_path, runner, check=check, mem=5120)
    second = _plan(tmp_path, runner, check=check, mem=5120)

    assert _read_kinds(runner) == ["admission", "ec2"]
    assert first["instance_memory"] == second["instance_memory"]
    assert second["instance_memory"]["check"] == check
    assert second["instance_memory"]["observed_at"] == OBSERVED_AT


def _fits(assessment):
    return [candidate["fits"] for candidate in assessment["candidates"]]


def test_assessments_sharing_a_cached_read_do_not_share_candidates(tmp_path):
    """Two demands behind one cache hit each keep their own verdicts.

    The first assessment is read back *after* the others have run: a cached
    candidate dict mutated in place by a later call would rewrite its
    ``fits`` and leave ``fits: "all"`` beside candidates that do not fit.
    """
    runner = _FakeRunner()
    _fleet(runner)

    first = _plan(tmp_path, runner, mem=1000, workers=1)["instance_memory"]
    second = _plan(tmp_path, runner, mem=5120, workers=8)["instance_memory"]
    third = _plan(tmp_path, runner, mem=70000, workers=1)["instance_memory"]

    assert _read_kinds(runner) == ["admission", "ec2"]
    assert (first["fits"], second["fits"], third["fits"]) == ("all", "some", "none")
    assert _fits(first) == [True] * 6
    assert _fits(second) == [m >= 40960 for m in MEMORY.values()]
    assert _fits(third) == [False] * 6
    candidate_lists = [a["candidates"] for a in (first, second, third)]
    assert len({id(lst) for lst in candidate_lists}) == 3
    candidates = [c for lst in candidate_lists for c in lst]
    assert len({id(c) for c in candidates}) == len(candidates)
    # Each assessment's report is self-consistent: its verdict is the one its
    # own candidates give.
    for assessment in (first, second, third):
        fitting = sum(_fits(assessment))
        expected = "all" if fitting == 6 else "some" if fitting else "none"
        assert assessment["fits"] == expected
    assert [c["type"] for c in first["candidates"]] == list(MEMORY)
    assert [c["memory_mib"] for c in first["candidates"]] == list(MEMORY.values())


def test_cached_read_holds_no_mutable_candidates(tmp_path):
    runner = _FakeRunner()
    _fleet(runner)

    _plan(tmp_path, runner, mem=5120, workers=8)

    (entry,) = memory._ADMISSION_CACHE.values()
    admitted, observed_at = entry
    assert admitted == tuple(MEMORY.items())
    assert observed_at == OBSERVED_AT


def test_cache_is_keyed_on_the_fleet_configuration(tmp_path):
    runner = _FakeRunner()
    for _ in range(3):
        _fleet(runner)

    _plan(tmp_path, runner, mem=5120)
    _plan(tmp_path, runner, mem=5120, region="us-west-2")
    _plan(tmp_path, runner, mem=5120, image_profile="simlong")

    admissions = [argv for argv in runner.calls if "admission" in argv]
    assert _read_kinds(runner) == ["admission", "ec2"] * 3
    assert admissions[0][2:4] == admissions[1][2:4] == ["--image-profile", "sim"]
    assert admissions[2][2:4] == ["--image-profile", "simlong"]
    assert admissions[0][-1] == "us-east-1" and admissions[1][-1] == "us-west-2"


def test_a_failed_read_is_not_cached(tmp_path):
    runner = _FakeRunner()
    _fleet(
        runner,
        exit_code=75,
        admission_document=fakes.admission(status="capacity_refused", types=[]),
    )
    _fleet(runner)

    failed = _plan(tmp_path, runner, mem=70000, workers=1)
    passed = _plan(tmp_path, runner, mem=70000, workers=1)

    assert failed["instance_memory"]["assessed"] is False
    assert passed["instance_memory"]["assessed"] is True
    assert _read_kinds(runner) == ["admission", "admission", "ec2"]
