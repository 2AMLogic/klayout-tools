"""``klt sim-merge --slices`` credits only the checks its own request declares,
and says which request and shards it merged (issue #12425).
``tests/test_sim_slice_merge.py`` covers the merge itself.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.sim_slices import (
    SHARDS,
    install_engine,
    refused,
    run,
    save,
    write_request,
)
from klayout_tools import sim, sim_merge, sim_slice_merge
from klayout_tools.cli import main
from klayout_tools.sim_slice import UnitSlice

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_UNCHECKED = {"measurements": [], "monte_carlo": None}
_RATINGS = {"terminal_voltage": {"limits": {"nfet": {"vgs": 1.5, "vds": 1.5}}}}


@pytest.fixture
def engine(monkeypatch):
    return install_engine(monkeypatch)


def _cut(request: Path, units=((0, 1), (1, 1)), **kwargs) -> list[str]:
    return [
        save(
            request.parent,
            f"{request.stem}{start}-report.json",
            run(
                request,
                f"{request.stem}{start}",
                UnitSlice(units=(start, count)),
                **kwargs,
            ),
        )
        for start, count in units
    ]


def _edit(path: str, name: str, change) -> str:
    report = json.loads(Path(path).read_text())
    change(report)
    return save(Path(path).parent, name, report)


def test_capture_intent_is_the_requests(tmp_path, engine):
    request = write_request(tmp_path, **_UNCHECKED, analysis={"kind": "op"})
    [whole] = _cut(request, [(0, 2)])
    merged = sim_slice_merge.merge_slices(str(request), [whole])
    assert merged["status"] == "not_checked"
    edited = _edit(
        whole, "edited.json", lambda r: r["coverage"].update(capture_only=True)
    )
    refused(request, [edited], None, 1, r"edited.json: coverage\.capture_only")

    options = {"capture_only": True, "waveforms": True}
    capturing = write_request(tmp_path, "capture.json", **_UNCHECKED, options=options)
    halves = _cut(capturing)
    assert sim_slice_merge.merge_slices(str(capturing), halves)
    for name, change in (
        ("dropped.json", lambda r: r["coverage"].pop("capture_only")),
        ("none.json", lambda r: r.pop("coverage")),
    ):
        edited = _edit(halves[1], name, change)
        message = rf"{name}: coverage\.capture_only"
        refused(capturing, [halves[0], edited], None, 1, message)


def test_plotted_capture_only_slices_merge(tmp_path, engine):
    """``--plot`` is what makes this request valid, so the merge has to resolve
    it as the jobs did."""
    request = write_request(tmp_path, **_UNCHECKED, options={"capture_only": True})
    paths = _cut(request, plot_dir=str(tmp_path / "plots"))
    merged = sim_slice_merge.merge_slices(str(request), paths)
    assert merged["coverage"]["capture_only"] is True
    assert merged["corner_count"] == 2


def test_undeclared_terminal_voltage_check_earns_nothing(tmp_path, engine):
    request = write_request(tmp_path, **_UNCHECKED)
    first, last = _cut(request)
    merged = sim_slice_merge.merge_slices(str(request), [first, last])
    assert merged["status"] == "not_checked"
    block = {"simulation_status": "pass", "reasons": [], "devices": []}
    edited = _edit(
        first, "edited.json", lambda r: r["corners"][0].update(terminal_voltage=block)
    )
    message = r"edited.json: corners\[0\]\.terminal_voltage must be absent"
    refused(request, [edited, last], None, 1, message)


@pytest.mark.parametrize(
    ("change", "field"),
    [
        (lambda row: row.pop("terminal_voltage"), "terminal_voltage is missing"),
        (
            lambda row: row["terminal_voltage"]["limits"]["nfet"].update(vgs=9.0),
            r"terminal_voltage\.limits must be this request's own",
        ),
        (
            lambda row: row["terminal_voltage"].pop("limits"),
            r"terminal_voltage\.limits is",
        ),
    ],
    ids=["dropped", "other-rating", "unrated"],
)
def test_every_row_was_held_to_the_requests_ratings(tmp_path, engine, change, field):
    request = write_request(tmp_path, **_UNCHECKED, checks=_RATINGS)
    paths = _cut(request)
    full = run(request, "full")
    merged = sim_slice_merge.merge_slices(str(request), paths)
    for key in ("status", "coverage"):
        assert merged[key] == full[key], key
    edited = _edit(paths[1], "edited.json", lambda r: change(r["corners"][0]))
    refused(
        request, [paths[0], edited], None, 1, rf"edited.json: corners\[0\]\.{field}"
    )


def test_coverage_form_is_the_requests(tmp_path, engine):
    request = write_request(tmp_path, options={"summarise_coverage": True})
    paths = _cut(request, [(0, 5), (5, 5)])
    full = run(request, "full")
    assert full["coverage"]["summary"]["checked_units"] == 20
    paths[0] = _edit(paths[0], "plain.json", lambda r: r["coverage"].pop("summary"))
    merged = sim_slice_merge.merge_slices(str(request), paths)
    assert merged["coverage"] == full["coverage"]


def test_recorded_request_hash_is_of_the_bytes_that_were_checked(
    tmp_path, engine, monkeypatch
):
    """An edit after the request was read does not reach the merge record."""
    request = write_request(tmp_path)
    paths = _cut(request, [(0, 10)])
    before = hashlib.sha256(request.read_bytes()).hexdigest()
    prepare = sim._prepare_sim_request

    def edit_then_prepare(*args, **kwargs):
        document = json.loads(request.read_text())
        document["monte_carlo"]["seed"] += 1
        request.write_text(json.dumps(document))
        return prepare(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sim, "_prepare_sim_request", edit_then_prepare)
        merged = sim_slice_merge.merge_slices(str(request), paths)
    assert hashlib.sha256(request.read_bytes()).hexdigest() != before
    assert [s["request_sha256"] for s in merged["merge"]["shards"]] == [before]
    refused(request, paths, "request_mismatch", 9)


@pytest.mark.parametrize(
    "shard",
    [
        {"shard_index": -1, "shard_count": 3},
        {"shard_index": 1, "shard_count": 3},
        {"shard_index": 0, "shard_count": 2},
        {"shard_index": 0, "shard_count": 11},
        {"shard_index": False, "shard_count": 3},
        {"shard_index": 0, "shard_count": None},
        {"shard_index": 0},
        {"shard_count": 3},
    ],
)
def test_recorded_shard_has_to_select_the_slice(tmp_path, engine, capsys, shard):
    request = write_request(tmp_path)
    paths = [
        save(tmp_path, f"s{index}.json", run(request, f"s{index}", selection))
        for index, selection in enumerate(SHARDS)
    ]

    def replace(report):
        block = report["environment"]["slice"]
        assert (block.pop("shard_index"), block.pop("shard_count")) == (0, 3)
        block.update(shard)

    paths[0] = _edit(paths[0], "edited.json", replace)
    with pytest.raises(sim_merge.MergeError) as excinfo:
        sim_slice_merge.merge_slices(str(request), paths)
    assert excinfo.value.exit_code == 1
    assert (
        main(["sim-merge", "--slices", str(request), *paths, "--format", "json"]) == 1
    )
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "edited.json: environment.slice.shard_index" in message
