"""Issue #11264: how a runner ``klt`` version reads for an `engine_version`
*minimum* pin (`">=N"` / `">=N.M"`), the diagnostic built from the published
images, and the report plumbing that carries it. The submission paths are in
``tests/test_sim_batch_prelaunch_submit.py``.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from klayout_tools import sim, sim_decks_pool
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_prelaunch as prelaunch
from klayout_tools.sim_batch_features import pop_remote_diagnostics
from klayout_tools.sim_batch_plan import prelaunch_diagnostics_field
from klayout_tools.sim_engine_version import validate_engine_version_pin
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_pin_settle import check_offhost_engine_version_pin
from test_sim_batch import (
    _batch_request,
    _image,
    _write_body,
    _write_request,
)
from test_sim_batch_image import pointer_record, serve_pointer

LACKS = prelaunch.BATCH_RUNNER_LACKS_ENGINE_MINIMUM_CODE
UNVERIFIED = prelaunch.BATCH_RUNNER_ENGINE_MINIMUM_UNVERIFIED_CODE
CLIENT = "0.10.14.dev668+gaa21c93a9041"
FEATURE = "batch_runner_request_feature_predated"


#: Read at import, before the fixture below replaces it.
SHIPPED_RELEASE = prelaunch.ENGINE_MINIMUM_RUNNER_RELEASE


@pytest.fixture(autouse=True)
def _pending_release(monkeypatch):
    """The fallback these cases cover: no release recorded as having the form."""
    monkeypatch.setattr(prelaunch, "ENGINE_MINIMUM_RUNNER_RELEASE", None)


@pytest.fixture(autouse=True)
def _no_host_fleet_config(monkeypatch):
    for name in (
        sb.MAX_JOB_SECONDS_ENV,
        sb.PROVISION_SCRIPT_ENV,
        sb.BUCKET_ENV,
        sim.BACKEND_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


def _entries(document: dict, *codes: str) -> list[dict]:
    return [d for d in document.get("diagnostics", []) if d["code"] in codes]


def _old(version: str | None = "0.10.13", **fields) -> dict:
    """A published image running klt ``version`` and a pin-satisfying ngspice."""
    return _image(klt_version=version, ngspice_version="47.2", **fields)


def _assessment(images: list[dict], reason: str | None = None) -> dict:
    return {"images": images, "reason": reason, "client_klt_version": CLIENT}


def _pinned(pin, pdk: str = "sky130A") -> dict:
    return {"engine_version": pin, "models": {"pdk": pdk}}


_find = prelaunch.engine_minimum_diagnostic


# --- reading one runner version --------------------------------------------- #


@pytest.mark.parametrize(
    ("version", "found"),
    [
        ("0.10.13", "predates"),
        ("0.9.2", "predates"),
        ("0.10.13+local", "predates"),
        ("0.10.14.dev668+gaa21c93a9041", "unknown"),
        ("0.10.14.dev0+unknown", "unknown"),
        (None, "unknown"),
        ("", "unknown"),
        ("not-a-version", "unknown"),
        ("unknown", "unknown"),
        # A numeric prefix is not an identity: the whole string has to parse.
        ("0.10.14-broken", "unknown"),
        ("0.10.13-broken", "unknown"),
        ("0.10.13+", "unknown"),
        ("0.10.13 (patched)", "unknown"),
        ("10", "unknown"),
        # Releases newer than the last one verified to lack the form.
        ("0.10.14", "unknown"),
        ("0.11.0", "unknown"),
        ("1.0", "unknown"),
    ],
)
def test_support_while_the_release_is_pending(version, found):
    """Releases through 0.10.13 predate the form; a later release is not
    known either way (a released client can ship with no boundary recorded),
    and a development build's version does not say whether it includes the
    merge."""
    assert prelaunch.minimum_runner_support(version) == found


@pytest.mark.parametrize(
    ("version", "found"),
    [
        ("0.10.13", "predates"),  # the same minor, an older patch
        ("0.10.14.dev130+g0123456789", "unknown"),
        ("0.10.14", "supported"),
        ("0.10.15", "supported"),
        ("0.11.0", "supported"),
        ("1.0", "supported"),
        ("0.9.99", "predates"),
        ("0.10", "predates"),
        ("0.7.1.dev307+gf44df5ad", "unknown"),
        ("0.10.14-broken", "unknown"),
    ],
)
def test_support_once_the_release_is_pinned(monkeypatch, version, found):
    monkeypatch.setattr(prelaunch, "ENGINE_MINIMUM_RUNNER_RELEASE", "0.10.14")
    assert prelaunch.minimum_runner_support(version) == found


# --- the warning and its diagnostic ----------------------------------------- #


@pytest.mark.parametrize("pin", [">=47", ">=47.1", " >=47 "])
def test_an_older_runner_is_named_with_the_boundary_and_the_remedy(capsys, pin):
    entry = _find(_pinned(pin), _assessment([_old()]))

    assert entry == {
        "code": LACKS,
        "severity": "warning",
        "message": entry["message"],
        "engine_version": pin.strip(),
        "first_supporting_release": None,
        "images": [
            {
                "pdk": "sky130A",
                "region": "us-east-1",
                "klt_version": "0.10.13",
                "support": "predates",
            }
        ],
        "runner_klt_version": "0.10.13",
        "client_klt_version": CLIENT,
        "source": "manifest",
    }
    err = capsys.readouterr().err
    assert err == ""  # finding it prints nothing
    held = prelaunch.HeldWarning(entry)
    held.announce()
    held.announce()  # once, however many jobs share it
    err = capsys.readouterr().err
    assert err.count("klt sim: warning:") == 1
    assert err.startswith(
        f"klt sim: warning: engine_version {pin.strip()} is a minimum"
    )
    for text in (
        "pdk sky130A, region us-east-1 running klt 0.10.13",
        "predates the minimum form",
        "klt releases through 0.10.13 lack it",
        "first supporting release was pending",
        "update the runner image",
        "rebuild it",
        "engine_version_unreported",
        "docs/cli/sim.md",
    ):
        assert text in err
    assert "ami-" not in err


def test_the_line_names_the_code_the_post_run_check_raises():
    """A runner without the form rejects the pin as an invalid request, so no
    version comes back and the rejection carries no pin ``runner_code``."""
    request = _pinned(">=47")
    units = [{"diagnostics": [{"code": "batch_job_failed", "message": "bad pin"}]}]
    with pytest.raises(SimError) as raised:
        check_offhost_engine_version_pin(
            validate_engine_version_pin(request), "batch", "ngspice", None, units
        )

    message = _find(request, _assessment([_old()]))["message"]

    assert f"fail closed with {raised.value.code}" in message


def test_a_pinned_release_names_the_boundary_in_both_directions(monkeypatch, capsys):
    monkeypatch.setattr(prelaunch, "ENGINE_MINIMUM_RUNNER_RELEASE", "0.10.14")
    entry = _find(_pinned(">=47"), _assessment([_old()]))
    assert entry["first_supporting_release"] == "0.10.14"
    err = entry["message"]
    assert "a runner klt understands it from 0.10.14" in err
    assert "update the runner image to klt 0.10.14 or later" in err
    assert "pending" not in err


@pytest.mark.parametrize("pin", ["47", "47.1", None])
def test_an_exact_pin_or_no_pin_gets_no_warning(capsys, pin):
    request = {} if pin is None else _pinned(pin)
    assert _find(request, _assessment([_old()])) is None
    assert capsys.readouterr().err == ""


def test_a_malformed_pin_is_not_this_modules_finding(capsys):
    assert _find(_pinned(">47"), _assessment([_old()])) is None
    assert capsys.readouterr().err == ""


def test_mixed_images_list_the_old_and_unknown_candidates_as_risks(monkeypatch, capsys):
    """Another candidate having the form does not clear the request: which
    image the fleet launches is not the client's to pick."""
    monkeypatch.setattr(prelaunch, "ENGINE_MINIMUM_RUNNER_RELEASE", "0.10.14")
    images = [
        _old("0.10.13"),
        _old("0.10.14", pdk="gf180mcu"),
        _old(None, pdk="gf180mcu", region="us-west-2"),
    ]
    entry = _find(_pinned(">=47"), _assessment(images))
    assert entry["code"] == LACKS
    assert entry["images"] == [
        {
            "pdk": "sky130A",
            "region": "us-east-1",
            "klt_version": "0.10.13",
            "support": "predates",
        },
        {
            "pdk": "gf180mcu",
            "region": "us-west-2",
            "klt_version": None,
            "support": "unknown",
        },
    ]
    assert entry["runner_klt_version"] == "0.10.13"
    err = entry["message"]
    assert "predate or may predate" in err
    assert "running klt <unknown> carries no readable klt version" not in err
    assert (
        "while pdk gf180mcu, region us-east-1 running klt 0.10.14 has it, but "
        "which image launches is the fleet's choice" in err
    )


