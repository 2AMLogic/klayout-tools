"""Tests for ``scripts/verify_macro_packing.py`` (issue #8889).

The checked-in GF180 witness is replayed through the real entry point, its
negative controls are single-row edits of the checked-in CSV, and the
script's standalone integer union is cross-checked against ``kdb.Region``
-- the integer rectangle-union pattern of ``src/klayout_tools/economy.py``
-- on a nested, translated fixture.
"""

from __future__ import annotations

import ast
import importlib.util
import itertools
import json
import random
import subprocess
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.economy_leaves import collect_leaf_placements

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "verify_macro_packing.py"
BENCH = REPO_ROOT / "benchmarks" / "macro-packing"
CASE = BENCH / "gf180-case.json"
PLACEMENT = BENCH / "gf180-placement.csv"
HEADER = "id,x_nm,y_nm,width_nm,height_nm"

_spec = importlib.util.spec_from_file_location("verify_macro_packing", SCRIPT)
verifier = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = verifier  # dataclasses resolve annotations via sys.modules
with pytest.MonkeyPatch.context() as _mp:  # the sibling loader, as when run directly
    _mp.syspath_prepend(str(SCRIPT.parent))
    _spec.loader.exec_module(verifier)

_ROW_00 = "00,490000,4569200,292000,87000"
_ROW_09 = "09,3055800,4097000,202000,101000"
_ROW_18 = "18,786000,4569200,307000,87000"


def _run(case: Path, placement: Path) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(case), str(placement)],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc


def _json(text: str) -> dict:
    return json.loads(text) if text.strip() else None


def _witness(tmp_path: Path, rows: dict[str, str | None]) -> Path:
    """The checked-in CSV with whole rows replaced (``None`` deletes one)."""
    out = []
    for line in PLACEMENT.read_text(encoding="utf-8").splitlines():
        row = rows.get(line.split(",")[0], line)
        if row is not None:
            out.append(row)
    path = tmp_path / "placement.csv"
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return path


def _fixture(
    tmp_path: Path,
    footprints: dict[str, tuple[int, int]],
    rows: list[str],
    *,
    clearance: int = 0,
    target: tuple[int, int] = (3, 100),
) -> tuple[Path, Path]:
    """A synthetic case with a core nothing can escape and no reserved region."""
    case = {
        "schema_version": 1,
        "case_id": "fixture",
        "core_nm": [-1_000_000, -1_000_000, 1_000_000, 1_000_000],
        "regions_nm": {},
        "clearance_nm": clearance,
        "target": {"open_fraction_max": list(target), "comparison": "strict"},
        "footprints": {
            i: {"kind": "leaf", "width_nm": w, "height_nm": h}
            for i, (w, h) in footprints.items()
        },
    }
    (tmp_path / "case.json").write_text(json.dumps(case), encoding="utf-8")
    (tmp_path / "placement.csv").write_text(
        "\n".join([HEADER, *rows]) + "\n", encoding="utf-8"
    )
    return tmp_path / "case.json", tmp_path / "placement.csv"


def _leaves_in_top(top: kdb.Cell) -> list[kdb.Box]:
    """Leaf boxes in top coordinates, wrapper expanded (``economy_leaves``)."""
    return [
        ibox for _, _, ibox, _ in collect_leaf_placements(kdb, top, lambda c: 0.0, True)
    ]


# --- the checked-in witness ---------------------------------------------------


def test_saved_gf180_witness_is_legal_and_meets_the_target():
    proc = _run(CASE, PLACEMENT)
    assert (proc.returncode, proc.stderr) == (0, "")
    result = _json(proc.stdout)
    assert result["schema_version"] == 1
    assert result["case_id"] == "gf180-cryo-char-4um"
    assert result["geometry_legal"] is True
    assert result["violations"] == []
    assert result["bbox_nm"] == [490000, 3438000, 3362800, 4660000]
    assert result["occupied_area_nm2"] == 3_406_814_400_000
    assert result["enclosing_area_nm2"] == 3_510_561_600_000
    assert result["open_area_nm2"] == 103_747_200_000
    assert result["open_fraction"] == pytest.approx(0.0295528784, abs=1e-10)
    assert result["target_met"] is True


