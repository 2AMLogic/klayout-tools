"""``klt sim-merge --slices`` refuses slices of another corner grid or of other
model files (issue #12425), where no corner id, seed or root library digest
shows the difference. ``tests/test_sim_slice_merge.py`` covers the merge itself.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.sim_slices import (
    SHARDS,
    UNITS,
    ids,
    install_engine,
    refused,
    run,
    save,
    write_request,
)
from klayout_tools import sim_slice_merge
from klayout_tools.sim_slice import UnitSlice

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


@pytest.fixture
def engine(monkeypatch):
    return install_engine(monkeypatch)


@pytest.mark.parametrize(
    ("ours", "theirs"),
    [
        (
            {"process": [{"name": "typ", "sections": ["tt", "res"]}]},
            {"process": [{"name": "typ", "sections": ["ss", "res"]}]},
        ),
        (
            {"process": ["tt"], "supply_v": {"vdd": [1.0]}},
            {"process": ["tt"], "supply_v": {"vddio": [1.0]}},
        ),
    ],
    ids=["bundle-sections", "renamed-rail"],
)
def test_slice_of_a_grid_with_the_same_corner_ids_is_refused(
    tmp_path, engine, ours, theirs
):
    """A corner id spells neither a bundle's sections nor a lone rail's name,
    so neither the ids, the seeds nor ``request_identity`` tell these apart."""
    grids = [{**grid, "temperature_c": [27, 85]} for grid in (ours, theirs)]
    requests = [
        write_request(tmp_path, f"{name}.json", corners=grid)
        for name, grid in zip("ab", grids, strict=True)
    ]
    with (tmp_path / "body.spice").open("a", encoding="utf-8") as netlist:
        netlist.write("Vddio vddio 0 DC 1.0\nR2 vddio 0 1k\n")
    (tmp_path / "corner.lib").write_text(
        "".join(f".lib {name}\n.endl {name}\n" for name in ("tt", "ss", "res"))
    )
    reports = [
        [run(request, f"{request.stem}{i}", shard) for i, shard in enumerate(SHARDS)]
        for request in requests
    ]
    for mine, other in zip(*reports, strict=True):
        assert ids(mine) == ids(other)
        assert (
            mine["environment"]["request_identity"]
            == other["environment"]["request_identity"]
        )
    a, b = (
        [save(tmp_path, f"{name}{i}-report.json", r) for i, r in enumerate(group)]
        for name, group in zip("ab", reports, strict=True)
    )
    assert ids(sim_slice_merge.merge_slices(str(requests[0]), a)) == ids(
        sim_slice_merge.merge_slices(str(requests[1]), b)
    )
    for paths in ([a[0], b[1], a[2]], b):
        refused(requests[0], paths, "corner_mismatch", 8, "another expansion")


_LIBRARIES = {
    "a/root.lib": "* a\n.lib tt\n.inc leaf.inc\n.endl\n",
    "a/leaf.inc": "* a\n",
    "b/root.lib": ".lib tt\n.inc leaf.inc\n.endl\n",
    "b/leaf.inc": "* b\n",
    "shared/root.lib": ".lib tt\n.inc leaf.inc\n.inc dev.inc\n.endl\n",
    "shared/leaf.inc": "* shared\n",
    "shared/dev.inc": "* devices\n",
    "params.inc": ".param corner_scale=1.0\n",
}


@pytest.fixture
def bundles(tmp_path, engine):
    """A request with two process bundles, each corner its own slice. Both use
    ``shared/root.lib``, which finds ``leaf.inc`` in the directory of the
    library read before it, so its dependencies differ between the two."""
    process = [
        {
            "name": family,
            "sections": [
                {"lib": f"{family}/root.lib", "section": "tt"},
                {"lib": "shared/root.lib", "section": "tt"},
            ],
        }
        for family in ("a", "b")
    ]
    request = write_request(
        tmp_path,
        models={"lib": "corner.lib", "param_file": "params.inc"},
        corners={"process": process, "temperature_c": [27]},
        monte_carlo=None,
    )
    for name, text in _LIBRARIES.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)

    def cut(index: int) -> str:
        report = run(request, f"bundle{index}", UnitSlice(units=(index, 1)))
        return save(tmp_path, f"bundle{index}.json", report)

    return request, cut


def test_slices_of_different_process_corners_list_different_libraries(
    tmp_path, bundles
):
    """Their closures differ without any file having changed, and name each
    library by its position in the request's list, not in the slice's."""
    request, cut = bundles
    paths = [cut(0), cut(1)]
    environments = [json.loads(Path(p).read_text())["environment"] for p in paths]
    listed = [e["sha256"] for e in environments[1]["corner_section_libs"]]
    assert listed == [
        hashlib.sha256(_LIBRARIES[f"{directory}/root.lib"].encode()).hexdigest()
        for directory in ("a", "shared", "b")
    ]
    closures = [environment["model_library_closure"] for environment in environments]
    assert [[entry["library"] for entry in group] for [group] in closures] == [
        ["corner_section_libs[0]", "corner_section_libs[1]"],
        ["corner_section_libs[2]", "corner_section_libs[1]"],
    ]
    assert [sorted(group[1]["files"]) for [group] in closures] == [
        ["../a/leaf.inc", "dev.inc"],
        ["../b/leaf.inc", "dev.inc"],
    ]
    full = run(request, "full")
    assert full["environment"]["model_library_closure"] == closures[0] + closures[1]
    merged = sim_slice_merge.merge_slices(str(request), paths[::-1])
    assert merged["measurements"] == full["measurements"]


@pytest.mark.parametrize(
    ("edited", "message"),
    [
        ("shared/dev.inc", r"corner_section_libs\[1\] dependency 'dev\.inc'"),
        ("b/root.lib", "per-section model library digests"),
        ("params.inc", "model parameter file digest"),
    ],
)
def test_model_file_edited_between_slices_is_refused(
    tmp_path, bundles, edited, message
):
    request, cut = bundles
    first = cut(0)
    path = tmp_path / edited
    path.write_text(path.read_text() + "* edited\n")
    refused(request, [first, cut(1)], "inconsistent_shards", 10, message)


def test_include_of_the_default_library_edited_between_slices_is_refused(
    tmp_path, engine
):
    request = write_request(tmp_path)
    (tmp_path / "corner.lib").write_text(".lib tt\n.include dev.inc\n.endl tt\n")
    device = tmp_path / "dev.inc"
    device.write_text("* before\n")

    def cut(name: str, index: int) -> str:
        return save(tmp_path, f"{name}.json", run(request, name, SHARDS[index]))

    paths = [cut(f"s{index}", index) for index in range(3)]
    assert ids(sim_slice_merge.merge_slices(str(request), paths)) == UNITS

    device.write_text("* after\n")
    late = cut("late", 1)
    roots = [
        json.loads(Path(path).read_text())["environment"]["models_lib_sha256"]
        for path in (paths[1], late)
    ]
    assert roots[0] == roots[1]  # the root digest does not see the edit
    mixed = [paths[0], late, paths[2]]
    refused(request, mixed, "inconsistent_shards", 10, "models.lib dependency")

    # An unknown closure is no evidence either way.
    report = json.loads(Path(late).read_text())
    report["environment"]["model_library_closure"] = None
    unknown = save(tmp_path, "unknown.json", report)
    assert sim_slice_merge.merge_slices(str(request), [paths[0], unknown, paths[2]])

    # A file that one slice read and another, with the same cards, did not.
    device.write_text("* before\n.include extra.inc\n")
    (tmp_path / "extra.inc").write_text("* extra\n")
    device_only = json.loads(Path(cut("extra", 1)).read_text())
    [[entry]] = device_only["environment"]["model_library_closure"]
    assert sorted(entry["files"]) == ["dev.inc", "extra.inc"]
    before = json.loads(Path(paths[0]).read_text())
    [[known]] = before["environment"]["model_library_closure"]
    entry["files"]["dev.inc"] = known["files"]["dev.inc"]
    path = save(tmp_path, "extra-file.json", device_only)
    refused(request, [paths[0], path, paths[2]], "inconsistent_shards", 10, "extra")
