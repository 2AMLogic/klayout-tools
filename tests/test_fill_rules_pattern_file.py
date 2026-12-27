"""Rules-file validation and examples for multilayer pattern fill (#11053)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.fill_rules_fixture import (
    FIN,
    FIN_FILL,
    GATE,
    GATE_FILL,
    corners,
    entry,
    level,
    member,
    pattern,
    rules,
    run,
    write,
)
from klayout_tools import fill_rules_file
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

    assert [r.fill_layer for r in loaded.layers] == [(12, 4)]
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
