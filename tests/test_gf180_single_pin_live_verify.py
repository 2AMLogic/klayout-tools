"""Offline tests for `scripts/gf180_single_pin_live_verify.py` (issue #9202).

The driver itself runs only as a Spot `repo-script` job on a real gf180mcuD
install (`docs/design/gf180-single-pin-markers-live-run.md`); what runs
here is its pure half on a tiny synthetic GDS: the 2 x 2 dbu marker scan,
the coarsened-marker check, the DEF single-pin net reader, the input pin
check, the refusal parser and the acceptance verdict.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"


def _load(name: str):
    if name in sys.modules:  # the driver already imported this sibling
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


live = _load("_gf180_single_pin_checks")

#: The refusal gf180-trng#1075 reported, verbatim.
_REPORTED_REFUSAL = (
    "block 'ring': gds 'layout/digital/trng_top.gds' cannot be composed at the "
    "required dbu=0.001: a shape vertex on layer 34/0 in cell 'trng_top' carries "
    "coordinate (472089, 763279) dbu, which is not on the ratio-2 (0.001um) grid "
    "-- composing would silently round it, so the request is refused and no output "
    "is written"
)

#: The committed marker for ``u_interface/_0529_`` and the 2 dbu box with even
#: edges nearest the same pin centre (472090, 763280) that the #9197 producer
#: stamps instead: shifted +1 dbu on each even axis.
_ODD = (472089, 763279, 472091, 763281)
_EVEN = (472090, 763280, 472092, 763282)


def _write_gds(path: Path, cell: str, dbu: float, shapes: list[tuple]) -> None:
    """A one-cell stream; each shape is ``(layer, datatype, kdb shape, property)``."""
    layout = kdb.Layout()
    layout.dbu = dbu
    top = layout.create_cell(cell)
    for layer, datatype, geometry, name in shapes:
        shape = top.shapes(layout.layer(layer, datatype)).insert(geometry)
        if name is not None:
            shape.set_property(live.DEF_NET_NAME_PROPERTY_ID, name)
    layout.write(str(path))


def _box(edges):
    return kdb.Box(*edges)


def test_driver_shares_the_checks_and_never_imports_klayout_tools():
    """The driver runs under the job interpreter before the pinned ``klt``
    venv exists, so neither half may import the image's own
    ``klayout_tools``; and the driver must bind the sibling module's checks,
    not a copy of them."""
    for name in (
        "gf180_single_pin_live_verify",
        "_gf180_single_pin_checks",
        "_gf180_single_pin_job",
    ):
        source = (SCRIPTS_DIR / f"{name}.py").read_text()
        assert re.search(r"^\s*(?:from|import)\s+klayout_tools", source, re.M) is None

    driver = _load("gf180_single_pin_live_verify")

    assert driver.evaluate_leg is live.evaluate_leg
    assert driver.scan_single_pin_markers is live.scan_single_pin_markers
    job = _load("_gf180_single_pin_job")

    assert driver.run_klt is job.run_klt
    assert job.parse_args([]).pdk_root is None
    assert job.parse_args(["--pdk-root", "/p/gf180mcuD"]).pdk_root == Path(
        "/p/gf180mcuD"
    )


def test_scan_lists_2x2_named_boxes_and_grades_their_edges(tmp_path):
    gds = tmp_path / "merged.gds"
    _write_gds(
        gds,
        "trng_top",
        0.0005,
        [
            (34, 0, _box(_ODD), "odd"),
            (34, 0, _box(_EVEN), "even"),
            (34, 0, _box((0, 0, 3, 3)), "too_big"),  # not a marker
            (34, 0, _box((10, 10, 12, 12)), None),  # unnamed
            (34, 20, kdb.Path([kdb.Point(0, 0), kdb.Point(99, 0)], 20), "wire"),
        ],
    )

    scan = live.scan_single_pin_markers(gds, "trng_top")

    assert scan["dbu_um"] == 0.0005
    assert scan["named_top_cell_shapes"] == 4
    assert [(m["net"], m["box_dbu"], m["edges_even"]) for m in scan["markers"]] == [
        ("odd", list(_ODD), False),  # sorted by bottom edge
        ("even", list(_EVEN), True),
    ]


def test_scan_refuses_a_stream_without_the_top_cell(tmp_path):
    gds = tmp_path / "other.gds"
    _write_gds(gds, "something_else", 0.0005, [])

    with pytest.raises(RuntimeError, match="no cell 'trng_top'"):
        live.scan_single_pin_markers(gds, "trng_top")


def test_composed_stream_takes_an_even_marker_and_rejects_an_odd_one(tmp_path):
    merged = [
        {"net": "even", "layer": "34/0", "box_dbu": list(_EVEN), "edges_even": True},
        {"net": "odd", "layer": "34/0", "box_dbu": list(_ODD), "edges_even": False},
    ]
    composed = tmp_path / "composed.gds"
    _write_gds(
        composed,
        "ring__trng_top",
        0.001,
        [(34, 0, _box((236045, 381640, 236046, 381641)), "even")],
    )

    taken = live.markers_taken_exactly(merged, composed, "ring__trng_top")

    assert [t["taken_exactly"] for t in taken] == [True, False]
    assert taken[0]["box_dbu_at_composed_dbu"] == [236045, 381640, 236046, 381641]
    assert taken[1]["box_dbu_at_composed_dbu"] == [236044, 381639, 236045, 381640]


_DEF = """\
DESIGN trng_top ;
UNITS DISTANCE MICRONS 2000 ;
NETS 6 ;
   - tie_a ( u_tie1 ZN ) + USE SIGNAL ;
   - tie_b ( u_tie2 ZN + SYNTHESIZED ) ;
   - port_only ( PIN clk ) + USE SIGNAL ;
   - two_pins ( u1 A ) ( u2 B ) + USE SIGNAL ;
   - routed_one ( u3 ZN )
     + ROUTED Metal1 ( 100 200 ) ( 300 200 )
     + USE SIGNAL ;
   - tie_c ( u_tie3 ZN )
     + SOURCE NETLIST
     + USE SIGNAL ;
