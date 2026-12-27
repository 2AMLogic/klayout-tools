"""``klt fill --rules``: the rules file and the CLI flags (issue #10983). A
malformed or incomplete file is refused before anything is written; with
``--rules`` neither ``--pdk`` nor the single-valued fill flags apply. The
process is invented (``tests/helpers/fill_rules_fixture.py``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.fill_rules_fixture import (
    FIN,
    GATE,
    NO_FILL,
    entry,
    gate_entry,
    rules,
    run,
    write,
)
from klayout_tools import fill_rules_file
from klayout_tools.cli import main
from klayout_tools.fill import FillError
from klayout_tools.fill_rules_file import load_fill_rules

_REFERENCE = Path(__file__).resolve().parents[1] / "docs" / "cli" / "fill.md"

_BAD_FILES = [
    ("[]", "must decode to a JSON object, got an array"),
    ('{"Process": "x"}', "--rules: unknown key(s) Process"),
    ("{}", "--rules needs a non-empty 'layers' array"),
    ('{"layers": []}', "--rules needs a non-empty 'layers' array"),
    ('{"layers": [5]}', "layers[0] must be a JSON object, got 5"),
    (
        '{"layers": [{}]}',
        "layers[0]: missing layer, fill_layer, spacing_um, fill_size_um",
    ),
    ('{"layers": [{"fill_szie_um": 1}]}', "layers[0]: unknown key(s) fill_szie_um"),
    (
        '{"layers": [{"layer": [10, 0], "fill_layer": [10, 4], "spacing_um": 0, '
        '"fill_size_um": 1, "min_density": 0.6, "max_density": 0.4}]}',
        "layers[0]: min_density 0.6 is above max_density 0.4",
    ),
    (
        '{"layers": [{"layer": [10, 0], "fill_layer": [10, 4], "spacing_um": 0, '
        '"fill_size_um": 1}, {"layer": [10, 0], "fill_layer": [11, 4], '
        '"spacing_um": 0, "fill_size_um": 1}]}',
        "--rules names drawing layer 10/0 twice",
    ),
]

_BAD_ENTRIES = [
    ("layer", [10], "layer must be a [layer, datatype] pair"),
    ("layer", [10, 0, 4], "layer must be a [layer, datatype] pair"),
    ("layer", ["10", 0], "layer must be a [layer, datatype] pair"),
    ("layer", [10.0, 0], "layer must be a [layer, datatype] pair"),
    ("layer", [10, True], "layer must be a [layer, datatype] pair"),
    ("layer", [-1, 0], "layer must be a [layer, datatype] pair"),
    ("layer", [70000, 0], "layer must be a [layer, datatype] pair"),
    ("fill_layer", "10/4", "fill_layer must be a [layer, datatype] pair"),
    ("spacing_um", "0.05", "layers[0]: spacing_um must be a finite number"),
    ("spacing_um", None, "spacing_um must be a finite number"),
    ("spacing_um", 10**400, "spacing_um must be a finite number"),
    ("spacing_um", -1, "spacing_um must be >= 0, got -1"),
    ("fill_size_um", 0, "fill_size_um must be > 0, got 0"),
    ("fill_size_um", [1], "fill_size_um must be a finite number, got [1]"),
    ("fill_size_um", [1, "a"], "fill_size_um[1] must be a finite number"),
    ("fill_size_um", [0.5, -1], "fill_size_um[1] must be > 0, got -1"),
    ("fill_gap_um", -0.1, "fill_gap_um must be >= 0"),
    (
        "grid_um",
        [0.5, 0.4],
        "grid_um[0] 0.5 is below fill_size_um[0] + fill_gap_um[0] (1.0)",
    ),
    (
        "grid_um",
        [2, 0.4],
        "grid_um[1] 0.4 is below fill_size_um[1] + fill_gap_um[1] (1.0)",
    ),
    ("min_density", 0, "min_density must be in (0, 1], got 0"),
    ("max_density", 1.5, "max_density must be in (0, 1], got 1.5"),
    ("min_density", "0.2", "min_density must be in (0, 1], got '0.2'"),
    ("max_density", True, "max_density must be in (0, 1], got True"),
    ("exclude_layers", 90, "exclude_layers must be an array"),
    ("exclude_layers", [[90]], "exclude_layers[0] must be a [layer, datatype] pair"),
    ("exclude_layers", [5], "exclude_layers[0] must be a [layer, datatype] pair"),
    ("exclude_layers", ["90/5"], "exclude_layers[0] must be a [layer, datatype] pair"),
    (
        "exclude_layers",
        [{"layer": [90, 5]}],
        "layers[0]: exclude_layers[0]: missing spacing_um",
    ),
    (
        "exclude_layers",
        [{"spacing_um": 1.0}],
        "layers[0]: exclude_layers[0]: missing layer",
    ),
    (
        "exclude_layers",
        [{"layer": [90, 5], "spacing_um": 1.0, "gap": 1}],
        "layers[0]: exclude_layers[0]: unknown key(s) gap",
    ),
    (
        "exclude_layers",
        [{"layer": 90, "spacing_um": 1.0}],
        "exclude_layers[0].layer must be a [layer, datatype] pair",
    ),
    (
        "exclude_layers",
        [{"layer": [90, 5], "spacing_um": -1}],
        "exclude_layers[0].spacing_um must be >= 0, got -1",
    ),
    (
        "exclude_layers",
        [{"layer": [90, 5], "spacing_um": "1"}],
        "exclude_layers[0].spacing_um must be a finite number",
    ),
    ("spacing_to", [], "layers[0]: spacing_to must be an object"),
    (
        "spacing_to",
        {"20": 1.0},
        "layers[0]: spacing_to key '20' must be \"layer/datatype\"",
    ),
    ("spacing_to", {"20/x": 1.0}, "spacing_to key '20/x' must be"),
    ("spacing_to", {"20/0/4": 1.0}, "spacing_to key '20/0/4' must be"),
    ("spacing_to", {"-1/0": 1.0}, "spacing_to key '-1/0' must be"),
    ("spacing_to", {"70000/0": 1.0}, "spacing_to key '70000/0' must be"),
    (
        "spacing_to",
        {"20/0": -1},
        "layers[0]: spacing_to['20/0'] must be >= 0, got -1",
    ),
    (
        "spacing_to",
        {"20/0": "1"},
        "layers[0]: spacing_to['20/0'] must be a finite number",
    ),
    (
        "spacing_to",
        {"20/0": 1.0, "020/0": 2.0},
        "layers[0]: spacing_to names 20/0 twice",
    ),
    (
        "spacing_to",
        {"10/0": 1.0},
        "layers[0]: spacing_to names the entry's own layer 10/0",
    ),
]


@pytest.mark.parametrize(("text", "message"), _BAD_FILES)
def test_a_malformed_file_is_refused(tmp_path, text, message):
    with pytest.raises(FillError, match=re.escape(message)):
        load_fill_rules(rules(tmp_path, text=text))


@pytest.mark.parametrize(
    ("first", "second", "message"),
    [
        (
            {},
            {"fill_layer": [10, 4]},
            "--rules names fill layer 10/4 twice (layers[0] and layers[1])",
        ),
        (
            {"fill_layer": [20, 0]},
            {},
            "layers[1]: layer 20/0 is the fill_layer of layers[0]",
        ),
        (
            {},
            {"fill_layer": [10, 0]},
            "layers[0]: layer 10/0 is the fill_layer of layers[1]",
        ),
        (
            {},
            {"exclude_layers": [[90, 5], [10, 4]]},
            "layers[1]: exclude_layers[1] 10/4 is the fill_layer of layers[0]",
        ),
        (
            {"exclude_layers": [[20, 4]]},
            {},
            "layers[0]: exclude_layers[0] 20/4 is the fill_layer of layers[1]",
        ),
        (
            {},
            {"spacing_to": {"10/4": 0.3}},
            "layers[1]: spacing_to['10/4'] 10/4 is the fill_layer of layers[0]",
        ),
        (
            {"spacing_to": {"20/4": 0.3}},
            {},
            "layers[0]: spacing_to['20/4'] 20/4 is the fill_layer of layers[1]",
        ),
    ],
)
def test_an_entry_may_not_name_another_entrys_fill_layer(
    tmp_path, first, second, message
):
    """Entries are filled independently, so a shared fill layer would pass a
    maximum without a miss. Refused before anything is written."""
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(max_density=0.3, **first),
        gate_entry(max_density=0.3) | second,
    )
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, path, out)
    assert not out.exists()


def test_an_entry_may_name_its_own_fill_layer(tmp_path):
    """Fill on the drawing layer itself, or a keep-out of the entry's own fill,
    involves no other entry's fill."""
    path = rules(
        tmp_path,
        entry(fill_layer=[10, 0]),
        gate_entry(exclude_layers=[[20, 4]]),
    )

    assert [r.fill_layer for r in load_fill_rules(path)] == [(10, 0), (20, 4)]


