"""Rules-file validation, CLI output and documented density-window examples."""

from __future__ import annotations

import json
import re

import pytest

from helpers.fill_rules_fixture import (
    FIN,
    FIN_FILL,
    FIN_FILL2,
    GATE,
    GATE_FILL,
    MARK,
    NO_FILL,
    WIRE,
    density,
    entry,
    fill_in,
    gate_entry,
    reference_json,
    rules,
    run,
    stepped,
    window,
    write,
)
from klayout_tools import fill_windows
from klayout_tools.cli import main
from klayout_tools.fill import FillError
from klayout_tools.fill_rules_file import load_fill_rules

_BAD_ENTRIES = [
    (
        {"min_density": 0.2, "min_window_um": 0},
        "layers[0]: min_window_um must be > 0, got 0",
    ),
    (
        {"min_density": 0.2, "min_window_um": [5, 5]},
        "layers[0]: min_window_um must be a finite number",
    ),
    (
        {"max_density": 0.3, "max_window_um": "5"},
        "layers[0]: max_window_um must be a finite number",
    ),
    (
        {"max_density": 0.3, "max_step_um": 0},
        "layers[0]: max_step_um must be > 0, got 0",
    ),
    (
        {"min_window_um": 50},
        "layers[0]: min_window_um needs min_density or sum_min_density",
    ),
    (
        {"min_step_um": 10},
        "layers[0]: min_step_um needs min_density or sum_min_density",
    ),
    ({"max_step_um": 10}, "layers[0]: max_step_um needs max_density"),
    (
        {"min_density": 0.2, "min_window_um": 100, "min_step_um": 150},
        "layers[0]: min_step_um 150.0 is above min_window_um 100.0",
    ),
    (
        {"max_density": 0.3, "max_window_um": 20, "max_step_um": 25},
        "layers[0]: max_step_um 25.0 is above max_window_um 20.0",
    ),
    (
        {"max_density": 0.3, "exempt_layers": 91},
        "layers[0]: exempt_layers must be an array",
    ),
    (
        {"max_density": 0.3, "exempt_layers": [[91]]},
        "layers[0]: exempt_layers[0] must be a [layer, datatype] pair",
    ),
    ({"exempt_layers": [list(MARK)]}, "layers[0]: exempt_layers needs a density limit"),
    (
        {"min_density": 0.2, "sum_min_density": 0.3},
        "layers[0]: sum_min_density must be an object",
    ),
    (
        {"min_density": 0.2, "sum_min_density": [30]},
        "layers[0]: sum_min_density must be an object with 'layers' and 'min'",
    ),
    (
        {"min_density": 0.2, "sum_min_density": {"layers": [WIRE]}},
        "layers[0]: sum_min_density: missing min",
    ),
    (
        {"min_density": 0.2, "sum_min_density": {"min": 0.3}},
        "layers[0]: sum_min_density: missing layers",
    ),
    (
        {
            "min_density": 0.2,
            "sum_min_density": {"layers": [WIRE], "min": 0.3, "with_layers": []},
        },
        "layers[0]: sum_min_density: unknown key(s) with_layers",
    ),
    (
        {"min_density": 0.2, "sum_min_density": {"layers": [], "min": 0.3}},
        "layers[0]: sum_min_density: layers needs at least one [layer, datatype] pair",
    ),
    (
        {"min_density": 0.2, "sum_min_density": {"layers": 30, "min": 0.3}},
        "layers[0]: sum_min_density.layers must be an array",
    ),
    (
        {"min_density": 0.2, "sum_min_density": {"layers": [WIRE], "min": 1.2}},
        "layers[0]: sum_min_density.min must be in (0, 1], got 1.2",
    ),
    (
        {"min_density": 0.2, "sum_min_density": {"layers": [WIRE], "min": None}},
        "layers[0]: sum_min_density.min must be in (0, 1], got None",
    ),
    (
        {"sum_min_density": {"layers": [FIN], "min": 0.3}},
        "layers[0]: sum_min_density.layers[0] 10/0 is this entry's own layer",
    ),
    (
        {"sum_min_density": {"layers": [FIN_FILL], "min": 0.3}},
        "layers[0]: sum_min_density.layers[0] 10/4 is this entry's own fill_layer",
    ),
    (
        {
            "fill_layer": [FIN_FILL, FIN_FILL2],
            "sum_min_density": {"layers": [FIN_FILL2], "min": 0.3},
        },
        "layers[0]: sum_min_density.layers[0] 10/5 is this entry's own fill_layer",
    ),
    (
        {"sum_min_density": {"layers": [WIRE, GATE, WIRE], "min": 0.3}},
        "layers[0]: sum_min_density.layers names 30/0 twice",
    ),
]