END NETS
END DESIGN
"""


def test_def_single_pin_nets_counts_unrouted_instance_pins_only():
    """A ``PIN`` terminal is a port, a routed net is drawn, and only
    one-instance-terminal nets are stamped -- klt's own rule."""
    nets = live.def_single_pin_nets(_DEF)

    assert nets == {
        "tie_a": ("u_tie1", "ZN"),
        "tie_b": ("u_tie2", "ZN"),
        "tie_c": ("u_tie3", "ZN"),
    }
    assert live.def_single_pin_nets("DESIGN x ;\nEND DESIGN\n") == {}


def test_wheel_expected_klayout_reads_the_generated_build_info(tmp_path):
    """``hatch_build.py`` writes ``_build_info.py`` with single quotes; the
    first live run read ``None`` from a double-quote-only pattern and so
    installed no KLayout pin."""
    import zipfile

    wheel = tmp_path / "klayout_tools-0.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(
            "klayout_tools/_build_info.py",
            "GIT_COMMIT = 'abc'\nKLAYOUT_VERSION_EXPECTED = '0.30.14'\n",
        )
    double = tmp_path / "double.whl"
    with zipfile.ZipFile(double, "w") as archive:
        archive.writestr(
            "klayout_tools/_build_info.py", 'KLAYOUT_VERSION_EXPECTED = "0.30.9"\n'
        )

    assert live.wheel_expected_klayout(wheel) == "0.30.14"
    assert live.wheel_expected_klayout(double) == "0.30.9"


def test_verify_inputs_pins_the_bytes_before_anything_runs(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "def").write_bytes(b"def-bytes")
    good = {"a/def": live.sha256_file(tmp_path / "a" / "def")}

    verified = live.verify_inputs(tmp_path, good)

    assert [entry["path"] for entry in verified] == ["a/def"]
    assert verified[0]["size"] == 9
    with pytest.raises(live.InputMismatch, match="not the pinned"):
        live.verify_inputs(tmp_path, {"a/def": "0" * 64})
    with pytest.raises(live.InputMismatch, match="input missing"):
        live.verify_inputs(tmp_path, {"a/missing": "0" * 64})


