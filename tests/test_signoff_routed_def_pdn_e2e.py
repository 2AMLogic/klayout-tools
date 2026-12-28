"""`klt signoff` grading the documented workflow of issue #11569 end to end:
the real ``klt place-and-route --from-def --gds`` response, cited in a
manifest beside ERC and gate-level LVS reports that hashed the same GDS.

The responses are produced by the public CLI on the synthetic routed block of
``tests/helpers/routed_def_pdn_fixtures.py``; the grading boundary alone, on
hand-built responses, is ``tests/test_signoff_routed_def_pdn.py``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.routed_def_pdn_fixtures import (
    _CELL,
    _NO_TAP_PLACEMENTS,
    _PLACEMENTS,
    _TAP,
    _build_env,
    _build_routed_env,
    _committed_gds,
    _def_text,
    _report,
    kdb,
)
from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report
from test_signoff import (
    ERC_CLEAN_ENVELOPE,
    ERC_SUPPLY_SPEC,
    LVS_MATCH_POWER_MATCH_ENVELOPE,
    POWER_CONNECTIVITY_UNCHECKED,
    _erc_evidence,
    _item_11,
    _manifest,
    _write,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


_PDN_SPEC = {
    **ERC_SUPPLY_SPEC,
    "stackup": [
        *ERC_SUPPLY_SPEC["stackup"],
        {"name": "M1", "layer": "19/0"},
        {"name": "M2", "layer": "20/0"},
    ],
}


def _grade(
    tmp_path: Path, report: dict, gds_hash: str, spec: dict = _PDN_SPEC, **lvs_overrides
):
    """Grade a manifest citing the CLI's response beside an ERC and a
    gate-level LVS report that both hashed ``gds_hash``."""
    erc = _erc_evidence(
        tmp_path,
        {
            **ERC_CLEAN_ENVELOPE,
            "top": "top",
            "provenance": {
                **ERC_CLEAN_ENVELOPE["provenance"],
                "input": {"content_hash": gds_hash},
            },
        },
        spec,
        prefix="e-erc",
    )
    lvs = _write(
        tmp_path,
        "e-lvs.json",
        {
            **LVS_MATCH_POWER_MATCH_ENVELOPE,
            "top": "top",
            **lvs_overrides,
            "provenance": {
                **LVS_MATCH_POWER_MATCH_ENVELOPE["provenance"],
                "input": {"content_hash": gds_hash},
            },
        },
    )
    pdn = _write(tmp_path, "pdn-from-def.json", report)
    return build_tier_report(
        _manifest(kind="digital", evidence={"11": [erc, lvs, pdn]})
    )


# --------------------------------------------------------------------------- #
# The consumer: `klt signoff` grading the documented workflow
# --------------------------------------------------------------------------- #


def _cli(capsys, *args: str) -> tuple[int, dict]:
    code = main([*args, "--format", "json"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out or captured.err)


def test_item_11_met_for_an_existing_gds_through_the_documented_workflow(
    tmp_path, monkeypatch, capsys
):
    """The acceptance case, every report produced by the published command on
    one routed block: supply ERC, gate-level LVS and the PDN facts collected
    from the routed DEF grade item 11 `met` -- with no OpenROAD process and
    the original DEF and GDS bytes untouched."""
    request_path, def_path, gds_path, spec, lvs_request = _build_routed_env(
        tmp_path, monkeypatch
    )
    before = (_sha256(def_path), _sha256(gds_path))

    report = _report(capsys, request_path, def_path, "--gds", gds_path)
    assert report["from_def"]["gds"]["matches_def"] is True, report["from_def"]
    assert report["from_def"]["gds"]["verified_grid_nets"] == ["VPWR", "VGND"]
    item = _grade_real_reports(tmp_path, capsys, report, gds_path, spec, lvs_request)
    assert item["status"] == "met", (item["reason"], item.get("detail"))
    assert item["reason"] is None
    power_delivery = item["citation"]["power_delivery"]
    assert power_delivery["pdn"] is True
    assert power_delivery["strap_layers"] == ["M2"]
    assert power_delivery["tapcell_master"] == _TAP
    assert power_delivery["routed_def"] == {
        "def_path": def_path,
        "def_content_hash": f"sha256:{before[0]}",
        "gds_path": gds_path,
        "gds_content_hash": f"sha256:{before[1]}",
    }
    # No reroute: the caller's artifacts are exactly the bytes they were.
    assert (_sha256(def_path), _sha256(gds_path)) == before


def test_item_11_unmet_for_an_unrelated_def_gds_pairing(tmp_path, monkeypatch, capsys):
    request_path, def_path, _ = _build_env(tmp_path, monkeypatch)
    other = tmp_path / "artifacts" / "other.gds"
    _committed_gds(other, placements=_PLACEMENTS[:1] + _PLACEMENTS[3:])

    report = _report(capsys, request_path, def_path, "--gds", str(other))
    item = _item_11(_grade(tmp_path, report, report["from_def"]["gds"]["content_hash"]))

    assert item["status"] == "unmet"
    assert item["reason"] == "def_gds_mismatch"
    assert item["detail"]["routed_def"]["def_only"] == [
        f"{_TAP} r0 (0, 0)",
        f"{_CELL} m0 (1040, 3200)",
    ]


def test_item_11_unmet_when_the_cited_erc_ran_on_another_gds(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)

    report = _report(capsys, request_path, def_path, "--gds", gds_path)
    item = _item_11(_grade(tmp_path, report, "sha256:someOtherLayout"))

    assert item["reason"] == "def_gds_mismatch"
    assert item["detail"]["routed_def"]["problem"] == "gds_is_not_the_cited_layout"


def test_item_11_stale_when_the_routed_def_changes_after_collection(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)
    report = _report(capsys, request_path, def_path, "--gds", gds_path)
    gds_hash = report["from_def"]["gds"]["content_hash"]
    assert _item_11(_grade(tmp_path, report, gds_hash))["status"] == "met"

    Path(def_path).write_text(_def_text(taps=False), encoding="utf-8")
    item = _item_11(_grade(tmp_path, report, gds_hash))

    assert item["status"] == "unmet"
    assert item["reason"] == "stale_evidence"


def test_item_11_unverified_without_a_compared_gds(tmp_path, monkeypatch, capsys):
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)

    report = _report(capsys, request_path, def_path)
    item = _item_11(_grade(tmp_path, report, f"sha256:{_sha256(gds_path)}"))

    assert item["reason"] == "def_gds_unverified"


@pytest.mark.parametrize(
    ("def_text", "placements", "spec", "reason"),
    [
        (_def_text(rails_only=True), _PLACEMENTS, _PDN_SPEC, "no_pdn"),
        (_def_text(taps=False), _NO_TAP_PLACEMENTS, _PDN_SPEC, "no_tapcell_master"),
        (_def_text(), _PLACEMENTS, ERC_SUPPLY_SPEC, "supply_spec_incomplete"),
    ],
    ids=["no-grid", "no-taps", "strap-outside-stackup"],
)
def test_item_11_keeps_its_pdn_reasons_on_measured_absences(
    tmp_path, monkeypatch, capsys, def_text, placements, spec, reason
):
    """A DEF without a grid, without the library's taps, or strapped on a
    layer the cited ERC spec's stackup never named, is refused by the
    branch's own reasons -- read from measured counts, not a configured echo."""
    request_path, def_path, gds_path = _build_env(
        tmp_path, monkeypatch, def_text=def_text, placements=placements
    )
    report = _report(capsys, request_path, def_path, "--gds", gds_path)

    item = _item_11(
        _grade(tmp_path, report, report["from_def"]["gds"]["content_hash"], spec)
    )

    assert item["status"] == "unmet"
    assert item["reason"] == reason


