"""``klt fill --rules``: the rules file and the CLI flags (issue #10983). A
malformed or incomplete file is refused before anything is written; with
``--rules`` neither ``--pdk`` nor the single-valued fill flags apply. The
``enclosed_by`` groups and their dependencies are checked over the whole
file too (issue #11066). The process is invented
(``tests/helpers/fill_rules_fixture.py``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.fill_rules_fixture import (
    FIN,
    FIN_FILL,
    NO_FILL,
    VIA_FILL,
    entry,
    gate_entry,
    rules,
    run,
    via_entry,
    write,
)
from klayout_tools import fill_rules_file
from klayout_tools.cli import main
from klayout_tools.fill import FillError
from klayout_tools.fill_rules_file import (
    fill_order,
    load_fill_rules,
    parse_fill_rules,
)

_REFERENCE = Path(__file__).resolve().parents[1] / "docs" / "cli" / "fill.md"

#: A group naming the fill layer of the entry after it in the file.
_GROUP = {"fill_layer": list(FIN_FILL), "margin_um": 0.1}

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
    ("enclosed_by", 5, "layers[0]: enclosed_by must be an array of groups, got 5"),
    ("enclosed_by", [5], "layers[0]: enclosed_by[0] must be a JSON object, got 5"),
    ("enclosed_by", [{}], "layers[0]: enclosed_by[0]: missing fill_layer, margin_um"),
    (
        "enclosed_by",
        [{"fill_layer": [20, 4]}],
        "layers[0]: enclosed_by[0]: missing margin_um",
    ),
    (
        "enclosed_by",
        [{"margin_um": 0.1}],
        "layers[0]: enclosed_by[0]: missing fill_layer",
    ),
    (
        "enclosed_by",
        [dict(_GROUP, margin=1)],
        "layers[0]: enclosed_by[0]: unknown key(s) margin",
    ),
    (
        "enclosed_by",
        [{"fill_layer": [20], "margin_um": 0.1}],
        "layers[0]: enclosed_by[0].fill_layer must be a [layer, datatype] pair",
    ),
    (
        "enclosed_by",
        [{"fill_layer": [20, 4], "margin_um": -1}],
        "layers[0]: enclosed_by[0].margin_um must be >= 0, got -1",
    ),
    (
        "enclosed_by",
        [{"fill_layer": [20, 4], "margin_um": "0.1"}],
        "layers[0]: enclosed_by[0].margin_um must be a finite number",
    ),
    (
        "enclosed_by",
        [dict(_GROUP, drawn_layers=40)],
        "layers[0]: enclosed_by[0].drawn_layers must be an array of",
    ),
    (
        "enclosed_by",
        [dict(_GROUP, drawn_layers=[[40]])],
        "layers[0]: enclosed_by[0].drawn_layers[0] must be a [layer, datatype] pair",
    ),
]

#: Files whose ``enclosed_by`` dependencies are refused, in file order.
_BAD_DEPENDENCIES = [
    (
        [gate_entry(enclosed_by=[{"fill_layer": list(VIA_FILL), "margin_um": 0.1}])],
        "--rules layers[0]: enclosed_by[0] fill_layer 30/4 is no entry's fill_layer",
    ),
    (
        [entry(enclosed_by=[{"fill_layer": list(FIN_FILL), "margin_um": 0.1}])],
        "--rules layers[0]: enclosed_by[0] fill_layer 10/4 is this entry's own "
        "fill_layer",
    ),
    (
        [
            gate_entry(enclosed_by=[dict(_GROUP, drawn_layers=[list(VIA_FILL)])]),
            via_entry(),
        ],
        "--rules layers[0]: enclosed_by[0].drawn_layers[0] 30/4 is the "
        "fill_layer of layers[1]",
    ),
    (
        [
            gate_entry(enclosed_by=[_GROUP]),
            entry(enclosed_by=[{"fill_layer": [20, 4], "margin_um": 0.1}]),
        ],
        "--rules: enclosed_by forms a cycle among 20/0, 10/0",
    ),
    (
        [
            entry(enclosed_by=[{"fill_layer": [20, 4], "margin_um": 0.1}]),
            gate_entry(enclosed_by=[{"fill_layer": list(VIA_FILL), "margin_um": 0.1}]),
            via_entry(enclosed_by=[{"fill_layer": list(FIN_FILL), "margin_um": 0.1}]),
        ],
        "--rules: enclosed_by forms a cycle among 10/0, 20/0, 30/0",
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


def _docstring_examples():
    """The indented ``::`` examples in the ``fill_rules_file`` docstring."""
    return [
        matched.group(1)
        for matched in re.finditer(r"::\n\n((?:    .*\n)+)", fill_rules_file.__doc__)
    ]


def _docstring_json():
    """The first example in the ``fill_rules_file`` module docstring."""
    return _docstring_examples()[0]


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
        entry(exclude_layers=[list(NO_FILL)], min_density=0.2, max_density=0.3),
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


@pytest.mark.parametrize(("entries", "message"), _BAD_DEPENDENCIES)
def test_an_invalid_enclosure_dependency_is_refused_over_the_whole_file(
    tmp_path, entries, message
):
    """A group naming a fill layer no entry fills, its own, another entry's
    among its drawn layers, or a cycle: refused before anything is written,
    and under ``--layers`` too."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, *entries)
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, path, out)
    assert not out.exists()
    with pytest.raises(FillError, match=re.escape(message)):
        run(src, path, out, layers=[(20, 0)])
    assert not out.exists()


