"""Named-clearance leases for ``klt economy --leases`` (issue #8991).

Fixtures are generated with ``klayout.db`` inside the tests (the
``tests/test_economy.py`` convention). The main one is the issue's own
reproduction: a 404 x 104 um ``TOP`` holding a 4 um perimeter ring drawn at
top level and three 100 x 100 um children ``A``, ``B``, ``C``, so the A|B gap
is 90 um and the B|C gap is 6 um while every whole-bbox AREA-EFF bound passes.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.economy import EconomyError, economy_report

AB_LEASE = {
    "name": "A|B",
    "between": ["A[0].right", "B[0].left"],
    "min_um": 8,
    "max_um": 18,
}
ROW_KEYS = {"name", "between", "measured_um", "min_um", "max_um", "status"}


def _make_lease_layout(path, xs=(4000, 194000, 300000)):
    """The issue's reproduction at dbu = 0.001: ``TOP`` is 404 x 104 um with
    a 4 um perimeter ring on layer 1/0; 100 x 100 um children ``A``, ``B``,
    ``C`` sit at y = 4 and x = ``xs`` (named ``A[0]``, ``B[0]``, ``C[0]``)."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    li = layout.layer(1, 0)
    top = layout.create_cell("TOP")
    for box in (
        (0, 0, 404000, 4000),
        (0, 100000, 404000, 104000),
        (0, 4000, 4000, 100000),
        (400000, 4000, 404000, 100000),
    ):
        top.shapes(li).insert(kdb.Box(*box))
    for name, x in zip("ABC", xs, strict=True):
        cell = layout.create_cell(name)
        cell.shapes(li).insert(kdb.Box(0, 0, 100000, 100000))
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(x, 4000)))
    layout.write(str(path))
    return str(path)


