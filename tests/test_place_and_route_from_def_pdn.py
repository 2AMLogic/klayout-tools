"""``klt place-and-route --from-def --gds``: the PDN evidence a committed
routed stream yields without a reroute (issue #11569).

The synthetic routed block and its committed GDS are
``tests/helpers/routed_def_pdn_fixtures.py``; every test here drives the
public CLI with an OpenROAD stub that fails the test if any engine process is
invoked. The manifest grading of these responses is
``tests/test_signoff_routed_def_pdn_e2e.py``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from pathlib import Path

import pytest

from helpers.routed_def_pdn_fixtures import (
    _CELL,
    _M1,
    _NO_TAP_PLACEMENTS,
    _PLACEMENTS,
    _TAP,
    _build_env,
    _committed_gds,
    _def_text,
    _report,
    _run,
    kdb,
)
from klayout_tools import (
    output_lock,
    place_and_route_def_evidence,
    place_and_route_merge_only,
)
from klayout_tools.cli import main


def _sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# --------------------------------------------------------------------------- #
# The producer: what `--from-def --gds` reports
# --------------------------------------------------------------------------- #


def test_cli_measures_the_pdn_from_the_def_and_ties_it_to_the_committed_gds(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)

    report = _report(capsys, request_path, def_path, "--gds", gds_path)

    # The two markers of a `place-and-route` envelope (issue #2025), so the
    # response is citable for item 11 -- with `stage_reached` saying that no
    # flow stage ran.
    assert report["stage_reached"] == "merge"
    power = report["power"]
    assert power["evidence"] == "def"
    assert power["pdn"] is True
    assert (power["power_net"], power["ground_net"]) == ("VPWR", "VGND")
    # The tap master is named because instances of it are in the DEF.
    assert power["tapcell_master"] == _TAP
    assert power["tapless"] is False
    assert [strap["layer"] for strap in power["straps"]] == ["M2"]
    assert power["placed"]["tapcells"] == 1
    assert {net["name"] for net in power["placed"]["special_nets"]} == {"VPWR", "VGND"}
    # The GDS was hashed and shown to describe the DEF: every component, as
    # the LEF/DEF reader placed it, is an instance of the committed GDS.
    gds = report["from_def"]["gds"]
    assert gds["path"] == gds_path
    assert gds["content_hash"] == f"sha256:{_sha256(gds_path)}"
    # The merge wrote the deck's 0.00025 um; the committed stream is at the
    # LEF's 0.001. Master names and placements still correspond (#12081).
    assert report["gds_dbu_um"] == pytest.approx(0.00025)
    assert gds["matches_def"] is True
    assert (gds["def_instances"], gds["gds_instances"]) == (4, 4)
    assert gds["def_only"] == gds["gds_only"] == []
    assert report["from_def"]["def_content_hash"] == f"sha256:{_sha256(def_path)}"


@pytest.mark.parametrize("separator", ["\f", "\v"])
def test_cli_rejects_a_miscount_even_with_a_matching_gds(
    tmp_path, monkeypatch, capsys, separator
):
    text = _def_text().replace("COMPONENTS 4 ;", "COMPONENTS 3 ;")
    text = text.replace("- tap1", separator + "- tap1")
    request, path, gds = _build_env(tmp_path, monkeypatch, def_text=text)
    report = _report(capsys, request, path, "--gds", gds)

    assert report["from_def"]["gds"]["matches_def"] is True
    assert report["power"]["placed"]["evidence"] == "unavailable"
    assert report["power"]["placed"]["components"] is None
    assert report["power"]["pdn"] is False


@pytest.mark.parametrize("separator", ["\f", "\v"])
def test_cli_reads_specialnets_after_a_line_break(
    tmp_path, monkeypatch, capsys, separator
):
    text = _def_text().replace("SPECIALNETS 2 ;", separator + "SPECIALNETS 2 ;")
    request, path, gds = _build_env(tmp_path, monkeypatch, def_text=text)
    power = _report(capsys, request, path, "--gds", gds)["power"]

    assert {net["name"] for net in power["placed"]["special_nets"]} == {"VPWR", "VGND"}
    assert power["pdn"] is True


def test_cli_correspondence_survives_a_finer_dbu_and_another_top_cell_name(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path, _ = _build_env(tmp_path, monkeypatch)
    fine = tmp_path / "artifacts" / "fine.gds"
    _committed_gds(fine, dbu=0.0005, top="gcd_top")

    report = _report(capsys, request_path, def_path, "--gds", str(fine))

    assert report["from_def"]["gds"]["matches_def"] is True


def test_cli_unrelated_def_gds_pairing_is_recorded_as_a_mismatch(
    tmp_path, monkeypatch, capsys
):
    """The negative case: a GDS whose placement is not the DEF's -- one
    component moved, one missing -- is refused as a correspondence, naming
    what each side alone holds. The merge itself still succeeds."""
    request_path, def_path, _ = _build_env(tmp_path, monkeypatch)
    other = tmp_path / "artifacts" / "other.gds"
    _committed_gds(other, placements=_PLACEMENTS[:1] + _PLACEMENTS[3:])

    report = _report(capsys, request_path, def_path, "--gds", str(other))

    # The merge itself still succeeds; the mismatch is a reported fact.
    gds = report["from_def"]["gds"]
    assert gds["matches_def"] is False
    assert (gds["def_instances"], gds["gds_instances"]) == (4, 2)
    assert sorted(gds["def_only"]) == [f"{_TAP} r0 (0, 0)", f"{_CELL} m0 (1040, 3200)"]
    assert gds["gds_only"] == []


def test_cli_without_gds_measures_the_def_but_names_no_gds(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path, _ = _build_env(tmp_path, monkeypatch)

    report = _report(capsys, request_path, def_path)

    assert report["power"]["pdn"] is True
    assert "gds" not in report["from_def"]


def test_cli_rail_only_def_has_no_pdn(tmp_path, monkeypatch, capsys):
    """The row-rail fallback's shape -- FOLLOWPIN rails, no straps, no vias
    -- is not a PDN, however many rails it drew."""
    request_path, def_path, _ = _build_env(
        tmp_path, monkeypatch, def_text=_def_text(rails_only=True)
    )

    report = _report(capsys, request_path, def_path)

    assert report["power"]["pdn"] is False
    assert report["power"]["straps"] == []
    assert all(
        net["followpin_segments"] > 0
        for net in report["power"]["placed"]["special_nets"]
    )


def test_cli_def_without_taps_names_no_tap_master(tmp_path, monkeypatch, capsys):
    request_path, def_path, _ = _build_env(
        tmp_path,
        monkeypatch,
        def_text=_def_text(taps=False),
        placements=_NO_TAP_PLACEMENTS,
    )

    report = _report(capsys, request_path, def_path)

    assert report["power"]["pdn"] is True
    assert report["power"]["tapcell_master"] is None
    assert report["power"]["tapless"] is False
    assert report["power"]["placed"]["tapcells"] == 0


def test_cli_tapless_library_is_documented_as_such(tmp_path, monkeypatch, capsys):
    request_path, def_path, _ = _build_env(
        tmp_path,
        monkeypatch,
        def_text=_def_text(taps=False),
        placements=_NO_TAP_PLACEMENTS,
        library={"tapcell": None},
    )

    report = _report(capsys, request_path, def_path)

    assert report["power"]["tapcell_master"] is None
    assert report["power"]["tapless"] is True


def test_cli_unverified_library_names_no_tap_master(tmp_path, monkeypatch, capsys):
    """A library neither in the tap tables nor documented tapless: no master
    is guessed, and the DEF is not searched for tap-shaped names."""
    request_path, def_path, _ = _build_env(tmp_path, monkeypatch, library=None)

    report = _report(capsys, request_path, def_path)

    assert report["power"]["tapcell_master"] is None
    assert report["power"]["tapless"] is False


def test_cli_supply_nets_come_from_the_request_power_block(
    tmp_path, monkeypatch, capsys
):
    """Naming supplies the DEF does not draw is not a PDN: both declared nets
    must be in `SPECIALNETS` with a grid, so a request naming VDD/VSS for a
    VPWR/VGND DEF reads `pdn: false` rather than grading the wrong nets."""
    request_path, def_path, _ = _build_env(
        tmp_path, monkeypatch, power={"power_net": "VDD", "ground_net": "VSS"}
    )

    report = _report(capsys, request_path, def_path)

    assert (report["power"]["power_net"], report["power"]["ground_net"]) == (
        "VDD",
        "VSS",
    )
    assert report["power"]["pdn"] is False


def test_cli_refuses_gds_without_from_def_and_names_missing_or_own_output(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)

    code = main(
        ["place-and-route", request_path, "--gds", gds_path, "--format", "json"]
    )
    assert code == 1
    assert "--gds requires --from-def" in capsys.readouterr().err

    code, _, err = _run(
        capsys, request_path, def_path, "--gds", str(tmp_path / "nope.gds")
    )
    assert code == 1
    assert "--gds GDS not found" in err

    # The merge's own output exists only once a `--from-def` run wrote it.
    _report(capsys, request_path, def_path)
    own_output = str(tmp_path / "artifacts" / "top_from_def.gds")
    code, _, err = _run(capsys, request_path, def_path, "--gds", own_output)
    assert code == 1
    assert "is this run's own output" in err


def test_cli_text_output_states_the_correspondence_and_the_pdn(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)

    _, out, _ = _run(capsys, request_path, def_path, "--gds", gds_path, fmt="text")

    assert "stage_reached: merge" in out
    assert "matches_def: yes (4 DEF components, 4 GDS instances)" in out
    assert "pdn: yes" in out
    assert f"tapcell_master: {_TAP}" in out
    assert "straps: M2" in out
    assert "def_only" not in out

    other = tmp_path / "artifacts" / "other.gds"
    _committed_gds(other, placements=_PLACEMENTS[:1] + _PLACEMENTS[3:])
    _, out, _ = _run(capsys, request_path, def_path, "--gds", str(other), fmt="text")

    assert "matches_def: NO (4 DEF components, 2 GDS instances)" in out
    assert f"def_only: {_TAP} r0 (0, 0)" in out


def test_cli_names_an_unreadable_or_ambiguous_committed_gds(
    tmp_path, monkeypatch, capsys
):
    """A `--gds` file KLayout cannot read, or one naming neither the block's
    top cell nor exactly one top-level cell, is refused by name before any
    comparison -- never read as a mismatch."""
    request_path, def_path, _ = _build_env(tmp_path, monkeypatch)
    (tmp_path / "artifacts" / "not_a_gds.gds").write_text(
        "not a stream", encoding="utf-8"
    )
    code, _, err = _run(
        capsys,
        request_path,
        def_path,
        "--gds",
        str(tmp_path / "artifacts" / "not_a_gds.gds"),
    )
    assert code == 1
    assert "could not read the --gds GDS" in err
    # The caller's file is named, not the private copy that was read.
    assert "klt-merge-" not in err

    ambiguous = kdb.Layout()
    ambiguous.create_cell("a").shapes(ambiguous.layer(*_M1)).insert(kdb.Box(0, 0, 1, 1))
    ambiguous.create_cell("b").shapes(ambiguous.layer(*_M1)).insert(kdb.Box(0, 0, 1, 1))
    ambiguous.write(str(tmp_path / "artifacts" / "ambiguous.gds"))
    code, _, err = _run(
        capsys,
        request_path,
        def_path,
        "--gds",
        str(tmp_path / "artifacts" / "ambiguous.gds"),
    )
    assert code == 1
    assert "has no cell named 'top' and 2 top-level cells" in err


def test_cli_a_gds_with_the_placement_but_not_the_grid_is_a_mismatch(
    tmp_path, monkeypatch, capsys
):
    """Same components, different routing: a rail-only stream must not borrow
    the grid of a strapped DEF."""
    request_path, def_path, _ = _build_env(tmp_path, monkeypatch)
    rails = tmp_path / "artifacts" / "rails.gds"
    _committed_gds(rails, straps=False)

    gds = _report(capsys, request_path, def_path, "--gds", str(rails))["from_def"][
        "gds"
    ]

    assert gds["matches_def"] is False
    assert "20/0" in gds["pdn_missing_layers"]
    assert gds["def_only"] == gds["gds_only"] == []


def test_cli_counts_every_element_of_an_array_reference(tmp_path, monkeypatch, capsys):
    """A one-reference, two-element array is two placements, not one."""
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)
    layout = kdb.Layout()
    layout.read(gds_path)
    top = layout.cell("top")
    tap = layout.cell(_TAP).cell_index()
    next(i for i in top.each_inst() if i.cell_index == tap).delete()
    step, none = kdb.Vector(100000, 0), kdb.Vector(0, 100000)
    top.insert(kdb.CellInstArray(tap, kdb.Trans(), step, none, 2, 1))
    layout.write(gds_path)

    gds = _report(capsys, request_path, def_path, "--gds", gds_path)["from_def"]["gds"]

    assert gds["matches_def"] is False
    assert (gds["def_instances"], gds["gds_instances"]) == (4, 5)
    assert gds["gds_only"] == [f"{_TAP} r0 (100000, 0)"]


def test_cli_compares_its_own_merge_while_it_holds_the_output_lock(
    tmp_path, monkeypatch, capsys
):
    """A concurrent same-top run must not replace the merge mid-comparison."""
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)
    held: list[bool] = []
    seen: list[bool] = []
    real_hold = output_lock.hold_output_dir
    real_compare = place_and_route_merge_only.def_gds_correspondence

    @contextlib.contextmanager
    def _hold(path):
        with real_hold(path):
            held.append(True)
            try:
                yield
            finally:
                held.pop()

    def _compare(*args, **kwargs):
        seen.append(bool(held))
        return real_compare(*args, **kwargs)

    monkeypatch.setattr(output_lock, "hold_output_dir", _hold)
    monkeypatch.setattr(place_and_route_merge_only, "def_gds_correspondence", _compare)
    _report(capsys, request_path, def_path, "--gds", gds_path)

    assert seen == [True]


@pytest.mark.parametrize(("angle", "mag"), [(45, 1), (0, 1.5)])
def test_cli_rejects_non_def_transforms(tmp_path, monkeypatch, capsys, angle, mag):
    request, routed, gds = _build_env(tmp_path, monkeypatch)
    layout = kdb.Layout()
    layout.read(gds)
    tap = next(i for i in layout.cell("top").each_inst() if i.cell.name == _TAP)
    tap.cplx_trans = kdb.ICplxTrans(mag, angle, False, 0, 0)
    layout.write(gds)
    comparison = _report(capsys, request, routed, "--gds", gds)["from_def"]["gds"]
    assert comparison["matches_def"] is False
    assert comparison["gds_only"] and comparison["def_only"]


@pytest.mark.parametrize("artifact", ["def", "gds"])
def test_cli_hashes_the_bytes_it_compared(tmp_path, monkeypatch, capsys, artifact):
    request, routed, gds = _build_env(tmp_path, monkeypatch)
    source = Path(routed if artifact == "def" else gds)
    original = _sha256(str(source))
    replacement = tmp_path / "replacement.gds"
    if artifact == "def":
        replacement.write_text(_def_text(rails_only=True))
        merge = place_and_route_merge_only._merge_def_to_gds

        def replace_after_merge(**kwargs):
            result = merge(**kwargs)
            replacement.replace(source)
            return result

        monkeypatch.setattr(
            place_and_route_merge_only, "_merge_def_to_gds", replace_after_merge
        )
    else:
        _committed_gds(replacement, straps=False)
        read = place_and_route_def_evidence._read_layout

        def replace_after_read(path, what):
            result = read(path, what)
            if what == "the --gds":
                replacement.replace(source)
            return result

        monkeypatch.setattr(
            place_and_route_def_evidence, "_read_layout", replace_after_read
        )

    report = _report(capsys, request, routed, "--gds", gds)
    assert _sha256(str(source)) != original
    assert report["power"]["pdn"] is True
    assert report["power"]["placed"]["def_path"] == routed
    assert report["from_def"]["gds"]["matches_def"] is True
    assert report["from_def"]["gds"]["path"] == gds
    digest = (
        report["from_def"]["def_content_hash"]
        if artifact == "def"
        else report["from_def"]["gds"]["content_hash"]
    )
    assert digest == f"sha256:{original}"


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (("--erc-spec", "spec.json"), "--erc-spec requires --gds"),
        (("--gds", "{gds}", "--erc-spec", "{tmp}/nope.json"), "--erc-spec file not"),
        (("--gds", "{gds}", "--erc-spec", "{bad}"), "--erc-spec"),
    ],
    ids=["no-gds", "missing", "invalid"],
)
def test_erc_spec_refusals(tmp_path, monkeypatch, capsys, extra, message):
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)
    bad = tmp_path / "bad_spec.json"
    bad.write_text("{}", encoding="utf-8")
    args = [a.format(gds=gds_path, tmp=tmp_path, bad=bad) for a in extra]

    code, _, err = _run(capsys, request_path, def_path, *args)

    assert code == 1
    assert message in err
    assert "ERC-spec/" not in err  # the caller's own file is named


@pytest.mark.parametrize(
    ("kinds", "bound"),
    [
        ({"VPWR": "supply", "VGND": "supply"}, ["VPWR", "VGND"]),
        ({"VPWR": "supply", "VGND": "signal"}, ["VPWR"]),
    ],
    ids=["both", "undeclared-supply"],
)
def test_erc_spec_binds_labelled_supply_straps(
    tmp_path, monkeypatch, capsys, kinds, bound
):
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "stackup": [
                    {"name": "poly", "layer": "66/20", "role": "gate"},
                    {"name": "M1", "layer": "19/0", "label_layer": "19/5"},
                    {"name": "M2", "layer": "20/0"},
                ],
                "vias": [{"name": "V1", "layer": "21/0", "between": ["M1", "M2"]}],
                "nets": [{"name": n, "kind": k} for n, k in kinds.items()],
            }
        ),
        encoding="utf-8",
    )
    args = ("--gds", gds_path, "--erc-spec", str(spec))

    report = _report(capsys, request_path, def_path, *args)
    _, text, _ = _run(capsys, request_path, def_path, *args, fmt="text")

    gds = report["from_def"]["gds"]
    assert gds["supply_bound_nets"] == bound
    assert gds["erc_spec_content_hash"].startswith("sha256:")
    assert f"supply_bound_nets: {', '.join(bound)}" in text