def test_witness_declares_528_pairs_and_equality_passes():
    case = verifier.load_case(CASE)
    rows = verifier.load_placement(PLACEMENT)
    kinds = [f.kind for f in case.footprints.values()]
    assert (kinds.count("bank"), kinds.count("mim")) == (29, 4)
    assert [r.id for r in rows if r.id.startswith("0")] == [
        f"{n:02d}" for n in range(10)
    ]
    assert "0" not in case.footprints
    rects = sorted((r.id, case.footprints[r.id].at(r.x, r.y)) for r in rows)
    gaps = [verifier.gap(a, b) for (_, a), (_, b) in itertools.combinations(rects, 2)]
    assert len(gaps) == 528
    assert min(gaps) == 4000


def test_one_nanometre_shift_fails_only_the_00_18_pair(tmp_path):
    proc = _run(CASE, _witness(tmp_path, {"18": _ROW_18.replace("786000", "785999")}))
    assert (proc.returncode, proc.stderr) == (1, "")
    result = _json(proc.stdout)
    assert result["geometry_legal"] is False
    assert result["target_met"] is False
    assert result["violations"] == [
        {
            "kind": "clearance",
            "ids": ["00", "18"],
            "measured_nm": 3999,
            "required_nm": 4000,
        }
    ]


@pytest.mark.parametrize(
    ("rows", "violations"),
    [
        ({"09": None}, [{"kind": "missing_footprint", "ids": ["09"]}]),
        (
            {"09": _ROW_09 + "\n" + _ROW_09},
            [{"kind": "duplicate_footprint", "ids": ["09"], "count": 2}],
        ),
        (
            {"09": _ROW_09.replace("09,", "9,", 1)},
            [
                {"kind": "unknown_footprint", "ids": ["9"]},
                {"kind": "missing_footprint", "ids": ["09"]},
            ],
        ),
        (
            {"18": _ROW_18.replace("307000", "300000")},
            [
                {
                    "kind": "dimension_mismatch",
                    "ids": ["18"],
                    "declared_nm": [307000, 87000],
                    "placed_nm": [300000, 87000],
                }
            ],
        ),
        (
            {"18": _ROW_18.replace("307000,87000", "87000,307000")},
            [
                {
                    "kind": "orientation_changed",
                    "ids": ["18"],
                    "declared_nm": [307000, 87000],
                    "placed_nm": [87000, 307000],
                }
            ],
        ),
        (
            {"00": _ROW_00.replace("490000", "440000")},
            [
                {
                    "kind": "core_containment",
                    "ids": ["00"],
                    "measured_nm": -2400,
                    "required_nm": 0,
                }
            ],
        ),
        (
            {"00": "00,1700000,2000000,292000,87000"},
            [
                {
                    "kind": "reserved_region",
                    "ids": ["00"],
                    "region": "decoder",
                    "measured_nm": -144420,
                    "required_nm": 4000,
                }
            ],
        ),
    ],
    ids=[
        "missing",
        "repeated",
        "leading zero dropped",
        "dimension",
        "orientation",
        "core escape",
        "reserved region",
    ],
)
def test_single_row_edits_are_rejected_naming_the_ids(tmp_path, rows, violations):
    proc = _run(CASE, _witness(tmp_path, rows))
    assert (proc.returncode, proc.stderr) == (1, "")
    result = _json(proc.stdout)
    assert result["violations"] == violations
    assert result["geometry_legal"] is False
    assert result["target_met"] is False


