"""``res_array`` ``params.runs`` single-body serpentine regressions (issue #8605).

``runs`` > 1 draws ONE continuous poly body of ``runs`` parallel runs joined by
poly bridges, both contacted heads on the same side -- the same device the
schematic declares, unlike ``series: true`` + ``rows`` (issue #5555), which is
k units / k head pairs. These tests pin the contract the generator makes:
curated-DRC clean, one extracted device whose ``L`` is the requested length,
an LVS match without ``combine_devices``, the validation surface, and the
``klt layout-plan`` route.
"""

import json
import re
from pathlib import Path

import pytest

from klayout_tools import gen, pdk
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import GenError, generate, list_generators
from klayout_tools.gen_base import MIN_SAME_LAYER_SPACING_UM
from klayout_tools.gen_res_serpentine import _res_serpentine_layout
from klayout_tools.layout_plan_execute import execute_layout_plan_document
from klayout_tools.lvs import run_lvs

#: `res_generic_po`'s deck sheet rho (`decks/sky130.py`), transcribed as a
#: literal so a deck-value drift fails loudly (see test_gen.py's twin).
_RES_GENERIC_PO_SHEET_RHO_OHM_SQ = 48.2


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """Scrub PDK env vars and empty the host search space -- see test_gen.py."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


def _install(tmp_path, *variants):
    root = tmp_path / "pdk_install"
    for variant in variants:
        (root / variant / "libs.tech").mkdir(parents=True)
    return root


@pytest.fixture()
def pdk_root(tmp_path):
    return _install(tmp_path, "sky130A")


def _gen(tmp_path, pdk_root, name="cell", variant="sky130A", **params):
    output = tmp_path / f"{name}.gds"
    report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": variant, "root": str(pdk_root)},
            "params": params,
            "options": {"output": str(output), "cell_name": "serp"},
        }
    )
    return output, report


def _extracted_lw(gds):
    """``(device_counts, L_um, W_um)`` from `klt extract` of ``gds``."""
    report = run_extract(str(gds), "sky130")
    cards = Path(report["netlist_path"]).read_text()
    found = re.findall(r"L=([0-9.]+)U W=([0-9.]+)U", cards)
    assert len(found) == 1, cards
    return report["device_counts"], float(found[0][0]), float(found[0][1])


def _region(gds, role):
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(gds))
    top = layout.top_cell()
    pair = gen._PDK_ROLE_LAYERS["sky130"][role]
    return kdb.Region(top.begin_shapes_rec(layout.layer(*pair))).merged(), layout.dbu


# (flavor, width_um, length_um, runs, spacing_um). 600um at 1.41um is the
# issue's reproducer (res_xhigh_po_1p41, ~425 squares); `high` and `generic`
# repeat it at their own sheet rho. 6 runs exercises a body with interior runs
# (both near-end and far-end bridges). `spacing_um=None` is the default (0.5);
# 0.21um is the curated deck's poly spacing minimum (poly.space.1), the
# tightest legal interior gap of a narrowed fold (issue #8651).
_CASES = [
    pytest.param("xhigh", 1.41, 600.0, 2, None, id="xhigh-2runs"),
    pytest.param("xhigh", 1.41, 600.0, 4, None, id="xhigh-4runs"),
    pytest.param("xhigh", 1.41, 600.0, 6, 0.21, id="xhigh-6runs-min-spacing"),
    pytest.param("xhigh", 1.41, 600.0, 4, 0.21, id="xhigh-4runs-min-spacing"),
    pytest.param("xhigh", 0.35, 120.0, 2, None, id="xhigh-narrowest-width"),
    pytest.param("high", 1.41, 600.0, 2, None, id="high-2runs"),
    pytest.param("high", 1.41, 600.0, 4, 0.21, id="high-4runs-min-spacing"),
    pytest.param("generic", 1.0, 300.0, 2, None, id="generic-2runs"),
    pytest.param("generic", 1.0, 300.0, 4, 0.21, id="generic-4runs-min-spacing"),
    pytest.param("generic", 1.0, 300.0, 6, None, id="generic-6runs"),
]


def _reference(tmp_path, flavor, width_um, length_um):
    """A one-resistor schematic for the cell, as the netlist declares it."""
    reference = tmp_path / "ref.spice"
    if flavor == "generic":
        r_ohm = length_um / width_um * _RES_GENERIC_PO_SHEET_RHO_OHM_SQ
        reference.write_text(
            f".subckt serp R0_A R0_B\nR1 R0_A R0_B {r_ohm:.5f} res_generic_po\n.ends\n"
        )
        return reference, {"form": "plain-element"}
    code = f"{width_um:.2f}".replace(".", "p")
    reference.write_text(
        ".subckt serp vsubs\n"
        f"XR1 a b vsubs sky130_fd_pr__res_{flavor}_po_{code} L={length_um:g}\n"
        ".ends\n"
    )
    return reference, {"form": "subckt-call", "deck": "sky130"}


def _lvs(gds, reference, ref_opts, flavor, **options):
    request = {
        "layout": {"file": str(gds), "deck": "sky130"},
        "reference": {"netlist": str(reference), "top": "serp", **ref_opts},
        "options": {
            "combine_devices": False,
            # The extracted L/W are what this feature promises; ask LVS to
            # compare them (the default is topology-only).
            **(
                {}
                if flavor == "generic"
                else {"compare_parameters": {f"res_{flavor}_po": ["L", "W"]}}
            ),
            **options,
        },
    }
    return run_lvs(json.dumps(request))


@pytest.mark.parametrize(
    ("flavor", "width_um", "length_um", "runs", "spacing_um"), _CASES
)
def test_serpentine_is_drc_clean_one_device_of_requested_l_and_lvs_match(
    tmp_path, pdk_root, flavor, width_um, length_um, runs, spacing_um
):
    """The issue's three acceptance checks on one generated cell: curated DRC
    clean (no rule waived), ONE extracted device whose L is the requested
    length, and an LVS match against a one-resistor netlist with
    ``combine_devices`` off."""
    output, report = _gen(
        tmp_path,
        pdk_root,
        flavor=flavor,
        width_um=width_um,
        length_um=length_um,
        runs=runs,
        **({} if spacing_um is None else {"spacing_um": spacing_um}),
    )

    assert report["device_count"] == 1
    assert report["drc_hints"]["serpentine"]["runs"] == runs
    assert report["drc_hints"]["serpentine"]["body_length_um"] == pytest.approx(
        length_um
    )

    drc = run_drc(str(output), "sky130")
    assert drc["status"] == "clean", drc["violations"]

    counts, got_l, got_w = _extracted_lw(output)
    assert counts == {f"res_{flavor}_po": 1}
    assert got_l == pytest.approx(length_um, abs=1e-9)  # exact: on the grid
    assert got_w == pytest.approx(width_um)

    reference, ref_opts = _reference(tmp_path, flavor, width_um, length_um)
    lvs = _lvs(output, reference, ref_opts, flavor)
    assert lvs["status"] == "match", lvs["mismatches"]
    assert lvs["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}


def test_serpentine_lvs_mismatches_a_reference_of_a_different_length(
    tmp_path, pdk_root
):
    """With L compared, a 2um-longer schematic must NOT match: the match
    above is a real length check, not topology only."""
    output, _ = _gen(
        tmp_path, pdk_root, flavor="xhigh", width_um=1.41, length_um=600.0, runs=2
    )
    reference, ref_opts = _reference(tmp_path, "xhigh", 1.41, 602.0)
    assert _lvs(output, reference, ref_opts, "xhigh")["status"] == "mismatch"


def test_serpentine_ports_share_a_side_and_poly_body_is_one_piece(tmp_path, pdk_root):
    import klayout.db as kdb

    output, report = _gen(
        tmp_path, pdk_root, flavor="xhigh", width_um=1.41, length_um=600.0, runs=4
    )

    ports = report["ports"]
    assert [p["name"] for p in ports] == ["R0_A", "R0_B"]
    assert {p["direction_deg"] for p in ports} == {180}  # both on the west side
    assert ports[0]["x_um"] == ports[1]["x_um"]
    assert ports[0]["y_um"] < ports[1]["y_um"]

    poly, _ = _region(output, "poly")
    assert poly.count() == 1  # runs, bridges and both heads: one connected body
    marker, dbu = _region(output, "res_mark")
    assert marker.count() == 1
    # The recognised body is a constant-width strip: area / W is its length.
    assert marker.area() * dbu * dbu / 1.41 == pytest.approx(600.0, abs=1e-6)

    li1, dbu = _region(output, "metal")
    assert li1.count() == 2  # one pad per head
    for p in ports:
        x, y = round(p["x_um"] / dbu), round(p["y_um"] / dbu)
        probe = kdb.Region(kdb.Box(x - 5, y - 5, x + 5, y + 5))
        assert (probe - li1).is_empty(), f"{p['name']} is not on an li1 pad"


def test_serpentine_hits_the_requested_length_exactly_when_runs_do_not_divide_it(
    tmp_path, pdk_root
):
    """123.455um in 4 runs is not a whole number of grid steps per run: the
    gaps absorb the remainder (one gap one step wider than its own floor, the
    rest exactly at theirs) so the extracted L is still exactly the request,
    not rounded to a multiple of the runs."""
    output, report = _gen(
        tmp_path, pdk_root, flavor="high", width_um=0.35, length_um=123.455, runs=4
    )
    hint = report["drc_hints"]["serpentine"]
    deltas = [
        round(g - f, 9)
        for g, f in zip(hint["gaps_um"], hint["gap_floors_um"], strict=True)
    ]
    assert deltas.count(0.005) == 1 and set(deltas) <= {0.0, 0.005}
    assert 4 * hint["run_length_um"] + sum(hint["gaps_um"]) == pytest.approx(123.455)

    assert run_drc(str(output), "sky130")["status"] == "clean"
    _, got_l, _ = _extracted_lw(output)
    assert got_l == pytest.approx(123.455, abs=1e-9)


@pytest.mark.parametrize("spacing_um", [0.5, 0.1])  # 0.1 is below poly.space.1
@pytest.mark.parametrize("length_um", [100.0, 123.455, 599.995, 600.0, 1000.005])
@pytest.mark.parametrize("runs", [2, 4, 6, 10])
def test_serpentine_layout_body_length_is_exact_on_the_grid(
    length_um, runs, spacing_um
):
    """Pure geometry: runs + gaps always sum to the requested length, every
    gap is its own floor rounded up to the grid (plus at most the one
    remainder step), and the grid-step counts are whole numbers. The floors
    come from the shapes facing each gap (issue #8651): two contacted heads
    for ``runs == 2``, a head pad and a headless run on the two outer gaps of
    a longer fold, and the deck's poly spacing minimum between headless runs."""
    width_um, poly_min_space_um = 0.69, 0.21
    info = _res_serpentine_layout(
        length_um,
        width_um,
        spacing_um,
        runs,
        (0.19, 2.0),
        2.16,
        0.005,
        poly_min_space_um,
    )
    s = info["serpentine"]
    assert s["body_length_um"] == pytest.approx(length_um, abs=1e-9)
    assert len(s["gaps_um"]) == runs - 1
    overhang_um = (info["unit"]["pad_height_um"] - width_um) / 2.0
    head_side_um = max(spacing_um, overhang_um + MIN_SAME_LAYER_SPACING_UM)
    body_um = max(spacing_um, poly_min_space_um)
    expected = (
        [max(spacing_um, 2.0 * overhang_um + MIN_SAME_LAYER_SPACING_UM)]
        if runs == 2
        else [head_side_um] + [body_um] * (runs - 3) + [head_side_um]
    )
    assert s["gap_floors_um"] == pytest.approx(expected)
    for gap_um, floor_um in zip(s["gaps_um"], s["gap_floors_um"], strict=True):
        assert gap_um >= max(spacing_um, floor_um) - 1e-9
        assert gap_um - floor_um <= 0.005 + 1e-9  # at most the one remainder step
    assert s["run_length_um"] / 0.005 == pytest.approx(
        round(s["run_length_um"] / 0.005)
    )


def test_serpentine_spacing_um_sets_the_run_gap_when_wide_enough(tmp_path, pdk_root):
    """The issue-comment experiment's geometry: two 298um runs 4um apart."""
    output, report = _gen(
        tmp_path,
        pdk_root,
        flavor="xhigh",
        width_um=1.41,
        length_um=600.0,
        runs=2,
        spacing_um=4.0,
    )
    hint = report["drc_hints"]["serpentine"]
    assert hint["run_length_um"] == pytest.approx(298.0)
    assert hint["gaps_um"] == [4.0]
    assert run_drc(str(output), "sky130")["status"] == "clean"
    assert _extracted_lw(output)[1] == pytest.approx(600.0)


def test_serpentine_default_spacing_is_widened_and_disclosed(tmp_path, pdk_root):
    _, report = _gen(
        tmp_path, pdk_root, flavor="xhigh", width_um=1.41, length_um=600.0, runs=2
    )
    notes = " ".join(report["drc_hints"]["notes"])
    assert "spacing_um widened from 0.5um" in notes
    assert report["drc_hints"]["min_spacing_um"] == pytest.approx(1.19)


def test_serpentine_snap_false_draws_the_off_grid_length_and_says_so(
    tmp_path, pdk_root
):
    _, report = _gen(
        tmp_path,
        pdk_root,
        flavor="xhigh",
        width_um=1.41,
        length_um=600.0013,
        runs=2,
        snap=False,
    )
    assert report["drc_hints"]["serpentine"]["body_length_um"] == pytest.approx(600.001)
    assert any("drew a body length of 600.001um" in w for w in report["warnings"])


# --------------------------------------------------------------------------- #
# runs=1 (the default) is the unchanged straight-unit path
# --------------------------------------------------------------------------- #


def test_runs_1_is_byte_identical_to_omitting_runs(tmp_path, pdk_root):
    import klayout.db as kdb

    base, base_report = _gen(
        tmp_path, pdk_root, name="a", flavor="xhigh", width_um=0.35, num=3
    )
    one, one_report = _gen(
        tmp_path, pdk_root, name="b", flavor="xhigh", width_um=0.35, num=3, runs=1
    )
    layouts = []
    for path in (base, one):
        layout = kdb.Layout()
        layout.read(str(path))
        layouts.append(layout)
    assert kdb.LayoutDiff().compare(layouts[0].top_cell(), layouts[1].top_cell())
    assert base_report["ports"] == one_report["ports"]
    assert base_report["drc_hints"] == one_report["drc_hints"]
    assert "serpentine" not in one_report["drc_hints"]
    assert [p["direction_deg"] for p in one_report["ports"]] == [180, 0] * 3


def test_runs_is_a_listed_integer_param_defaulting_to_1():
    res_array = next(
        g for g in list_generators()["generators"] if g["name"] == "res_array"
    )
    runs = next(p for p in res_array["params"] if p["name"] == "runs")
    assert runs["default"] == 1
    assert runs["type"] == "int"


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("extra", "needle"),
    [
        ({"runs": 3}, "is odd"),
        ({"runs": 7}, "is odd"),
        ({"runs": 0}, "params.runs must be >= 1"),
        ({"runs": -2}, "params.runs must be >= 1"),
        ({"runs": 2.5}, "params.runs must be an integer"),
        ({"runs": 2, "num": 4}, "params.num=4"),
        ({"runs": 2, "dummy": 1}, "params.dummy=1"),
        ({"runs": 2, "rows": 2}, "params.rows=2"),
        ({"runs": 2, "series": True}, "params.series=True"),
        ({"runs": 2, "metal_level": 1}, "params.metal_level=1"),
        ({"runs": 2, "num": 2, "series": True}, "params.num=2"),
    ],
)
def test_serpentine_request_errors_name_the_conflict(tmp_path, pdk_root, extra, needle):
    with pytest.raises(GenError) as err:
        _gen(
            tmp_path, pdk_root, flavor="xhigh", width_um=1.41, length_um=600.0, **extra
        )
    assert needle in str(err.value)
    assert "res_array" in str(err.value)


