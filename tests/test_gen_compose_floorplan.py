"""Bounded flat floorplanning, the independent geometry oracle and explicit replay."""

import csv
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from test_gen_compose import _write_offset_origin_library_gds
from test_gen_compose import pdk_root as pdk_root

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "benchmarks/macro-packing"
CLI = ROOT / "scripts/search_macro_packing.py"


def run(case, *args):
    return json.loads(
        subprocess.check_output([sys.executable, str(CLI), str(case), *map(str, args)])
    )


def manifest(tmp_path, **overrides):
    doc = json.loads((DATA / "small-case.json").read_text())
    doc.update(overrides)
    path = tmp_path / "case.json"
    path.write_text(json.dumps(doc))
    return path


def write_sources(root, sources):
    for name, text in sources.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def test_small_optimum_and_exact_inclusive_target(tmp_path):
    case = DATA / "small-case.json"
    csv_path = tmp_path / "out.csv"
    result = run(case, "--work-limit", 4, "--csv", csv_path)
    assert result["outcome"] == "budget_exhausted"
    assert result["verification"]["enclosing_area_nm2"] == 210
    assert result["verification"]["geometry_legal"]
    assert [r["id"] for r in csv.DictReader(csv_path.open())] == ["00", "01"]
    equal = manifest(
        tmp_path, target={"comparison": "inclusive", "open_fraction_max": [1, 21]}
    )
    assert run(equal, "--work-limit", 0)["outcome"] == "verified_geometry"


def test_area_proof_and_search_miss_are_distinct(tmp_path):
    case = manifest(tmp_path, core_nm=[0, 0, 14, 14])
    proof = run(case)
    assert proof["outcome"] == "proven_infeasible"
    assert proof["placement"] is None
    assert proof["proof"]
    case = manifest(tmp_path, core_nm=[0, 0, 10, 20])
    missed = run(case, "--work-limit", 5)
    assert missed["outcome"] == "budget_exhausted"
    assert missed["placement"] is None


def test_search_honors_anchor_keepout_and_aspect_without_outline(tmp_path):
    path = manifest(
        tmp_path,
        fixed_nm={"00": [-20, 5]},
        regions_nm={"pad": [-9, 5, 1, 15]},
        aspect_ratio_range=["1/3", "1"],
        target={"open_fraction_max": [1, 1]},
    )
    data = json.loads(path.read_text())
    del data["core_nm"]
    path.write_text(json.dumps(data))
    result = run(path, "--work-limit", 40, "--seed", 19)
    assert result["outcome"] == "verified_geometry"
    assert result["placement"]["target_bbox_um"]["00"] == {"x": -0.020, "y": 0.005}
    left, bottom, right, top = result["verification"]["bbox_nm"]
    assert (top - bottom) / 3 <= right - left <= top - bottom
    assert result["verification"]["violations"] == []


def test_illegal_seed_never_becomes_the_incumbent(tmp_path):
    case = manifest(tmp_path, fixed_nm={"00": [5, 5]}, regions_nm={"pad": [0, 0, 4, 4]})
    witness = DATA / "small-placement.csv"
    result = run(case, "--initial", witness, "--work-limit", 0)
    assert result["placement"] is None
    assert result["outcome"] == "budget_exhausted"
    result = run(case, "--initial", witness, "--work-limit", 16)
    assert result["verification"]["geometry_legal"]


@pytest.mark.usefixtures("pdk_isolation")
def test_search_emits_replayable_transforms_for_off_origin_cells(tmp_path, pdk_root):
    import klayout.db as kdb

    from klayout_tools.gen_compose import compose

    case = manifest(
        tmp_path,
        footprints={
            "00": {
                "width_nm": 2010,
                "height_nm": 1200,
                "kind": "macro",
                "orientations": ["mirror_x"],
            },
            "01": {"width_nm": 2010, "height_nm": 1200, "kind": "macro"},
        },
        core_nm=[-3000, -2000, 6000, 4000],
        clearance_nm=41,
    )
    result = run(case, "--work-limit", 4)
    library = _write_offset_origin_library_gds(
        tmp_path / "library.gds", {"source": (-0.16, 0.03, 2.01, 1.20)}
    )
    output = tmp_path / "replay.gds"
    report = compose(
        {
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "blocks": [
                {
                    "id": i,
                    "cell": {"gds_path": library, "cell_name": "source"},
                    "orientation": o,
                }
                for i, o in result["orientations"].items()
            ],
            "placement": result["placement"],
            "options": {"cell_name": "replay", "output": str(output)},
        }
    )
    layout = kdb.Layout()
    layout.read(str(output))
    instances = list(layout.top_cell().each_inst())
    assert {inst.cell.name.split("__")[0] for inst in instances} == {"00", "01"}
    for inst in instances:
        i = inst.cell.name.split("__")[0]
        assert (inst.bbox().width(), inst.bbox().height()) == (2010, 1200)
        target = result["placement"]["target_bbox_um"][i]
        assert (inst.bbox().left, inst.bbox().bottom) == (
            round(target["x"] * 1000),
            round(target["y"] * 1000),
        )
        block = next(b for b in report["blocks"] if b["id"] == i)
        assert inst.trans.disp == kdb.Vector(
            *(round(block["offset_um"][axis] * 1000) for axis in "xy")
        )
        assert inst.trans * kdb.Vector(1, 0) == kdb.Vector(-1 if i == "00" else 1, 0)