def test_a_spacing_to_neighbour_may_fill_onto_its_own_drawing_layer(tmp_path):
    """The neighbour is named by its drawing layer, so its fill layer being
    that layer is no other entry's fill being named."""
    path = rules(
        tmp_path,
        entry(spacing_to={"20/0": 0.3}),
        entry(layer=list(GATE), fill_layer=[20, 0]),
    )

    assert [r.fill_layer for r in load_fill_rules(path)] == [(10, 4), (20, 0)]


def test_keep_out_distances_and_neighbour_spacings_are_read_in_file_order(tmp_path):
    path = rules(
        tmp_path,
        entry(
            exclude_layers=[[91, 0], {"layer": [90, 5], "spacing_um": 1.5}],
            spacing_to={"30/0": 0.3, "20/0": 0.2},
        ),
    )

    [rule] = load_fill_rules(path)

    assert rule.exclude_layers == ((91, 0), (90, 5))
    assert rule.exclude_spacing_um == (0.0, 1.5)
    assert list(rule.spacing_to.items()) == [((30, 0), 0.3), ((20, 0), 0.2)]


@pytest.mark.parametrize(("key", "value", "message"), _BAD_ENTRIES)
def test_a_malformed_entry_is_refused(tmp_path, key, value, message):
    bad = entry()
    bad[key] = value

    with pytest.raises(FillError, match=re.escape(message)):
        load_fill_rules(rules(tmp_path, bad))