@pytest.mark.parametrize(("clearance_gap", "legal"), [(4000, True), (3999, False)])
def test_reserved_region_keeps_the_pair_clearance(tmp_path, clearance_gap, legal):
    """ID ``00`` parked ``clearance_gap`` left of the decoder, nothing else moved.

    Either way the parked footprint stretches the enclosure below the old
    box, so even the legal variant misses the target -- with exit 0.
    """
    row = f"00,{1600000 - clearance_gap - 292000},2000000,292000,87000"
    proc = _run(CASE, _witness(tmp_path, {"00": row}))
    result = _json(proc.stdout)
    assert proc.returncode == (0 if legal else 1)
    assert result["geometry_legal"] is legal
    assert result["bbox_nm"] == [490000, 2000000, 3362800, 4660000]
    assert result["target_met"] is False


# --- nested fixtures against klayout --------------------------------------------


@pytest.mark.parametrize(("target", "target_met"), [((1, 2), True), ((1, 3), False)])
def test_translated_wrapper_scores_its_two_leaves_like_klayout(
    tmp_path, target, target_met
):
    layout = kdb.Layout()
    layer = layout.layer(1, 0)
    leaf = layout.create_cell("LEAF")
    leaf.shapes(layer).insert(kdb.Box(0, 0, 10, 10))
    wrapper = layout.create_cell("WRAPPER")  # two 10 x 10 leaves, 10 apart
    wrapper.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
    wrapper.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans(20, 0)))
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(wrapper.cell_index(), kdb.Trans(100, 50)))

    boxes = _leaves_in_top(top)
    assert [(b.left, b.bottom, b.right, b.top) for b in boxes] == [
        (100, 50, 110, 60),
        (120, 50, 130, 60),
    ]
    union = kdb.Region()  # economy.py's pattern: insert, merge, integer area
    for box in boxes:
        union.insert(box)
    union = union.merged()
    assert (union.area(), union.bbox().width(), union.bbox().height()) == (200, 30, 10)

    rows = [
        f"L{n},{b.left},{b.bottom},{b.right - b.left},{b.top - b.bottom}"
        for n, b in enumerate(boxes)
    ]
    case, placement = _fixture(
        tmp_path, {"L0": (10, 10), "L1": (10, 10)}, rows, clearance=10, target=target
    )
    proc = _run(case, placement)
    assert (proc.returncode, proc.stderr) == (0, "")
    result = _json(proc.stdout)
    assert result["violations"] == []
    assert result["bbox_nm"] == [100, 50, 130, 60]
    assert result["occupied_area_nm2"] == union.area()
    assert result["enclosing_area_nm2"] == 300
    assert result["open_fraction"] == 1 / 3
    assert result["target_met"] is target_met


def test_hard_macro_is_one_footprint_despite_internal_hierarchy(tmp_path):
    layout = kdb.Layout()
    layer = layout.layer(1, 0)
    unit = layout.create_cell("UNIT")
    unit.shapes(layer).insert(kdb.Box(0, 0, 4, 10))
    macro = layout.create_cell("MIM")  # three units on a 5 pitch: internal gaps
    for n in range(3):
        macro.insert(kdb.CellInstArray(unit.cell_index(), kdb.Trans(5 * n, 0)))
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(macro.cell_index(), kdb.Trans(1000, 2000)))

    # The wrapper-expansion heuristic cannot see the declared hard-macro boundary.
    expanded = kdb.Region()
    for box in _leaves_in_top(top):
        expanded.insert(box)
    assert expanded.merged().area() == 120

    box = macro.bbox().transformed(kdb.Trans(1000, 2000))
    assert (box.left, box.bottom, box.right, box.top) == (1000, 2000, 1014, 2010)
    case, placement = _fixture(
        tmp_path, {"452": (14, 10)}, [f"452,1000,2000,{box.right - box.left},10"]
    )
    proc = _run(case, placement)
    assert (proc.returncode, proc.stderr) == (0, "")
    result = _json(proc.stdout)
    assert result["violations"] == []
    assert result["occupied_area_nm2"] == 140
    assert result["enclosing_area_nm2"] == 140
    assert result["open_area_nm2"] == 0
    assert result["target_met"] is True


