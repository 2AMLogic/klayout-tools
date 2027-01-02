"""``image_profile: "simlong"`` cannot run SG13CMOS5L (issue #12105), and
neither can ``"simxlong"`` (issue #10889).

The fleet runs both profiles on the ``sim`` image, and naming one overrides the
PDK route to the ``cmos5l`` image, so the client refuses the pair itself.
"""

import subprocess

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_runner_version import RecoveryPreflight
from klayout_tools.sim_errors import SimError
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _write_body,
    _write_request,
)
from test_sim_batch_image import other_calls, pointer_record, serve_pointer

CMOS5L = ["ihp-sg13cmos5l", "sg13cmos5l"]
#: The opt-in profiles: both run on the ``sim`` image.
LONG_PROFILES = ["simlong", "simxlong"]


def request_for(tmp_path, pdk, profile="simlong"):
    request = _batch_request(tmp_path)
    # A regression that launches gives up at once instead of polling the fake.
    request["batch"]["poll_timeout_s"] = 0
    (tmp_path / "batch-fleet.env").write_text(
        "BATCH_MAX_JOB_SECONDS=3600\nBATCH_SIMLONG_MAX_JOB_SECONDS=7200\n"
        "BATCH_SIMXLONG_MAX_JOB_SECONDS=14400\n"
    )
    if pdk is None:
        del request["models"]
    else:
        request["models"] = {"pdk": pdk}
    if profile is not None:
        request["batch"]["image_profile"] = profile
    return request


def resolve(request, **kwargs):
    return sb.resolve_batch_config(request, corner_count=1, timeout_s=30, **kwargs)


def assert_refusal(error, pdk, profile="simlong"):
    assert error.code == "batch_image_profile_invalid"
    message = str(error)
    assert f"image_profile {profile!r} cannot run" in message
    assert f"{profile!r} runs on the 'sim' image" in message
    assert f"models.pdk {pdk!r}" in message
    # Changing only the PDK would be refused again: drop the profile too.
    assert "omit request.batch.image_profile or set it to 'sim'" in message
    assert ("set models.pdk to 'ihp-sg13cmos5l'" in message) == (pdk == "sg13cmos5l")


@pytest.mark.parametrize("profile", LONG_PROFILES)
@pytest.mark.parametrize("pdk", CMOS5L)
def test_a_run_is_refused_before_any_s3_call_or_launch(
    tmp_path, monkeypatch, pdk, profile
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    _write_body(tmp_path)
    path = _write_request(tmp_path, request_for(tmp_path, pdk, profile))
    with pytest.raises(SimError) as error:
        sim.run_sim(str(path))
    assert_refusal(error.value, pdk, profile)
    assert runner.calls == []


@pytest.mark.parametrize("pdk", CMOS5L)
@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ("AccessDenied", 254),  # a failed read
        (FileNotFoundError("aws"), 0),  # no way to read
        (subprocess.TimeoutExpired("aws", 5), 0),
        ("", 1),  # no pointer published
    ],
)
def test_the_refusal_does_not_depend_on_the_pointer(
    tmp_path, monkeypatch, pdk, payload, code
):
    calls = serve_pointer(monkeypatch, payload, code=code)
    with pytest.raises(SimError) as error:
        resolve(request_for(tmp_path, pdk))
    assert_refusal(error.value, pdk)
    assert calls == []


def test_the_family_name_with_a_readable_pointer_gets_no_refused_advice(
    tmp_path, monkeypatch
):
    calls = serve_pointer(monkeypatch, pointer_record())
    request = request_for(tmp_path, "sg13cmos5l")
    with pytest.raises(SimError) as error:
        resolve(request)
    assert_refusal(error.value, "sg13cmos5l")
    assert calls == []
    # Following the whole remedy is accepted.
    del request["batch"]["image_profile"]
    request["models"]["pdk"] = "ihp-sg13cmos5l"
    resolve(request)
    assert other_calls(calls) == []


@pytest.mark.parametrize("profile", LONG_PROFILES)
@pytest.mark.parametrize("has_fleet", [True, False])
def test_a_dry_run_is_refused_with_or_without_a_fleet_config(
    tmp_path, monkeypatch, has_fleet, profile
):
    monkeypatch.delenv(sb.PROVISION_SCRIPT_ENV, raising=False)
    request = request_for(tmp_path, "ihp-sg13cmos5l", profile)
    if not has_fleet:
        del request["batch"]["provision_script_path"]
    with pytest.raises(SimError) as error:
        sb.dry_run_runner_check(request, corner_count=1, timeout_s=30)
    assert_refusal(error.value, "ihp-sg13cmos5l", profile)


@pytest.mark.parametrize("profile", [None, "sim"])
def test_cmos5l_is_accepted_on_the_default_and_sim_profiles(tmp_path, profile):
    config = resolve(request_for(tmp_path, "ihp-sg13cmos5l", profile))
    assert config.image_profile == "sim"


@pytest.mark.parametrize("pdk", ["sky130A", "ihp-sg13g2", "sg13g2", None])
def test_simlong_is_unchanged_for_what_the_sim_image_carries(tmp_path, pdk):
    config = resolve(request_for(tmp_path, pdk))
    assert (config.image_profile, config.max_job_seconds) == ("simlong", 7200)


@pytest.mark.parametrize("pdk", ["sky130A", "ihp-sg13g2", "sg13g2", None])
def test_simxlong_runs_what_the_sim_image_carries(tmp_path, pdk):
    config = resolve(request_for(tmp_path, pdk, "simxlong"))
    assert (config.image_profile, config.max_job_seconds) == ("simxlong", 14400)


@pytest.mark.parametrize("profile", LONG_PROFILES)
def test_a_job_already_submitted_stays_collectable(tmp_path, profile):
    config = resolve(
        request_for(tmp_path, "ihp-sg13cmos5l", profile),
        check_runner=False,
        check_budget_ceiling=False,
    )
    assert config.image_profile == profile


@pytest.mark.parametrize("profile", LONG_PROFILES)
def test_a_shard_map_attach_does_not_launch_the_unstarted_shard(tmp_path, profile):
    request = request_for(tmp_path, "ihp-sg13cmos5l", profile)
    config = resolve(request, check_runner=False, check_budget_ceiling=False)
    recovery = RecoveryPreflight(request, config)
    with pytest.raises(SimError) as error:
        recovery.admit(lambda: None)
    assert_refusal(error.value, "ihp-sg13cmos5l", profile)
    assert "no recovery instance was launched" in str(error.value)
    assert recovery.refusal is not None
