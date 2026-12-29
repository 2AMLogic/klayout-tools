"""The absence policy survives report collection and grid reductions."""

import json

import pytest

from helpers.sim_reassess_bench import (
    OTHER,
    PLAIN_LOG,
    grade_view,
    stub_engine,
    write_request,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_merge
from test_sim import _base_remote_request, _install_fake_remote_transport
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _status,
)
from test_sim_merge import _plan, _write
from test_sim_on_absent import OPTED, REACHED_LOG, _by_name

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

BOUNDED = {**OPTED, "limits": {"max": 1e-7}}
DEFAULT = {key: value for key, value in BOUNDED.items() if key != "on_absent"}
GRID = {"supply_v": {"vvdd": [1.62, 1.8]}}


def _stub_grid(monkeypatch):
    stub_engine(
        monkeypatch,
        {
            "1.62": PLAIN_LOG.replace("1.500e-09", "1.62"),
            "1.8": REACHED_LOG.replace("1.500e-09", "1.8"),
        },
    )


def test_merged_shards_match_the_unsharded_absence_grade(tmp_path, monkeypatch):
    _stub_grid(monkeypatch)
    specs = [BOUNDED, OTHER]
    single = sim.run_sim(str(write_request(tmp_path, specs, corners=GRID)))
    shards = {
        str(voltage): sim.run_sim(
            str(
                write_request(
                    tmp_path, specs, corners={"supply_v": {"vvdd": [voltage]}}
                )
            )
        )
        for voltage in GRID["supply_v"]["vvdd"]
    }
    manifest = _plan(tmp_path, shards)
    paths = [
        _write(tmp_path, f"{key}.report", report) for key, report in shards.items()
    ]

    merged = sim_merge.merge_reports(manifest, paths)

    assert grade_view(merged) == grade_view(single)
    for report in [*shards.values(), merged]:
        assert _by_name(report, "tcross")["on_absent"] == "inconclusive"
        assert "on_absent" not in _by_name(report, "other")
    assert _by_name(merged, "tcross")["status"] == "inconclusive"
    assert _by_name(merged, "other")["status"] == "pass"


@pytest.mark.parametrize("distrust", [False, True])
def test_sibling_monte_carlo_uses_every_trusted_sample(tmp_path, monkeypatch, distrust):
    _stub_grid(monkeypatch)
    options = {"fail_on_diagnostic": ["measurement_absent"]} if distrust else {}
    path = write_request(tmp_path, [BOUNDED, OTHER], corners=GRID, options=options)
    request = json.loads(path.read_text())
    request["monte_carlo"] = {"n": 2, "seed": 1, "vary": "mismatch"}
    path.write_text(json.dumps(request))

    report = sim.run_sim(str(path))

    assert report["inconclusive"] == 2
    stats = _by_name(report, "other")["monte_carlo"]
    assert (stats["n"], stats["inconclusive"]) == ((2, 2) if distrust else (4, 0))
    assert stats["mean"] == pytest.approx(1.8 if distrust else 1.71)
    missing, reached = stats["by_corner"]
    assert (missing["n"], missing["inconclusive"]) == ((0, 2) if distrust else (2, 0))
    assert (reached["n"], reached["inconclusive"]) == (2, 0)
    assert _by_name(report, "tcross")["monte_carlo"]["absent"] == 2


@pytest.mark.parametrize("distrust", [False, True])
def test_derived_range_uses_trusted_sibling_values(tmp_path, monkeypatch, distrust):
    _stub_grid(monkeypatch)
    derived = {
        "name": "spread",
        "derive": {
            "from": "other",
            "axis": "supply_v.vvdd",
            "reduce": "range",
            "group_by": [],
        },
        "limits": {"max": 0.2},
    }
    options = {"fail_on_diagnostic": ["measurement_absent"]} if distrust else {}
    path = write_request(
        tmp_path, [BOUNDED, OTHER, derived], corners=GRID, options=options
    )

    report = sim.run_sim(str(path))

    spread = _by_name(report, "spread")
    (group,) = spread["derive"]["groups"]
    assert report["status"] == "inconclusive"
    if distrust:
        assert spread["status"] == "inconclusive"
        assert group["reason"] == "source_inconclusive"
    else:
        assert spread["status"] == "pass"
        assert group["reason"] is None
        assert group["value"] == pytest.approx(0.18)


@pytest.mark.parametrize("backend", ["remote", "batch"])
@pytest.mark.parametrize(
    ("worker_spec", "log", "global_policy", "expected"),
    [
        (DEFAULT, PLAIN_LOG, [], "refused"),
        (DEFAULT, PLAIN_LOG, ["measurement_absent"], "refused"),
        (BOUNDED, PLAIN_LOG, [], "inconclusive"),
        (DEFAULT, REACHED_LOG, [], "pass"),
        (DEFAULT, "Error: measure tcross : malformed card\n", [], "error"),
    ],
    ids=["legacy-pass", "legacy-inconclusive", "supported", "reached", "error"],
)
def test_offhost_collection_refuses_an_unapplied_absence_policy(
    tmp_path, monkeypatch, backend, worker_spec, log, global_policy, expected
):
    options = {"keep_artifacts": False, "fail_on_diagnostic": global_policy}
    worker_path = write_request(tmp_path, [worker_spec, OTHER], options=options)
    with monkeypatch.context() as worker:
        stub_engine(worker, log)
        worker_report = sim.run_sim(str(worker_path))

    if backend == "remote":
        request = _base_remote_request()
        _install_fake_remote_transport(
            monkeypatch, remote_report_factory=lambda _: worker_report
        )
    else:
        request = _batch_request(tmp_path)
        runner = _FakeRunner()
        runner.default = fake_completed(_status("done"))
        runner.outputs = {"report.json": json.dumps(worker_report)}
        _install_fake_batch_transport(monkeypatch, runner=runner)

    request.update(
        measurements=[BOUNDED, OTHER],
        options=options,
        corners={"supply_v": {"vvdd": [1.8]}},
    )
    path = tmp_path / "client.json"
    path.write_text(json.dumps(request))
    if expected == "refused":
        with pytest.raises(
            sim.SimError, match=rf"{backend} worker .* on_absent"
        ) as exc:
            sim.run_sim(str(path), artifacts_dir=str(tmp_path / "client-artifacts"))
        assert exc.value.code == "on_absent_unsupported_worker"
    else:
        report = sim.run_sim(
            str(path), artifacts_dir=str(tmp_path / "client-artifacts")
        )
        assert report["corners"][0]["status"] == report["status"] == expected
        assert report["passed"] == int(expected == "pass")
        assert report["inconclusive"] == int(expected == "inconclusive")
