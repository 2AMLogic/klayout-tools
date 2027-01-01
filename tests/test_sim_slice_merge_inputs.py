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
from klayout_tools import env_provenance_repo, sim, sim_slice_merge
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


def test_param_file_digest_is_the_one_from_dispatch(tmp_path, monkeypatch, bundles):
    request, cut = bundles
    params = tmp_path / "params.inc"
    before = hashlib.sha256(params.read_bytes()).hexdigest()
    run_local = sim._BACKENDS["local"]

    def edit_before_returning(**kwargs):
        result = run_local(**kwargs)
        params.write_text(".param corner_scale=2.0\n")
        return result

    with monkeypatch.context() as patch:
        patch.setitem(sim._BACKENDS, "local", edit_before_returning)
        first = cut(0)
    second = cut(1)
    env = json.loads(Path(first).read_text())["environment"]
    assert env["models_param_file_sha256"] == before
    refused(
        request, [first, second], "inconsistent_shards", 10, "parameter file digest"
    )


@pytest.fixture
def nested(tmp_path, engine, monkeypatch):
    """The local deck expands $PDK_ROOT with the request's pin, not the ambient one."""
    pin = tmp_path / "pinned"
    models = pin / "sky130A/libs.tech/ngspice"
    models.mkdir(parents=True)
    (models / "sky130.lib.spice").write_text("* stub\n")
    leaf = pin / "load.inc"
    leaf.write_text("R2 out 0 1k\n")
    (pin / "network.inc").write_text(".include load.inc\n")
    ambient = tmp_path / "ambient"
    ambient.mkdir()
    (ambient / "network.inc").write_text("* different tree\n")
    monkeypatch.setenv("PDK_ROOT", str(ambient))
    request = write_request(
        tmp_path,
        corners={"temperature_c": [27, 85]},
        monte_carlo=None,
        models={"pdk": "sky130A", "pdk_root": str(pin)},
    )
    with (tmp_path / "body.spice").open("a") as body:
        body.write('.include "$PDK_ROOT/network.inc"\n')

    def cut(index: int, name: str) -> str:
        report = run(request, name, UnitSlice(units=(index, 1)))
        assert report["environment"]["netlist_identity"] is None
        return save(tmp_path, f"{name}.json", report)

    return request, cut, leaf


def test_nested_pinned_include_checked_between_jobs_and_at_merge(nested):
    request, cut, leaf = nested
    first, second = cut(0, "first"), cut(1, "second")
    assert sim_slice_merge.merge_slices(str(request), [first, second])
    leaf.write_text("R2 out 0 4k\n")
    late = cut(1, "late")
    refused(request, [first, late], "inconsistent_shards", 10, "netlist.*first.json")
    refused(request, [first, second], "inconsistent_shards", 10, "resolves to here")


def test_direct_include_digests_alone_are_insufficient(tmp_path, nested):
    request, cut, _ = nested
    first, second = cut(0, "first"), cut(1, "second")
    report = json.loads(Path(second).read_text())
    del report["environment"]["slice"]["netlist_closure_sha256"]
    old = save(tmp_path, "old.json", report)
    refused(request, [first, old], None, 1, "old.json: .*netlist_closure_sha256")


def test_matching_inputs_still_require_the_same_engine(tmp_path, nested):
    request, cut, _ = nested
    first, second = cut(0, "first"), cut(1, "second")
    report = json.loads(Path(second).read_text())
    report["environment"]["engine"] = "xyce"
    other = save(tmp_path, "other.json", report)
    refused(request, [first, other], "inconsistent_shards", 10, "other.json: engine")


def test_unreadable_nested_include_prevents_dispatch_and_merge(nested, engine):
    request, cut, leaf = nested
    paths = [cut(0, "first"), cut(1, "second")]
    leaf.unlink()
    refused(request, paths, None, 1, "load.inc")
    engine.forbidden = True
    with pytest.raises(sim.SimError, match="load.inc"):
        cut(1, "missing")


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


@pytest.mark.parametrize(
    ("second", "shared"),
    [
        ("lib/corner.lib", True),
        ("link/corner.lib", True),
        ("lib/sibling.lib", True),
        ("other/corner.lib", False),
    ],
    ids=["same-file", "symlinked-directory", "same-directory", "same-basename"],
)
def test_one_dependency_read_through_two_library_names(
    tmp_path, engine, second, shared
):
    """``models.lib`` and a per-section library can be one file, or share an
    include. Each job then read it under another name."""
    (tmp_path / "lib").mkdir()
    (tmp_path / "other").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "lib", target_is_directory=True)
    request = write_request(
        tmp_path,
        models={"lib": "lib/corner.lib"},
        corners={
            "process": [
                "tt",
                {"name": "ss", "sections": [{"lib": second, "section": "ss"}]},
            ]
        },
        monte_carlo=None,
    )
    text = "".join(f".lib {name}\n.include dev.inc\n.endl\n" for name in ("tt", "ss"))
    for library in {"lib/corner.lib", second}:
        (tmp_path / library).write_text(text)
    device = tmp_path / "lib/dev.inc"
    device.write_text(".param rload=1000\n")
    (tmp_path / "other/dev.inc").write_text("* unrelated\n")

    def cut(name: str, index: int) -> str:
        report = run(request, name, UnitSlice(units=(index, 1)))
        [[entry]] = report["environment"]["model_library_closure"]
        assert entry["library"] == ("models.lib", "corner_section_libs[0]")[index]
        assert list(entry["files"]) == ["dev.inc"]
        return save(tmp_path, f"{name}.json", report)

    first, last = cut("first", 0), cut("last", 1)
    assert ids(sim_slice_merge.merge_slices(str(request), [first, last])) == [
        "tt/novdd/27C",
        "ss/novdd/27C",
    ]
    device.write_text(".param rload=4000\n")
    late = cut("late", 1)
    if shared:
        message = r"late.json: corner_section_libs\[0\] dependency 'dev\.inc'"
        refused(request, [first, late], "inconsistent_shards", 10, message)
    else:
        assert sim_slice_merge.merge_slices(str(request), [first, late])


def test_closure_of_an_undeclared_library_is_refused(tmp_path, engine):
    request = write_request(tmp_path)
    report = run(request, "whole", UnitSlice(units=(0, 10)))
    report["environment"]["model_library_closure"][0][0]["library"] = (
        "corner_section_libs[3]"
    )
    path = save(tmp_path, "foreign.json", report)
    refused(request, [path], "inconsistent_shards", 10, "does not declare")


def test_jobs_in_other_directories_of_a_checkout_merge(tmp_path, engine, monkeypatch):
    """The netlist's display path says where a job ran. Its contents decide."""
    monkeypatch.setattr(
        env_provenance_repo, "find_repo_root", lambda *_: str(tmp_path.resolve())
    )
    paths, requests = [], []
    for index, shard in enumerate(SHARDS):
        home = tmp_path / str(index)
        home.mkdir()
        requests.append(write_request(home))
        paths.append(save(home, "report.json", run(requests[-1], "out", shard)))
    netlists = [json.loads(Path(path).read_text())["netlist"] for path in paths]
    assert [n["path"] for n in netlists] == [f"{i}/body.spice" for i in range(3)]
    merged = sim_slice_merge.merge_slices(str(requests[2]), paths[::-1])
    assert ids(merged) == UNITS
    assert merged["netlist"] == netlists[0]
