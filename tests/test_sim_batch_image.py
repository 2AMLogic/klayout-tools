"""Exercise the published sim image through the same S3 command used by preflight."""

import json
import subprocess
from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_image import (
    read_batch_runner_pointer,
)
from klayout_tools.sim_errors import SimError
from test_sim_batch import (
    _batch_request,
    _pin_client_version,
    _provision_script,
    _write_body,
    _write_request,
)


def pointer_record() -> dict:
    """A fresh ``eda-batch-image/1`` record: the shape of ``current.json``."""
    return {
        "schema": "eda-batch-image/1",
        "ami_id": "ami-0123456789abcdef0",
        "region": "us-east-1",
        "source_commit": "2am-bake-commit",
        "tools": {"klt_build": "0.9.2", "klt": "0.5.0", "ngspice": "ngspice-47"},
        "pdk": {
            "variants": "sky130A gf180mcuD ihp-sg13g2",
            "gf180mcu_open_pdks": "a" * 40,
        },
    }


@pytest.fixture
def pointer():
    return pointer_record()


def _is_pointer_read(argv):
    return len(argv) > 2 and argv[-2].endswith("/current.json")


def serve_pointer(
    monkeypatch, payload, *, code=0, client="0.9.1", timeouts=0, budgets=None
):
    """Answer the S3 pointer read with ``payload`` through the real parser.

    ``payload`` is a record, raw text, or an exception to raise; the first
    ``timeouts`` reads raise ``TimeoutExpired`` instead (issue #11336), and
    each read's budget lands in ``budgets`` when given. Returns every argv
    ``sim_batch`` ran, so a test can prove a refusal came before any
    upload or launch (:func:`other_calls` is empty). Any other command raises
    at once: a gate that stopped refusing fails the test on its first upload
    instead of polling a fake job until the timeout."""
    calls: list[list[str]] = []

    def run(argv, timeout_s):
        calls.append(list(argv))
        if not _is_pointer_read(argv):
            raise AssertionError(f"command after the pointer read: {argv}")
        if budgets is not None:
            budgets.append(timeout_s)
        if len(calls) <= timeouts:
            raise subprocess.TimeoutExpired(argv, timeout_s)
        if isinstance(payload, Exception):
            raise payload
        if code == 0:
            text = payload if isinstance(payload, str) else json.dumps(payload)
            Path(argv[-1]).write_text(text)
        return subprocess.CompletedProcess(argv, code)

    _pin_client_version(monkeypatch, client)
    monkeypatch.setattr(
        sb.sim_batch_image, "read_batch_runner_pointer", read_batch_runner_pointer
    )
    monkeypatch.setattr(sb, "_run_subprocess", run)
    return calls


def other_calls(calls):
    """Everything but the pointer read: uploads, launches, polls."""
    return [argv for argv in calls if not _is_pointer_read(argv)]


#: Pointer reads that yield no identity: the preflight treats each as unknown
#: and ``published_runner.status_reason`` names the kind (issue #11336). A
#: timeout is the one failure retried, so it costs two reads.
UNREADABLE_POINTERS = [
    ("", 1, "read_failed", 1),
    ("AccessDenied", 254, "read_failed", 1),
    ("{", 0, "invalid", 1),
    ("[]", 0, "invalid", 1),
    (FileNotFoundError("aws"), 0, "read_failed", 1),
    (subprocess.TimeoutExpired("aws", 5), 0, "timeout", 2),
]


def _preflight(
    tmp_path, monkeypatch, payload, *, pdk=None, code=0, timeouts=0, batch=None
):
    calls = []

    def get_object(argv, timeout):
        calls.append(argv[:-1])
        if len(calls) <= timeouts:
            raise subprocess.TimeoutExpired(argv, timeout)
        if isinstance(payload, Exception):
            raise payload
        if code == 0:
            Path(argv[-1]).write_text(payload)
        return subprocess.CompletedProcess(argv, code)

    _pin_client_version(monkeypatch, "0.9.1")
    monkeypatch.setattr(
        sb.sim_batch_image, "read_batch_runner_pointer", read_batch_runner_pointer
    )
    monkeypatch.setattr(sb, "_run_subprocess", get_object)
    runner, resolved = {}, {}
    provision = _provision_script(tmp_path)
    provision.with_name("batch-fleet.env").write_text(
        'BATCH_IMAGES_PREFIX="published"\nBATCH_LAUNCH_TEMPLATE="test-runner"\n'
        'BATCH_JOB_BUCKET="test-job-bucket"\nBATCH_REGION="us-east-1"\n'
    )
    request = {
        "batch": {
            "provision_script_path": str(provision),
            "profile": "test-submit",
            **(batch or {}),
        }
    }
    if pdk:
        request["models"] = {"pdk": pdk}
    sb.dry_run_runner_check(
        request, corner_count=75, timeout_s=30, runner_out=runner, config_out=resolved
    )
    sb._assess_deck_support(request, resolved["config"])
    return runner, calls