def test_a_missing_unreadable_or_non_json_file_is_refused(tmp_path, monkeypatch):
    out = tmp_path / "out.gds"
    src = write(tmp_path / "in.gds")
    with pytest.raises(FillError, match="--rules file not found: .*nope.json"):
        run(src, tmp_path / "nope.json", out)
    with pytest.raises(FillError, match="--rules is not a file:"):
        run(src, tmp_path, out)
    with pytest.raises(FillError, match="not valid JSON: "):
        run(src, rules(tmp_path, text="{not json"), out)

    def refuse(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("builtins.open", refuse)
    with pytest.raises(FillError, match="could not read --rules file"):
        load_fill_rules(str(tmp_path / "rules.json"))


def test_a_fill_size_too_small_for_the_dbu_is_refused(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(fill_size_um=0.0004))
    out = tmp_path / "out.gds"

    with pytest.raises(
        FillError, match=re.escape("--rules layer 10/0: fill_size_um too small")
    ):
        run(src, path, out)
    assert not out.exists()


def _reference_json(heading):
    """The first ``json`` block under ``heading`` in ``docs/cli/fill.md``."""
    section = _REFERENCE.read_text(encoding="utf-8").split(f"\n{heading}\n", 1)[1]
    return section.split("\n```json\n", 1)[1].split("\n```\n", 1)[0]


def _docstring_json():
    """The indented example in the ``fill_rules_file`` module docstring."""
    return re.search(r"::\n\n((?:    .*\n)+)", fill_rules_file.__doc__).group(1)


@pytest.mark.parametrize(
    "example",
    [lambda: _reference_json("## Rules file"), _docstring_json],
    ids=["reference", "docstring"],
)
def test_a_documented_rules_file_fills_and_meets_its_densities(tmp_path, example):
    src = write(tmp_path / "in.gds", [(FIN, (1, 1, 2, 2))])
    path = rules(tmp_path, text=example())

    report = run(
        src, path, tmp_path / "out.gds", extent_um=(0, 0, 10, 10), window_um=5.0
    )

    [layer] = report["layers"]
    assert layer["fill_shape_count"] > 0
    assert layer["misses"] == []


def test_the_documented_report_entry_is_what_a_run_reports(tmp_path):
    src = write(tmp_path / "in.gds", [(FIN, (6, 6, 9, 9)), (NO_FILL, (0, 0, 5, 5))])
    path = rules(
        tmp_path,
        entry(
            exclude_layers=[list(NO_FILL)],
            spacing_to={"20/0": 0.3},
            min_density=0.2,
            max_density=0.3,
        ),
    )

    report = run(
        src, path, tmp_path / "out.gds", extent_um=(0, 0, 10, 10), window_um=5.0
    )

    assert report["layers"] == [json.loads(_reference_json("## JSON"))]


def _cli(*argv):
    return main(["fill", *argv, "--format", "json"])


def test_cli_rules_refuses_magic_input_even_with_a_gds_suffix(tmp_path, capsys):
    src = tmp_path / "in.gds"
    src.write_text("magic\ntech scmos\n<< metal1 >>\nrect 0 0 10 10\n<< end >>\n")
    path = rules(tmp_path, entry())
    out = tmp_path / "out.gds"

    rc = _cli(str(src), "--rules", path, "--extent", "0,0,10,10", "-o", str(out))

    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "fill"
    assert error["message"].startswith("Magic input is not supported:")
    assert not out.exists()


def test_cli_takes_rules_without_a_pdk(tmp_path, capsys):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(), entry(layer=[20, 0], fill_layer=[20, 4]))
    out = tmp_path / "out.gds"

    rc = _cli(
        str(src),
        "--rules",
        path,
        "--layers",
        "[[20,0]]",
        "--extent",
        "0,0,10,10",
        "-o",
        str(out),
    )

    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["pdk"], data["rules"]) == (None, path)
    assert [(e["layer"], e["fill_layer"]) for e in data["layers"]] == [("20/0", "20/4")]


