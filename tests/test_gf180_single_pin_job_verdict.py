"""Job-verdict tests for `scripts/gf180_single_pin_live_verify.py` (issue #9202).

The driver exits 0 only when the live check verified what #9202 asks for, so
every way a step can fail must reach its exit code. These tests drive
`main()` with the steps that need a `klt`, a PDK or the fleet substituted by
recorded legs, and the verdict functions directly, one failing step at a time
-- a requested route that never completes, a control refused for the wrong
reason, a marker the composer lost, a stale file offered as evidence, a
fleet submit without a commit. The pure checks they build on are in
`tests/test_gf180_single_pin_live_verify.py`.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"


def _load(name: str):
    if name in sys.modules:  # the driver already imported this sibling
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


live = _load("_gf180_single_pin_checks")
verdict = _load("_gf180_single_pin_verdict")
venv = _load("_klt_wheel_venv")  # the job and the driver import this sibling
job = _load("_gf180_single_pin_job")
driver = _load("gf180_single_pin_live_verify")

#: The refusal gf180-trng#1075 reported, verbatim, over the committed marker
#: whose lower-left corner is (472089, 763279).
_REFUSAL = (
    "block 'ring': gds 'layout/digital/trng_top.gds' cannot be composed at the "
    "required dbu=0.001: a shape vertex on layer 34/0 in cell 'trng_top' carries "
    "coordinate (472089, 763279) dbu, which is not on the ratio-2 (0.001um) grid "
    "-- composing would silently round it, so the request is refused and no output "
    "is written"
)
_ODD = (472089, 763279, 472091, 763281)
_EVEN = (472090, 763280, 472092, 763282)
_DEF = "NETS 1 ;\n   - tie ( u_tie ZN ) + USE SIGNAL ;\nEND NETS\n"


def _marker(net="tie", edges=_EVEN, layer="34/0"):
    return {
        "net": net,
        "layer": layer,
        "box_dbu": list(edges),
        "edges_even": all(edge % 2 == 0 for edge in edges),
    }


def _passing_leg() -> dict:
    return {
        "outcome": "merged",
        "scan": {"markers": [_marker()]},
        "merge": {
            "payload": {
                "def_net_names": {
                    "single_pin_markers": 1,
                    "unresolved_single_pin_nets": [],
                }
            }
        },
        "compose": {"exit_code": 0, "dbu_um": 0.001},
        "composed_markers": [
            {"net": "tie", "layer": "34/0", "taken_exactly": True},
        ],
        "extract": {"exit_code": 0, "net_count": 1, "nets": [{"name": "tie"}]},
    }


def _refused(message=_REFUSAL, exit_code=1) -> dict:
    """The control's compose step as the driver records it."""
    return {
        "exit_code": exit_code,
        "refusal": live.parse_refusal(message if exit_code else None),
    }


def _odd_scan() -> dict:
    return {"markers": [_marker("odd", _ODD)]}


# -- the three boxes of one leg ------------------------------------------------


def test_evaluate_leg_passes_only_when_all_three_boxes_hold():
    assert verdict.evaluate_leg(_passing_leg(), ["tie"])["all_passed"] is True


def _no_readback(leg):
    del leg["composed_markers"]


def _readback_short(leg):
    leg["scan"]["markers"].append(_marker("second"))
    leg["merge"]["payload"]["def_net_names"]["single_pin_markers"] = 2


