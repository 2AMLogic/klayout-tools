"""``klt place-and-route --resume`` past a killed ``post_route_spef`` pass
(issue #11401): the pass's request keys are outside the stage input hash, so
dropping the pass reuses every stage, and the records survive restoring it.
Reuses ``test_place_and_route_resume``'s stubbed OpenROAD environment.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.place_and_route_macro_view_fakes import _stub_view_writers
from klayout_tools import place_and_route, place_and_route_sta
from klayout_tools import place_and_route_resume as resume
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route import (
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
)
from test_place_and_route_resume import STAGES, _env, _record_stage_runs, _strip
from test_sdf_time_unit import _write_fixture_sdf_after

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: The keys only the ``post_route_spef`` pass consumes (issue #11401): the
#: ones a caller drops to resume past a killed pass.
SPEF_PASS_KEYS = ("post_route_spef", "post_route_sdf", "post_route_sdf_time_unit")

SPEF_PASS_REQUESTS = {
    "spef": {"post_route_spef": True},
    "sdf": {"post_route_spef": True, "post_route_sdf": True},
    "sdf_unit": {
        "post_route_spef": True,
        "post_route_sdf": True,
        "post_route_sdf_time_unit": "1ns",
    },
}

#: The exclusion set before issue #11401, when the pass's keys were hashed.
_EXCLUDE_BEFORE_11401 = (
    "target_stage",
    "threads",
    "stage_timeout_s",
    "fail_on_skipped_lef_rule",
)


def _stub_spef_pass(monkeypatch, request: dict) -> list[dict]:
    """The stubbed `post_route_spef` pass: its OpenSTA session, `klt extract`
    and, with `post_route_sdf`, a real SDF where `write_sdf` points. Returns
    the extract calls."""
    _stub_openroad_success_with_post_route_spef(
        monkeypatch, writes_sdf=True if request.get("post_route_sdf") else None
    )
    if request.get("post_route_sdf"):
        _write_fixture_sdf_after(place_and_route_sta, monkeypatch)
    return _stub_run_extract_for_post_route_spef(monkeypatch)


def _spef_pass_env(tmp_path, monkeypatch, **overrides) -> tuple[str, list[dict]]:
    request_path = _env(tmp_path, monkeypatch, **overrides)
    return request_path, _stub_spef_pass(monkeypatch, overrides)


def _run_whose_spef_pass_dies(
    tmp_path, monkeypatch, *layers, **overrides
) -> tuple[str, list[dict]]:
    """The issue's scenario: a `route` run with the pass requested, whose
    stages all committed and whose pass then died. The pass runs after the
    stage loop, so from the records' point of view an exception and a
    SIGKILL are the same event. ``layers`` stub what its stages write."""
    request_path = _env(tmp_path, monkeypatch, **overrides)
    extract_calls = _stub_spef_pass(monkeypatch, overrides)
    for layer in layers:
        layer(monkeypatch)

    def died(*args, **kwargs):
        raise PlaceAndRouteError("request.post_route_spef: killed")

    with monkeypatch.context() as killed:
        killed.setattr(place_and_route, "_post_route_spef_metrics", died)
        with pytest.raises(PlaceAndRouteError, match="killed"):
            run_place_and_route(request_path)
    assert extract_calls == []
    assert all(
        (tmp_path / "artifacts" / f"gcd_{stage}.commit.json").is_file()
        for stage in STAGES
    )
    return request_path, extract_calls


def _read_request(tmp_path) -> dict:
    return json.loads((tmp_path / "request.json").read_text())


def _write_request(tmp_path, request: dict) -> None:
    (tmp_path / "request.json").write_text(json.dumps(request))


def _without_pass(request: dict) -> dict:
    return {key: value for key, value in request.items() if key not in SPEF_PASS_KEYS}


@pytest.mark.parametrize(
    "key, value", list(zip(SPEF_PASS_KEYS, [True, True, "1ns"], strict=True))
)
def test_spef_pass_key_does_not_move_the_stage_hash(key, value):
    def digest(request):
        return resume.stage_input_hash(
            stage="route",
            previous_hash=None,
            request=request,
            script_lines=["read_db foo.odb"],
            input_files=[],
        )

    base = {"seed": 1, "target_stage": "route"}
    assert digest({**base, key: value}) == digest(base)
    assert digest({**base, "seed": 2}) != digest(base)


@pytest.mark.parametrize(
    "pass_request", SPEF_PASS_REQUESTS.values(), ids=SPEF_PASS_REQUESTS.keys()
)
def test_dropping_the_spef_pass_resumes_without_routing_or_extracting(
    tmp_path, monkeypatch, pass_request
):
    """Acceptance 1 and 2: after the pass died, dropping its keys and
    resuming reuses every stage, runs no extraction and reports
    `spef_sta: null`."""
    request_path, extract_calls = _run_whose_spef_pass_dies(
        tmp_path, monkeypatch, **pass_request
    )
    _write_request(tmp_path, _without_pass(_read_request(tmp_path)))

    ran = _record_stage_runs(monkeypatch)
    report = run_place_and_route(request_path, resume=True)

    assert report["resume"]["resumed_stages"] == STAGES
    assert ran == []
    assert extract_calls == []
    assert report["stage_reached"] == "route"
    assert report["spef_sta"] is None
    assert os.path.isfile(report["gds_path"])


@pytest.mark.parametrize(
    "pass_request", SPEF_PASS_REQUESTS.values(), ids=SPEF_PASS_REQUESTS.keys()
)
def test_stage_records_survive_dropping_and_restoring_the_spef_pass(
    tmp_path, monkeypatch, pass_request
):
    """Acceptance 3: the records survive both directions, so restoring the
    pass afterwards still routes nothing, and the report without the pass is
    the complete report minus `spef_sta`."""
    request_path, extract_calls = _run_whose_spef_pass_dies(
        tmp_path, monkeypatch, **pass_request
    )
    original = _read_request(tmp_path)
    _write_request(tmp_path, _without_pass(original))
    ran = _record_stage_runs(monkeypatch)
    dropped = run_place_and_route(request_path, resume=True)
    assert dropped["resume"]["resumed_stages"] == STAGES
    assert ran == []

    _write_request(tmp_path, original)
    ran.clear()
    restored = run_place_and_route(request_path, resume=True)

    assert restored["resume"]["resumed_stages"] == STAGES
    assert ran == []
    assert len(extract_calls) == 1
    assert restored["spef_sta"]["worst_slack_ns"] == -0.5
    assert _strip(dict(restored, spef_sta=None)) == _strip(dropped)
    if "post_route_sdf" in pass_request:
        assert os.path.isfile(restored["spef_sta"]["sdf_path"])
    if "post_route_sdf_time_unit" in pass_request:
        assert restored["spef_sta"]["sdf_time_unit"] == "1ns"


def test_dropping_the_spef_pass_does_not_hide_a_stage_input_change(
    tmp_path, monkeypatch
):
    """Acceptance 4: the pass's keys are the only ones leaving the hash."""
    request_path, _ = _run_whose_spef_pass_dies(
        tmp_path, monkeypatch, post_route_spef=True
    )
    request = _without_pass(_read_request(tmp_path))
    request["seed"] += 1
    _write_request(tmp_path, request)

    ran = _record_stage_runs(monkeypatch)
    report = run_place_and_route(request_path, resume=True)

    assert report["resume"]["resumed_stages"] == []
    assert ran[:1] == ["floorplan"]


