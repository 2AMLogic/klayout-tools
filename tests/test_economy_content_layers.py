"""Tests for ``klt economy --content-layers`` (issue #9940).

Split out of ``test_economy.py`` for the file-size ratchet.
"""

import hashlib
import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.economy import EconomyError, economy_report
from klayout_tools.economy_content import parse_content_layers

# sha256 of the canonical selection text
# "klt-economy-content-layers/1\\n68/20\\n81/2" -- see content_layers_digest.
_BOTH_LAYERS_DIGEST = (
    "sha256:54b62a50b99401adefd52ee2d8cad5169fc42bc856a06b741ce4c64198f1a201"
)


def _make_blanket_layout() -> kdb.Layout:
    """TOP carries a 10 x 10 um boundary on 81/2 and an inset 6 x 6 um
    rectangle on 68/20 at (2, 2) - (8, 8); dbu = 0.001 um.

    Over every layer the union is the whole 100 um2 bbox (utilization 1.0,
    no empty region); over 68/20 alone it is 36 um2 inside that 100 um2
    frame -- the saturation issue #9940 reports.
    """
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(81, 2)).insert(kdb.Box(0, 0, 10000, 10000))
    top.shapes(layout.layer(68, 20)).insert(kdb.Box(2000, 2000, 8000, 8000))
    return layout


def _write(tmp_path) -> str:
    path = tmp_path / "blanket.gds"
    _make_blanket_layout().write(str(path))
    return str(path)


def _report(tmp_path, **kwargs):
    return economy_report(_write(tmp_path), **kwargs)


# --- default selection unchanged --------------------------------------------


def test_default_selection_saturates_and_echoes_stream_layers(tmp_path):
    report = _report(tmp_path, max_empty_regions=1, grid_cols=2, grid_rows=2)

    assert report["bbox_area_um2"] == pytest.approx(100.0)
    assert report["drawn_area_um2"] == pytest.approx(100.0)
    assert report["utilization"] == pytest.approx(1.0)
    assert report["whitespace_fraction"] == pytest.approx(0.0)
    assert report["empty_region_count"] == 0
    assert report["annotation_layers_excluded"] == []
    assert report["content_layers"] == {
        "source": "default",
        "layers": ["68/20", "81/2"],
        "missing": [],
        "digest": _BOTH_LAYERS_DIGEST,
    }


def test_economy_report_preserves_positional_budget(tmp_path):
    report = economy_report(_write(tmp_path), None, 2, 2, 1, 200.0)

    assert report["budget"]["budget_um2"] == 200.0
    assert report["budget"]["status"] == "pass"


def test_economy_report_preserves_positional_reference(tmp_path):
    report = economy_report(_write(tmp_path), None, 2, 2, 1, None, 200.0)

    assert report["reference"]["ratio"] == pytest.approx(0.5)


# --- filtered top-level figures ---------------------------------------------