@pytest.mark.parametrize(
    ("name", "hpwl"), [("carrier", 1654966875), ("isolated-ring", 1872993615)]
)
def test_cryochar_reproducibility_and_pin_scores(tmp_path, monkeypatch, name, hpwl):
    monkeypatch.syspath_prepend(str(CLI.parent))
    import benchmark_macro_packing as bench

    data = DATA / "cryochar"
    nets = bench.load_nets(data / "core-pins.csv")
    assert (len(nets), sum(map(len, nets))) == (1363, 3472)
    case, witness = data / f"{name}-case.json", data / f"{name}-placement.csv"
    assert bench.hpwl_nm(nets, bench.replay(witness)) == hpwl
    source = json.loads(case.read_text())["source"]
    assert hashlib.sha256(witness.read_bytes()).hexdigest() == source["sha256"]
    published = json.loads((data / "results.json").read_text())
    recorded = next(
        row
        for row in published["rows"]
        if row["case_manifest"] == case.name
        and row["engine"] == "maxrects"
        and row["initial"] == "witness"
    )
    result_csv = data / f"{name}-result.csv"
    assert (
        hashlib.sha256(result_csv.read_bytes()).hexdigest()
        == recorded["placement_sha256"]
    )
    assert (
        bench.verifier.verify(bench.verifier.load_case(case), bench.replay(result_csv))
        == recorded["verification"]
    )
    assert bench.hpwl_nm(nets, bench.replay(result_csv)) == recorded["hpwl_nm"]
    saved = tmp_path / "placement.csv"
    args = ["--initial", witness, "--work-limit", 5, "--seed", 42, "--csv", saved]
    first = run(case, *args)
    csv_bytes = saved.read_bytes()
    assert first == run(case, *args)
    assert saved.read_bytes() == csv_bytes
    assert first["outcome"] == "verified_geometry"
    assert first["verification"]["open_fraction"] <= 0.03


@pytest.mark.parametrize("stem", ["carrier", "isolated-ring"])
def test_search_recovers_target_from_expanded_coordinates(tmp_path, stem):
    data = DATA / "cryochar"
    with (data / f"{stem}-placement.csv").open() as f:
        rows = list(csv.DictReader(f))
    loose = tmp_path / "loose.csv"
    with loose.open("w") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        for row in rows:
            for axis in ("x_nm", "y_nm"):
                row[axis] = 105 * int(row[axis]) // 100
            writer.writerow(row)
    case = data / f"{stem}-case.json"
    initial = run(case, "--initial", loose, "--work-limit", 0)
    assert initial["verification"]["open_fraction"] > 0.11
    result = run(case, "--initial", loose, "--work-limit", 2)
    assert result["outcome"] == "verified_geometry"
    assert result["best_trial"] > 0


def test_benchmark_smoke_checks_the_published_inputs(monkeypatch):
    monkeypatch.syspath_prepend(str(CLI.parent))
    import benchmark_macro_packing as bench

    smoke = bench.floorplan_benchmark(seed=9278, work_limit=2)
    published = json.loads((DATA / "cryochar/results.json").read_text())
    for key in (
        "pins_sha256",
        "runner_sha256",
        "search_sha256",
        "column_sha256",
        "verifier_sha256",
    ):
        assert smoke[key] == published[key]
    assert len(smoke["rows"]) == len(published["rows"]) == 12
    for row, recorded in zip(smoke["rows"], published["rows"], strict=True):
        for key in (
            "engine",
            "initial",
            "case_sha256",
            "initial_hpwl_nm",
            "initial_verification",
        ):
            assert row[key] == recorded[key]
        if row["initial"] == "expanded_witness":
            assert row["outcome"] == recorded["outcome"] == "verified_geometry"
            assert recorded["verification"]["open_fraction"] <= 0.03