def test_integer_union_matches_klayout_region():
    rng = random.Random(8889)
    for _ in range(25):
        rects = []
        for _ in range(rng.randint(1, 40)):
            x0, y0 = rng.randint(0, 60), rng.randint(0, 60)
            rects.append(
                verifier.Rect(x0, y0, x0 + rng.randint(1, 30), y0 + rng.randint(1, 30))
            )
        region = kdb.Region()
        for r in rects:
            region.insert(kdb.Box(r.x0, r.y0, r.x1, r.y1))
        region = region.merged()
        scored = verifier.score(rects, (3, 100), True)
        assert scored["occupied_area_nm2"] == region.area()
        assert (
            scored["enclosing_area_nm2"]
            == region.bbox().width() * region.bbox().height()
        )
        assert scored["bbox_nm"] == [
            region.bbox().left,
            region.bbox().bottom,
            region.bbox().right,
            region.bbox().top,
        ]


# --- scoring edge cases ---------------------------------------------------------


@pytest.mark.parametrize(("space", "target_met"), [(2, True), (3, False)])
def test_exactly_three_percent_is_not_below_three_percent(tmp_path, space, target_met):
    """A 100 x 10 box holding two leaves split by a ``space``-wide gap."""
    rows = ["A,0,0,49,10", f"B,{49 + space},0,{51 - space},10"]
    case, placement = _fixture(
        tmp_path, {"A": (49, 10), "B": (51 - space, 10)}, rows, clearance=space
    )
    proc = _run(case, placement)
    assert proc.returncode == 0
    result = _json(proc.stdout)
    assert result["geometry_legal"] is True
    assert result["occupied_area_nm2"] == 1000 - 10 * space
    assert result["enclosing_area_nm2"] == 1000
    assert result["open_fraction"] == space / 100
    assert result["target_met"] is target_met


def test_overlapping_footprints_are_counted_once_and_fail_the_target(tmp_path):
    case, placement = _fixture(
        tmp_path, {"A": (10, 10), "B": (10, 10)}, ["A,0,0,10,10", "B,5,0,10,10"]
    )
    proc = _run(case, placement)
    assert proc.returncode == 1
    result = _json(proc.stdout)
    assert result["violations"] == [
        {"kind": "clearance", "ids": ["A", "B"], "measured_nm": -5, "required_nm": 0}
    ]
    assert (result["occupied_area_nm2"], result["enclosing_area_nm2"]) == (150, 150)
    assert result["open_fraction"] == 0.0
    assert result["target_met"] is False


def test_nothing_placed_has_no_box_and_no_verdict_area(tmp_path):
    case, placement = _fixture(tmp_path, {"A": (10, 10)}, [])
    proc = _run(case, placement)
    assert proc.returncode == 1
    result = _json(proc.stdout)
    assert result["violations"] == [{"kind": "missing_footprint", "ids": ["A"]}]
    assert result["bbox_nm"] is None
    assert result["open_fraction"] is None
    assert result["target_met"] is False


# --- inputs that cannot be evaluated ---------------------------------------------