@pytest.mark.parametrize(
    ("breaks", "box"),
    [
        (lambda leg: leg["scan"]["markers"][0].update(edges_even=False), "markers"),
        (
            lambda leg: leg["merge"]["payload"]["def_net_names"].update(
                single_pin_markers=2
            ),
            "markers",
        ),
        (lambda leg: leg["scan"].update(markers=[]), "markers"),
        (lambda leg: leg["compose"].update(exit_code=1), "compose"),
        (lambda leg: leg["compose"].update(dbu_um=0.0005), "compose"),
        (lambda leg: leg["compose"].pop("dbu_um"), "compose"),
        (lambda leg: leg["composed_markers"][0].update(taken_exactly=False), "compose"),
        (_no_readback, "compose"),
        (_readback_short, "compose"),
        (lambda leg: leg["composed_markers"][0].update(net="other"), "compose"),
        (lambda leg: leg.update(composed_markers=[]), "compose"),
        (lambda leg: leg["extract"].update(nets=[{"name": "$1"}]), "extract"),
        (lambda leg: leg["extract"].update(exit_code=1), "extract"),
    ],
)
def test_evaluate_leg_fails_the_box_that_broke(breaks, box):
    leg = _passing_leg()
    breaks(leg)
    key = {
        "markers": "markers_even_edged",
        "compose": "compose_accepts",
        "extract": "extract_keeps_names",
    }[box]

    boxes = verdict.evaluate_leg(leg, ["tie"])

    assert boxes[key]["passed"] is False
    assert boxes["all_passed"] is False


def test_a_marker_the_composer_lost_is_named_in_the_record():
    """Extraction reads the stream from before the compose, so only the
    read-back can see the loss; it is what the compose box reports."""
    leg = _passing_leg()
    leg["composed_markers"][0]["taken_exactly"] = False

    box = verdict.evaluate_leg(leg, ["tie"])["compose_accepts"]

    assert box["exit_code"] == 0
    assert box["not_taken_exactly"] == [leg["composed_markers"][0]]
    assert box["markers_read_back"] == 1


# -- the control ---------------------------------------------------------------


def test_the_control_passes_on_the_refusal_gf180_trng_reported():
    grade = verdict.control_acceptance(_odd_scan(), _refused())

    assert grade["passed"] is True
    assert grade["odd_markers_in_stream"] == 1


@pytest.mark.parametrize(
    "compose",
    [
        _refused(_REFUSAL.replace("layer 34/0", "layer 99/0")),  # another layer
        _refused(_REFUSAL.replace("cell 'trng_top'", "cell 'other_top'")),
        _refused(_REFUSAL.replace("dbu=0.001", "dbu=0.002")),  # another dbu
        _refused(_REFUSAL.replace("(472089, 763279)", "(472090, 763279)")),
        _refused(_REFUSAL.replace("block 'ring'", "block 'other'")),
        _refused("request.blocks: required"),  # refused, but not over the grid
        _refused(exit_code=0),  # the composer accepted the committed stream
        _refused(exit_code=None),  # it never answered
    ],
    ids=["layer", "cell", "dbu", "corner", "block", "request", "accepted", "timeout"],
)
def test_the_control_fails_unless_refused_for_the_reported_reason(compose):
    assert verdict.control_acceptance(_odd_scan(), compose)["passed"] is False


def test_a_control_stream_without_an_odd_marker_proves_nothing():
    even_only = {"markers": [_marker("even", _EVEN)]}

    assert verdict.control_acceptance(even_only, _refused())["passed"] is False
    assert verdict.control_acceptance({"markers": []}, _refused())["passed"] is False


# -- main(): the exit code ---------------------------------------------------------


def _run_job(
    tmp_path,
    monkeypatch,
    *,
    with_route=False,
    route=None,
    control=None,
    openroad=True,
    overrides=None,
):
    """`main()` with the steps that need a klt, a PDK or the fleet replaced by
    recorded legs (``overrides`` replaces a step by name); returns its exit
    code and the record it wrote."""
    inputs = tmp_path / "inputs"
    (inputs / "layout/digital").mkdir(parents=True)
    (inputs / "layout/digital/trng_top.def").write_text(_DEF)
    legs = {"from_def": _passing_leg(), "route": route or _passing_leg()}
    steps = {
        "verify_inputs": lambda *_: [],
        "_resolve_klt": lambda *_: "klt",
        "_resolve_pdk": lambda *_: {},
        "check_klt_identity": lambda *_: None,
        "scan_single_pin_markers": lambda *_: _odd_scan(),
        "_compose": lambda *_: copy.deepcopy(control or _refused()),
        "_leg": lambda klt, work, name, *_: copy.deepcopy(legs[name]),
    }
    for name, step in {**steps, **(overrides or {})}.items():
        monkeypatch.setattr(driver, name, step)
    monkeypatch.setattr(
        driver.shutil, "which", lambda name: "/bin/openroad" if openroad else None
    )
    monkeypatch.setattr(job, "EVIDENCE", [])
    record_path = tmp_path / "out" / "record.json"
    argv = [
        *("--inputs-dir", str(inputs)),
        *("--work-dir", str(tmp_path / "work")),
        *("--record", str(record_path)),
        *("--job-budget-s", "100000"),
        *(["--with-route"] if with_route else []),
    ]
    exit_code = driver.main(argv)
    return exit_code, json.loads(record_path.read_text())