def _make_wrapper_layout(path):
    """``TOP`` holding wrapper ``COMP`` (leaves ``A`` at x = 0..2 um and ``B``
    at x = 5..7 um, both 1 um tall) beside a 1 um ``GUARD`` square at x = 10.
    Without ``flatten_wrappers`` the children are ``COMP[0]`` and
    ``GUARD[0]``; with it, ``COMP[0]/A[0]``, ``COMP[0]/B[0]``, ``GUARD[0]``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    li = layout.layer(1, 0)
    leaves = {}
    for name, x in (("A", 0), ("B", 5000)):
        cell = layout.create_cell(name)
        cell.shapes(li).insert(kdb.Box(0, 0, 2000, 1000))
        leaves[name] = (cell.cell_index(), x)
    guard = layout.create_cell("GUARD")
    guard.shapes(li).insert(kdb.Box(0, 0, 1000, 1000))
    comp = layout.create_cell("COMP")
    for index, x in leaves.values():
        comp.insert(kdb.CellInstArray(index, kdb.Trans(x, 0)))
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(comp.cell_index(), kdb.Trans(0, 0)))
    top.insert(kdb.CellInstArray(guard.cell_index(), kdb.Trans(10000, 0)))
    layout.write(str(path))
    return str(path)


def _leases(tmp_path, leases, raw=None):
    path = tmp_path / "leases.json"
    path.write_text(raw if raw is not None else json.dumps({"leases": leases}))
    return str(path)


def _block(gds, leases, **kwargs):
    return economy_report(gds, leases=leases, **kwargs)["leases"]


# --- verdicts ---------------------------------------------------------------


def test_reproduction_90um_gap_is_above_max(tmp_path):
    gds = _make_lease_layout(tmp_path / "top.gds")
    assert _block(gds, _leases(tmp_path, [AB_LEASE])) == {
        "leases": [
            {
                "name": "A|B",
                "between": ["A[0].right", "B[0].left"],
                "measured_um": 90.0,
                "min_um": 8.0,
                "max_um": 18.0,
                "status": "above_max",
            }
        ],
        "status": "fail",
    }


def test_below_min_and_inclusive_bounds(tmp_path):
    gds = _make_lease_layout(tmp_path / "top.gds")
    leases = _leases(
        tmp_path,
        [
            {"name": "B|C", "between": ["B[0].right", "C[0].left"], "min_um": 8},
            {"name": "ring|A", "between": ["bbox.left", "A[0].left"], "min_um": 4},
            {"name": "C|ring", "between": ["C[0].right", "bbox.right"], "max_um": 4},
            {"name": "A.top", "between": ["A[0].top", "bbox.top"], "max_um": 0},
        ],
    )
    block = _block(gds, leases)
    assert [row["status"] for row in block["leases"]] == [
        "below_min",
        "pass",
        "pass",
        "pass",
    ]
    assert [row["measured_um"] for row in block["leases"]] == [6.0, 4.0, 4.0, 0.0]
    assert block["leases"][0]["min_um"] == 8.0
    assert block["leases"][0]["max_um"] is None
    assert block["leases"][1]["max_um"] is None
    assert block["leases"][2]["min_um"] is None
    assert block["status"] == "fail"
    assert set(block) == {"leases", "status"}
    assert all(set(row) == ROW_KEYS for row in block["leases"])


def test_row_order_is_file_order(tmp_path):
    gds = _make_lease_layout(tmp_path / "top.gds")
    leases = _leases(
        tmp_path,
        [
            {"name": "z", "between": ["bbox.left", "bbox.right"], "max_um": 404},
            {"name": "a", "between": ["bbox.left", "A[0].left"], "max_um": 4},
        ],
    )
    block = _block(gds, leases)
    assert [row["name"] for row in block["leases"]] == ["z", "a"]
    assert block["leases"][0]["measured_um"] == 404.0
    assert block["status"] == "pass"


def test_reversed_and_overlapping_selectors_measure_negative(tmp_path):
    gds = _make_lease_layout(tmp_path / "top.gds")
    reversed_lease = {
        "name": "B<A",
        "between": ["B[0].left", "A[0].right"],
        "min_um": 8,
    }
    row = _block(gds, _leases(tmp_path, [reversed_lease]))["leases"][0]
    assert row["measured_um"] == -90.0
    assert row["status"] == "below_min"

    overlap = _make_lease_layout(tmp_path / "overlap.gds", xs=(4000, 99000, 300000))
    max_only = {"name": "A|B", "between": AB_LEASE["between"], "max_um": 18}
    row = _block(overlap, _leases(tmp_path, [max_only]))["leases"][0]
    assert (row["measured_um"], row["status"]) == (-5.0, "pass")
    ab_only_min = {"name": "A|B", "between": AB_LEASE["between"], "min_um": 0}
    row = _block(overlap, _leases(tmp_path, [ab_only_min]))["leases"][0]
    assert (row["measured_um"], row["status"]) == (-5.0, "below_min")


def test_edges_are_in_top_cell_coordinates(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.001
    li = layout.layer(1, 0)
    rotated = layout.create_cell("R")
    rotated.shapes(li).insert(kdb.Box(0, 0, 2000, 10000))
    top = layout.create_cell("TOP")
    top.insert(
        kdb.CellInstArray(rotated.cell_index(), kdb.Trans(kdb.Trans.R90, 100000, 20000))
    )
    gds = str(tmp_path / "rot.gds")
    layout.write(gds)
    leases = _leases(
        tmp_path,
        [
            {"name": "R|ring", "between": ["R[0].top", "bbox.top"], "max_um": 0},
            {"name": "R_h", "between": ["R[0].bottom", "R[0].top"], "max_um": 2},
            {"name": "R_w", "between": ["R[0].left", "R[0].right"], "max_um": 10},
        ],
    )
    block = _block(gds, leases)
    assert [row["measured_um"] for row in block["leases"]] == [0.0, 2.0, 10.0]
    assert block["status"] == "pass"


def test_same_instance_and_vertical_edges(tmp_path):
    gds = _make_lease_layout(tmp_path / "top.gds")
    leases = _leases(
        tmp_path,
        [
            {"name": "A_width", "between": ["A[0].left", "A[0].right"], "max_um": 100},
            {"name": "A_height", "between": ["A[0].bottom", "A[0].top"], "max_um": 100},
        ],
    )
    block = _block(gds, leases)
    assert [row["measured_um"] for row in block["leases"]] == [100.0, 100.0]
    assert block["status"] == "pass"


def test_empty_lease_list_passes(tmp_path):
    gds = _make_lease_layout(tmp_path / "top.gds")
    assert _block(gds, _leases(tmp_path, [])) == {"leases": [], "status": "pass"}


def test_block_absent_without_leases(tmp_path):
    gds = _make_lease_layout(tmp_path / "top.gds")
    assert "leases" not in economy_report(gds)


# --- selector resolution ----------------------------------------------------


def test_glob_must_match_exactly_one_instance(tmp_path):
    gds = _make_lease_layout(tmp_path / "top.gds")
    ok = {"name": "glob", "between": ["A[0].right", "B*.left"], "max_um": 18}
    assert _block(gds, _leases(tmp_path, [ok]))["leases"][0]["measured_um"] == 90.0
    bracket = {"name": "glob", "between": ["A[[]0].right", "B*.left"], "max_um": 18}
    assert _block(gds, _leases(tmp_path, [bracket]))["leases"][0]["measured_um"] == 90.0

    ambiguous = {"name": "glob", "between": ["A[0].right", "[AB]*.left"], "max_um": 18}
    with pytest.raises(
        EconomyError, match="is ambiguous \\(matches A\\[0\\], B\\[0\\]\\)"
    ):
        economy_report(gds, leases=_leases(tmp_path, [ambiguous]))


def test_names_follow_flatten_wrappers(tmp_path):
    gds = _make_wrapper_layout(tmp_path / "w.gds")
    between = ["COMP[0]/A[0].right", "COMP[0]/B[0].left"]
    leases = _leases(tmp_path, [{"name": "A|B", "between": between, "max_um": 18}])

    with pytest.raises(EconomyError, match="COMP\\[0\\]/A\\[0\\].right"):
        economy_report(gds, leases=leases)

    report = economy_report(gds, leases=leases, attribute=True, flatten_wrappers=True)
    assert report["leases"]["leases"][0]["measured_um"] == 3.0
    names = {child["name"] for child in report["attribution"]["children"]}
    assert set(names) == {"COMP[0]/A[0]", "COMP[0]/B[0]", "GUARD[0]"}


def test_what_if_edits_are_judged(tmp_path):
    gds = _make_lease_layout(tmp_path / "top.gds")
    leases = _leases(tmp_path, [AB_LEASE])
    moves = tmp_path / "moves.json"
    moves.write_text(json.dumps({"moves": [{"instance": "B", "dx_um": -78}]}))
    assert _block(gds, leases)["leases"][0]["status"] == "above_max"
    block = _block(gds, leases, what_if=str(moves))
    assert block["leases"][0]["measured_um"] == 12.0
    assert block["leases"][0]["status"] == "pass"
    assert block["status"] == "pass"


# --- errors: each names the lease, exit 1, nothing on stdout ----------------


@pytest.mark.parametrize(
    "lease, message",
    [
        (
            {"name": "L", "between": ["NOPE.left", "bbox.right"], "max_um": 1},
            "selector 'NOPE.left' matches no instance in top cell 'TOP'",
        ),
        (
            {"name": "L", "between": ["X*.left", "bbox.right"], "max_um": 1},
            "selector 'X*.left' matches no instance",
        ),
        (
            {"name": "L", "between": ["[AB]*.left", "bbox.right"], "max_um": 1},
            "is ambiguous (matches A[0], B[0])",
        ),
        (
            {"name": "L", "between": ["A[0].right", "B[0].top"], "max_um": 1},
            "'A[0].right' and 'B[0].top' are not on the same axis",
        ),
        (
            {"name": "L", "between": ["A[0].middle", "bbox.right"], "max_um": 1},
            "'A[0].middle' has an unknown edge 'middle'",
        ),
        (
            {"name": "L", "between": ["A[0]", "bbox.right"], "max_um": 1},
            "'A[0]' is not '<instance>.<edge>'",
        ),
        ({"name": "L", "between": ["A[0].right"], "max_um": 1}, ".between"),
        ({"name": "L", "between": "A[0].right", "max_um": 1}, ".between"),
        ({"name": "L", "between": ["A[0].right", "bbox.left"]}, "min_um or max_um"),
        (
            {
                "name": "L",
                "between": ["A[0].right", "bbox.left"],
                "min_um": 18,
                "max_um": 8,
            },
            "min_um (18.0) must be <= max_um (8.0)",
        ),
        (
            {
                "name": "L",
                "between": ["A[0].right", "bbox.left"],
                "min_um": "wide",
            },
            "min_um must be a number, got 'wide'",
        ),
        (
            {
                "name": "L",
                "between": ["A[0].right", "bbox.left"],
                "max_um": 10**400,
            },
            "max_um must be finite, got",
        ),
        (
            {"name": "L", "between": ["A[0].right", "bbox.left"], "max_um": 1e308},
            "max_um (1e+308) is too large to express in dbu",
        ),
    ],
)
def test_bad_lease_names_the_lease(tmp_path, capsys, lease, message):
    gds = _make_lease_layout(tmp_path / "top.gds")
    argv = ["economy", gds, "--leases", _leases(tmp_path, [lease])]
    assert main(argv + ["--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["message"].startswith(
        "lease 'L' (leases[0])"
    )
    assert message in captured.err
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert message in captured.err


def test_duplicate_lease_name(tmp_path, capsys):
    gds = _make_lease_layout(tmp_path / "top.gds")
    leases = _leases(tmp_path, [AB_LEASE, AB_LEASE])
    assert main(["economy", gds, "--leases", leases]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "lease 'A|B' (leases[1]) is named more than once" in captured.err


@pytest.mark.parametrize(
    "raw, message",
    [
        ("{not json", "could not read leases file"),
        ("[]", "leases file must be a JSON object"),
        ("{}", "leases file must have a 'leases' list"),
        ('{"leases": {}}', "leases file must have a 'leases' list"),
        ('{"lease": []}', "leases file has unknown key(s): lease"),
        ('{"leases": [1]}', "leases[0] must be an object"),
        (
            '{"leases": [{"name": "", "between": [], "max_um": 1}]}',
            "leases[0].name must be a non-empty string",
        ),
        (
            '{"leases": [{"between": ["a.left", "b.left"], "max_um": 1}]}',
            "leases[0].name must be a non-empty string",
        ),
        (
            '{"leases": [{"name": "L", "between": ["a.left", "b.left"], "tol": 1}]}',
            "leases[0] has unknown key(s): tol",
        ),
    ],
)
def test_malformed_lease_file(tmp_path, capsys, raw, message):
    gds = _make_lease_layout(tmp_path / "top.gds")
    assert main(["economy", gds, "--leases", _leases(tmp_path, None, raw=raw)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert message in captured.err


def test_missing_lease_file(tmp_path, capsys):
    gds = _make_lease_layout(tmp_path / "top.gds")
    missing = str(tmp_path / "nope.json")
    assert main(["economy", gds, "--leases", missing, "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["message"] == (
        f"leases file not found: {missing}"
    )


# --- CLI --------------------------------------------------------------------


def test_cli_json_leases_sits_beside_budget(tmp_path, capsys):
    gds = _make_lease_layout(tmp_path / "top.gds")
    leases = _leases(tmp_path, [AB_LEASE])
    argv = ["economy", gds, "--leases", leases, "--budget-um2", "1", "--format", "json"]
    assert main(argv) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["budget"]["status"] == "fail"
    assert payload["leases"]["leases"][0]["status"] == "above_max"
    keys = list(payload)
    assert keys.index("leases") == keys.index("budget") + 1
    assert keys[-1] == "provenance"


def test_cli_text_leases_beside_budget(tmp_path, capsys):
    gds = _make_lease_layout(tmp_path / "top.gds")
    leases = _leases(tmp_path, [AB_LEASE])
    argv = ["economy", gds, "--leases", leases, "--budget-um2", "1"]
    assert main(argv) == 0
    lines = capsys.readouterr().out.splitlines()
    budget = next(i for i, line in enumerate(lines) if line.startswith("budget:"))
    assert lines[budget + 1] == "leases: fail (1 lease(s))"
    assert lines[budget + 2] == (
        "  A|B: A[0].right -> B[0].left  measured=90.000 um  [min=8, max=18]  above_max"
    )


def test_cli_text_passing_lease(tmp_path, capsys):
    gds = _make_lease_layout(tmp_path / "top.gds")
    leases = _leases(
        tmp_path,
        [{"name": "ring|A", "between": ["bbox.left", "A[0].left"], "max_um": 4}],
    )
    assert main(["economy", gds, "--leases", leases]) == 0
    out = capsys.readouterr().out
    assert "leases: pass (1 lease(s))" in out
    assert "  ring|A: bbox.left -> A[0].left  measured=4.000 um  [max=4]  pass" in out
