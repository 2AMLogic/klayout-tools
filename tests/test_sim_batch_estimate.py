"""The hold ``klt sim --backend batch-service`` prints equals the launch
service's, for every golden case of the vendored contract; the vendored
fixtures match their schemas and publish nothing they should not; and the
plan built from the service's limits."""

from __future__ import annotations

import json
import re

import jsonschema
import pytest

from helpers.spot_launch_documents import FIXTURES, fixture, schema
from klayout_tools import sim
from klayout_tools.sim_batch_estimate import (
    EstimateError,
    compute_hold,
    describe,
    format_usd,
    resolved_shape,
)
from klayout_tools.sim_batch_service_plan import balanced_sizes, plan_request

CONFIG = fixture("config")
CASES = fixture("hold-cases")["cases"]

REQUEST = {
    "netlist": "body.spice",
    "analysis": {"kind": "tran", "args": "1n 1u"},
    "models": {"pdk": "sky130A"},
}


@pytest.mark.parametrize(
    "case", CASES, ids=lambda c: f"{c['shape']}-{c['max_seconds']}"
)
def test_hold_equals_the_services_for_every_golden_case(case):
    hold = compute_hold(
        CONFIG, case["shape"], case["max_seconds"], case["max_launch_attempts"]
    )

    assert hold.attempts_allowed == case["attempts_allowed"]
    assert hold.kill_seconds == case["kill_seconds"]
    assert hold.per_attempt_usd_micros == case["per_attempt_usd_micros"]
    assert hold.hold_usd_micros == case["hold_usd_micros"]


def test_the_golden_cases_cover_the_arithmetic():
    jsonschema.validate(fixture("hold-cases"), schema("hold-cases"))
    assert len(CASES) >= 8
    assert {case["max_launch_attempts"] for case in CASES} >= {None, 1}
    assert any(case["max_seconds"] is None for case in CASES)


def test_the_per_attempt_figure_is_rounded_up_never_down():
    config = json.loads(json.dumps(CONFIG))
    config["shapes"]["sim"]["rate_usd_micros_per_hour"] = 1
    config["budget"]["kill_margin_s"] = 0

    assert compute_hold(config, "sim", 1).per_attempt_usd_micros == 1
    assert compute_hold(config, "sim", 3600).per_attempt_usd_micros == 1
    assert compute_hold(config, "sim", 3601).per_attempt_usd_micros == 2


def test_a_configuration_that_cannot_price_the_request_is_refused():
    with pytest.raises(EstimateError, match="no shape 'nope'"):
        compute_hold(CONFIG, "nope")
    for key in ("kill_margin_s", "default_attempts", "max_attempts"):
        broken = json.loads(json.dumps(CONFIG))
        del broken["budget"][key]
        with pytest.raises(EstimateError):
            compute_hold(broken, "sim")
    broken = json.loads(json.dumps(CONFIG))
    broken["shapes"]["sim"]["rate_usd_micros_per_hour"] = 1.5
    with pytest.raises(EstimateError, match="rate"):
        compute_hold(broken, "sim")


def test_money_is_printed_rounded_up_to_the_cent():
    assert format_usd(714000) == "$0.72"
    assert format_usd(710000) == "$0.71"
    assert format_usd(1) == "$0.01"
    assert format_usd(0) == "$0.00"
    assert format_usd(34221600) == "$34.23"
    assert format_usd(None) == "unknown"
    text = describe(compute_hold(CONFIG, "sim", 60, 1))
    assert "1 attempt x $0.39" in text and "killed at 960s" in text


def test_the_separate_pdk_shape_is_the_one_priced():
    assert resolved_shape("sim", "ihp-sg13cmos5l") == "cmos5l"
    assert resolved_shape("sim", "ihp-sg13cmos5l-rev2") == "cmos5l"
    assert resolved_shape("sim", "sky130A") == "sim"
    assert resolved_shape("simlong", "ihp-sg13cmos5l") == "simlong"
    assert resolved_shape("sim", None) == "sim"


# --------------------------------------------------------------------------- #
# The plan
# --------------------------------------------------------------------------- #


def test_balanced_sizes_match_the_shard_cut():
    assert balanced_sizes(7, 3) == [3, 2, 2]
    assert balanced_sizes(4, 4) == [1, 1, 1, 1]
    assert balanced_sizes(5, 1) == [5]


def test_one_job_when_the_request_fits():
    plan = plan_request(REQUEST, CONFIG, units=12, timeout_s=120)

    (job,) = plan.jobs
    assert (job.units, job.max_seconds) == (12, 12 * 120 + 120)
    assert plan.wait_seconds is None
    assert plan.queue_budget_s == CONFIG["limits"]["default_wait_s"]
    assert plan.notices == ()


def test_a_bound_that_does_not_fit_the_shape_splits_the_request():
    # 64 units x 120 s does not fit the shape's hour: 29 units per job do.
    plan = plan_request(REQUEST, CONFIG, units=64, timeout_s=120)

    assert [job.units for job in plan.jobs] == [22, 21, 21]
    assert all(job.max_seconds <= 3600 for job in plan.jobs)
    assert plan.hold_usd_micros == sum(j.hold.hold_usd_micros for j in plan.jobs)
    assert "sent as 3 jobs" in plan.notices[-1]
    assert len(plan.lines()) == 3 + 1 + 1


