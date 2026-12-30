"""Issue #11557 on the pinned IHP ``sg13g2.lvs``: the two reproducers.

The schematic's own form ties every body terminal to its rail -- an HBT's
``S``, a MOS ``B`` on ``vss``/``vdd``, no tap instances -- while the layout
draws the PDK's tap cells between the rail and the body net, the way the
PDK's own device cells are meant to be used. Left alone the pinned runset
fails exactly as reported (each extracted tap unmatched, each body net
without a reference counterpart). With ``hints.layout_short_nets`` it pairs
every device and net while the report keeps binding the schematic's own
file.

Devices are the PDK's own ``sg13g2_pr.gds`` cells (``npn13G2``, ``ptap1``,
``ntap1``, the default ``pmos``), placed and wired at top level; the
substrate is named by a plain p+ tap under metal labelled ``sub``, since the
deck connects no substrate text layer. Skips cleanly without the standalone
``klayout`` or the pinned install; the coverage without a PDK is
``tests/test_lvs_runset_layout_ties.py`` (hermetic) and
``tests/test_lvs_runset_layout_ties_deck.py`` (a synthetic deck).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

import lvs_tmp_repo
from klayout_tools import lvs, pdk
from klayout_tools._provenance import sha256_file
from klayout_tools.lvs import run_lvs
from test_lvs_runset_cmos5l_cards import _pinned_runset

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

pytestmark = pytest.mark.skipif(
    shutil.which("klayout") is None, reason="klayout binary absent"
)

CATEGORY = "hints.layout_short_nets_applied"
M1, M1T, CONT, ACT, PSD, NWELL, NWELLT = (
    (8, 0),
    (8, 25),
    (6, 0),
    (1, 0),
    (14, 0),
    (31, 0),
    (31, 25),
)

#: The schematic's own form, minimal: the HBT's substrate on the rail.
MINIMAL = ".subckt TOP c b vss\nQ1 c b vss vss npn13G2 le=900n we=70n m=1\n.ends\n"
#: ... and with a PMOS whose body sits in a tapped well beside a second,
#: empty tapped well, as a block with two supply domains has.
MULTI_WELL = (
    ".subckt TOP c b vss dp gp vdd\n"
    "Q1 c b vss vss npn13G2 le=900n we=70n m=1\n"
    "M1 dp gp vdd vdd sg13_lv_pmos w=0.15u l=0.13u ng=1 m=1\n"
    ".ends\n"
)
MINIMAL_TIE = {"layout_short_nets": {"nets": [["vss", "sub"]]}}
ALL_TIES = {"layout_short_nets": {"nets": [["vss", "sub"], ["vdd", "WELL1", "WELL2"]]}}


@pytest.fixture(scope="module")
def runset() -> Path:
    return _pinned_runset("ihp-sg13g2")


@pytest.fixture(scope="module")
def primitives(runset) -> Path:
    try:
        lib = Path(pdk.find_pdk(variant="ihp-sg13g2")["assets"]["libs_ref"])
    except Exception:  # any resolution failure means "absent"
        pytest.skip("no ihp-sg13g2 PDK install")
    path = lib / "sg13g2_pr" / "gds" / "sg13g2_pr.gds"
    if not path.is_file():
        pytest.skip("install lacks the sg13g2_pr primitives")
    return path


def _layout(path: Path, primitives: Path, *, wells: bool, labels: bool = True) -> None:
    """``TOP``: one ``npn13G2`` (C on ``c``, B on ``b``, E on ``vss``), one or
    two ``ptap1`` from ``vss`` to the substrate, and with ``wells`` a PMOS in
    ``WELL1`` and an ``ntap1`` each on ``WELL1`` and an empty ``WELL2``, both
    from ``vdd``. Coordinates are the PDK cells' own, in database units."""
    ly = kdb.Layout()
    ly.read(str(primitives))
    top = ly.create_cell("TOP")

    def box(layer, *coords):
        top.shapes(ly.layer(*layer)).insert(kdb.Box(*coords))

    def text(layer, name, x, y):
        top.shapes(ly.layer(*layer)).insert(kdb.Text(name, x, y))

    def place(cell, x, y):
        top.insert(kdb.CellInstArray(ly.cell(cell).cell_index(), kdb.Trans(x, y)))

    place("npn13G2", 0, 0)  # C pad top, B pad bottom, E column in the middle
    box(M1, 350, -600, 2640, -200)  # E, led right
    text(M1T, "vss", 1500, -400)
    box(M1, -975, 1020, 975, 2000)
    text(M1T, "c", 0, 1700)
    box(M1, -3000, -1250, -925, -1010)
    text(M1T, "b", -2500, -1130)
    # Two ptap1 in parallel between vss and the substrate (the deck combines them).
    for i in range(2):
        place("ptap1", 2000 + 1200 * i, -2000)
    box(M1, 2140, -1910, 3840, -1310)
    box(M1, 2140, -1910, 2640, -200)
    # Name the substrate: a plain p+ tap under metal labelled sub. Without
    # labels the substrate and both wells stay unnamed (issue #12166).
    if labels:
        box(ACT, -6000, -2000, -5200, -1200)
        box(PSD, -6030, -2030, -5170, -1170)
        box(CONT, -5800, -1800, -5400, -1400)
        box(M1, -6000, -2000, -5200, -1200)
        text(M1T, "sub", -5600, -1600)
    if wells:
        for i in range(2):
            x = 8000 + i * 8000
            place("ntap1", x, 0)
            box(NWELL, x - 3000, -3000, x + 4000, 4000)
            if labels:
                text(NWELLT, f"WELL{i + 1}", x - 2000, 3000)
            box(M1, x + 140, 90, x + 640, 5000)
        box(M1, 8140, 4600, 16640, 5000)
        text(M1T, "vdd", 8400, 4800)
        place("pmos", 9500, 1000)  # in WELL1: S left, D right, gate in the middle
        box(M1, 9570, 1020, 9730, 1280)
        box(M1, 9570, 1280, 9730, 5000)  # S up to the vdd rail
        box(M1, 10140, 1020, 10300, 1280)
        box(M1, 10300, 1020, 11000, 1280)
        text(M1T, "dp", 10700, 1150)
        box(M1, 9870, 895, 10000, 2000)  # gate, contacted over the poly
        for gy in (950, 1150):
            box(CONT, 9915, gy, 9985, gy + 70)
        text(M1T, "gp", 9935, 1700)
    ly.write(str(path))