def test_item_11_met_for_a_tapless_library_through_the_entry_point(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path, gds_path = _build_env(
        tmp_path,
        monkeypatch,
        def_text=_def_text(taps=False),
        placements=_NO_TAP_PLACEMENTS,
        library={"tapcell": None},
    )
    report = _report(capsys, request_path, def_path, "--gds", gds_path)

    item = _item_11(_grade(tmp_path, report, report["from_def"]["gds"]["content_hash"]))

    assert item["status"] == "met"
    assert item["citation"]["power_delivery"]["tapless"] is True


def test_item_11_unproven_when_the_lvs_power_connectivity_is_unchecked(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)
    report = _report(capsys, request_path, def_path, "--gds", gds_path)

    item = _item_11(
        _grade(
            tmp_path,
            report,
            report["from_def"]["gds"]["content_hash"],
            power_connectivity=POWER_CONNECTIVITY_UNCHECKED,
        )
    )

    assert item["status"] == "unmet"
    assert item["reason"] == "lvs_supply_unproven"


def test_item_11_unmet_for_the_same_placement_with_another_routing(
    tmp_path, monkeypatch, capsys
):
    """A strapped DEF paired with a rail-only stream of the same placement:
    supply continuity can hold there, but the measured grid is not in it."""
    request_path, def_path, _ = _build_env(tmp_path, monkeypatch)
    rails = tmp_path / "artifacts" / "rails.gds"
    _committed_gds(rails, straps=False)

    report = _report(capsys, request_path, def_path, "--gds", str(rails))
    item = _item_11(_grade(tmp_path, report, report["from_def"]["gds"]["content_hash"]))

    assert item["reason"] == "def_gds_mismatch"
    assert "20/0" in item["detail"]["routed_def"]["pdn_missing_layers"]


def test_item_11_accepts_the_portable_paths_the_producer_writes(
    tmp_path, monkeypatch, capsys
):
    """``request.portable_paths`` records ``{path, scope: "repo"}``; the grader
    resolves both artifacts through it, drift checks included."""
    (tmp_path / ".git").mkdir()
    request_path, def_path, gds_path = _build_env(
        tmp_path, monkeypatch, portable_paths=True
    )

    report = _report(capsys, request_path, def_path, "--gds", gds_path)
    assert report["from_def"]["def_path"] == {
        "path": "evidence/top.def",
        "scope": "repo",
    }
    gds_hash = report["from_def"]["gds"]["content_hash"]
    assert _item_11(_grade(tmp_path, report, gds_hash))["status"] == "met"

    with Path(gds_path).open("ab") as stream:
        stream.write(b"\0\0")
    item = _item_11(_grade(tmp_path, report, gds_hash))

    assert item["reason"] == "stale_evidence"
    assert item["detail"]["routed_def"]["problem"] == "gds_changed"


def test_item_11_stale_when_a_pdk_root_token_artifact_changes(
    tmp_path, monkeypatch, capsys
):
    """A DEF under the PDK root is recorded as ``$PDK_ROOT/...``; the grader
    places the token on this host, so a changed file is stale."""
    request_path, def_path, gds_path = _build_env(
        tmp_path, monkeypatch, portable_paths=True
    )
    installed = tmp_path / "install/asap7/libs.ref" / _CELL / "def" / "top.def"
    installed.parent.mkdir()
    installed.write_bytes(Path(def_path).read_bytes())

    report = _report(capsys, request_path, str(installed), "--gds", gds_path)
    assert report["from_def"]["def_path"] == (
        f"$PDK_ROOT/asap7/libs.ref/{_CELL}/def/top.def"
    )
    gds_hash = report["from_def"]["gds"]["content_hash"]
    assert _item_11(_grade(tmp_path, report, gds_hash))["status"] == "met"

    installed.write_text(
        installed.read_text().replace("SHAPE STRIPE", "SHAPE FOLLOWPIN")
    )
    item = _item_11(_grade(tmp_path, report, gds_hash))

    assert item["reason"] == "stale_evidence"
    assert item["detail"]["routed_def"]["problem"] == "def_changed"


def _grade_real_reports(tmp_path, capsys, report, gds_path, spec, lvs_request):
    # Exit 4: no antenna table applies; the connectivity verdict is clean.
    code, erc = _cli(capsys, "erc", gds_path, spec)
    assert code == 4 and erc["erc_findings"] == [], erc
    code, lvs = _cli(capsys, "lvs", lvs_request)
    assert code == 0 and lvs["power_connectivity"]["status"] == "match", lvs

    evidence = [
        _write(tmp_path, f"gcd_{name}.json", envelope)
        for name, envelope in (("erc", erc), ("lvs", lvs), ("pdn", report))
    ]
    result = build_tier_report(_manifest(kind="digital", evidence={"11": evidence}))

    return _item_11(result)


#: Defects that leave the strap run and the via cut both drawn, but apart.
_DISCONNECTED = ("shifted-strap", "insulated-landing", "split-strap")


def _disconnect(defect: str, text: str, top, strap_layer: int) -> str:
    """Separate each supply's M2 strap from the grid: ``shifted-strap`` moves
    it off its via in DEF and GDS alike; ``insulated-landing`` leaves the DEF
    good and rings the via landing with a one-dbu gap in the GDS;
    ``split-strap`` cuts the GDS strap with a one-dbu slot."""
    straps = top.shapes(strap_layer)
    straps.clear()
    for x, y in ((200, 2600), (1900, 100)):
        strap = kdb.Region(kdb.Box(x - 50, 0, x + 50, 2700))
        landing = kdb.Region(kdb.Box(x - 30, y - 30, x + 30, y + 30))
        if defect == "shifted-strap":
            moved = x + 300 if x < 1000 else x - 300
            text = text.replace(
                f"( {x} 0 ) ( {x} 2700 )", f"( {moved} 0 ) ( {moved} 2700 )"
            )
            strap = strap.moved(moved - x, 0) + landing
        elif defect == "insulated-landing":
            strap = (strap - landing.sized(1)) + landing
        else:
            strap -= kdb.Region(kdb.Box(x - 50, 1500, x + 50, 1501))
        straps.insert(strap)
    return text


@pytest.mark.parametrize(
    "defect",
    ["landing-only", "inside-pad", "via-before-point", "one-missing-cut"]
    + list(_DISCONNECTED),
)
def test_item_11_requires_a_physical_grid_on_each_supply(
    tmp_path, monkeypatch, capsys, defect
):
    request, routed, gds, spec, lvs_request = _build_routed_env(tmp_path, monkeypatch)
    text = Path(routed).read_text()
    layout = kdb.Layout()
    layout.read(gds)
    top = layout.cell("top")
    if defect in _DISCONNECTED:
        text = _disconnect(defect, text, top, layout.layer(69, 20))
    elif defect in {"landing-only", "inside-pad"}:
        stripes = top.shapes(layout.layer(69, 20))
        stripes.clear()
        for x, y in ((200, 2600), (1900, 100)):
            short = f"  NEW M2 20 + SHAPE STRIPE ( {x} {y - 10} ) ( {x} {y + 10} )\n"
            text = text.replace(
                f"  NEW M2 100 + SHAPE STRIPE ( {x} 0 ) ( {x} 2700 )\n",
                short if defect == "inside-pad" else "",
            )
            stripes.insert(kdb.Box(x - 30, y - 30, x + 30, y + 30))
    elif defect == "via-before-point":
        for x, y in ((200, 2600), (1900, 100)):
            text = text.replace(f"( {x} {y} ) V1", f"V1 ( {x} {y} )")
        top.shapes(layout.layer(68, 44)).clear()
    else:
        cuts = top.shapes(layout.layer(68, 44))
        next(shape for shape in cuts.each() if shape.bbox().center().x == 200).delete()
    Path(routed).write_text(text)
    layout.write(gds)
    report = _report(capsys, request, routed, "--gds", gds)
    item = _grade_real_reports(tmp_path, capsys, report, gds, spec, lvs_request)
    assert item["status"] == "unmet"
    comparison = report["from_def"]["gds"]
    assert "VPWR" not in comparison["verified_grid_nets"]
    if defect == "landing-only":
        assert report["power"]["pdn"] is False
        assert item["reason"] == "no_pdn"
    else:
        assert comparison["matches_def"] is False
        assert item["reason"] == "def_gds_mismatch"
    if defect in _DISCONNECTED:
        assert comparison["pdn_missing_layers"] == [
            "VGND: strap continuity",
            "VPWR: strap continuity",
        ]


def _without_rail_annotations(text: str, top, layout) -> str:
    """Each supply's via and M1 landing moved off its rail to an isolated pad,
    in DEF and GDS alike, with the optional FOLLOWPIN annotations removed."""
    for layer, datatype, half in ((68, 20, 30), (68, 44, 25)):
        shapes = top.shapes(layout.layer(layer, datatype))
        for shape in list(shapes.each()):
            box = shape.bbox()
            if box.width() == 2 * half:
                y = box.center().y
                shape.delete()
                shapes.insert(box.moved(0, 800 - y))
    for x, y in ((200, 2600), (1900, 100)):
        text = text.replace(f"( {x} {y} ) V1", f"( {x} 800 ) V1")
    return text.replace(" + SHAPE FOLLOWPIN", "")


def _borrowed_ground(text: str, top, layout) -> str:
    """VGND's record repeats VPWR's routing and the ground strap and cut are
    gone from the GDS, so one conductor would answer for both supplies."""
    head, rest = text.split("- VPWR\n", 1)
    power, rest = rest.split("  + USE POWER ;\n", 1)
    _, tail = rest.split("  + USE GROUND ;\n", 1)
    for layer, datatype in ((69, 20), (68, 44)):
        shapes = top.shapes(layout.layer(layer, datatype))
        for shape in list(shapes.each()):
            if shape.bbox().center().x == 1900:
                shape.delete()
    return (
        f"{head}- VPWR\n{power}  + USE POWER ;\n- VGND\n{power}  + USE GROUND ;\n{tail}"
    )


@pytest.mark.parametrize(
    "defect", [_without_rail_annotations, _borrowed_ground], ids=lambda f: f.__name__
)
def test_item_11_binds_each_strap_to_its_own_supply(
    tmp_path, monkeypatch, capsys, defect
):
    request, routed, gds, spec, lvs_request = _build_routed_env(tmp_path, monkeypatch)
    layout = kdb.Layout()
    layout.read(gds)
    top = layout.cell("top")
    Path(routed).write_text(defect(Path(routed).read_text(), top, layout))
    layout.write(gds)

    report = _report(capsys, request, routed, "--gds", gds)
    item = _grade_real_reports(tmp_path, capsys, report, gds, spec, lvs_request)

    assert report["from_def"]["gds"]["matches_def"] is True, report["from_def"]
    assert item["status"] == "unmet"
    assert item["reason"] == "no_pdn"
    assert item["detail"]["supplies_without_grid"] == ["VPWR", "VGND"]


def test_item_11_does_not_count_an_unplaced_tap_record(tmp_path, monkeypatch, capsys):
    unplaced = _def_text(taps=False).replace(
        "COMPONENTS 3 ;\n", "COMPONENTS 4 ;\n- tap1 tapcell + UNPLACED ;\n"
    )
    request_path, def_path, gds_path = _build_env(
        tmp_path, monkeypatch, def_text=unplaced, placements=_NO_TAP_PLACEMENTS
    )

    report = _report(capsys, request_path, def_path, "--gds", gds_path)
    item = _item_11(_grade(tmp_path, report, report["from_def"]["gds"]["content_hash"]))

    assert report["from_def"]["gds"]["matches_def"] is True, report["from_def"]
    assert report["power"]["placed"]["tapcells"] == 0
    assert item["reason"] == "no_tapcell_master"


def test_item_11_requires_the_stackup_to_map_the_drawn_strap_layer(
    tmp_path, monkeypatch, capsys
):
    request, routed, gds, spec, lvs_request = _build_routed_env(tmp_path, monkeypatch)
    document = json.loads(Path(spec).read_text())
    document["stackup"][-1]["layer"] = "70/20"
    Path(spec).write_text(json.dumps(document))

    report = _report(capsys, request, routed, "--gds", gds)
    item = _grade_real_reports(tmp_path, capsys, report, gds, spec, lvs_request)

    assert item["status"] == "unmet"
    assert item["reason"] == "supply_spec_incomplete"
    assert item["detail"]["strap_layers_outside_stackup"] == [
        {"layer": "M2", "gds_layer": "69/20"}
    ]