def test_an_unknown_candidate_beside_a_current_one_is_still_a_risk(monkeypatch, capsys):
    monkeypatch.setattr(prelaunch, "ENGINE_MINIMUM_RUNNER_RELEASE", "0.10.14")
    images = [_old("0.10.14"), _old("0.10.14.dev9+gabc1234", pdk="gf180mcu")]
    entry = _find(_pinned(">=47"), _assessment(images))
    assert entry["code"] == UNVERIFIED
    assert entry["images"] == [
        {
            "pdk": "gf180mcu",
            "region": "us-east-1",
            "klt_version": "0.10.14.dev9+gabc1234",
            "support": "unknown",
        }
    ]
    assert entry["runner_klt_version"] == "0.10.14.dev9+gabc1234"
    err = entry["message"]
    assert "cannot be verified before launch" in err
    assert (
        "running klt 0.10.14.dev9+gabc1234 is a development build, whose version "
        "does not show whether it includes the form" in err
    )
    assert "update the runner image to klt 0.10.14 or later" in err


def test_a_fully_current_set_produces_no_warning(monkeypatch, capsys):
    monkeypatch.setattr(prelaunch, "ENGINE_MINIMUM_RUNNER_RELEASE", "0.10.14")
    images = [_old("0.10.14"), _old("0.11.0", pdk="gf180mcu")]
    assert _find(_pinned(">=47"), _assessment(images)) is None
    assert capsys.readouterr().err == ""