def test_hosts_is_the_least_number_of_jobs():
    plan = plan_request(REQUEST, CONFIG, units=4, timeout_s=120, hosts=2)

    assert [job.units for job in plan.jobs] == [2, 2]


def test_one_unit_longer_than_the_shape_is_bounded_with_a_notice():
    plan = plan_request(REQUEST, CONFIG, units=1, timeout_s=5000)

    (job,) = plan.jobs
    assert job.max_seconds == 3600
    assert "killed at 3600s" in plan.notices[0]


def test_a_tiny_job_is_raised_to_the_services_floor():
    request = {**REQUEST, "batch": {"job_timeout_s": 10}}

    plan = plan_request(request, CONFIG, units=1, timeout_s=120)

    assert plan.jobs[0].max_seconds >= CONFIG["limits"]["min_max_seconds"]


def test_the_long_profile_and_launch_attempts_reach_the_hold():
    request = {
        **REQUEST,
        "batch": {"image_profile": "simlong", "max_launch_attempts": 1},
    }

    plan = plan_request(request, CONFIG, units=40, timeout_s=120)

    (job,) = plan.jobs
    assert plan.priced_shape == "simlong"
    assert job.hold.attempts_allowed == 1
    assert job.hold == compute_hold(CONFIG, "simlong", 40 * 120 + 120, 1)


def test_the_capacity_wait_is_sent_and_clamped_to_the_services_longest():
    asked = {**REQUEST, "batch": {"capacity_wait_s": 90.5}}
    over = {**REQUEST, "batch": {"capacity_wait_s": 90000}}

    plan = plan_request(asked, CONFIG, units=1, timeout_s=120)
    clamped = plan_request(over, CONFIG, units=1, timeout_s=120)
    # The CLI folds --wait-for-capacity into the request; the flag only
    # says where the value came from.
    flagged = plan_request(
        {**REQUEST, "batch": {"capacity_wait_s": 300}},
        CONFIG,
        units=1,
        timeout_s=120,
        capacity_wait_flag=300,
    )

    assert (plan.wait_seconds, plan.queue_budget_s) == (91, 90.5)
    assert clamped.wait_seconds == CONFIG["limits"]["max_wait_s"]
    assert "shortened" in clamped.notices[0]
    assert flagged.wait_seconds == 300
    assert flagged.capacity_wait.source == "flag"


def test_an_unknown_shape_in_the_configuration_is_a_bad_response():
    config = json.loads(json.dumps(CONFIG))
    del config["shapes"]["sim"]

    with pytest.raises(sim.SimError) as caught:
        plan_request(REQUEST, config, units=1, timeout_s=120)

    assert caught.value.code == "batch_service_bad_response"


# --------------------------------------------------------------------------- #
# The vendored files
# --------------------------------------------------------------------------- #

_SCHEMA_OF = {
    "config": "config",
    "hold-cases": "hold-cases",
    "request-create-sim": "request-create",
    "request-outputs-interrupted": "request-outputs",
    "request-ready": "request-ready",
    "cancel-recorded": "cancel",
}


def _schema_for(name: str) -> str:
    if name.startswith("error-"):
        return "error"
    if name.startswith("upload-failure"):
        return "upload-failure"
    return _SCHEMA_OF.get(name, "request")


@pytest.mark.parametrize(
    "path", sorted((FIXTURES / "fixtures").glob("*.json")), ids=lambda p: p.stem
)
def test_every_vendored_fixture_matches_its_schema(path):
    document = json.loads(path.read_text())
    validator = jsonschema.Draft202012Validator(schema(_schema_for(path.stem)))

    validator.validate(document)


#: What a public repository must not carry: an organisation's repository
#: names, a cloud account number, a real service or store host.
_FORBIDDEN = (
    re.compile(r"2AMLogic/", re.IGNORECASE),
    re.compile(r"(?<![0-9a-f])\d{12}(?![0-9a-f])"),
    re.compile(r"workers\.dev|amazonaws\.com|cloudflare", re.IGNORECASE),
    re.compile(r"s3://|arn:aws", re.IGNORECASE),
    re.compile(r"\bcrew-\d|captain", re.IGNORECASE),
)
_ALLOWED_HOSTS = {"s3.example.invalid", "json-schema.org", "2amlogic.com"}
_PLACEHOLDER_LIMIT = 9_000_000


def test_the_vendored_files_publish_nothing_identifying():
    files = sorted(FIXTURES.rglob("*.json")) + [FIXTURES / "README.md"]
    assert len(files) > 25
    for path in files:
        text = path.read_text()
        for pattern in _FORBIDDEN:
            assert not pattern.search(text), (path.name, pattern.pattern)
        hosts = set(re.findall(r"https?://([^/\"\s]+)", text))
        assert hosts <= _ALLOWED_HOSTS, (path.name, hosts)


def test_every_vendored_budget_limit_is_the_placeholder():
    limits = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "limit_usd_micros":
                    limits.append(value)
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for path in (FIXTURES / "fixtures").glob("*.json"):
        walk(json.loads(path.read_text()))

    assert len(limits) >= 5
    assert set(limits) == {_PLACEHOLDER_LIMIT}
    for path in (FIXTURES / "fixtures").glob("request-*.json"):
        assert (
            json.loads(path.read_text())
            .get("repo", "example-org/")
            .startswith("example-org/")
        )