SIBLINGS = (
    "macro_packing_candidates",
    "macro_packing_case",
    "macro_packing_flow",
    "macro_packing_hierarchy",
    "macro_packing_refine",
    "macro_packing_refine_access",
    "macro_packing_routing",
    "macro_packing_variants",
)
MACRO_PACKING = ("verify_macro_packing", "search_macro_packing", *SIBLINGS)
DIGEST_ENTRIES = {
    "verifier_sha256": "verify_macro_packing",
    "search_sha256": "search_macro_packing",
}


def test_benchmark_digests_cover_the_sibling_import_graph(monkeypatch):
    monkeypatch.syspath_prepend(str(CLI.parent))
    import benchmark_macro_packing as bench

    published = [
        json.loads(path.read_text())
        for path in (
            DATA / "results.json",
            DATA / "cryochar/results.json",
            DATA / "interlock/results.json",
        )
    ]
    members = {
        "verify_macro_packing": {
            "verify_macro_packing",
            "macro_packing_case",
            "macro_packing_flow",
            "macro_packing_routing",
            "macro_packing_variants",
        },
        "search_macro_packing": set(MACRO_PACKING),
    }
    for field, entry in DIGEST_ENTRIES.items():
        path = CLI.parent / f"{entry}.py"
        assert set(bench.import_closure(path)) == members[entry]
        assert all(
            doc[field] == bench.closure_sha256(path)
            for doc in published
            if field in doc
        )


@pytest.mark.parametrize("edited", SIBLINGS)
def test_sibling_edit_moves_each_digest_whose_entry_imports_it(
    tmp_path, monkeypatch, edited
):
    monkeypatch.syspath_prepend(str(CLI.parent))
    import benchmark_macro_packing as bench

    write_sources(
        tmp_path,
        {
            f"{name}.py": (CLI.parent / f"{name}.py").read_text()
            + ("# edited\n" if name == edited else "")
            for name in MACRO_PACKING
        },
    )
    published = json.loads((DATA / "cryochar/results.json").read_text())
    for field, entry in DIGEST_ENTRIES.items():
        real, copy = CLI.parent / f"{entry}.py", tmp_path / f"{entry}.py"
        assert bench.sha256(copy) == bench.sha256(real)
        assert (bench.closure_sha256(copy) != published[field]) == (
            edited in bench.import_closure(real)
        )


def test_benchmark_digest_follows_a_new_sibling_import(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(CLI.parent))
    import benchmark_macro_packing as bench

    write_sources(
        tmp_path,
        {
            "entry.py": "import json\nimport loader\n",
            "loader.py": "import entry\nfrom alpha import value\n",
            "alpha.py": "value = 1\n",
        },
    )
    entry = tmp_path / "entry.py"
    members = bench.import_closure(entry)
    assert set(members) == {"entry", "loader", "alpha"}
    assert list(members) != sorted(members)
    preimage = "".join(f"{name}:{digest}\n" for name, digest in sorted(members.items()))
    before = hashlib.sha256(preimage.encode()).hexdigest()
    assert bench.closure_sha256(entry) == before
    write_sources(tmp_path, {"alpha.py": "value = 2\n"})
    assert bench.closure_sha256(entry) != before


def test_benchmark_digest_resolves_packages_and_relative_imports(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(CLI.parent))
    import benchmark_macro_packing as bench

    write_sources(
        tmp_path,
        {
            "entry.py": "import os\nfrom pkg.sub import VALUE\n",
            "pkg/__init__.py": "from . import leaf\n",
            "pkg/leaf.py": "from .sub.helper import VALUE\n",
            "pkg/sub/__init__.py": "VALUE = 1\n",
            "pkg/sub/helper.py": "from ..leaf import nothing\n",
        },
    )
    assert set(bench.import_closure(tmp_path / "entry.py")) == {
        "entry",
        "pkg",
        "pkg.leaf",
        "pkg.sub",
        "pkg.sub.helper",
    }