# (the first entry's overrides, the second entry's, the message)
_BAD_FILES = [
    (
        {"fill_layer": [FIN_FILL, FIN_FILL2]},
        {"sum_min_density": {"layers": [FIN_FILL2], "min": 0.3}},
        "layers[1]: sum_min_density.layers[0] 10/5 is the fill_layer of layers[0]",
    ),
    (
        {"fill_layer": [FIN_FILL, FIN_FILL2]},
        {"exempt_layers": [FIN_FILL2]},
        "layers[1]: exempt_layers[0] 10/5 is the fill_layer of layers[0]",
    ),
    (
        {"exempt_layers": [list(GATE_FILL)]},
        {},
        "layers[0]: exempt_layers[0] 20/4 is the fill_layer of layers[1]",
    ),
    (
        {},
        {"exempt_layers": [list(FIN_FILL)]},
        "layers[1]: exempt_layers[0] 10/4 is the fill_layer of layers[0]",
    ),
    (
        {"sum_min_density": {"layers": [GATE_FILL], "min": 0.3}},
        {},
        "layers[0]: sum_min_density.layers[0] 20/4 is the fill_layer of layers[1]",
    ),
    (
        {},
        {"sum_min_density": {"layers": [FIN_FILL], "min": 0.3}},
        "layers[1]: sum_min_density.layers[0] 10/4 is the fill_layer of layers[0]",
    ),
]


@pytest.mark.parametrize(("overrides", "message"), _BAD_ENTRIES)
def test_a_bad_window_exempt_or_sum_value_is_refused(tmp_path, overrides, message):
    """Each case is a well-formed entry apart from the named value, so the
    limit a window key needs is given unless the case takes it away."""

    with pytest.raises(FillError, match=re.escape(message)):
        load_fill_rules(rules(tmp_path, entry(**overrides)))


@pytest.mark.parametrize(("first", "second", "message"), _BAD_FILES)
def test_no_entry_names_another_entries_fill_layer_in_the_new_roles(
    tmp_path, first, second, message
):
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path, entry(max_density=0.3, **first), gate_entry(max_density=0.3, **second)
    )
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, path, out)
    assert not out.exists()


def test_an_entry_may_exempt_its_own_fill_layer(tmp_path):
    path = rules(tmp_path, entry(exempt_layers=[list(FIN_FILL)], max_density=0.3))

    assert [r.exempt_layers for r in load_fill_rules(path)] == [(FIN_FILL,)]


def test_the_new_keys_are_read_and_echoed(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(
            min_density=0.2,
            max_density=0.3,
            min_window_um=50,
            min_step_um=10,
            max_window_um=20,
            max_step_um=5,
            exempt_layers=[list(MARK)],
            sum_min_density={"layers": [WIRE], "min": 0.3},
        ),
    )
    out = tmp_path / "out.gds"

    [rule] = load_fill_rules(path)
    assert (rule.min_window_um, rule.min_step_um) == (50.0, 10.0)
    assert (rule.max_window_um, rule.max_step_um) == (20.0, 5.0)
    assert rule.exempt_layers == (MARK,)
    assert (rule.sum_min.layers, rule.sum_min.min_density) == ((WIRE,), 0.3)

    [e] = run(src, path, out)["layers"]
    assert (e["min_window_um"], e["min_step_um"]) == (50.0, 10.0)
    assert (e["max_window_um"], e["max_step_um"]) == (20.0, 5.0)
    assert e["exempt_layers"] == ["91/0"]
    assert e["sum_min_density"] == {"layers": ["30/0"], "min": 0.3}