def _request(
    tmp_path: Path,
    runset: Path,
    primitives: Path,
    *,
    wells,
    hints=None,
    labels=True,
):
    gds = tmp_path / "top.gds"
    _layout(gds, primitives, wells=wells, labels=labels)
    sp = tmp_path / "reference.sp"
    sp.write_text(MULTI_WELL if wells else MINIMAL)
    request = {
        "engine": "klayout-runset",
        "layout": {"file": str(gds), "top": "TOP"},
        "reference": {"netlist": str(sp)},
        "deck_file": str(runset),
        "deck_vars": {"run_mode": "deep"},
    }
    if hints:
        request["hints"] = hints
    return request


def _warnings(report: dict) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == CATEGORY]


@pytest.mark.parametrize(
    ("wells", "ties", "expected"),
    [
        (False, MINIMAL_TIE, [("vss", "sub", {"ptap1": 1})]),
        (
            True,
            ALL_TIES,
            [
                ("vss", "sub", {"ptap1": 1}),
                ("vdd", "WELL1", {"ntap1": 1}),
                ("vdd", "WELL2", {"ntap1": 1}),
            ],
        ),
    ],
)
def test_the_drawn_tie_matches_and_binds_the_schematic_file(
    tmp_path, runset, primitives, wells, ties, expected
):
    request = _request(tmp_path, runset, primitives, wells=wells)
    plain = run_lvs(json.dumps(request))
    assert plain["status"] == "mismatch"
    unmatched = {m["category"] for m in plain["mismatches"] if m["severity"] == "error"}
    assert "device.unmatched" in unmatched and "net.unmatched" in unmatched
    taps = {"ptap1": 1, **({"ntap1": 2} if wells else {})}
    assert {
        k: v for k, v in plain["device_census"]["layout"].items() if "tap" in k
    } == taps
    assert "hints" not in plain

    tied = run_lvs(json.dumps({**request, "hints": ties}))
    assert tied["status"] == "match", [m["description"] for m in tied["mismatches"]]
    assert tied["mismatches"] == _warnings(tied)
    assert all(
        w["severity"] == "warning" and w["side"] == "layout" for w in tied["mismatches"]
    )
    applied = [
        (w["details"]["members"][0], w["details"]["members"][1], w["details"]["taps"])
        for w in tied["mismatches"]
    ]
    assert applied == expected
    assert all(w["details"]["circuit"] == "TOP" for w in tied["mismatches"])
    assert not any("tap" in k for k in tied["device_census"]["layout"])
    assert tied["hints"] == ties
    assert tied["reference"] == request["reference"]["netlist"]
    assert tied["environment"]["reference_sha256"] == sha256_file(
        request["reference"]["netlist"]
    )
    assert tied["error_count"] == 0