def test_batch_preflight_uses_one_resolved_pointer(tmp_path, monkeypatch, pointer):
    runner, calls = _preflight(
        tmp_path, monkeypatch, json.dumps(pointer), pdk="gf180mcuD"
    )
    assert calls == [
        [
            "aws",
            "--region",
            "us-east-1",
            "--profile",
            "test-submit",
            "s3api",
            "get-object",
            "--bucket",
            "test-job-bucket",
            "--key",
            "published/test-runner/current.json",
        ]
    ]
    assert runner["status"] == "match"
    assert runner["images"] == [
        {
            "pdk": "gf180mcu",
            "region": "us-east-1",
            "klt_version": "0.9.2",
            "klt_ref": None,
            "pdk_variants": pointer["pdk"]["variants"].split(),
            "open_pdks_commit": "a" * 40,
            "ngspice_version": "47",
            "pdk_snapshot": None,
        }
    ]


def test_fallback_version_refuses_under_enforce(tmp_path, monkeypatch, pointer):
    del pointer["tools"]["klt_build"]
    with pytest.raises(SimError) as error:
        _preflight(tmp_path, monkeypatch, json.dumps(pointer))
    assert error.value.code == "batch_runner_version_mismatch"
    # The refused image is named by PDK, region and runner version (#9187).
    assert "pdk gf180mcu, region us-east-1 running klt 0.5.0" in str(error.value)
    assert pointer["ami_id"] not in str(error.value)


def test_unpinned_pdk_and_pre_pin_images(tmp_path, monkeypatch, pointer):
    pointer["pdk"]["sky130_open_pdks"] = "unknown"
    runner, calls = _preflight(tmp_path, monkeypatch, json.dumps(pointer))
    assert len(calls) == 1
    assert {r["pdk"]: r["open_pdks_commit"] for r in runner["images"]} == {
        "sky130A": None,
        "gf180mcu": "a" * 40,
        "sg13g2": None,
    }


@pytest.mark.parametrize(("payload", "code", "reason", "reads"), UNREADABLE_POINTERS)
def test_unavailable_pointer_is_unknown_and_says_why(
    tmp_path, monkeypatch, payload, code, reason, reads
):
    runner, calls = _preflight(tmp_path, monkeypatch, payload, code=code)
    assert len(calls) == reads
    assert (runner["status"], runner["images"]) == ("unknown", [])
    # A non-zero exit is no proof the pointer is absent (issue #11336).
    assert runner["status_reason"] == reason


@pytest.mark.parametrize(
    "change",
    [
        {"region": "us-west-2"},
        {"schema": "eda-batch-image/2"},
        {"ami_id": None},
        {"tools": []},
        {"pdk": {"variants": ["gf180mcuD", None]}},
    ],
)
def test_unusable_record_is_unknown(tmp_path, monkeypatch, pointer, change):
    runner, _ = _preflight(tmp_path, monkeypatch, json.dumps(pointer | change))
    assert (runner["status"], runner["images"]) == ("unknown", [])
    assert runner["status_reason"] == "invalid"


def test_default_pointer_does_not_describe_cmos5l(tmp_path, monkeypatch, pointer):
    runner, calls = _preflight(
        tmp_path, monkeypatch, json.dumps(pointer), pdk="ihp-sg13cmos5l"
    )
    # Unknown by design: nothing was read, so there is no read failure to name.
    assert (runner["status"], runner["images"], calls) == ("unknown", [], [])
    assert "status_reason" not in runner


# Issue #11777: the family name ``sg13cmos5l`` is checked against the default
# image's inventory; only ``ihp-sg13cmos5l`` selects the separate CMOS5L image.


def test_cmos5l_family_name_is_refused_naming_its_image_variant(
    tmp_path, monkeypatch, pointer
):
    calls = serve_pointer(monkeypatch, pointer)
    _write_body(tmp_path)
    request = _batch_request(tmp_path, models={"pdk": "sg13cmos5l"})
    with pytest.raises(SimError) as error:
        sim.run_sim(str(_write_request(tmp_path, request)))
    message = str(error.value)
    assert "PDK variant 'sg13cmos5l' is not shipped" in message
    assert "use models.pdk: 'ihp-sg13cmos5l'" in message
    assert "use one of those variants" not in message
    assert len(calls) == 1 and other_calls(calls) == []  # no upload or launch