@pytest.mark.parametrize("with_pass", [False, True], ids=["without_pass", "with_pass"])
def test_records_from_before_the_pass_left_the_hash(tmp_path, monkeypatch, with_pass):
    """Acceptance 5: a request that never named the pass digests as before,
    so its records are reused across the upgrade; one that did re-runs once."""
    overrides = {"post_route_spef": True} if with_pass else {}
    request_path, _ = _spef_pass_env(tmp_path, monkeypatch, **overrides)
    with monkeypatch.context() as old:
        old.setattr(resume, "_REQUEST_HASH_EXCLUDE", _EXCLUDE_BEFORE_11401)
        run_place_and_route(request_path)

    ran = _record_stage_runs(monkeypatch)
    upgraded = run_place_and_route(request_path, resume=True)
    assert upgraded["resume"]["resumed_stages"] == (STAGES if not with_pass else [])
    assert ran == ([] if not with_pass else STAGES)

    ran.clear()
    again = run_place_and_route(request_path, resume=True)
    assert again["resume"]["resumed_stages"] == STAGES
    assert ran == []


def test_macro_views_switch_timing_sources_without_rerouting(tmp_path, monkeypatch):
    """Recover the estimated model after an interruption, then restore SPEF
    and SDF export from the same committed route."""
    request_path, extract_calls = _run_whose_spef_pass_dies(
        tmp_path,
        monkeypatch,
        _stub_view_writers,
        macro_views=True,
        **SPEF_PASS_REQUESTS["sdf_unit"],
    )
    original = _read_request(tmp_path)
    _write_request(tmp_path, _without_pass(original))
    records = list((tmp_path / "artifacts").glob("*.commit.json"))
    committed = {path: path.read_bytes() for path in records}

    ran = _record_stage_runs(monkeypatch)
    dropped = run_place_and_route(request_path, resume=True)

    assert dropped["resume"]["resumed_stages"] == STAGES
    assert ran == []
    assert extract_calls == []
    assert dropped["spef_sta"] is None
    views = dropped["macro_views"]
    assert views["parasitics_source"] == "global_routing_estimate"
    lib = Path(views["lib"]["path"])
    assert "/* estimate */" in lib.read_text()

    _write_request(tmp_path, original)
    restored = run_place_and_route(request_path, resume=True)

    assert restored["resume"]["resumed_stages"] == STAGES
    assert ran == []
    assert len(extract_calls) == 1
    assert restored["spef_sta"]["sdf_time_unit"] == "1ns"
    assert restored["macro_views"]["lef"] == views["lef"]
    assert restored["macro_views"]["lib"]["path"] == str(lib)
    assert restored["macro_views"]["parasitics_source"] == "post_route_spef"
    assert "/* SPEF */" in lib.read_text()

    _write_request(tmp_path, _without_pass(original))
    assert run_place_and_route(request_path, resume=True)["macro_views"] == views
    assert "/* estimate */" in lib.read_text()
    assert ran == []
    assert len(extract_calls) == 1
    assert {path: path.read_bytes() for path in records} == committed


@pytest.mark.parametrize("missing", ["gcd.abstract.lef", "gcd.timing-estimate.lib"])
def test_resume_rebuilds_missing_route_view_artifact(tmp_path, monkeypatch, missing):
    request_path = _env(tmp_path, monkeypatch, macro_views=True)
    _stub_view_writers(monkeypatch)
    first = run_place_and_route(request_path)

    lib = Path(first["macro_views"]["lib"]["path"])
    lib.unlink()
    reused = run_place_and_route(request_path, resume=True)
    assert reused["resume"]["resumed_stages"] == STAGES
    assert reused["macro_views"] == first["macro_views"]

    lib.with_name(missing).unlink()
    rerun = run_place_and_route(request_path, resume=True)
    assert rerun["resume"]["resumed_stages"] == STAGES[:-1]
    assert rerun["macro_views"] == first["macro_views"]
