"""The recorded substrate-eddy grid axes against the solved FEM meshes."""

import json

import pytest

from _substrate_eddy_support import EXAMPLE, load_compare


@pytest.fixture
def compare(monkeypatch):
    return load_compare(monkeypatch)


def _cells(axis, low, high):
    """The steps of `axis` between `low` and `high`."""
    return [
        b - a
        for a, b in zip(axis, axis[1:], strict=False)
        if a >= low - 1e-9 and b <= high + 1e-9
    ]


def test_recorded_axes_match_the_solved_meshes_and_their_refinements(compare):
    """`mesh_axes.json` is the driver's own `--mesh-only` report.

    Its meshes are the solved ones; the larger box keeps every cell of the
    smaller one; the finer mesh leaves the loop interior, the bar and the
    gap above the epi as they were and refines the rest near the loop.
    """
    results = json.loads((EXAMPLE / "results.json").read_text())
    recorded = json.loads((EXAMPLE / "mesh_axes.json").read_text())
    assert list(recorded) == list(compare["FEM_RUNS"])
    for name, record in recorded.items():
        mesh = results["fem"][name]["mesh"]
        assert record["mesh"] == {k: mesh[k] for k in record["mesh"]}
    physics = compare["FEM_PHYSICS"]
    half, width, epi = (physics[k] for k in ("half_um", "bar_width_um", "epi_um"))
    inner, top = half - width, physics["bar_height_um"] + physics["bar_thickness_um"]
    for record in recorded.values():
        x = record["axes"]["x"]
        inside = [v for v in x if inner - 1e-6 < abs(v) <= half + 1e-6]
        assert sorted(round(v, 6) for v in inside) == [
            -half,
            -inner,
            inner,
            half,
        ]  # a one-cell bar width
    coarse, larger, fine, finer = (
        recorded[name]["axes"]
        for name in (
            compare["BOX_LARGE"],
            compare["BOX_LARGER"],
            compare["MESH_FINE"],
            compare["MESH_FINER"],
        )
    )
    box = results["fem"][compare["BOX_LARGE"]]["params"]
    assert [x for x in larger["x"] if abs(x) <= box["box_half_um"]] == coarse["x"]
    assert [z for z in larger["z"] if z <= box["box_top_um"]] == coarse["z"]
    assert [x for x in finer["x"] if abs(x) <= inner] == [
        x for x in fine["x"] if abs(x) <= inner
    ]
    assert [z for z in finer["z"] if epi <= z <= top] == [
        z for z in fine["z"] if epi <= z <= top
    ]
    assert (
        _cells(finer["x"], half, box["box_half_um"])[0]
        < _cells(fine["x"], half, box["box_half_um"])[0]
    )
    assert (
        _cells(finer["z"], top, box["box_top_um"])[0]
        < _cells(fine["z"], top, box["box_top_um"])[0]
    )
    assert (
        _cells(finer["z"], -box["wafer_um"], 0.0)[-1]
        < _cells(fine["z"], -box["wafer_um"], 0.0)[-1]
    )
    assert len(_cells(finer["z"], 0.0, epi)) > len(_cells(fine["z"], 0.0, epi))