def test_an_unreadable_version_cannot_be_verified(capsys):
    entry = _find(_pinned(">=47"), _assessment([_old("not-a-version")]))
    assert entry["code"] == UNVERIFIED
    assert entry["images"][0]["support"] == "unknown"
    assert (
        "running klt not-a-version carries no readable klt version" in entry["message"]
    )


@pytest.mark.parametrize(
    ("reason", "text"),
    [
        ("timeout", "every attempt to read it timed out"),
        ("read_failed", "the read command failed"),
        ("invalid", "not a usable eda-batch-image/1 record"),
        (None, "publishes no runner klt identity for this request"),
    ],
)
def test_no_published_identity_cannot_be_verified(capsys, reason, text):
    entry = _find(_pinned(">=47"), _assessment([], reason))
    assert entry["code"] == UNVERIFIED
    assert entry["images"] == [] and entry["runner_klt_version"] is None
    err = entry["message"]
    assert (
        "the batch image pointer publishes no runner klt identity for this request"
        in err
    )
    assert text in err


def test_a_separate_image_profile_cannot_be_verified(capsys):
    request = _pinned(">=47", pdk="ihp-sg13cmos5l")
    entry = _find(request, _assessment([]))
    assert entry["code"] == UNVERIFIED and entry["images"] == []
    assert (
        "pdk ihp-sg13cmos5l runs on a separate image profile whose runner the "
        "batch pointer does not describe" in entry["message"]
    )


