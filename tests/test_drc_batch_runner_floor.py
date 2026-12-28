"""Runner-version floors of ``klt drc --backend batch`` request fields (issue
#11421).

The runner executes ``request.json`` with its own ``klt``. A field whose
meaning the client's klt introduced in a later patch release -- the first is
the sky130A ``--deck-var feol=true`` opt-in, klt 0.10.1 (issue #9294) -- can
be read another way on an older runner within the same major.minor, which is
all the runner-version gate compares. These tests cover the two refusals:
at submit, against the published runner image (``submit_refusal``, driven
through ``klt drc --backend batch``), and in the job command, as real
``bash`` against the stub ``klt`` of ``test_drc_batch_deck_preflight``. No
fleet.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import _drc_batch_runner_floor as floor
from klayout_tools import drc_batch as db
from test_drc_batch import _argv, _run, fake, repo  # noqa: F401 (fixtures)

CLIENT_VERSION = "0.10.14"
FEOL = {"pdk": "sky130A", "engine": "klayout", "deck_vars": {"feol": "true"}}
IMAGE = {
    "pdk": "sky130A",
    "region": "us-east-1",
    "klt_version": "0.10.0",
    "klt_ref": None,
}
FLOOR = floor.Floor(
    what="--deck-var feol=true",
    since="0.10.1",
    variant="sky130A",
    sibling="sky130A_mr.drc",
)


def _cmd(tmp_path: Path, request: dict, **kw) -> str:
    spec = db.build_job_spec(
        tarball_path=str(tmp_path / db.BATCH_TREE_FILENAME),
        pdk="sky130A",
        timeout_s=60,
        client_version=CLIENT_VERSION,
        request=request,
        **kw,
    )
    return spec.cmd


def _execute(tmp_path: Path, request: dict, version: str, **kw):
    from test_drc_batch_deck_preflight import _execute as run_job

    return run_job(tmp_path, _cmd(tmp_path, request, **kw), STUB_KLT_VERSION=version)


# --------------------------------------------------------------------------- #
# Which requests carry a floor
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("engine", ["klayout", "both"])
def test_the_opt_in_is_the_first_floored_field(engine) -> None:
    assert floor.request_floors({**FEOL, "engine": engine}) == [FLOOR]


@pytest.mark.parametrize(
    "body",
    [
        {**FEOL, "deck_vars": {}},
        {**FEOL, "deck_vars": {"feol": "0"}},
        {**FEOL, "deck_vars": {"feol": "false"}},
        {**FEOL, "deck_vars": {"feol": "FaLsE"}},
        {**FEOL, "pdk": "sky130B"},
        {**FEOL, "deck_file": "decks/x.drc"},
        {**FEOL, "engine": "curated"},
        {**FEOL, "engine": None},
        {"pdk": "sky130A", "deck_vars": {"feol": "true"}},
        {"pdk": "sky130A", "engine": "klayout"},
        {**FEOL, "deck_vars": "feol=true"},
        {},
    ],
)
def test_no_opt_in_no_floor(body) -> None:
    assert floor.request_floors(body) == []
    assert floor.submit_refusal(body, [IMAGE]) is None
    assert floor.preflight_script(body) == ""
    assert _cmd(Path("/nonexistent"), body) == _cmd(Path("/nonexistent"), {})


# --------------------------------------------------------------------------- #
# Submit: the published runner image
# --------------------------------------------------------------------------- #


def test_submit_refusal_names_field_versions_and_image() -> None:
    why = floor.submit_refusal(FEOL, [IMAGE])
    for part in (
        "--deck-var feol=true",
        "sky130A_mr.drc",
        "klt 0.10.1 or newer",
        "pdk sky130A, region us-east-1 running klt 0.10.0",
        "the request was not submitted and no instance was launched",
    ):
        assert part in why


@pytest.mark.parametrize(
    "version", ["0.10.1", "0.10.14.dev3+gabc1234", "0.11.0", "1.0"]
)
def test_a_capable_published_runner_goes_on(version) -> None:
    assert floor.submit_refusal(FEOL, [{**IMAGE, "klt_version": version}]) is None


@pytest.mark.parametrize("version", [None, "", "klt-dev", "unknown"])
def test_an_unreadable_published_version_defers_to_the_runner(version) -> None:
    assert floor.submit_refusal(FEOL, [{**IMAGE, "klt_version": version}]) is None


def test_no_published_image_defers_to_the_runner() -> None:
    assert floor.submit_refusal(FEOL, []) is None
    assert floor.submit_refusal(FEOL, None) is None


def test_one_capable_image_among_several_defers() -> None:
    images = [IMAGE, {**IMAGE, "klt_version": "0.10.1"}]
    assert floor.submit_refusal(FEOL, images) is None


def test_batch_submit_refuses_before_any_s3_write(
    repo,  # noqa: F811 (shared fixture)
    fake,  # noqa: F811
    capsys,
    monkeypatch,
) -> None:
    real = db._batch_common.resolve_batch_config

    def published(*args, **kwargs):
        return dataclasses.replace(real(*args, **kwargs), runner_images=[IMAGE])

    monkeypatch.setattr(db._batch_common, "resolve_batch_config", published)
    rc, error = _run(
        capsys,
        _argv(
            repo / "layout" / "reference.gds",
            "--engine",
            "klayout",
            "--deck-var",
            "feol=true",
            "--backend",
            "batch",
            "--format",
            "json",
        ),
    )
    assert rc == 1
    assert fake.calls == []
    assert error["error"]["code"] == "batch_runner_feature_unsupported"
    for part in (
        "refused before submission",
        "--deck-var feol=true",
        "klt 0.10.1 or newer",
        "klt 0.10.0",
        "no local fallback",
    ):
        assert part in error["error"]["message"]


def test_batch_submit_goes_on_when_the_published_runner_can_run_it(
    repo,  # noqa: F811 (shared fixture)
    fake,  # noqa: F811
    capsys,
    monkeypatch,
) -> None:
    real = db._batch_common.resolve_batch_config
    capable = {**IMAGE, "klt_version": "0.10.1"}

    def published(*args, **kwargs):
        return dataclasses.replace(real(*args, **kwargs), runner_images=[capable])

    monkeypatch.setattr(db._batch_common, "resolve_batch_config", published)
    fake.failures["launch"] = fake_completed(returncode=75, stderr="no capacity")
    rc, error = _run(
        capsys,
        _argv(
            repo / "layout" / "reference.gds",
            "--engine",
            "klayout",
            "--deck-var",
            "feol=true",
            "--backend",
            "batch",
            "--format",
            "json",
        ),
    )
    assert rc == 1
    assert error["error"]["code"] == "batch_no_capacity"
    assert "--print-deck-hash" not in fake.job_json["cmd"]
    assert "klt 0.10.1 or newer" in fake.job_json["cmd"]
    assert fake.runner_requests == []


# --------------------------------------------------------------------------- #
# The job command, as the runner's bash runs it
# --------------------------------------------------------------------------- #


def test_old_runner_is_refused_before_klt_drc(tmp_path) -> None:
    rc, outputs, calls = _execute(tmp_path, FEOL, "0.10.0")
    assert rc == 1
    assert calls == []
    assert (outputs / "runner_identity.json").exists()
    envelope = json.loads((outputs / "report.json").read_text(encoding="utf-8"))
    assert envelope["error"]["command"] == "drc"
    assert envelope["error"]["code"] == "batch_runner_feature_unsupported"
    message = envelope["error"]["message"]
    for part in (
        "--deck-var feol=true",
        "sky130A_mr.drc",
        "klt 0.10.0",
        "klt 0.10.1 or newer",
        "DRC was not run",
    ):
        assert part in message


@pytest.mark.parametrize("version", ["0.10.0", ""])
def test_refusal_report_preserves_deck_var_text(tmp_path, version) -> None:
    value = 'section "A"\n' + r"layers\@RUNNER@"
    request = {**FEOL, "deck_vars": {"feol": value}}
    rc, outputs, calls = _execute(tmp_path, request, version, version_check="warn")
    assert (rc, calls) == (1, [])
    error = json.loads((outputs / "report.json").read_text(encoding="utf-8"))["error"]
    assert error["code"] == "batch_runner_feature_unsupported"
    assert f"--deck-var feol={value} selects" in error["message"]


@pytest.mark.parametrize(
    ("version", "supported"),
    [
        ("0.10.1.dev212+gabc", False),
        ("0.10.1rc1", False),
        ("0.10.1+local.dev2", True),
        ("0.10.1.post1.dev2", True),
        ("0.10.2.dev1", True),
    ],
)
def test_submit_and_runner_agree_at_the_release_floor(
    tmp_path, version, supported
) -> None:
    why = floor.submit_refusal(FEOL, [{**IMAGE, "klt_version": version}])
    rc, outputs, calls = _execute(tmp_path, FEOL, version)
    if supported:
        assert why is None
        assert (rc, calls) == (0, ["drc"])
    else:
        assert version in why
        assert (rc, calls) == (1, [])
        error = json.loads((outputs / "report.json").read_text())["error"]
        assert error["code"] == "batch_runner_feature_unsupported"
        assert f"klt {version}" in error["message"]


@pytest.mark.parametrize("version", ["0.10.1", "0.10.2", "0.10.14.dev3+gabc1234"])
def test_capable_runner_runs_as_before(tmp_path, version) -> None:
    rc, outputs, calls = _execute(tmp_path, FEOL, version)
    assert rc == 0
    assert calls == ["drc"]
    assert json.loads((outputs / "report.json").read_text(encoding="utf-8")) == {
        "status": "clean"
    }


def test_floor_holds_with_an_unreadable_runner_version(tmp_path) -> None:
    """Under ``enforce`` the version preflight refuses an unreadable runner
    first (exit 87); under ``warn`` the floor gate is what refuses it."""
    enforce, warn = tmp_path / "enforce", tmp_path / "warn"
    for path in (enforce, warn):
        path.mkdir()
    rc, _, calls = _execute(enforce, FEOL, "")
    assert (rc, calls) == (87, [])
    rc, outputs, calls = _execute(warn, FEOL, "", version_check="warn")
    assert (rc, calls) == (1, [])
    message = json.loads((outputs / "report.json").read_text(encoding="utf-8"))[
        "error"
    ]["message"]
    assert "could not be established" in message
    assert "klt 0.10.1 or newer" in message


def test_both_engine_gets_the_same_gate(tmp_path) -> None:
    cmd = _cmd(tmp_path, {**FEOL, "engine": "both"})
    assert cmd != _cmd(tmp_path, {})
    assert "klt 0.10.1 or newer" in cmd