def test_main_exits_zero_when_every_step_holds(tmp_path, monkeypatch):
    exit_code, record = _run_job(tmp_path, monkeypatch)

    assert exit_code == 0
    assert record["verdict"]["exit_code"] == 0
    assert record["verdict"]["route_all_boxes_passed"] is None
    assert record["legs"]["route"] == {"outcome": "not_requested"}


def test_main_exits_zero_for_a_requested_route_that_completed(tmp_path, monkeypatch):
    exit_code, record = _run_job(tmp_path, monkeypatch, with_route=True)

    assert exit_code == 0
    assert record["verdict"]["route_all_boxes_passed"] is True


def _timed_out(leg):
    leg.clear()
    leg["outcome"] = "timeout"


def _not_merged(leg):
    leg.clear()
    leg["outcome"] = "not_merged"


@pytest.mark.parametrize(
    "breaks",
    [
        _timed_out,
        _not_merged,
        lambda leg: leg["extract"].update(exit_code=1),
        lambda leg: leg["composed_markers"][0].update(taken_exactly=False),
        lambda leg: leg["scan"].update(markers=[_marker("odd", _ODD)]),
    ],
    ids=["timeout", "not_merged", "extract_failed", "marker_lost", "odd_marker"],
)
def test_main_fails_a_requested_route_that_did_not_hold(tmp_path, monkeypatch, breaks):
    route = _passing_leg()
    breaks(route)

    exit_code, record = _run_job(tmp_path, monkeypatch, with_route=True, route=route)

    assert exit_code == 1
    assert record["verdict"]["route_all_boxes_passed"] is False
    assert record["verdict"]["from_def_all_boxes_passed"] is True  # route alone
    assert record["verdict"]["control_refused"] is True


def test_main_fails_a_requested_route_that_was_skipped(tmp_path, monkeypatch):
    exit_code, record = _run_job(tmp_path, monkeypatch, with_route=True, openroad=False)

    assert record["legs"]["route"]["outcome"] == "skipped"
    assert exit_code == 1


def test_main_does_not_grade_a_route_nobody_requested(tmp_path, monkeypatch):
    broken = _passing_leg()
    _timed_out(broken)

    exit_code, record = _run_job(tmp_path, monkeypatch, route=broken)

    assert exit_code == 0
    assert record["legs"]["route"] == {"outcome": "not_requested"}


@pytest.mark.parametrize(
    "control",
    [
        _refused(_REFUSAL.replace("layer 34/0", "layer 99/0")),
        _refused(exit_code=0),
        _refused(exit_code=None),
        _refused(_REFUSAL.replace("dbu=0.001", "dbu=0.002")),
    ],
    ids=["unrelated_layer", "accepted", "timeout", "other_dbu"],
)
def test_main_fails_a_control_not_refused_for_the_reported_reason(
    tmp_path, monkeypatch, control
):
    exit_code, record = _run_job(tmp_path, monkeypatch, control=control)

    assert exit_code == 1
    assert record["verdict"]["control_refused"] is False
    assert record["verdict"]["from_def_all_boxes_passed"] is True
    assert record["control"]["acceptance"]["passed"] is False


def test_main_fails_when_a_step_raises(tmp_path, monkeypatch):
    def broken(*_):
        raise RuntimeError("the leg blew up")

    exit_code, record = _run_job(tmp_path, monkeypatch, overrides={"_leg": broken})

    assert exit_code == 1
    assert "the leg blew up" in record["failure"]


# -- evidence: only what this invocation produced -----------------------------


def _fake_klt(tmp_path, body):
    script = tmp_path / "fake-klt"
    script.write_text("#!/bin/sh\n" + body)
    script.chmod(0o755)
    return str(script)