def test_serpentine_explicit_num_1_and_dummy_0_are_accepted(tmp_path, pdk_root):
    """`num`/`dummy` default to an array (4 / 1); `runs` alone must not trip
    over those defaults, and the explicit one-body values are fine too."""
    _, bare = _gen(
        tmp_path,
        pdk_root,
        name="a",
        flavor="xhigh",
        width_um=1.41,
        length_um=600.0,
        runs=2,
    )
    _, explicit = _gen(
        tmp_path,
        pdk_root,
        name="b",
        flavor="xhigh",
        width_um=1.41,
        length_um=600.0,
        runs=2,
        num=1,
        dummy=0,
    )
    assert bare["ports"] == explicit["ports"]
    assert bare["device_count"] == explicit["device_count"] == 1


def test_serpentine_too_many_runs_for_the_length_is_refused_cleanly(
    tmp_path, pdk_root, capfd
):
    with pytest.raises(GenError, match="too many for params.length_um=10") as err:
        _gen(tmp_path, pdk_root, flavor="xhigh", width_um=1.41, length_um=10.0, runs=4)
    assert "bend minimum" in str(err.value)
    # Raised before KLayout builds the PCell, so no PCell-produce trace.
    assert "PCellDeclaration" not in capfd.readouterr().err


@pytest.mark.parametrize("variant", ["gf180mcuD", "ihp-sg13g2"])
def test_serpentine_is_refused_on_other_pdk_families(tmp_path, variant):
    """Not silently drawn straight: only sky130 is characterised."""
    root = _install(tmp_path, variant)
    with pytest.raises(GenError, match="only supported on sky130, not on PDK family"):
        _gen(tmp_path, root, variant=variant, width_um=1.0, length_um=50.0, runs=2)