@pytest.mark.parametrize(
    ("statement", "name", "stem"),
    [
        ("import loader", "loader", "loader"),
        ("import loader.child", "loader.child", "loader/child"),
        ("from loader import child", "loader.child", "loader/child"),
    ],
)
def test_benchmark_digest_prefers_packages_to_modules(
    tmp_path, monkeypatch, statement, name, stem
):
    monkeypatch.syspath_prepend(str(CLI.parent))
    import benchmark_macro_packing as bench

    write_sources(
        tmp_path,
        {
            "entry.py": statement + "\n",
            "loader.py": "VALUE = 1\n",
            "loader/__init__.py": "VALUE = 2\n",
            "loader/child.py": "VALUE = 3\n",
            "loader/child/__init__.py": "VALUE = 4\n",
        },
    )
    entry = tmp_path / "entry.py"
    initializer = tmp_path / stem / "__init__.py"
    shadowed = tmp_path / f"{stem}.py"
    members = bench.import_closure(entry)
    assert set(members) == {"entry", "loader", name}
    assert members["loader"] == bench.sha256(tmp_path / "loader/__init__.py")
    assert members[name] == bench.sha256(initializer)
    before = bench.closure_sha256(entry)
    shadowed.write_text("VALUE = 5\n")
    assert bench.closure_sha256(entry) == before
    initializer.write_text("VALUE = 6\n")
    assert bench.closure_sha256(entry) != before


def test_benchmark_digest_stops_resolving_at_a_module(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(CLI.parent))
    import benchmark_macro_packing as bench

    write_sources(
        tmp_path,
        {
            "entry.py": "from loader import VALUE\n",
            "loader.py": "VALUE = 1\n",
            "loader/VALUE.py": "VALUE = 2\n",
        },
    )
    entry = tmp_path / "entry.py"
    assert set(bench.import_closure(entry)) == {"entry", "loader"}
    before = bench.closure_sha256(entry)
    write_sources(tmp_path, {"loader/VALUE.py": "VALUE = 3\n"})
    assert bench.closure_sha256(entry) == before


def test_pin_wirelength_uses_oriented_offsets_from_each_box(monkeypatch):
    monkeypatch.syspath_prepend(str(CLI.parent))
    from search_macro_packing import Placement, hpwl_nm

    rows = [Placement("a", 0, 10, 30, 20), Placement("b", 40, 0, 10, 10)]
    nets = [[("a", 2, 3), ("b", 5, 1)]]
    assert hpwl_nm(nets, rows) == 55
    assert hpwl_nm(nets, rows, {"a": "rotate_180"}) == 43


def test_floorplan_benchmark_scores_the_declared_orientations(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(CLI.parent))
    import benchmark_macro_packing as bench

    data = tmp_path / "cryochar"
    data.mkdir()
    pins = data / "core-pins.csv"
    pins.write_text(
        "net,id,pin,x_nm,y_nm\nn0,a,A0,2,3\nn0,b,B0,5,1\nn1,b,B1,9,8\nn1,c,C0,2,2\n"
    )
    for stem in ("carrier", "isolated-ring"):
        (data / f"{stem}-case.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "case_id": f"oriented-{stem}",
                    "units": "nm",
                    "core_nm": [0, 0, 50, 50],
                    "regions_nm": {},
                    "clearance_nm": 1,
                    "target": {"open_fraction_max": [4, 5], "comparison": "strict"},
                    "footprints": {
                        "a": {
                            "kind": "macro",
                            "width_nm": 30,
                            "height_nm": 20,
                            "orientations": ["mirror_x"],
                        },
                        "b": {"kind": "macro", "width_nm": 10, "height_nm": 10},
                        "c": {
                            "kind": "macro",
                            "width_nm": 20,
                            "height_nm": 10,
                            "orientations": ["rotate_180"],
                        },
                    },
                }
            )
        )
        (data / f"{stem}-placement.csv").write_text(
            "id,x_nm,y_nm,width_nm,height_nm\na,0,10,30,20\nb,40,0,10,10\nc,0,40,20,10\n"
        )
    monkeypatch.setattr(bench, "DATA", tmp_path)
    rows = bench.floorplan_benchmark(seed=0, work_limit=0)["rows"]
    case, witness = data / "carrier-case.json", data / "carrier-placement.csv"
    cli = run(case, "--initial", witness, "--pins", pins, "--work-limit", 0)
    unoriented = bench.hpwl_nm(bench.load_nets(pins), bench.replay(witness))
    assert (cli["hpwl_nm"], unoriented) == (100, 136)
    assert len(rows) == 12
    for row in rows:
        if row["initial"] == "witness":
            assert row["outcome"] == "verified_geometry"
            assert row["hpwl_nm"] == row["initial_hpwl_nm"] == cli["hpwl_nm"]