def test_content_layers_filter_top_level_figures(tmp_path):
    report = _report(
        tmp_path,
        content_layers=[(68, 20)],
        max_empty_regions=1,
        grid_cols=2,
        grid_rows=2,
    )

    # The measurement frame stays the full top-cell bbox, so the excluded
    # boundary still defines the footprint.
    assert report["bbox_um"]["width"] == pytest.approx(10.0)
    assert report["bbox_area_um2"] == pytest.approx(100.0)
    assert report["drawn_area_um2"] == pytest.approx(36.0)
    assert report["utilization"] == pytest.approx(0.36)
    assert report["whitespace_area_um2"] == pytest.approx(64.0)
    assert report["whitespace_fraction"] == pytest.approx(0.64)

    assert report["tight_bbox_um"] == {
        "left": 2.0,
        "bottom": 2.0,
        "right": 8.0,
        "top": 8.0,
        "width": 6.0,
        "height": 6.0,
    }
    assert report["bbox_tightness"] == pytest.approx(0.36)

    # 8x6 margin grid over 10 um: column 1 (1.25-2.5 um) is 0.4 covered over
    # four of six rows (mean 0.267 >= 0.2) so the left/right band is one
    # column; row 1 (1.667-3.333 um) is 0.8 covered over six of eight columns
    # (mean 0.6) so the bottom/top band is one row.
    assert report["dead_margins_um"] == pytest.approx(
        {"left": 1.25, "right": 1.25, "bottom": 1.667, "top": 1.667}
    )

    # Every 5 x 5 um grid cell holds one 3 x 3 um corner of the rectangle.
    cells = report["whitespace_grid"]["cells"]
    assert [c["covered_fraction"] for c in cells] == pytest.approx([0.36] * 4)

    # bbox minus the inset rectangle is one connected frame-shaped polygon.
    assert report["empty_region_count"] == 1
    (region,) = report["largest_empty_regions"]
    assert region["area_um2"] == pytest.approx(64.0)
    assert region["bbox_um"]["width"] == pytest.approx(10.0)
    assert region["fill_fraction"] == pytest.approx(0.64)

    # The per-cell block keeps its own all-layer (annotation-excluded)
    # selection: TOP alone is still 100 um2 drawn over a 100 um2 extent.
    assert report["cells"] == [
        {
            "name": "TOP",
            "bbox_um": report["bbox_um"],
            "bbox_area_um2": pytest.approx(100.0),
            "drawn_area_um2": pytest.approx(100.0),
            "utilization": pytest.approx(1.0),
        }
    ]
    assert report["annotation_layers_excluded"] == []


def test_area_eff_checks_read_the_filtered_figures(tmp_path):
    saturated = _report(
        tmp_path, area_eff_min_utilization=0.5, area_eff_require_bbox_tightness=True
    )
    assert saturated["area_eff"]["status"] == "pass"

    filtered = _report(
        tmp_path,
        content_layers=[(68, 20)],
        area_eff_min_utilization=0.5,
        area_eff_require_bbox_tightness=True,
        area_eff_max_empty_region_fraction=0.5,
    )
    checks = filtered["area_eff"]["checks"]
    assert checks["utilization"] == {
        "floor": 0.5,
        "actual": pytest.approx(0.36),
        "status": "fail",
    }
    assert checks["bbox_tightness"]["status"] == "fail"
    assert checks["largest_empty_region_fraction"] == {
        "max_allowed_fraction": 0.5,
        "actual_fraction": pytest.approx(0.64),
        "status": "fail",
    }
    assert filtered["area_eff"]["status"] == "fail"


def test_content_layers_missing_from_stream_is_reported_not_fatal(tmp_path):
    report = _report(tmp_path, content_layers=[(68, 20), (72, 20)])

    assert report["content_layers"]["layers"] == ["68/20", "72/20"]
    assert report["content_layers"]["missing"] == ["72/20"]
    assert report["drawn_area_um2"] == pytest.approx(36.0)

    nothing = _report(tmp_path, content_layers=[(72, 20)])
    assert nothing["content_layers"]["missing"] == ["72/20"]
    assert nothing["drawn_area_um2"] == 0.0
    assert nothing["utilization"] == 0.0
    assert nothing["tight_bbox_um"] is None
    assert nothing["bbox_tightness"] == 0.0
    assert nothing["empty_region_count"] == 1


# --- echo and digest ---------------------------------------------------------


def test_content_layers_digest_is_order_and_duplicate_independent(tmp_path):
    one = _report(tmp_path, content_layers=[(68, 20)])
    assert one["content_layers"] == {
        "source": "explicit",
        "layers": ["68/20"],
        "missing": [],
        "digest": one["content_layers"]["digest"],
    }
    assert one["content_layers"]["digest"].startswith("sha256:")
    assert len(one["content_layers"]["digest"]) == len("sha256:") + 64

    shuffled = _report(tmp_path, content_layers=[(81, 2), (68, 20), (68, 20)])
    assert shuffled["content_layers"]["layers"] == ["68/20", "81/2"]
    assert shuffled["content_layers"]["digest"] == _BOTH_LAYERS_DIGEST
    assert shuffled["content_layers"]["digest"] != one["content_layers"]["digest"]

    # The default selection spelled out explicitly is the same selection.
    default = _report(tmp_path)
    assert default["content_layers"]["digest"] == shuffled["content_layers"]["digest"]