def test_an_unasserted_tie_still_fails(tmp_path, runset, primitives):
    request = _request(tmp_path, runset, primitives, wells=True)
    report = run_lvs(
        json.dumps(
            {
                **request,
                "hints": {
                    "layout_short_nets": {"nets": [["vss", "sub"], ["vdd", "WELL1"]]}
                },
            }
        )
    )
    assert report["status"] == "mismatch"
    assert "device.unmatched" in {m["category"] for m in report["mismatches"]}
    assert report["device_census"]["layout"]["ntap1"] == 1
    assert len(_warnings(report)) == 2


def test_an_unbridged_or_unresolved_pair_is_an_error(tmp_path, runset, primitives):
    request = _request(tmp_path, runset, primitives, wells=False)
    for nets, message in (
        ([["vss", "c"]], "no tap device .* bridges layout nets 'vss' and 'c'"),
        ([["vss", "nope"]], "'nope' in group \\['vss', 'nope'\\] names no net"),
    ):
        with pytest.raises(lvs.LvsError, match=message):
            run_lvs(
                json.dumps({**request, "hints": {"layout_short_nets": {"nets": nets}}})
            )


def test_rerun_replays_the_ties(tmp_path, runset, primitives):
    request = _request(tmp_path, runset, primitives, wells=True, hints=ALL_TIES)
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match", report["mismatches"]
    path = tmp_path / "lvs.json"
    path.write_text(json.dumps(report))
    assert lvs.rerun_lvs_report(str(path))["drift"] == []


def _taps(*pairs: tuple[str, str]) -> dict:
    taps = [{"rail": rail, "device_class": cls} for rail, cls in pairs]
    return {"layout_short_nets": {"taps": taps}}


def test_unlabelled_bodies_are_selected_from_the_extraction(
    tmp_path, runset, primitives
):
    """Issue #12166: no substrate contact and no nwell text, so the three body
    nets carry no stored name and only the tap devices identify them."""
    request = _request(tmp_path, runset, primitives, wells=True, labels=False)
    plain = run_lvs(json.dumps(request))
    assert plain["status"] == "mismatch"
    hints = _taps(("vss", "ptap1"), ("vdd", "ntap1"))
    tied = run_lvs(json.dumps({**request, "hints": hints}))
    assert tied["status"] == "match", [m["description"] for m in tied["mismatches"]]
    assert tied["mismatches"] == _warnings(tied)
    details = [w["details"] for w in tied["mismatches"]]
    assert [(d["circuit"], d["members"][0], d["taps"]) for d in details] == [
        ("TOP", "vss", {"ptap1": 1}),
        ("TOP", "vdd", {"ntap1": 1}),
        ("TOP", "vdd", {"ntap1": 1}),
    ]
    bodies = [d["members"][1] for d in details]
    assert len(set(bodies)) == 3 and all(b.startswith("$") for b in bodies)
    assert tied["hints"] == hints
    for key, path in (
        ("layout_sha256", request["layout"]["file"]),
        ("reference_sha256", request["reference"]["netlist"]),
    ):
        assert tied["environment"][key] == sha256_file(path)
    path = tmp_path / "lvs.json"
    path.write_text(json.dumps(tied))
    rerun = lvs.rerun_lvs_report(str(path))
    assert rerun["drift"] == []
    assert rerun["fresh"]["mismatches"] == tied["mismatches"]


def test_an_unselected_or_unbridged_unlabelled_body_is_not_joined(
    tmp_path, runset, primitives
):
    request = _request(tmp_path, runset, primitives, wells=True, labels=False)
    report = run_lvs(json.dumps({**request, "hints": _taps(("vss", "ptap1"))}))
    assert report["status"] == "mismatch"
    assert report["device_census"]["layout"]["ntap1"] == 2
    assert len(_warnings(report)) == 1
    # No ptap1 reaches vdd, and no ntap1 reaches vss.
    for rail, cls in (("vdd", "ptap1"), ("vss", "ntap1")):
        with pytest.raises(
            lvs.LvsError, match=f"no '{cls}' tap device .* connects rail '{rail}'"
        ):
            run_lvs(json.dumps({**request, "hints": _taps((rail, cls))}))