def _assert_input_error(case: Path, placement: Path, code: str) -> None:
    proc = _run(case, placement)
    assert (proc.returncode, proc.stdout) == (2, "")
    payload = json.loads(proc.stderr)
    assert payload["schema_version"] == 1
    error = payload["error"]
    assert (error["command"], error["code"]) == ("verify_macro_packing", code)
    assert error["message"]


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"schema_version": 2}, "unsupported_schema_version"),
        ({"schema_version": True}, "unsupported_schema_version"),
        ({"schema_version": 1.0}, "unsupported_schema_version"),
        ({"case_id": ""}, "invalid_name"),
        ({"core_nm": [0, 0, 10]}, "invalid_rectangle"),
        ({"clearance_nm": -1}, "invalid_clearance"),
        ({"target": {"open_fraction_max": 0.03}}, "invalid_target"),
        ({"footprints": {}}, "invalid_footprints"),
        (
            {"footprints": {"A": {"kind": "l", "width_nm": 10, "height_nm": 0}}},
            "invalid_footprints",
        ),
    ],
)
def test_malformed_manifest_gives_no_verdict(tmp_path, changes, code):
    case, placement = _fixture(tmp_path, {"A": (10, 10)}, ["A,0,0,10,10"])
    doc = json.loads(case.read_text(encoding="utf-8"))
    doc.update(changes)
    case.write_text(json.dumps(doc), encoding="utf-8")
    _assert_input_error(case, placement, code)


@pytest.mark.parametrize(
    ("row", "code"),
    [
        (b"A,0,0,ten,10", "invalid_integer"),
        (b"A,0,0,10", "invalid_csv"),
        (b",0,0,10,10", "invalid_name"),
        (b'A,0,0,10,"10', "invalid_csv"),
        (b"\xff,0,0,10,10", "invalid_csv"),
    ],
)
def test_malformed_placement_gives_no_verdict(tmp_path, row, code):
    case, placement = _fixture(tmp_path, {"A": (10, 10)}, [])
    placement.write_bytes(HEADER.encode() + b"\n" + row + b"\n")
    _assert_input_error(case, placement, code)


@pytest.mark.skipif(not hasattr(sys, "get_int_max_str_digits"), reason="no digit limit")
@pytest.mark.parametrize("digits", [4301, 4300], ids=["coordinate", "computed_edge"])
def test_integer_conversion_limit_gives_no_verdict(tmp_path, monkeypatch, digits):
    monkeypatch.setenv("PYTHONINTMAXSTRDIGITS", "4300")
    case, placement = _fixture(tmp_path, {"A": (10, 10)}, [f"A,{'9' * digits},0,10,10"])
    _assert_input_error(case, placement, "invalid_integer")


def test_unreadable_or_malformed_inputs_give_no_verdict(tmp_path):
    case, placement = _fixture(tmp_path, {"A": (10, 10)}, [])
    _assert_input_error(case, tmp_path / "missing.csv", "unreadable_input")
    _assert_input_error(tmp_path / "missing.json", placement, "unreadable_input")
    placement.write_text("id,x,y\nA,0,0\n", encoding="utf-8")
    _assert_input_error(case, placement, "invalid_csv")
    case.write_text("{", encoding="utf-8")
    _assert_input_error(case, PLACEMENT, "invalid_json")


def test_wrong_argument_count_exits_two():
    usage = subprocess.run(
        [sys.executable, str(SCRIPT), "one-argument"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (usage.returncode, usage.stdout) == (2, "")


def _imported(path: Path) -> set[str]:
    nodes = list(ast.walk(ast.parse(path.read_text(encoding="utf-8"))))
    names = [a.name for n in nodes if isinstance(n, ast.Import) for a in n.names]
    names += [n.module or "" for n in nodes if isinstance(n, ast.ImportFrom)]
    return {name.split(".")[0] for name in names}


def test_script_imports_only_the_standard_library():
    """No install needed: the script and its three sibling loaders are stdlib-only."""
    loader = SCRIPT.with_name("macro_packing_case.py")
    variants = loader.with_name("macro_packing_variants.py")
    routing = loader.with_name("macro_packing_routing.py")
    assert _imported(SCRIPT) <= sys.stdlib_module_names | {loader.stem}
    assert _imported(loader) <= sys.stdlib_module_names | {variants.stem, routing.stem}
    assert _imported(variants) <= sys.stdlib_module_names
    assert _imported(routing) <= sys.stdlib_module_names | {variants.stem}