# --------------------------------------------------------------------------- #
# klt layout-plan route
# --------------------------------------------------------------------------- #


def test_layout_plan_folds_a_netlist_resistor_into_one_serpentine(tmp_path):
    """The issue's reproducer through ``klt layout-plan``: one
    ``res_xhigh_po_1p41`` of L=600 and ``params.runs`` on the group. The
    group's ``length_um`` is still the netlist L (no new binding), the plan's
    cell is DRC clean and extracts as ONE device of L=600."""
    root = _install(tmp_path, "sky130A")
    source = tmp_path / "r.spice"
    source.write_text(
        ".subckt rr A B SUB\n"
        "XR1 A B SUB sky130_fd_pr__res_xhigh_po_1p41 L=600u mult=1 m=1\n"
        ".ends\n"
    )
    request = {
        "netlist": {"path": str(source), "top": "rr", "form": "subckt-call"},
        "pdk": {"root": str(root), "variant": "sky130A"},
        "device_groups": [
            {
                "id": "r",
                "devices": [{"name": "1", "device_class": "RES_XHIGH_PO"}],
                "generator": "res_array",
                "params": {"runs": 2},
            }
        ],
        "rows": [{"order": ["r"], "spacing_um": 0}],
        "routing": {"width_um": 0.3},
        "options": {"output": str(tmp_path / "r.gds")},
    }
    report = execute_layout_plan_document(request, request_dir=str(tmp_path))

    resolved = report["device_groups"][0]["resolved_params"]
    assert resolved["length_um"] == 600.0  # from the netlist L, unchanged binding
    assert resolved["width_um"] == 1.41
    assert resolved["runs"] == 2
    assert report["unrouted_nets"] == []

    assert run_drc(report["gds_path"], "sky130")["status"] == "clean"
    counts, got_l, got_w = _extracted_lw(report["gds_path"])
    assert counts == {"res_xhigh_po": 1}
    assert (got_l, got_w) == (pytest.approx(600.0), pytest.approx(1.41))
