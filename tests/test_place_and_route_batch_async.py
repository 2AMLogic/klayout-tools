"""Tests for `klt place-and-route --submit-only` / `--attach` / `--job-status`
(issue #9761, `src/klayout_tools/place_and_route_batch_async.py`).

Reuses `test_place_and_route_batch`'s fake transport: `aws` and the launch
script are replaced, and OpenROAD on this host fails the test. The fake plays
the fleet, so state that must survive between the submitting and the
collecting session lives in it and in the manifest file, nothing else.
"""

# ruff: noqa: F401, F811  (fixtures are imported from the sibling test modules)

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import place_and_route_batch as par_batch
from klayout_tools import place_and_route_batch_async as par_async
from klayout_tools.cli import main
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_batch_async import run_place_and_route_async
from test_place_and_route_batch import _FakeRunner, _status, fake
from test_place_and_route_batch_capacity_wait import fleet
from test_place_and_route_batch_single import _single
from test_place_and_route_corners import CORNERS

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

UNSUPPORTED = par_async.ASYNC_UNSUPPORTED_CODE


def _submit(request_path: str, **kwargs: Any) -> dict[str, Any]:
    return run_place_and_route_async(
        request_path, backend="batch", submit_only=True, **kwargs
    )


def _attach(request_path: str, manifest: str, **kwargs: Any) -> dict[str, Any]:
    return run_place_and_route_async(
        request_path, backend="batch", attach=manifest, **kwargs
    )


def _stage_root(request_path: str) -> Path:
    return Path(request_path).parent / ".klt" / "place-and-route"


def _reads_of_the_job(fake: _FakeRunner) -> list[str]:
    """What the fleet was asked to download: a job's status or its outputs."""
    sources = [argv[argv.index("cp") + 1] for argv in fake.calls if "cp" in argv]
    return [s for s in sources if s.endswith(("/status.json", "/outputs/"))]


def _edit_request(request_path: str, **changes: Any) -> None:
    path = Path(request_path)
    request = json.loads(path.read_text(encoding="utf-8"))
    request.update(changes)
    path.write_text(json.dumps(request), encoding="utf-8")


def _error(capsys) -> dict[str, Any]:
    return json.loads(capsys.readouterr().err)["error"]


# --------------------------------------------------------------------------- #
# --submit-only
# --------------------------------------------------------------------------- #


def test_submit_only_launches_one_job_and_returns_without_polling(fake):
    request_path = _single(fake)

    payload = _submit(request_path)

    assert len(fake.launched) == 1
    assert payload["status"] == "submitted"
    assert payload["job_id"] == fake.launched[0]
    assert payload["schema_version"] == par_async.ASYNC_SCHEMA_VERSION
    assert payload["bucket"] and payload["region"] and payload["launched_at"]
    # No poll, no collection, nothing installed next to the request.
    assert _reads_of_the_job(fake) == []
    assert not (_stage_root(request_path) / "gcd_floorplan.odb").exists()
    # The whole flow ships as one job, exactly as a blocking run's.
    unit = json.loads(fake.upload(fake.launched[0], "request.json").read_text())
    assert unit["pdk"]["corner"] == CORNERS[0]
    assert "backend" not in unit