def test_without_the_keys_a_limit_uses_the_command_line_window(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(min_density=0.2, max_density=0.3))
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, window_um=7.0)["layers"]

    assert [
        e[k] for k in ("min_window_um", "min_step_um", "max_window_um", "max_step_um")
    ] == [
        7.0,
        7.0,
        7.0,
        7.0,
    ]
    assert (e["exempt_layers"], e["sum_min_density"]) == ([], None)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            {"min_density": 0.2, "min_step_um": 150},
            "--rules layer 10/0: min_step_um 150.0 is above min_window_um 100.0",
        ),
        (
            {"max_density": 0.3, "max_window_um": 0.0004},
            "--rules layer 10/0: max_window_um 0.0004 too small to represent",
        ),
        (
            {"min_density": 0.2, "min_window_um": 5, "min_step_um": 0.0004},
            "--rules layer 10/0: min_step_um 0.0004 too small to represent",
        ),
    ],
    ids=["step above --window", "window", "step"],
)
def test_a_window_the_run_cannot_hold_is_refused(tmp_path, overrides, message):
    """A step is also checked against ``--window``, which the file cannot
    see; nothing is written."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(**overrides))
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, path, out, window_um=100.0)
    assert not out.exists()


@pytest.mark.parametrize("kind", ["min", "max"])
@pytest.mark.parametrize("named", [False, True], ids=["--window", "entry window"])
def test_invalid_step_is_refused_before_building_any_tiling(
    tmp_path, monkeypatch, kind, named
):
    """Even a later rule must fail before the 4,000 x 4,000 measuring lattice
    is allocated. A 0.0104 um step rounds to 10 dbu but exceeds 0.010 um."""

    def unexpected_tiling(*args):
        pytest.fail("allocated a window lattice before checking all selected limits")

    monkeypatch.setattr(fill_windows, "Tiling", unexpected_tiling)
    src = write(tmp_path / "in.gds")
    limit = {f"{kind}_density": 0.3, f"{kind}_step_um": 0.0104}
    if named:
        limit[f"{kind}_window_um"] = 0.010
    path = rules(tmp_path, gate_entry(min_density=0.1), entry(**limit))
    out = tmp_path / "out.gds"
    where = "layers[1]" if named else "--rules layer 10/0"
    message = f"{where}: {kind}_step_um 0.0104 is above {kind}_window_um 0.01"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, path, out, window_um=0.010)
    assert not out.exists()


@pytest.mark.parametrize(
    "heading",
    ["### A window per limit", "### A minimum over a sum of layers"],
)
def test_the_documented_examples_fill_and_meet_their_limits(tmp_path, heading):
    src = write(
        tmp_path / "in.gds", [((2, 0), (10, 10, 14, 12)), ((1, 0), (2, 2, 4, 4))]
    )
    path = rules(tmp_path, text=reference_json(heading))
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 60, 60), window_um=30)["layers"]

    assert e["layer"] == "2/0"
    assert e["fill_shape_count"] > 0
    assert (e["misses"], e["target_reached"]) == ([], True)


def test_the_documented_window_example_holds_in_every_stepped_window(tmp_path):
    src = write(tmp_path / "in.gds", [((2, 0), (10, 10, 14, 12))])
    path = rules(tmp_path, text=reference_json("### A window per limit"))
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 60, 60), window_um=30)["layers"]

    both = fill_in(out, (2, 4))[0] + fill_in(out, (2, 0))[0]
    minimums = [density(both, *w) for w in stepped(0, 0, 60, 60, 50, 10)]
    assert len(minimums) == 6 * 6
    assert min(minimums) >= 0.2 - 1e-9
    maximums = [density(both, *w) for w in stepped(0, 0, 60, 60, 20, 20)]
    assert max(maximums) <= 0.6 + 1e-9
    assert (e["min_window_um"], e["min_step_um"], e["max_window_um"]) == (
        50.0,
        10.0,
        20.0,
    )


def test_the_documented_sum_example_counts_the_named_layer(tmp_path):
    src = write(tmp_path / "in.gds", [((1, 0), (2, 2, 4, 4))])
    path = rules(tmp_path, text=reference_json("### A minimum over a sum of layers"))
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 20, 20), window_um=10)["layers"]

    assert e["sum_min_density"] == {"layers": ["1/0"], "min": 0.3}
    assert e["misses"] == []
    wire, layout = fill_in(out, (1, 0))
    fill, _ = fill_in(out, (2, 4))
    assert density(wire + fill, 0, 0, 10, 10) >= 0.3
    assert layout.find_layer(1, 4) is None


def test_cli_text_names_the_window_of_each_miss(tmp_path, capsys):
    """The minimum is judged over 10 um windows stepped by 5 um, the maximum
    over 5 um ones; only the minimum's window, with a keep-out in it, is a
    miss, and the line says which window it was judged in."""
    src = write(tmp_path / "in.gds", [(NO_FILL, (0, 0, 5, 5))])
    path = rules(
        tmp_path,
        entry(
            exclude_layers=[list(NO_FILL)],
            min_density=0.5,
            min_window_um=10,
            min_step_um=5,
            max_density=0.6,
            max_window_um=5,
        ),
    )
    out = tmp_path / "out.gds"
    argv = [
        "fill",
        str(src),
        "--rules",
        path,
        "--extent",
        "0,0,10,10",
        "--window",
        "10",
        "-o",
        str(out),
    ]

    assert main(argv) == 0
    text = capsys.readouterr().out
    assert "window_um: 10.0" in text
    assert text.count("\nmiss: ") == 1
    assert (
        "miss: 10/0 [0.0, 0.0, 10.0, 10.0] min density_after=0.45 "
        "window=10.0 step=5.0" in text
    )

    assert main([*argv, "--format", "json"]) == 0
    [e] = json.loads(capsys.readouterr().out)["layers"]
    assert (
        e["min_window_um"],
        e["min_step_um"],
        e["max_window_um"],
        e["max_step_um"],
    ) == (
        10.0,
        5.0,
        5.0,
        5.0,
    )
    assert e["misses"] == [
        {"window_um": window(0, 0, 10, 10), "missed": "min", "density_after": 0.45}
    ]