def test_content_layers_leave_the_input_hash_alone(tmp_path):
    path = _write(tmp_path)
    expected = "sha256:" + hashlib.sha256(open(path, "rb").read()).hexdigest()

    filtered = economy_report(path, content_layers=[(68, 20)])
    assert filtered["provenance"]["input"]["content_hash"] == expected
    assert filtered["content_layers"]["digest"] != expected


def test_parse_content_layers_accepts_whitespace_and_deduplicates():
    assert parse_content_layers(
        " 68/20 , 81/2,68/20 ", "--content-layers", EconomyError
    ) == (
        (68, 20),
        (81, 2),
    )
    assert parse_content_layers("81/2", "--content-layers", EconomyError) == ((81, 2),)


@pytest.mark.parametrize(
    "raw",
    ["", "68", "68/20,", "68/20;69/20", "a/b", "-68/20", "68/20/0", "68.0/20"],
)
def test_parse_content_layers_rejects_malformed_entries(raw):
    with pytest.raises(EconomyError, match="--content-layers"):
        parse_content_layers(raw, "--content-layers", EconomyError)


def test_reserved_annotation_layer_is_rejected():
    with pytest.raises(EconomyError, match="994/0"):
        parse_content_layers("68/20,994/0", "--content-layers", EconomyError)


def test_library_revalidates_pairs(tmp_path):
    with pytest.raises(EconomyError, match="non-negative integers"):
        _report(tmp_path, content_layers=[("68", 20)])
    with pytest.raises(EconomyError, match="non-negative integers"):
        _report(tmp_path, content_layers=[(-68, 20)])
    with pytest.raises(EconomyError, match="at least one layer"):
        _report(tmp_path, content_layers=[])


@pytest.mark.parametrize(
    "pairs",
    [
        [(True, 0), (1, 0)],
        [(1, 0), (True, 0)],
        [(68, False), (68, 0)],
        [(68, 0), (68, False)],
    ],
)
def test_library_rejects_boolean_content_layers(tmp_path, pairs):
    with pytest.raises(EconomyError, match="non-negative integers"):
        _report(tmp_path, content_layers=pairs)


# --- CLI -----------------------------------------------------------------


def test_cli_content_layers_regression(tmp_path, capsys):
    path = _write(tmp_path)
    common = [
        "--max-empty-regions",
        "1",
        "--grid-cols",
        "2",
        "--grid-rows",
        "2",
        "--format",
        "json",
    ]

    assert main(["economy", path, *common]) == 0
    default = json.loads(capsys.readouterr().out)
    assert default["utilization"] == pytest.approx(1.0)

    assert (
        main(
            [
                "economy",
                path,
                "--content-layers",
                "68/20",
                "--area-eff-min-utilization",
                "0.5",
                *common,
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["bbox_area_um2"] == pytest.approx(100.0)
    assert payload["drawn_area_um2"] == pytest.approx(36.0)
    assert payload["utilization"] == pytest.approx(0.36)
    assert payload["whitespace_fraction"] == pytest.approx(0.64)
    assert payload["empty_region_count"] == 1
    assert payload["area_eff"]["checks"]["utilization"]["status"] == "fail"
    assert payload["area_eff"]["status"] == "fail"
    assert payload["content_layers"]["layers"] == ["68/20"]


def test_cli_malformed_content_layers_is_a_usage_error(tmp_path, capsys):
    path = _write(tmp_path)

    assert (
        main(["economy", path, "--content-layers", "68/20,", "--format", "json"]) == 2
    )
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["command"] == "economy"
    assert "--content-layers" in payload["error"]["message"]
    assert "''" in payload["error"]["message"]

    assert main(["economy", path, "--content-layers", "994/0", "--format", "json"]) == 2
    assert "994/0" in json.loads(capsys.readouterr().err)["error"]["message"]


def test_cli_text_lists_content_layers(tmp_path, capsys):
    path = _write(tmp_path)

    assert main(["economy", path, "--content-layers", "81/2,68/20"]) == 0
    out = capsys.readouterr().out
    assert "content_layers: explicit 68/20, 81/2\n" in out