_FAILS = 'echo \'{"error": {"message": "boom"}}\' >&2\nexit 1\n'


def test_a_failed_step_registers_nothing_an_earlier_run_left(tmp_path, monkeypatch):
    """A compose or extraction that fails writes no stream or SPICE; the one
    an earlier run left at the same path must not be archived as its output."""
    monkeypatch.setattr(job, "EVIDENCE", [])
    work = tmp_path / "work"
    work.mkdir()
    (work / "block_composed.gds").write_bytes(b"older run")
    (work / "block.spice").write_bytes(b"* older run")
    (work / "block_gen_compose.json").write_text('{"older": "run"}')
    klt = _fake_klt(tmp_path, _FAILS)
    gds = tmp_path / "in.gds"
    gds.write_bytes(b"gds")

    assert driver._compose(klt, work, "block", gds, "from_def")["exit_code"] == 1
    assert driver._extract(klt, work, "block", gds, "from_def")["exit_code"] == 1
    shipped = tmp_path / "out"
    names = [entry["name"] for entry in job.collect_evidence(shipped)]

    assert "evidence/from_def/composed.gds" not in names
    assert "evidence/from_def/extracted.spice" not in names
    assert not (shipped / "evidence/from_def/composed.gds").exists()
    # the failure's own envelope is this run's, and is kept
    assert "evidence/from_def/gen_compose.json" in names
    envelope = (shipped / "evidence/from_def/gen_compose.json").read_text()
    assert "boom" in envelope


def test_a_timed_out_merge_keeps_no_response_from_an_earlier_run(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "EVIDENCE", [])
    work = tmp_path / "work"
    (work / "route").mkdir(parents=True)
    (work / "route" / "place_and_route.json").write_text('{"older": "run"}')
    klt = _fake_klt(tmp_path, "sleep 30\n")
    request = {"netlist": "n.v", "outputs": {"dir": "x"}}

    leg = driver._leg(klt, work, "route", request, [], 0.5)
    names = [entry["name"] for entry in job.collect_evidence(tmp_path / "out")]

    assert leg["outcome"] == "timeout"
    assert "evidence/route/place_and_route.json" not in names


def test_collect_evidence_ships_only_this_runs_files(tmp_path, monkeypatch):
    shipped = tmp_path / "out"
    older = shipped / "evidence" / "route" / "trng_top.gds"
    older.parent.mkdir(parents=True)
    older.write_bytes(b"older run")
    fresh = tmp_path / "fresh.gds"
    fresh.write_bytes(b"this run")
    monkeypatch.setattr(job, "EVIDENCE", [])
    job.keep(fresh, "from_def/trng_top_from_def.gds")

    manifest = job.collect_evidence(shipped)

    assert [entry["name"] for entry in manifest] == [
        "evidence/from_def/trng_top_from_def.gds"
    ]
    assert not older.exists()


# -- the producer identity -------------------------------------------------------


def _identity(klt_commit, rs_commit, rs_src_sha256):
    return {
        "klt": {"version": {"git_commit": klt_commit}},
        "job": {"rs_commit": rs_commit, "rs_src_sha256": rs_src_sha256},
    }


def test_a_fleet_submit_without_a_commit_is_refused():
    """`repo-script-submit.py --tarball` resolves no commit on the submit
    host: without `--commit` the job sees an empty `RS_COMMIT`, which used to
    skip the identity check for a `klt` reporting commit "other"."""
    for empty in ("", None):
        with pytest.raises(RuntimeError, match="submitted without --commit"):
            live.check_klt_identity(_identity("other", empty, "ab" * 32))


def test_a_fleet_job_verifies_the_wheel_against_the_submitted_commit():
    live.check_klt_identity(_identity("b7e01df9", "b7e01df9", "ab" * 32))
    with pytest.raises(RuntimeError, match="not the submitted commit"):
        live.check_klt_identity(_identity("other", "b7e01df9", "ab" * 32))


def test_a_local_run_has_no_submitted_commit_to_check():
    live.check_klt_identity(_identity("other", None, None))
    live.check_klt_identity(_identity("other", "", ""))