def test_a_release_newer_than_the_last_old_one_is_unverified_while_pending():
    """A released client that shipped with no boundary recorded must not call
    its own release too old."""
    entry = _find(_pinned(">=47"), _assessment([_old("0.10.14")]))
    assert entry["code"] == UNVERIFIED
    assert entry["images"][0]["support"] == "unknown"
    assert (
        "running klt 0.10.14 is a release newer than 0.10.13, and this client "
        "does not record which release first has the form" in entry["message"]
    )
    assert "predates" not in entry["message"]


@pytest.mark.parametrize("boundary", [None, "0.10.14"])
def test_an_unreadable_identity_from_the_pointer_cannot_be_verified(
    tmp_path, monkeypatch, capsys, boundary
):
    """``0.10.14-broken`` through the real ``eda-batch-image/1`` parser: its
    numeric prefix neither predates the form nor supports it."""
    monkeypatch.setattr(prelaunch, "ENGINE_MINIMUM_RUNNER_RELEASE", boundary)
    record = pointer_record()
    record["tools"].update(klt_build="0.10.14-broken", ngspice="ngspice-47.2")
    serve_pointer(monkeypatch, record, client="0.10.14")
    request = _batch_request(tmp_path, engine_version=">=47", models={"pdk": "sky130A"})
    _write_body(tmp_path)

    report = sim.run_sim(str(_write_request(tmp_path, request)), dry_run=True)

    [entry] = _entries(report, LACKS, UNVERIFIED)
    assert entry["code"] == UNVERIFIED
    assert entry["images"][0]["support"] == "unknown"
    assert "carries no readable klt version" in capsys.readouterr().err


# --- the report plumbing ----------------------------------------------------- #


def test_prelaunch_diagnostics_field_lists_feature_then_minimum():
    feature = {"code": FEATURE, "severity": "warning"}
    entry = {"code": LACKS, "severity": "warning"}
    config = sb.BatchConfig(
        provision_script="p",
        bucket="b",
        jobs_prefix="j",
        profile="p",
        region=None,
        poll_interval_s=0.0,
        poll_timeout_s=1.0,
    )
    assert prelaunch_diagnostics_field(config) == {}
    assert config.prelaunch_diagnostics() == ()
    config = replace(
        config, feature_diagnostic=feature, engine_minimum_diagnostic=entry
    )
    assert config.prelaunch_diagnostics() == (feature, entry)
    assert prelaunch_diagnostics_field(config) == {"diagnostics": [feature, entry]}


def test_pop_remote_diagnostics_lifts_the_minimum_entry_too():
    entry = {"code": LACKS}
    feature = {"code": FEATURE}
    remote = {
        "engine_minimum_diagnostic": entry,
        "fleet": [{"request_feature_diagnostic": feature}],
    }
    assert pop_remote_diagnostics(remote) == [feature, entry]
    assert remote == {"fleet": [{}]}


def test_hoist_batch_diagnostics_lifts_the_prelaunch_minimum():
    entry = {"code": LACKS, "severity": "warning"}
    report = {"environment": {"remote": {}}}
    sim_decks_pool.hoist_batch_diagnostics(report, prelaunch_minimum=entry)
    assert report["diagnostics"] == [entry]
    assert report["environment"]["remote"] == {}


def test_the_shipped_boundary_is_the_first_release_with_the_form(monkeypatch):
    """``v0.10.14`` is the first tag containing merge ``8370dd954``."""
    monkeypatch.setattr(prelaunch, "ENGINE_MINIMUM_RUNNER_RELEASE", SHIPPED_RELEASE)
    assert SHIPPED_RELEASE == "0.10.14"
    assert prelaunch.minimum_runner_support("0.10.13") == "predates"
    assert prelaunch.minimum_runner_support("0.10.14") == "supported"
    assert prelaunch.minimum_runner_support("0.10.15.dev1") == "unknown"