def test_submit_only_writes_a_manifest_naming_the_job(fake):
    request_path = _single(fake)

    payload = _submit(request_path)

    manifest_path = _stage_root(request_path) / par_async.MANIFEST_NAME
    assert payload["manifest_path"] == str(manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["job_id"] == payload["job_id"]
    assert manifest["request_sha256"] == payload["request_sha256"]
    assert manifest["request"] == "request.json"
    assert manifest["bucket"] == payload["bucket"]
    assert not list(_stage_root(request_path).glob("*.tmp.*"))


def test_submit_only_takes_a_one_element_rebuild_list(fake):
    request_path = _single(fake, pdk={"rebuild_corners": [CORNERS[1]]})

    payload = _submit(request_path)

    unit = json.loads(fake.upload(payload["job_id"], "request.json").read_text())
    assert unit["pdk"] == {"cell_library": "sky130_fd_sc_hd", "corner": CORNERS[1]}


def test_submit_only_waits_out_a_capacity_refusal(fake, fleet):
    transport = fleet(refusals=2)
    request_path = _single(fake)

    payload = _submit(request_path, capacity_wait_s=600)

    assert transport.attempts == 3
    assert payload["job_id"] == fake.launched[0]
    assert fleet.budgets == [600.0]


def test_submit_only_without_a_wait_fails_with_the_capacity_code(fake, fleet):
    fleet(refusals=1)
    request_path = _single(fake)

    with pytest.raises(PlaceAndRouteError) as excinfo:
        _submit(request_path)

    assert excinfo.value.code == "batch_no_capacity"
    assert not (_stage_root(request_path) / par_async.MANIFEST_NAME).exists()


def test_a_manifest_that_cannot_be_written_is_an_error_naming_the_job(fake):
    request_path = _single(fake)
    (_stage_root(request_path) / par_async.MANIFEST_NAME).mkdir(parents=True)

    with pytest.raises(PlaceAndRouteError) as excinfo:
        _submit(request_path)

    assert excinfo.value.code == par_async.MANIFEST_WRITE_FAILED_CODE
    assert fake.launched[0] in str(excinfo.value)
    assert f"--job-status {fake.launched[0]}" in str(excinfo.value)


# --------------------------------------------------------------------------- #
# --attach
# --------------------------------------------------------------------------- #


def test_attach_returns_the_report_a_blocking_run_would(fake):
    request_path = _single(fake)
    blocking = run_place_and_route(request_path, backend="batch")
    shutil.rmtree(_stage_root(request_path).parent)
    manifest = _submit(request_path)["manifest_path"]
    assert not (_stage_root(request_path) / "gcd_floorplan.odb").exists()

    attached = _attach(request_path, manifest)

    assert len(fake.launched) == 2  # the blocking run's job and the submit's
    assert attached["environment"]["remote"]["job_id"] == fake.launched[1]
    assert attached["environment"]["backend"] == "batch"
    stage_root = _stage_root(request_path)
    assert (stage_root / "gcd_floorplan.odb").read_text() == f"odb for {CORNERS[0]}"
    assert attached["odb_path"] == str(stage_root / "gcd_floorplan.odb")
    for report in (blocking, attached):
        report["environment"].pop("remote")
    assert attached == blocking


@pytest.mark.parametrize("collect_later", [False, True])
@pytest.mark.parametrize(
    ("target", "nominal", "inventory", "accepted"),
    [
        ("place", CORNERS[0], {}, False),
        ("place", CORNERS[0], {"corners": [CORNERS[0]]}, False),
        ("place", CORNERS[0], {"corners": list(reversed(CORNERS))}, False),
        ("place", CORNERS[0], {"corners": CORNERS}, True),
        ("place", None, {"corners": list(reversed(CORNERS))}, True),
        ("floorplan", CORNERS[0], {"corners": None}, True),
        ("floorplan", CORNERS[0], {}, False),
    ],
)
def test_batch_collect_confirms_the_requested_repair_corners(
    fake, collect_later, target, nominal, inventory, accepted
):
    pdk = {"repair_corners": CORNERS}
    if nominal is not None:
        pdk["corner"] = nominal
    request_path = _single(
        fake,
        pdk=pdk,
        target_stage=target,
        constraints={"clock_port": "clk", "clock_period_ns": 2},
    )
    run_corner = nominal or fake.nominal_corner
    outputs = fake.default_outputs(run_corner)
    report = json.loads(outputs["report.json"])
    report["stage_reached"] = target
    report["provenance"]["deck"]["name"] = f"sky130_fd_sc_hd__{run_corner}"
    report["timing_repair"] = inventory
    if target != "floorplan":
        report["provenance"]["repair_decks"] = {
            name: fake.deck_hash[name] for name in CORNERS if name != run_corner
        }
    outputs["report.json"] = json.dumps(report)
    fake.outputs[run_corner] = outputs

    def collect():
        if collect_later:
            manifest = _submit(request_path)["manifest_path"]
            return _attach(request_path, manifest)
        return run_place_and_route(request_path, backend="batch")

    stage_dir = _stage_root(request_path)
    if accepted:
        assert collect()["timing_repair"] == inventory
        assert (stage_dir / "gcd_floorplan.odb").is_file()
    else:
        with pytest.raises(PlaceAndRouteError, match="did not confirm") as excinfo:
            collect()
        assert excinfo.value.code == "batch_deck_mismatch"
        assert not (stage_dir / "gcd_floorplan.odb").exists()
    assert len(fake.launched) == 1
    unit = json.loads(fake.upload(fake.launched[0], "request.json").read_text())
    assert unit["pdk"]["repair_corners"] == CORNERS


def test_attach_needs_nothing_but_the_manifest_and_the_request(fake):
    """A new session: no shared objects, only files on disk."""
    request_path = _single(fake)
    manifest = _submit(request_path)["manifest_path"]
    launched = list(fake.launched)

    assert _reads_of_the_job(fake) == []
    report = _attach(request_path, str(Path(manifest)))

    assert report["status"] == "ok"
    assert _reads_of_the_job(fake)  # attach is what polls and collects
    assert fake.launched == launched  # collecting launches nothing
    assert (_stage_root(request_path) / par_async.MANIFEST_NAME).is_file()


def test_attach_treats_a_legacy_manifest_as_heavy(fake):
    request_path = _single(fake)
    manifest = Path(_submit(request_path)["manifest_path"])
    document = json.loads(manifest.read_text())
    del document["image_profile"], document["job_timeout_s"]
    manifest.write_text(json.dumps(document))

    report = _attach(request_path, str(manifest))

    assert report["environment"]["remote"]["image_profile"] == "heavy"


def test_attach_refuses_a_profile_that_differs_from_the_submitted_job(fake, tmp_path):
    (tmp_path / "batch-fleet.env").write_text("BATCH_HEAVYLONG_MAX_JOB_SECONDS=28800\n")
    request_path = _single(fake)
    manifest = _submit(request_path)["manifest_path"]
    _edit_request(request_path, batch={"image_profile": "heavylong"})

    with pytest.raises(PlaceAndRouteError, match="image_profile") as exc:
        _attach(request_path, manifest)

    assert exc.value.code == par_async.MANIFEST_MISMATCH_CODE
    assert len(fake.launched) == 1


@pytest.mark.parametrize(
    ("field", "value"), [("image_profile", "sim"), ("job_timeout_s", -1)]
)
def test_attach_rejects_an_invalid_saved_profile_or_timeout(fake, field, value):
    request_path = _single(fake)
    manifest = Path(_submit(request_path)["manifest_path"])
    document = json.loads(manifest.read_text())
    document[field] = value
    manifest.write_text(json.dumps(document))
    fake.calls.clear()

    with pytest.raises(PlaceAndRouteError, match=field) as exc:
        _attach(request_path, str(manifest))

    assert exc.value.code == par_async.MANIFEST_INVALID_CODE
    assert fake.calls == []


def test_attach_to_a_job_still_running_times_out_without_collecting(fake):
    request_path = _single(fake)
    manifest = _submit(request_path)["manifest_path"]
    fake.status[CORNERS[0]] = _status("running")
    _edit_request(request_path, batch={"poll_interval_s": 0, "poll_timeout_s": 0.05})

    with pytest.raises(PlaceAndRouteError) as excinfo:
        _attach(request_path, manifest)

    assert excinfo.value.code == "batch_poll_timeout"
    assert "may still finish on the fleet" in str(excinfo.value)
    assert Path(manifest).is_file()  # still there for the next attach
    assert len(fake.launched) == 1


def test_attach_to_a_failed_job_is_an_error_without_local_fallback(fake):
    request_path = _single(fake)
    manifest = _submit(request_path)["manifest_path"]
    fake.status[CORNERS[0]] = _status("failed", exit_code="1", detail="boom")

    with pytest.raises(PlaceAndRouteError) as excinfo:
        _attach(request_path, manifest)

    assert fake.launched[0] in str(excinfo.value)
    assert "no local fallback" in str(excinfo.value)
    assert excinfo.value.code is not None


def test_attach_fails_a_deck_that_differs_from_this_hosts(fake):
    request_path = _single(fake)
    manifest = _submit(request_path)["manifest_path"]
    fake.deck_hash[CORNERS[0]] = "sha256:not-this-hosts-deck"

    with pytest.raises(PlaceAndRouteError) as excinfo:
        _attach(request_path, manifest)

    assert excinfo.value.code == "batch_deck_mismatch"


def test_attach_refuses_a_request_the_job_was_not_submitted_from(fake):
    request_path = _single(fake)
    manifest = _submit(request_path)["manifest_path"]
    calls = len(fake.calls)
    _edit_request(request_path, seed=7)

    with pytest.raises(PlaceAndRouteError) as excinfo:
        _attach(request_path, manifest)

    assert excinfo.value.code == par_async.MANIFEST_MISMATCH_CODE
    assert fake.launched[0] in str(excinfo.value)
    assert len(fake.calls) == calls  # refused before reading anything


def test_attach_accepts_a_request_that_differs_only_in_how_it_is_submitted(fake):
    request_path = _single(fake)
    manifest = _submit(request_path)["manifest_path"]
    _edit_request(
        request_path, batch={"poll_interval_s": 0, "job_timeout_s": 7200}, threads=2
    )

    report = _attach(request_path, manifest)

    assert report["status"] == "ok"


def test_attach_refuses_a_manifest_from_another_fleet_config(fake):
    request_path = _single(fake)
    manifest = Path(_submit(request_path)["manifest_path"])
    document = json.loads(manifest.read_text(encoding="utf-8"))
    document["bucket"] = "some-other-bucket"
    manifest.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(PlaceAndRouteError) as excinfo:
        _attach(request_path, str(manifest))

    assert excinfo.value.code == par_async.MANIFEST_MISMATCH_CODE
    assert "some-other-bucket" in str(excinfo.value)


@pytest.mark.parametrize(
    ("content", "why"),
    [
        (None, "cannot be read"),
        ("not json", "is not JSON"),
        ("[]", "is not a JSON object"),
        ('{"schema_version": 99}', "schema_version 99"),
        ('{"schema_version": 1}', "has no `job_id`"),
        (
            '{"schema_version": 1, "job_id": "../x", "bucket": "b", "region": "r", '
            '"jobs_prefix": "p", "request_sha256": "s"}',
            "invalid job id",
        ),
    ],
)
def test_attach_refuses_an_unusable_manifest(fake, tmp_path, content, why):
    request_path = _single(fake)
    manifest = tmp_path / "manifest.json"
    if content is not None:
        manifest.write_text(content, encoding="utf-8")

    with pytest.raises(PlaceAndRouteError, match=why) as excinfo:
        _attach(request_path, str(manifest))

    assert excinfo.value.code == par_async.MANIFEST_INVALID_CODE
    assert fake.calls == []


# --------------------------------------------------------------------------- #
# Refusals: before anything is uploaded
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("flag", ["submit_only", "attach"])
def test_a_multi_corner_request_is_refused(fake, flag):
    """The fixture's own request names several `pdk.rebuild_corners`."""
    kwargs: dict[str, Any] = (
        {"submit_only": True} if flag == "submit_only" else {"attach": "m.json"}
    )

    with pytest.raises(PlaceAndRouteError, match="single unit only") as excinfo:
        run_place_and_route_async(fake.request_path, backend="batch", **kwargs)

    assert excinfo.value.code == UNSUPPORTED
    assert fake.calls == []


@pytest.mark.parametrize("flag", ["submit_only", "attach"])
def test_resume_is_refused(fake, flag):
    request_path = _single(fake)
    kwargs: dict[str, Any] = (
        {"submit_only": True} if flag == "submit_only" else {"attach": "m.json"}
    )

    with pytest.raises(PlaceAndRouteError, match="--resume") as excinfo:
        run_place_and_route_async(request_path, backend="batch", resume=True, **kwargs)

    assert excinfo.value.code == UNSUPPORTED
    assert fake.calls == []


def test_resume_with_a_multi_corner_request_is_refused_with_the_async_code(fake):
    """The verb's older resume-vs-rebuild_corners error carries no code."""
    with pytest.raises(PlaceAndRouteError) as excinfo:
        run_place_and_route_async(
            fake.request_path, backend="batch", resume=True, submit_only=True
        )

    assert excinfo.value.code == UNSUPPORTED


def test_an_explicit_local_backend_is_refused(fake):
    request_path = _single(fake)

    with pytest.raises(PlaceAndRouteError, match="requires the batch backend") as exc:
        run_place_and_route_async(request_path, backend="local", submit_only=True)

    assert exc.value.code == UNSUPPORTED
    assert fake.calls == []


def test_a_host_default_batch_never_runs_a_single_unit_locally(fake, monkeypatch):
    """`--submit-only` must refuse, not fall through to a blocking local run."""
    monkeypatch.setenv(par_batch.BACKEND_ENV, "batch")
    request_path = _single(fake)

    with pytest.raises(PlaceAndRouteError, match="requires the batch backend") as exc:
        run_place_and_route_async(request_path, submit_only=True)

    assert exc.value.code == UNSUPPORTED
    assert "host-default" in str(exc.value)
    assert fake.calls == []


def test_submit_only_and_attach_are_mutually_exclusive(fake):
    request_path = _single(fake)

    with pytest.raises(PlaceAndRouteError, match="mutually exclusive") as excinfo:
        run_place_and_route_async(
            request_path, backend="batch", submit_only=True, attach="m.json"
        )

    assert excinfo.value.code == UNSUPPORTED
    assert fake.calls == []


def test_outputs_dir_is_refused(fake, tmp_path):
    request_path = _single(fake, outputs={"dir": str(tmp_path / "out")})

    with pytest.raises(PlaceAndRouteError, match="outputs.dir") as excinfo:
        _submit(request_path)

    assert excinfo.value.code == UNSUPPORTED
    assert fake.calls == []


def test_attach_refuses_a_capacity_wait(fake):
    request_path = _single(fake)

    with pytest.raises(PlaceAndRouteError, match="launches nothing") as excinfo:
        _attach(request_path, "m.json", capacity_wait_s=600)

    assert excinfo.value.code == UNSUPPORTED
    assert fake.calls == []
