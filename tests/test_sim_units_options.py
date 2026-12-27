"""`corners.options` beside `corners.units` in `klt sim` (issue #10685).

The solver-option axis is a crossed one, so a request that declares it next to
an explicit unit list is refused instead of running the units with the axis
dropped. Sibling of `tests/test_sim_options.py`, which sits at the per-file
size ratchet's limit. Unit tests need no simulator: the refusal is raised at
validation, before any corner runs.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim


def _expand(corners: dict) -> list[sim.CornerPoint]:
    return sim.expand_corners(corners, [])


@pytest.mark.parametrize(
    "options",
    [
        {"reltol": [0.5]},
        {"seed": [7, 8]},
        {"bogus": ["x"]},
        {"RelTol": [0.5], "abstol": [1e-12]},
    ],
)
def test_units_refuse_a_declared_options_axis(options):
    """The units branch returned before it read ``corners.options``, so the axis
    was dropped without a word and the run reported ``pass``."""
    with pytest.raises(
        sim.SimError,
        match=r"corners\.units cannot be combined with corners\.options"
        r".*ngspice_options",
    ):
        _expand({"units": [{}], "options": options})


@pytest.mark.parametrize("options", [{}, None], ids=["empty-map", "null"])
def test_units_with_an_empty_options_map_expand_as_if_omitted(options):
    units = [{"process": "tt"}, {"temperature_c": 85}]
    points = _expand({"units": units, "options": options})
    expected = ["tt/novdd/27C", "default/novdd/85C"]
    assert [p.corner_id for p in points] == expected
    assert [p.corner_id for p in _expand({"units": units})] == expected
    assert [p.options for p in points] == [{}, {}]


@pytest.mark.parametrize("dry_run", [False, True])
def test_units_with_options_is_refused_before_any_corner_runs(tmp_path, dry_run):
    """The issue's request: it used to report one passing corner with no
    ``options`` on it, so a refusal must leave no artifact directory."""
    (tmp_path / "body.cir").write_text(
        "* b\n.param rload=500\nV1 in 0 1\nR1 in 0 {rload}\n"
    )
    request = {
        "netlist": "body.cir",
        "analysis": {"kind": "op", "args": ""},
        "backend": "local",
        "corners": {"units": [{}], "options": {"reltol": [0.5]}},
        "measurements": [{"name": "i", "expr": "i(v1)"}],
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    with pytest.raises(
        sim.SimError, match=r"corners\.units cannot be combined with corners\.options"
    ):
        sim.run_sim(str(path), artifacts_dir=str(tmp_path / "a"), dry_run=dry_run)
    assert not (tmp_path / "a").exists()
