"""``landing.distance_from_label_um`` and the far-landing warning on
``blocks[].derived_ports[]`` (#9528).

A derived landing is expected on the label's own pad. "Label to net" carries
no devices, so the metals/vias net the access search enumerates can include a
conductor ``klt extract`` keeps separate, and the nearest legal point can
stand on that other conductor, reported as a success. The search still chooses
the same point; it is now reported with its distance from the label and, beyond
one ladder footprint, a warning of its own. Synthetic sky130 macros only (open
PDK layer numbers)."""

import json
import math

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.extract import run_extract
from klayout_tools.gen_compose import GenComposeError, compose
from klayout_tools.gen_compose_landing_warning import _far_landing_warning
from test_gen_compose import pdk_root as pdk_root
from test_gen_compose_port_derivation import (
    ACCESS,
    KEEPOUT,
    MET1,
    MET1_PIN,
    VIA1,
    _blocks,
    _make_macro,
    _spec,
    _two_strip_macro,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

KEEPOUT_ACCESS = {**ACCESS, "keepout_layers": [{"layer": 200, "datatype": 0}]}
FAR = "expected on the label's own pad"
CAP = "hit its candidate cap"


def _report(blocks, name="A"):
    return next(r for r in blocks["m"]["derived_ports"] if r["name"] == name)


def _footprint(landing):
    return max(landing["pad_sides_um"].values())


def _landing(distance_um, footprint_um):
    return {
        "distance_from_label_um": distance_um,
        "pad_sides_um": {"68/20": footprint_um},
    }


def _open_strip_macro(tmp_path):
    return _make_macro(
        tmp_path, [(MET1, (0.0, 0.0, 10.0, 1.0))], [(MET1_PIN, "A", 5.0, 0.5)]
    )


def _keepout_macro(tmp_path):
    """Label A at (2.0, 0.5) on a strip a keep-out shape covers up to x=5."""
    return _make_macro(
        tmp_path,
        [(MET1, (0.0, 0.0, 10.0, 1.0)), (KEEPOUT, (0.0, -1.0, 5.0, 2.0))],
        [(MET1_PIN, "A", 2.0, 0.5)],
    )


def _cap_joined_macro(tmp_path):
    """Label ``A`` sits on a 0.34 um met1 pad that its own via1 escape fills.
    Three microns east an unlabelled met1 strap runs up to the ``met3`` bottom
    plate of a MiM capacitor, whose ``capm`` top plate a ``via3`` lands on the
    ``met4`` that is also label A's own escape."""
    met3, capm, via3, met4, via2, met2 = (
        (70, 20),
        (89, 44),
        (70, 44),
        (71, 20),
        (69, 44),
        (69, 20),
    )
    return _make_macro(
        tmp_path,
        [
            (met3, (5.0, 10.0, 20.0, 15.0)),
            (capm, (10.0, 10.0, 20.0, 15.0)),
            (via3, (14.0, 11.5, 16.0, 13.5)),
            (met4, (1.0, 11.0, 17.0, 14.0)),
            (via3, (2.0, 12.0, 2.2, 12.2)),
            (met3, (0.5, 11.0, 3.5, 14.0)),
            (via2, (2.0, 12.0, 2.2, 12.2)),
            (met2, (0.5, 11.0, 3.5, 14.0)),
            (VIA1, (1.925, 11.925, 2.075, 12.075)),
            (MET1, (1.83, 11.83, 2.17, 12.17)),
            (via2, (6.0, 11.9, 6.2, 12.1)),
            (met2, (5.0, 11.0, 8.0, 14.0)),
            (VIA1, (6.0, 11.925, 6.15, 12.075)),
            (MET1, (5.0, 11.75, 9.0, 12.25)),
        ],
        [(MET1_PIN, "A", 2.0, 12.0)],
    )


def _request(gds, access):
    return {
        "pdk": {"variant": "sky130A"},
        "blocks": [
            {
                "id": "m",
                "cell": {
                    "gds_path": gds,
                    "cell_name": "macro",
                    "ports_from_labels": _spec(["A"], access),
                },
            }
        ],
        "placement": {"strategy": "row", "order": ["m"], "spacing_um": 1.0},
        "options": {"output": "top.gds"},
    }


def test_landing_reports_its_distance_from_the_label(tmp_path):
    """The field is the distance between the two reported points, and the
    point chosen is unchanged: the one the search picked before the field."""
    report = _report(_blocks(_two_strip_macro(tmp_path), _spec(["A"], ACCESS)))
    landing, label = report["landing"], report["label_um"]
    assert landing["distance_from_label_um"] == pytest.approx(
        math.hypot(landing["x_um"] - label["x"], landing["y_um"] - label["y"]),
        rel=1e-12,
    )
    assert landing["distance_from_label_um"] > _footprint(landing)
    assert (landing["x_um"], landing["y_um"]) == pytest.approx((5.565, 0.21))


def test_landing_within_one_footprint_adds_no_warning(tmp_path):
    blocks = _blocks(_open_strip_macro(tmp_path), _spec(["A"], ACCESS))
    landing = _report(blocks)["landing"]
    assert 0.0 < landing["distance_from_label_um"] < _footprint(landing)
    assert blocks["m"]["derived_port_warnings"] == []


@pytest.mark.parametrize(
    "label_x,expected_um",
    [(5.0, 0.0), (5.003, 0.002)],
    ids=["on-grid", "off-grid"],
)
def test_ladder_free_landing_within_manufacturing_grid_is_quiet(
    tmp_path, label_x, expected_um
):
    gds = _make_macro(
        tmp_path, [(MET1, (0.0, 0.0, 10.0, 1.0))], [(MET1_PIN, "A", label_x, 0.5)]
    )
    blocks = _blocks(gds, _spec(["A"], {"up_to": "metal2"}))
    landing = _report(blocks)["landing"]
    assert landing["pad_sides_um"] == {"68/20": 0.0}
    assert landing["distance_from_label_um"] == pytest.approx(expected_um, abs=1e-9)
    assert all(FAR not in w for w in blocks["m"]["derived_port_warnings"])


def test_without_access_there_is_no_landing_field_or_warning(tmp_path):
    blocks = _blocks(_two_strip_macro(tmp_path), _spec(["A"]))
    report = _report(blocks)
    assert report["landing"] is None
    assert "distance_from_label_um" not in report
    assert blocks["m"]["derived_port_warnings"] == []


def test_keepout_blocked_pad_lands_far_and_warns(tmp_path):
    """The label's own pad is under a keep-out shape: the nearest legal point
    is more than a footprint away, and is reported with its distance."""
    blocks = _blocks(_keepout_macro(tmp_path), _spec(["A"], KEEPOUT_ACCESS))
    landing = _report(blocks)["landing"]
    assert landing["truncated"] is False
    assert landing["x_um"] > 5.0
    assert landing["distance_from_label_um"] == pytest.approx(3.25, abs=0.01)
    assert landing["distance_from_label_um"] > _footprint(landing)
    assert len(blocks["m"]["derived_port_warnings"]) == 1
    assert FAR in blocks["m"]["derived_port_warnings"][0]


def test_ladder_free_landing_respects_keepout_layers(tmp_path):
    gds = _keepout_macro(tmp_path)
    access = {**KEEPOUT_ACCESS, "up_to": "metal2", "grid_um": 0.25}
    landing = _report(_blocks(gds, _spec(["A"], access)))["landing"]
    assert landing["via_count"] == 0
    # The keep-out ends at x=5.0, including the grid point on its edge.
    assert (landing["x_um"], landing["y_um"]) == pytest.approx((5.25, 0.5))

    # Naming the landing metal itself covers every remaining candidate.
    access["keepout_layers"] = [{"layer": 68, "datatype": 20}]
    with pytest.raises(GenComposeError, match=r"no legal landing.*keep_out: [1-9]"):
        _blocks(gds, _spec(["A"], access))


def test_far_landing_warns_naming_block_port_and_distance(tmp_path):
    blocks = _blocks(_two_strip_macro(tmp_path), _spec(["A"], ACCESS))
    landing = _report(blocks)["landing"]
    (warning,) = blocks["m"]["derived_port_warnings"]
    assert warning.startswith("block 'm' port 'A': ")
    assert f"{landing['distance_from_label_um']:.3g} um" in warning
    assert f"{_footprint(landing):.3g} um" in warning
    assert FAR in warning
    assert "`klt extract --probe`" in warning
    assert CAP not in warning


def test_cap_hit_and_far_landing_are_two_distinct_warnings(tmp_path):
    blocks = _blocks(
        _keepout_macro(tmp_path),
        _spec(["A"], {**KEEPOUT_ACCESS, "grid_um": 0.1, "max_candidates": 600}),
    )
    landing = _report(blocks)["landing"]
    assert landing["truncated"] is True
    assert landing["candidates_evaluated"] < 600
    assert landing["distance_from_label_um"] > _footprint(landing)
    assert len(blocks["m"]["derived_port_warnings"]) == 2
    cap, far = blocks["m"]["derived_port_warnings"]
    assert CAP in cap and FAR not in cap
    assert FAR in far and f"{landing['distance_from_label_um']:.3g} um" in far
    assert CAP not in far


def test_cap_hit_on_a_near_landing_keeps_only_the_cap_warning(tmp_path):
    blocks = _blocks(
        _open_strip_macro(tmp_path), _spec(["A"], {**ACCESS, "max_candidates": 1})
    )
    landing = _report(blocks)["landing"]
    assert landing["truncated"] is True
    assert landing["distance_from_label_um"] < _footprint(landing)
    (warning,) = blocks["m"]["derived_port_warnings"]
    assert CAP in warning and FAR not in warning


@pytest.mark.parametrize(
    "distance",
    [0.0, 0.21, 0.42, 0.42 * (1 + 1e-12)],
    ids=["zero", "half", "at", "noise"],
)
def test_landing_at_or_within_one_footprint_is_not_far(distance):
    assert _far_landing_warning("m", "A", _landing(distance, 0.42)) is None


@pytest.mark.parametrize("label_x, warn", [(4.5, False), (4.499, True)])
def test_ladder_free_warning_uses_effective_grid_step(
    tmp_path, pdk_root, label_x, warn
):
    # The 0.503 um request snaps to 0.5 um. No grid row crosses the strip,
    # so its centre is the only candidate, either 0.500 or 0.501 um away.
    gds = _make_macro(
        tmp_path, [(MET1, (0.0, 0.1, 10.0, 0.4))], [(MET1_PIN, "A", label_x, 0.25)]
    )
    request = _request(gds, {"up_to": "metal2", "grid_um": 0.503})
    request["pdk"]["root"] = str(pdk_root)
    request["options"]["output"] = str(tmp_path / "top.gds")
    response = compose(request)
    landing = response["blocks"][0]["derived_ports"][0]["landing"]
    assert landing["via_count"] == 0
    assert landing["distance_from_label_um"] == pytest.approx(5.0 - label_x)
    if warn:
        (warning,) = response["warnings"]
        assert FAR in warning and "grid step, 0.5 um" in warning
    else:
        assert response["warnings"] == []


def test_landing_beyond_one_footprint_is_far():
    warning = _far_landing_warning("m", "A", _landing(3.04, 0.42))
    assert warning is not None
    assert warning.startswith("block 'm' port 'A': ")
    assert "3.04 um" in warning and "0.42 um" in warning
    assert FAR in warning and "`klt extract --probe`" in warning


def test_landing_can_sit_on_a_net_the_device_aware_extractor_keeps_separate(
    tmp_path,
):
    """The metals/vias model the search used reads the label's pad and the
    strap as one net (nothing applies the extractor's top-plate-via exclusion
    here), while ``klt extract --probe`` on the same geometry keeps them apart,
    one MiM cap between them. The landing is on the strap: the same point the
    search picked before the field existed."""
    gds = _cap_joined_macro(tmp_path)
    blocks = _blocks(gds, _spec(["A"], ACCESS))
    landing = _report(blocks)["landing"]
    assert (landing["x_um"], landing["y_um"]) == pytest.approx((5.04, 11.97))
    assert landing["distance_from_label_um"] == pytest.approx(3.04, abs=0.01)
    assert landing["truncated"] is False
    (warning,) = blocks["m"]["derived_port_warnings"]
    assert FAR in warning and CAP not in warning

    label_nets = blocks["m"]["label_nets"]
    strap_net = label_nets.nets.probe(MET1, 6500, 12000)
    assert strap_net is not None
    assert strap_net.cluster_id == label_nets.ports["A"][0].cluster_id

    report = run_extract(
        gds,
        "sky130",
        output=str(tmp_path / "macro.spice"),
        probes=[
            {"name": "label", "layer": "metal1", "x": 2.0, "y": 12.0},
            {
                "name": "landing",
                "layer": "metal1",
                "x": landing["x_um"],
                "y": landing["y_um"],
            },
        ],
    )
    assert report["device_counts"] == {"sky130_fd_pr__model__cap_mim": 1}
    by_name = {entry["name"]: entry for entry in report["probes"]}
    assert by_name["label"]["net"] == "A"
    assert by_name["landing"]["found"] is True
    assert by_name["landing"]["cluster_id"] != by_name["label"]["cluster_id"]


def test_compose_response_carries_the_distance_and_the_warning(tmp_path, pdk_root):
    request = _request(_two_strip_macro(tmp_path), ACCESS)
    request["pdk"]["root"] = str(pdk_root)
    request["options"]["output"] = str(tmp_path / "top.gds")
    response = compose(request)
    landing = response["blocks"][0]["derived_ports"][0]["landing"]
    assert landing["distance_from_label_um"] > _footprint(landing)
    assert "x_composed_um" in landing
    far = [w for w in response["warnings"] if FAR in w]
    assert len(far) == 1
    assert far[0].startswith("block 'm' port 'A': ")


def test_cli_json_carries_the_distance_and_the_warning(tmp_path, pdk_root, capsys):
    request = _request(_two_strip_macro(tmp_path), ACCESS)
    request["pdk"]["root"] = str(pdk_root)
    request["options"]["output"] = str(tmp_path / "top.gds")
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request))
    assert main(["gen-compose", str(request_path), "--format", "json"]) == 0
    response = json.loads(capsys.readouterr().out)
    landing = response["blocks"][0]["derived_ports"][0]["landing"]
    assert landing["distance_from_label_um"] > max(landing["pad_sides_um"].values())
    assert [FAR in w for w in response["warnings"]] == [True]


@pytest.mark.parametrize("orientation", ["none", "mirror_x", "rotate_180"])
def test_distance_is_the_same_in_the_composed_frame(tmp_path, pdk_root, orientation):
    request = _request(_two_strip_macro(tmp_path), ACCESS)
    request["pdk"]["root"] = str(pdk_root)
    request["placement"] = {
        "strategy": "explicit",
        "order": ["m"],
        "origins_um": {"m": {"x": 500.0, "y": 300.0}},
    }
    if orientation != "none":
        request["blocks"][0]["orientation"] = orientation
    request["options"]["output"] = str(tmp_path / f"{orientation}.gds")
    landing = compose(request)["blocks"][0]["derived_ports"][0]["landing"]
    source = _report(_blocks(_two_strip_macro(tmp_path), _spec(["A"], ACCESS)))
    assert landing["distance_from_label_um"] == pytest.approx(
        source["landing"]["distance_from_label_um"]
    )
