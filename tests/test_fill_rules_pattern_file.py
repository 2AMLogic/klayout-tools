"""Rules-file validation and examples for multilayer pattern fill (#11053)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.fill_rules_fixture import (
    FIN,
    FIN_FILL,
    FIN_FILL2,
    GATE,
    GATE_FILL,
    corners,
    entry,
    fill_in,
    level,
    member,
    pattern,
    rules,
    run,
    split_entry,
    write,
)
from klayout_tools import fill_rules_file
from klayout_tools.cli import main
from klayout_tools.fill import FillError
from klayout_tools.fill_rules_file import load_fill_rules

_REFERENCE = Path(__file__).resolve().parents[1] / "docs" / "cli" / "fill.md"
_A = member(FIN_FILL, size_um=(2, 2))


def _file(bad):
    return json.dumps({"patterns": [bad]})


_BAD_PATTERNS = [
    ([], "--rules patterns[0] must be a JSON object, got []"),
    ({"levels": [], "members": []}, "patterns[0]: missing pitch_um"),
    (dict(pattern(_A), grid_um=[1, 1]), "patterns[0]: unknown key(s) grid_um"),
    (pattern(_A, pitch_um=0), "patterns[0]: pitch_um must be > 0, got 0"),
    (pattern(_A, pitch_um=[0.5, -1]), "patterns[0]: pitch_um[1] must be > 0, got -1"),
    (
        pattern(_A, pitch_um="x"),
        "patterns[0]: pitch_um must be a finite number, got 'x'",
    ),
    (pattern(_A, levels=[]), "patterns[0]: levels must be a non-empty array"),
    (pattern(_A, levels=[7]), "patterns[0].levels[0] must be a JSON object, got 7"),
    (
        pattern(_A, levels=[{"layer": [10, 0]}]),
        "levels[0]: missing fill_layer, spacing_um",
    ),
    (
        pattern(_A, levels=[level(fill_size_um=1)]),
        "levels[0]: unknown key(s) fill_size_um",
    ),
    (
        pattern(_A, levels=[level(min_density=0.6, max_density=0.4)]),
        "levels[0]: min_density 0.6 is above max_density 0.4",
    ),
    (
        pattern(_A, levels=[level(exclude_layers=90)]),
        "levels[0]: exclude_layers must be an array",
    ),
    (
        pattern(_A, levels=[level(spacing_um=-1)]),
        "levels[0]: spacing_um must be >= 0, got -1",
    ),
    (pattern(levels=[level()]), "patterns[0]: members must be a non-empty array"),
    (pattern({"fill_layer": [10, 4]}), "members[0]: missing size_um"),
    (pattern(member(offset_um=1, extra=1)), "members[0]: unknown key(s) extra"),
    (pattern(member(size_um=0)), "members[0]: size_um must be > 0, got 0"),
    (
        pattern(member(size_um=[1])),
        "members[0]: size_um must be a finite number, got [1]",
    ),
    (pattern(member(size_um=[1, -1])), "members[0]: size_um[1] must be > 0, got -1"),
    (
        pattern(member(offset_um=[1, "a"])),
        "members[0]: offset_um[1] must be a finite number, got 'a'",
    ),
    (
        pattern(member(offset_um=[1])),
        "members[0]: offset_um must be a finite number, got [1]",
    ),
    (pattern({"fill_layer": [10, 4]}), "members[0]: missing size_um"),
    (
        pattern(member((12, 4), size_um=(2, 2)), levels=[level()]),
        "members[0]: fill_layer 12/4 is not a level of patterns[0]",
    ),
    (
        pattern(_A, levels=[level(), level(GATE, GATE_FILL)]),
        "levels[1]: fill layer 20/4 has no member",
    ),
    (
        pattern(member(FIN_FILL, size_um=(0.5, 4)), pitch_um=(0.4, 4.2)),
        "patterns[0]: pitch_um [0.4, 4.2] is too small: members[0] overlaps itself "
        "on fill layer 10/4 at lattice offset [-1, 0]",
    ),
    (
        pattern(member(FIN_FILL, size_um=(4, 0.5)), pitch_um=(4.2, 0.4)),
        "patterns[0]: pitch_um [4.2, 0.4] is too small: members[0] overlaps itself "
        "on fill layer 10/4 at lattice offset [0, -1]",
    ),
    (
        pattern(member(FIN_FILL, size_um=(4, 4)), pitch_um=(1e-9, 1e-9)),
        "patterns[0]: pitch_um [1e-09, 1e-09] is too small: members[0] overlaps "
        "itself on fill layer 10/4 at lattice offset [-3999999998, -3999999998]",
    ),
    (
        pattern(
            member(FIN_FILL, offset_um=(0, 0), size_um=(0.3, 4)),
            member(FIN_FILL, offset_um=(0.2, 0), size_um=(0.3, 4)),
            pitch_um=(1.0, 4.2),
        ),
        "patterns[0]: members[0] overlaps members[1] on fill layer 10/4",
    ),
    (
        pattern(
            member(FIN_FILL, offset_um=(0, 0), size_um=(0.2, 4)),
            member(FIN_FILL, offset_um=(0.25, 0), size_um=(0.2, 4)),
            pitch_um=(0.4, 4.2),
        ),
        "patterns[0]: pitch_um [0.4, 4.2] is too small: members[0] overlaps "
        "members[1] on fill layer 10/4 at lattice offset [-1, 0]",
    ),
]


@pytest.mark.parametrize(("bad", "message"), _BAD_PATTERNS)
def test_a_pattern_that_cannot_repeat_is_refused(tmp_path, bad, message):
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, rules(tmp_path, text=_file(bad)), out)
    assert not out.exists()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('{"patterns": []}', "--rules needs a non-empty 'patterns' array"),
        (
            '{"layers": [], "patterns": []}',
            "--rules needs a non-empty 'layers' array",
        ),
    ],
)
def test_an_empty_array_is_refused(tmp_path, text, message):
    with pytest.raises(FillError, match=re.escape(message)):
        load_fill_rules(rules(tmp_path, text=text))


@pytest.mark.parametrize(
    ("data", "key"),
    [
        ({"layers": None, "patterns": [pattern(_A)]}, "layers"),
        ({"layers": [entry(fill_layer=[12, 4])], "patterns": None}, "patterns"),
        ({"layers": None}, "layers"),
        ({"patterns": None}, "patterns"),
    ],
)
def test_a_null_array_is_refused_beside_a_valid_one_or_alone(tmp_path, data, key):
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"
    path = rules(tmp_path, text=json.dumps(data))

    with pytest.raises(FillError, match=f"--rules needs a non-empty '{key}' array"):
        run(src, path, out)
    assert not out.exists()


def _nm(*values):
    return tuple(value / 1000 for value in values)


@pytest.mark.parametrize(
    ("first", "second", "pitch", "message"),
    [
        # Clear in um (10.6-31.2, 31.3-41.3 nm); written as 11-32 and 31-41.
        (
            (10.6, 20.6),
            (31.3, 10),
            50,
            "members[0] overlaps members[1] on fill layer 10/4",
        ),
        # Clear in um across tiles (35.6-50.3, next 50.4-60.4 nm); written as
        # 36-51 on a 50 nm pitch, where the next tile starts at 50.
        (
            (0, 10),
            (35.6, 14.7),
            50.4,
            "pitch_um [0.05, 0.03] is too small: members[0] overlaps members[1] "
            "on fill layer 10/4 at lattice offset [-1, 0]",
        ),
    ],
)
def test_an_overlap_made_by_rounding_to_the_dbu_is_refused(
    tmp_path, first, second, pitch, message
):
    """Each member is ``(x offset, width)`` in nm on a 1 nm database unit."""
    members = [
        member(FIN_FILL, offset_um=_nm(x, 0), size_um=_nm(width, 30))
        for x, width in (first, second)
    ]
    path = rules(tmp_path, patterns=[pattern(*members, pitch_um=_nm(pitch, 30))])
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"

    assert load_fill_rules(path).patterns  # legal as written, in um
    expected = f"patterns[0] (snapped to the 0.001 um database grid): {message}"
    with pytest.raises(FillError, match=re.escape(expected)):
        run(src, path, out)
    assert not out.exists()


#: A grid on which a whole number of units is not a short decimal of um.
_FRACTIONAL_DBU = 1 / 3000


def _fill_on_fractional_grid(tmp_path, pitch, *x_spans):
    """``klt fill`` over three 160-unit pitches of an empty layout, with one
    10/4 member per ``(x offset, width)`` in database units and a 20/4 member
    under the first; the exit code and the output path."""
    layout = kdb.Layout()
    layout.dbu = _FRACTIONAL_DBU
    layout.create_cell("TOP")
    src, out = tmp_path / "grid.gds", tmp_path / "out.gds"
    layout.write(str(src))

    def um(units):
        return round(units * _FRACTIONAL_DBU, 9)

    members = [
        member(fill, offset_um=(um(x), 0), size_um=(um(width), 0.1))
        for fill, (x, width) in [(FIN_FILL, span) for span in x_spans]
        + [(GATE_FILL, x_spans[0])]
    ]
    path = rules(tmp_path, patterns=[pattern(*members, pitch_um=(um(pitch), 0.1))])
    code = main(
        ["fill", str(src), "--rules", path, "--extent", "0,0,0.16,0.1"]
        + ["--window", "0.1", "-o", str(out), "--format", "json"]
    )
    return code, out


def test_members_that_meet_on_a_fractional_grid_touch(tmp_path, capsys):
    code, out = _fill_on_fractional_grid(tmp_path, 159.6, (0, 79.8), (79.8, 79.8))

    assert code == 0
    assert json.loads(capsys.readouterr().out)["patterns"][0]["placement_count"] == 3
    fill, _layout = fill_in(out, FIN_FILL)
    assert sorted((p.bbox().left, p.bbox().right) for p in fill.each()) == [
        (left, left + 80) for left in range(0, 480, 80)
    ]


@pytest.mark.parametrize(
    ("pitch", "spans", "message"),
    [
        (159.6, [(10.6, 68.6), (79.3, 79.8)], "members[0] overlaps members[1]"),
        (159.4, [(0, 79.8), (79.8, 79.55)], "at lattice offset [-1, 0]"),
    ],
)
def test_a_one_unit_overlap_on_a_fractional_grid_is_refused(
    tmp_path, capsys, pitch, spans, message
):
    code, out = _fill_on_fractional_grid(tmp_path, pitch, *spans)

    assert code == 1
    error = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "database grid" in error and message in error
    assert not out.exists()


def test_touching_members_and_replicas_are_legal_and_layers_may_overlap(tmp_path):
    """Members of one layer may touch each other and their own replicas, and
    members on different layers may overlap: only same-layer replicas with
    positive area in common are refused."""
    touching = pattern(
        member(FIN_FILL, offset_um=(0, 0), size_um=(0.2, 4)),
        member(FIN_FILL, offset_um=(0.2, 0), size_um=(0.2, 4)),
        member(GATE_FILL, offset_um=(0.1, 0), size_um=(0.2, 4)),
        pitch_um=(0.4, 4.2),
    )
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"

    [pat] = run(
        src, rules(tmp_path, patterns=[touching]), out, extent_um=(0, 0, 0.4, 4)
    )["patterns"]

    assert pat["placement_count"] == 1
    assert corners(out, FIN_FILL) == [(0, 0, 0.2, 4), (0.2, 0, 0.4, 4)]
    assert corners(out, GATE_FILL) == [(0.1, 0, 0.3, 4)]


@pytest.mark.parametrize(
    ("entries", "patterns", "message"),
    [
        (
            [entry()],
            [pattern(_A)],
            "--rules names fill layer 10/4 twice (layers[0] and patterns[0].levels[0])",
        ),
        (
            [split_entry()],
            [pattern(member(FIN_FILL2))],
            "--rules names fill layer 10/5 twice (layers[0] and patterns[0].levels[0])",
        ),
        (
            [split_entry()],
            [pattern(member(GATE_FILL), levels=[level(FIN_FILL2, GATE_FILL)])],
            "patterns[0].levels[0]: layer 10/5 is the fill_layer of layers[0]",
        ),
        (
            [split_entry()],
            [
                pattern(
                    member(GATE_FILL),
                    levels=[level(GATE, GATE_FILL, exclude_layers=[[10, 5]])],
                )
            ],
            "patterns[0].levels[0]: exclude_layers[0] 10/5 is the fill_layer "
            "of layers[0]",
        ),
        (
            [],
            [pattern(_A), pattern(_A)],
            "--rules names fill layer 10/4 twice "
            "(patterns[0].levels[0] and patterns[1].levels[0])",
        ),
        (
            [],
            [pattern(_A, levels=[level(), level(GATE, FIN_FILL)])],
            "--rules names fill layer 10/4 twice "
            "(patterns[0].levels[0] and patterns[0].levels[1])",
        ),
        (
            [entry(fill_layer=[12, 4], exclude_layers=[[10, 4]])],
            [pattern(_A)],
            "layers[0]: exclude_layers[0] 10/4 is the fill_layer "
            "of patterns[0].levels[0]",
        ),
        (
            [entry(layer=[10, 4], fill_layer=[12, 4])],
            [pattern(_A)],
            "layers[0]: layer 10/4 is the fill_layer of patterns[0].levels[0]",
        ),
        (
            [entry(fill_layer=[12, 4])],
            [
                pattern(
                    member((10, 4), size_um=(2, 2)), levels=[level((12, 4), (10, 4))]
                )
            ],
            "patterns[0].levels[0]: layer 12/4 is the fill_layer of layers[0]",
        ),
        (
            [],
            [
                pattern(_A),
                pattern(
                    member((12, 4), size_um=(2, 2)),
                    levels=[level((11, 0), (12, 4), exclude_layers=[[10, 4]])],
                ),
            ],
            "patterns[1].levels[0]: exclude_layers[0] 10/4 is the fill_layer "
            "of patterns[0].levels[0]",
        ),
    ],
)
def test_no_entry_or_level_shares_a_fill_layer_with_another(
    tmp_path, entries, patterns, message
):
    """A pattern's level owns its fill layer as an ordinary entry does, so a
    pattern and an ordinary rule never both write one layer. Refused before
    anything is written."""
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, rules(tmp_path, *entries, patterns=patterns), out)
    assert not out.exists()


def test_a_level_may_name_its_own_fill_layer_and_share_a_drawing_layer(tmp_path):
    """Fill on the drawing layer itself involves no other entry's fill, and
    a drawing layer may be read by an ordinary entry and a level alike."""
    path = rules(
        tmp_path,
        entry(fill_layer=[12, 4]),
        patterns=[
            pattern(
                member(FIN_FILL, size_um=(2, 2)),
                levels=[level(FIN_FILL, FIN_FILL)],
                pitch_um=(5, 5),
            )
        ],
    )
    loaded = load_fill_rules(path)

    assert [r.fill_layers for r in loaded.layers] == [((12, 4),)]
    assert [lv.fill_layer for lv in loaded.patterns[0].levels] == [(10, 4)]
    report = run(write(tmp_path / "in.gds"), path, tmp_path / "out.gds", layers=[FIN])
    assert [e["fill_layer"] for e in report["layers"]] == ["12/4"]
    assert report["patterns"] == []


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (
            pattern(member(size_um=(0.0002, 0.5)), pitch_um=(0.0004, 1)),
            "--rules patterns[0]: pitch_um too small to represent at this dbu",
        ),
        (
            pattern(member(size_um=(0.0004, 1)), pitch_um=(1, 2)),
            "--rules patterns[0].members[0]: size_um too small "
            "to represent at this dbu",
        ),
    ],
)
def test_a_pattern_too_small_for_the_dbu_is_refused(tmp_path, bad, message):
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, rules(tmp_path, patterns=[bad]), out)
    assert not out.exists()


def test_an_error_after_a_layers_filter_names_the_pattern_by_its_file_index(
    tmp_path,
):
    skipped = pattern(_A)
    chosen = pattern(member(GATE_FILL, size_um=(0.0001, 1)), pitch_um=(2, 2))
    path = rules(tmp_path, patterns=[skipped, chosen])
    out = tmp_path / "out.gds"

    message = "--rules patterns[1].members[0]: size_um too small"
    with pytest.raises(FillError, match=re.escape(message)):
        run(write(tmp_path / "in.gds"), path, out, layers=[GATE])
    assert not out.exists()


def _reference_json(heading):
    """The first ``json`` block under ``heading`` in ``docs/cli/fill.md``."""
    section = _REFERENCE.read_text(encoding="utf-8").split(f"\n{heading}\n", 1)[1]
    return section.split("\n```json\n", 1)[1].split("\n```\n", 1)[0]


def test_the_documented_pattern_file_fills_as_its_report_example(tmp_path):
    """The window at 5, 0 of the example starts with 10/4 at 16%, so a tile
    there would pass its 30% cap: that site is skipped and the other is
    placed whole. The report is the documented one."""
    src = write(tmp_path / "in.gds", [(FIN_FILL, (8, 3, 10, 5))])
    path = rules(tmp_path, text=_reference_json("### Patterns"))

    report = run(src, path, tmp_path / "out.gds", extent_um=(0, 0, 10, 5), window_um=5)

    assert report["layers"] == []
    assert report["patterns"] == [
        json.loads(_reference_json("### Patterns in the report"))
    ]


def test_the_docstring_pattern_fills(tmp_path):
    examples = re.findall(r"::\n\n((?:    .*\n)+)", fill_rules_file.__doc__)
    assert len(examples) == 2
    src = write(tmp_path / "in.gds")

    report = run(
        src,
        rules(tmp_path, text=examples[1]),
        tmp_path / "out.gds",
        extent_um=(0, 0, 2, 4),
    )

    [pat] = report["patterns"]
    assert pat["placement_count"] == 5
    assert [(e["fill_layer"], e["fill_shape_count"]) for e in pat["levels"]] == [
        ("10/4", 5),
        ("11/4", 5),
    ]