@pytest.mark.parametrize(
    "flags",
    [
        ["--pdk", "sky130"],
        ["--spacing", "1"],
        ["--fill-size", "1"],
        ["--fill-gap", "1"],
        ["--target-density", "0.5"],
    ],
)
def test_cli_refuses_the_pdk_flags_with_rules(tmp_path, capsys, flags):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry())
    out = tmp_path / "out.gds"

    rc = _cli(
        str(src), "--rules", path, "--extent", "0,0,10,10", "-o", str(out), *flags
    )

    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert message.startswith(
        f"--rules does not take {flags[0]}: the rules file carries"
    )
    assert not out.exists()


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (
            ["--extent", "0,0,10,10"],
            "--pdk is required without --rules (supported: sky130, gf180mcu)",
        ),
        (
            ["--pdk", "sky130", "--extent", "0,0,10,10"],
            "--layers is required with --pdk",
        ),
    ],
)
def test_cli_still_needs_pdk_and_layers_together(tmp_path, capsys, argv, message):
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"

    rc = _cli(str(src), *argv, "-o", str(out))

    assert rc == 1
    assert json.loads(capsys.readouterr().err)["error"]["message"] == message


def test_cli_bad_rules_file_exits_1_with_the_envelope(tmp_path, capsys):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, {"layer": [10, 0]})
    out = tmp_path / "out.gds"

    rc = _cli(str(src), "--rules", path, "--extent", "0,0,10,10", "-o", str(out))

    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == "fill"
    assert envelope["error"]["message"] == (
        "--rules layers[0]: missing fill_layer, spacing_um, fill_size_um"
    )
    assert not out.exists()


def test_cli_text_names_the_rules_and_lists_each_miss(tmp_path, capsys):
    src = write(tmp_path / "in.gds", [(FIN, (6, 6, 9, 9))])
    path = rules(tmp_path, entry(max_density=0.3))
    out = tmp_path / "out.gds"

    rc = main(
        [
            "fill",
            str(src),
            "--rules",
            path,
            "--extent",
            "0,0,10,10",
            "--window",
            "5",
            "-o",
            str(out),
        ]
    )

    text = capsys.readouterr().out
    assert rc == 0
    assert f"rules: {path}" in text
    assert "pdk:" not in text
    assert "10/0   10/4      21       0.0900      0.3000  False" in text
    assert "miss: 10/0 [5.0, 5.0, 10.0, 10.0] max density_after=0.36" in text