def test_cmos5l_image_variant_passes_the_submit_gate(tmp_path, monkeypatch, pointer):
    calls = serve_pointer(monkeypatch, pointer)  # the same default inventory
    request = _batch_request(tmp_path, models={"pdk": "ihp-sg13cmos5l"})
    config = sb.resolve_batch_config(request, corner_count=3, timeout_s=30)
    assert (config.runner_images, calls) == ([], [])


@pytest.mark.parametrize(
    ("pdk", "expected"),
    [
        ("sg13g2", "use one of those variants as models.pdk"),
        ("sky130B", "unsupported PDK 'sky130B'"),
        ("sg13cmos5l-custom", "use one of those variants as models.pdk"),
    ],
)
def test_other_refused_pdks_get_no_cmos5l_remedy(
    tmp_path, monkeypatch, pointer, pdk, expected
):
    serve_pointer(monkeypatch, pointer)
    request = _batch_request(tmp_path, models={"pdk": pdk})
    with pytest.raises(SimError) as error:
        sb.resolve_batch_config(request, corner_count=3, timeout_s=30)
    message = str(error.value)
    assert expected in message
    assert "ihp-sg13cmos5l" not in message


# Issue #11336: a read that outlasts its 5 s budget on a loaded client host
# is retried once before the runner is reported unknown, and the budget is
# the request's to raise.


def test_a_slow_first_read_is_retried_and_still_matches(tmp_path, monkeypatch, pointer):
    runner, calls = _preflight(
        tmp_path, monkeypatch, json.dumps(pointer), pdk="gf180mcuD", timeouts=1
    )
    assert len(calls) == 2
    assert runner["status"] == "match"
    assert len(runner["images"]) == 1
    assert "status_reason" not in runner


def test_a_read_that_never_answers_stays_unknown_after_one_retry(
    tmp_path, monkeypatch, pointer
):
    runner, calls = _preflight(tmp_path, monkeypatch, json.dumps(pointer), timeouts=99)
    assert len(calls) == 2  # bounded: the first read and one retry
    assert (runner["status"], runner["images"]) == ("unknown", [])
    assert runner["status_reason"] == "timeout"


def test_the_pointer_read_budget_is_the_requests_and_defaults_to_five_seconds(
    tmp_path, monkeypatch, pointer
):
    budgets = []

    def get_object(argv, timeout):
        budgets.append(timeout)
        Path(argv[-1]).write_text(json.dumps(pointer))
        return subprocess.CompletedProcess(argv, 0)

    _pin_client_version(monkeypatch, "0.9.1")
    monkeypatch.setattr(
        sb.sim_batch_image, "read_batch_runner_pointer", read_batch_runner_pointer
    )
    monkeypatch.setattr(sb, "_run_subprocess", get_object)
    provision = _provision_script(tmp_path)
    provision.with_name("batch-fleet.env").write_text(
        'BATCH_JOB_BUCKET="test-job-bucket"\nBATCH_REGION="us-east-1"\n'
    )
    request = {"batch": {"provision_script_path": str(provision)}}
    sb.dry_run_runner_check(request, corner_count=1, timeout_s=30, runner_out={})
    request["batch"]["image_pointer_timeout_s"] = 20
    monkeypatch.setenv(sb.sim_batch_image.IMAGE_POINTER_TIMEOUT_ENV, "7")
    sb.dry_run_runner_check(request, corner_count=1, timeout_s=30, runner_out={})
    del request["batch"]["image_pointer_timeout_s"]
    sb.dry_run_runner_check(request, corner_count=1, timeout_s=30, runner_out={})
    # A blank request value reads as unset, like max_job_seconds, so the host's applies.
    request["batch"]["image_pointer_timeout_s"] = "  "
    sb.dry_run_runner_check(request, corner_count=1, timeout_s=30, runner_out={})
    assert budgets == [5.0, 20.0, 7.0, 7.0]


# Issue #9700: the pre-submit ``engine_version`` pin, read through the real
# ``eda-batch-image/1`` parser. Pass a corner count of three to preflight for
# an ``ihp-sg13g2`` request pinning ``"47"``.


def _pinned_request(tmp_path, pin="47", pdk="ihp-sg13g2"):
    request = _batch_request(tmp_path)
    request["engine_version"] = pin
    request["models"] = {"pdk": pdk}
    return request


def _dry_run(tmp_path, request):
    runner: dict = {}
    sb.dry_run_runner_check(request, corner_count=3, timeout_s=30, runner_out=runner)
    return runner