def test_parse_refusal_names_what_the_composer_refused():
    refusal = live.parse_refusal(_REPORTED_REFUSAL)

    assert refusal["block"] == "ring"
    assert refusal["required_dbu_um"] == 0.001
    assert (refusal["layer"], refusal["cell"]) == ("34/0", "trng_top")
    assert refusal["coordinate"] == [472089, 763279]
    assert live.is_dbu_refusal(refusal)
    assert not live.is_dbu_refusal(live.parse_refusal(None))
    assert not live.is_dbu_refusal(live.parse_refusal("request.blocks: required"))


def test_refusal_names_a_marker_only_on_its_layer_and_corner():
    markers = [{"net": "odd", "layer": "34/0", "box_dbu": list(_ODD)}]
    refusal = live.parse_refusal(_REPORTED_REFUSAL)

    assert live.refusal_names_a_marker(refusal, markers)
    assert not live.refusal_names_a_marker(
        {**refusal, "coordinate": [472090, 763279]}, markers
    )
    assert not live.refusal_names_a_marker({**refusal, "layer": "34/20"}, markers)
    assert not live.refusal_names_a_marker({**refusal, "coordinate": None}, markers)


def test_compose_request_is_the_refused_ring_fit_shape():
    """`klt gen-compose` refuses a request without a `placement` object (the
    first live run's finding); the block keeps the refused request's id and
    `explicit` strategy, and the `cell` form klt documents for a stream no
    `klt gen` verb produced."""
    request = live.compose_request(Path("merged.gds"), Path("out.gds"), "fp_block")

    assert request["blocks"] == [
        {"id": "ring", "cell": {"gds_path": "merged.gds", "cell_name": "trng_top"}}
    ]
    assert request["placement"] == {
        "strategy": "explicit",
        "order": ["ring"],
        "origins_um": {"ring": {"x": 0.0, "y": 0.0}},
    }
    assert request["pdk"] == {"variant": "gf180mcuD"}
    assert request["options"] == {"cell_name": "fp_block", "output": "out.gds"}


def _passing_leg() -> dict:
    return {
        "scan": {
            "markers": [
                {
                    "net": "tie",
                    "layer": "34/0",
                    "box_dbu": list(_EVEN),
                    "edges_even": True,
                }
            ]
        },
        "merge": {
            "payload": {
                "def_net_names": {
                    "single_pin_markers": 1,
                    "unresolved_single_pin_nets": [],
                }
            }
        },
        "compose": {"exit_code": 0},
        "extract": {"exit_code": 0, "net_count": 1, "nets": [{"name": "tie"}]},
    }


def test_evaluate_leg_passes_only_when_all_three_boxes_hold():
    leg = _passing_leg()
    assert live.evaluate_leg(leg, ["tie"])["all_passed"] is True


@pytest.mark.parametrize(
    ("breaks", "box"),
    [
        ("odd_marker", "markers_even_edged"),
        ("unreported_marker", "markers_even_edged"),
        ("no_markers", "markers_even_edged"),
        ("compose_refused", "compose_accepts"),
        ("name_lost", "extract_keeps_names"),
    ],
)
def test_evaluate_leg_fails_the_box_that_broke(breaks, box):
    leg = _passing_leg()
    marker = leg["scan"]["markers"][0]
    if breaks == "odd_marker":
        marker["edges_even"] = False
    elif breaks == "unreported_marker":
        leg["merge"]["payload"]["def_net_names"]["single_pin_markers"] = 2
    elif breaks == "no_markers":
        leg["scan"]["markers"] = []
    elif breaks == "compose_refused":
        leg["compose"]["exit_code"] = 1
    else:
        leg["extract"]["nets"] = [{"name": "$1"}]

    boxes = live.evaluate_leg(leg, ["tie"])

    assert boxes[box]["passed"] is False
    assert boxes["all_passed"] is False
