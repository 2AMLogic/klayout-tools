"""`klt pex --attach --hosts N` under `options.require_pdk_match` (issue
#10812): a leg whose collected results the required PDK revision check
withholds keeps every shard map for the next attach, on the fake fleet of
`test_pex_sharded_async` under the real `run_sim`."""

# ruff: noqa: F401, F811
from __future__ import annotations

import hashlib
import json
import os

import pytest

from helpers.pdk_install_fixtures import scrub_pdk_search_space
from klayout_tools import pex as pex_module
from klayout_tools.pex import run_pex
from test_pex import resistor_layout
from test_pex_sharded_async import _fake_fleet, _fleet_request
from test_sim_batch import _capture

#: The ``SOURCES`` text of the local PDK tree the host sees: its stamp is the
#: one the fleet's workers report once their evidence reads right.
_MATCHING_TREE = "open_pdks abc\n"


def _tree_sha(text):
    """The stamp a host derives from a local tree's ``SOURCES`` text."""
    return hashlib.sha256(text.strip().encode()).hexdigest()


def _worker_capture(stamp_sha256):
    """A worker's ``worker_environment.json`` reporting the given PDK stamp."""
    pdk = json.loads(_capture())["pdk"]
    return _capture(pdk={**pdk, "stamp_sha256": stamp_sha256})


def _matching_host(monkeypatch, tmp_path):
    """A host whose only PDK install is a tree with the matching stamp. The
    host's stamp is part of the shard map's fingerprint, so it is the same
    at submit and at every attach."""
    scrub_pdk_search_space(monkeypatch)
    variant = tmp_path / "pdkroot" / "sky130A"
    variant.joinpath("libs.tech").mkdir(parents=True, exist_ok=True)
    variant.joinpath("SOURCES").write_text(_MATCHING_TREE)
    monkeypatch.setenv("PDK_ROOT", str(variant.parent))


def _gated_request(tmp_path, **batch):
    """``_fleet_request`` under ``options.require_pdk_match`` (issue #3462)."""
    path = _fleet_request(tmp_path, **batch)
    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
    document["options"] = {"require_pdk_match": True}
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(document, handle)
    return path


@pytest.mark.parametrize(
    ("device_only_leg", "withheld_jobs", "worker_stamp", "code"),
    [
        (False, "every", None, "pdk_stamp_not_comparable"),
        (False, "every", "b" * 64, "pdk_stamp_mismatch"),
        (True, "last leg", "b" * 64, "pdk_stamp_mismatch"),
    ],
    ids=["not-comparable", "mismatch", "device-only-mismatch"],
)
def test_attach_keeps_shard_maps_when_a_required_pdk_stamp_withholds_results(
    tmp_path,
    resistor_layout,
    monkeypatch,
    device_only_leg,
    withheld_jobs,
    worker_stamp,
    code,
):
    """Issue #10812: under ``options.require_pdk_match`` an attach whose
    worker evidence the host cannot match withholds the collected corners of
    that leg's shards -- coded ``pdk_stamp_mismatch`` or
    ``pdk_stamp_not_comparable`` -- although the jobs ran and were collected.
    Every map stays (all or nothing), so the same ``--attach`` can be
    repeated; with a matching stamp read, it collects every leg and submits
    nothing."""
    _matching_host(monkeypatch, tmp_path)
    matching = _worker_capture(_tree_sha(_MATCHING_TREE))
    runner, job_ids = _fake_fleet(monkeypatch, {}, worker_environment=matching)
    codes: list[str] = []
    real_run_sim = pex_module.run_sim

    def _spy(*args, **kwargs):
        report = real_run_sim(*args, **kwargs)
        for corner in report.get("corners", []):
            codes.extend(item["code"] for item in corner["diagnostics"])
        return report

    monkeypatch.setattr(pex_module, "run_sim", _spy)
    request = _gated_request(tmp_path)
    common = dict(
        artifacts_dir=str(tmp_path / "art"),
        backend="batch",
        hosts=2,
        device_only_leg=device_only_leg,
    )
    submitted = run_pex(
        resistor_layout, [request], "sky130", submit_only=True, **common
    )
    common["attach"] = submitted["manifest_path"]
    maps = [leg["attach"] for leg in submitted["legs"]]
    launches = len(runner.argvs_matching("launch", "--apply"))
    assert launches == len(job_ids) == 2 * len(maps)

    # The workers' captures differ from the host's stamp, or are missing.
    withheld = job_ids if withheld_jobs == "every" else job_ids[-2:]
    for job_id in withheld:
        if worker_stamp is None:
            del runner.outputs_by_job[job_id]["worker_environment.json"]
        else:
            runner.outputs_by_job[job_id]["worker_environment.json"] = _worker_capture(
                worker_stamp
            )
    report = run_pex(resistor_layout, [request], "sky130", **common)

    assert codes == [code] * len(withheld)
    assert {row["status"] for row in report["delta"]} == (
        {"error"} if withheld_jobs == "every" else {"pass"}
    )
    assert report["unfinished"] == []
    assert report["backend_failure"] is None
    assert all(os.path.exists(path) for path in maps)

    # Read again with a matching stamp: the same --attach collects every leg.
    for job_id in withheld:
        runner.outputs_by_job[job_id]["worker_environment.json"] = matching
    codes.clear()
    report = run_pex(resistor_layout, [request], "sky130", **common)

    assert codes == []
    assert all(row["status"] != "error" for row in report["delta"])
    assert len(runner.argvs_matching("launch", "--apply")) == launches
    assert not any(os.path.exists(path) for path in maps)


def test_correcting_the_host_stamp_collects_both_pex_legs(
    tmp_path, resistor_layout, monkeypatch
):
    _matching_host(monkeypatch, tmp_path)
    sources = tmp_path / "pdkroot" / "sky130A" / "SOURCES"
    sources.write_text("older revision")
    runner, _ = _fake_fleet(
        monkeypatch, {}, worker_environment=_worker_capture(_tree_sha(_MATCHING_TREE))
    )
    request = _gated_request(tmp_path)
    common = dict(artifacts_dir=str(tmp_path / "art"), backend="batch", hosts=2)
    submitted = run_pex(
        resistor_layout, [request], "sky130", submit_only=True, **common
    )
    common["attach"] = submitted["manifest_path"]
    maps = [leg["attach"] for leg in submitted["legs"]]
    assert len(maps) == 2

    withheld = run_pex(resistor_layout, [request], "sky130", **common)
    assert {row["status"] for row in withheld["delta"]} == {"error"}
    assert all(os.path.exists(path) for path in maps)

    sources.write_text(_MATCHING_TREE)
    collected = run_pex(resistor_layout, [request], "sky130", **common)
    assert {row["status"] for row in collected["delta"]} == {"pass"}
    assert not any(os.path.exists(path) for path in maps)
    assert len(runner.argvs_matching("launch", "--apply")) == 4