def test_pin_the_pointer_excludes_is_refused_once_before_any_submit(
    tmp_path, monkeypatch, pointer
):
    pointer["tools"]["ngspice"] = "ngspice-46"
    calls = serve_pointer(monkeypatch, pointer)
    with pytest.raises(SimError) as error:
        _dry_run(tmp_path, _pinned_request(tmp_path))
    assert error.value.code == "engine_version_unmet"
    message = str(error.value)
    assert "requires ngspice 47" in message and "running ngspice 46" in message
    assert "no instance was launched" in message
    assert pointer["ami_id"] not in message
    assert len(calls) == 1 and other_calls(calls) == []  # the pointer read alone


@pytest.mark.parametrize(
    ("ngspice", "pin"),
    [
        ("ngspice-47", "47"),  # the IHP artifact binary's own string
        ("42+ds-3build1", "42"),  # an apt-installed ngspice records dpkg's form
    ],
)
def test_pin_the_pointer_satisfies_is_not_refused(
    tmp_path, monkeypatch, pointer, ngspice, pin
):
    pointer["tools"]["ngspice"] = ngspice
    calls = serve_pointer(monkeypatch, pointer)
    runner = _dry_run(tmp_path, _pinned_request(tmp_path, pin))
    assert runner["status"] == "match"
    assert runner["images"][0]["ngspice_version"] == ngspice.removeprefix("ngspice-")
    assert other_calls(calls) == []


@pytest.mark.parametrize("ngspice", [None, "", "unknown", "future"])
def test_pin_a_pointer_with_no_readable_version_defers_to_the_runner(
    tmp_path, monkeypatch, pointer, ngspice
):
    """A record without a usable ``tools.ngspice`` is unknown, not a refusal."""
    if ngspice is None:
        del pointer["tools"]["ngspice"]
    else:
        pointer["tools"]["ngspice"] = ngspice
    serve_pointer(monkeypatch, pointer)
    runner = _dry_run(tmp_path, _pinned_request(tmp_path))
    assert runner["status"] == "match" and len(runner["images"]) == 1


@pytest.mark.parametrize(("payload", "code", "reason", "reads"), UNREADABLE_POINTERS)
def test_pin_an_unreadable_pointer_defers_to_the_runner(
    tmp_path, monkeypatch, payload, code, reason, reads
):
    calls = serve_pointer(monkeypatch, payload, code=code)
    runner = _dry_run(tmp_path, _pinned_request(tmp_path))
    assert (runner["status"], runner["images"]) == ("unknown", [])
    assert runner["status_reason"] == reason
    assert len(calls) == reads and other_calls(calls) == []


def test_pin_a_slow_first_read_still_refuses_the_excluded_engine(
    tmp_path, monkeypatch, pointer
):
    pointer["tools"]["ngspice"] = "ngspice-46"
    calls = serve_pointer(monkeypatch, pointer, timeouts=1)
    with pytest.raises(SimError) as error:
        _dry_run(tmp_path, _pinned_request(tmp_path))
    assert error.value.code == "engine_version_unmet"
    assert len(calls) == 2 and other_calls(calls) == []


def test_pin_on_the_separate_cmos5l_profile_defers_without_a_read(
    tmp_path, monkeypatch, pointer
):
    pointer["tools"]["ngspice"] = "ngspice-46"
    calls = serve_pointer(monkeypatch, pointer)
    runner = _dry_run(tmp_path, _pinned_request(tmp_path, pdk="ihp-sg13cmos5l"))
    assert (runner["status"], runner["images"], calls) == ("unknown", [], [])


@pytest.mark.parametrize("pin", ["47", "46"])
def test_a_skewed_client_is_refused_for_the_skew_not_the_engine(
    tmp_path, monkeypatch, pointer, pin
):
    """Three jobs sampled from the 46 shard failures on 2026-12-10 (#9649)
    used a 0.9.2 client and a klt 0.10.0 runner. Each exited 87 and its ngspice
    probe reported 47. The preflight checks version skew before the engine
    pin, so even a pin the image excludes is reported as the skew."""
    pointer["tools"].update(klt_build="0.10.0", klt="0.10.0", ngspice="ngspice-47")
    calls = serve_pointer(monkeypatch, pointer, client="0.9.2")
    with pytest.raises(SimError) as error:
        _dry_run(tmp_path, _pinned_request(tmp_path, pin))
    assert error.value.code == sb.BATCH_RUNNER_MISMATCH_CODE
    assert "klt 0.10.0" in str(error.value)
    assert len(calls) == 1 and other_calls(calls) == []