def test_a_group_may_name_the_entrys_own_fill_layer_among_its_drawn_layers(tmp_path):
    """Only a group's ``fill_layer`` is a dependency. Its drawn layers are
    read from the input, so the entry's own fill among them is no other
    entry's business, as for ``exclude_layers``."""
    group = {"fill_layer": [20, 4], "margin_um": 0, "drawn_layers": [list(FIN_FILL)]}
    path = rules(tmp_path, gate_entry(), entry(enclosed_by=[group]))

    [dependent] = [r for r in load_fill_rules(path) if r.layer == FIN]
    [other] = [r for r in load_fill_rules(path) if r.layer != FIN]
    assert (dependent.enclosed_by[0].drawn_layers, other.enclosed_by) == (
        (FIN_FILL,),
        (),
    )


def test_cli_layers_omitting_a_producer_exits_1_with_the_envelope(tmp_path, capsys):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(), gate_entry(enclosed_by=[_GROUP]))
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

    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert (envelope["schema_version"], envelope["error"]["command"]) == (1, "fill")
    assert envelope["error"]["message"] == (
        "--layers omits 10/0, whose fill on 10/4 must enclose the fill of "
        "20/0 (enclosed_by[0])"
    )
    assert not out.exists()


def test_fill_order_takes_the_first_ready_entry_in_file_order():
    """40/0 needs 10/4 and 20/4, 50/0 needs 20/4: 20/0 goes first, then
    50/0, then 10/0, which unblocks 40/0. Entries without groups keep the
    file order and carry none."""

    def needs(*fill_layers):
        return [{"fill_layer": list(lay), "margin_um": 0} for lay in fill_layers]

    ordered = fill_order(
        parse_fill_rules(
            {
                "layers": [
                    entry(
                        layer=[40, 0],
                        fill_layer=[40, 4],
                        enclosed_by=needs(FIN_FILL, (20, 4)),
                    ),
                    entry(
                        layer=[50, 0], fill_layer=[50, 4], enclosed_by=needs((20, 4))
                    ),
                    gate_entry(),
                    entry(),
                ]
            }
        )
    )

    assert [r.name for r in ordered] == ["20/0", "50/0", "10/0", "40/0"]
    assert [r.enclosed_by for r in ordered if r.layer in (FIN, (20, 0))] == [(), ()]


def test_the_documented_enclosure_examples_are_valid_and_reorder_the_entries(
    tmp_path,
):
    """The docstring's file lists a via above the producer it names; the
    reference's via names two producers, one with a drawn layer."""
    docstring = load_fill_rules(rules(tmp_path, text=_docstring_examples()[1]))

    assert [r.name for r in docstring] == ["3/0", "1/0"]
    assert [r.name for r in fill_order(docstring)] == ["1/0", "3/0"]
    assert [vars(g) for g in docstring[0].enclosed_by] == [
        {"fill_layer": (1, 4), "drawn_layers": (), "margin_um": 0.07}
    ]

    via = json.loads(_reference_json("### Enclosure"))
    reference = load_fill_rules(
        rules(
            tmp_path,
            via,
            {"layer": [1, 0], "fill_layer": [1, 4], "spacing_um": 0, "fill_size_um": 1},
            {"layer": [2, 0], "fill_layer": [2, 4], "spacing_um": 0, "fill_size_um": 1},
        )
    )

    assert [r.name for r in reference] == ["3/0", "1/0", "2/0"]
    assert [r.name for r in fill_order(reference)] == ["1/0", "2/0", "3/0"]
    assert [vars(g) for g in reference[0].enclosed_by] == [
        {"fill_layer": (1, 4), "drawn_layers": ((1, 0),), "margin_um": 0.07},
        {"fill_layer": (2, 4), "drawn_layers": (), "margin_um": 0.07},
    ]
