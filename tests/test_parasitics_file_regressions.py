"""Regressions of ``--parasitics-file`` (issue #11236): coupling terms that
need zero or ``null`` ground coefficients, one snapshot of the file per
invocation, and the report, verification and netlist details around them.

Fixtures are those of ``tests/test_parasitics_file.py``.
"""

from __future__ import annotations

import gzip
import hashlib
import inspect
import json
import os
import subprocess

import klayout.db as kdb
import pytest

from helpers.parasitics_file_fixtures import (
    LABEL,
    METAL0,
    METAL1,
    METAL2,
    curated_document,
    document,
    make_wiring_layout,
    nets,
    run_wiring,
    sky130_document,
    write_file,
)
from klayout_tools.cli import main
from klayout_tools.decks import get_extraction_deck
from klayout_tools.env_provenance_repo import checkout_root_for
from klayout_tools.extract import (
    ExtractError,
    check_extract_report,
    extract_netlist_from_layout,
    rerun_extract_report,
    run_extract,
)
from klayout_tools.parasitics_file import (
    ParasiticsFileError,
    load_parasitics_file,
    one_snapshot,
    record_file_corner,
    recorded_deck_options,
)
from klayout_tools.pex import run_pex
from klayout_tools.pex_dry_run import run_pex_dry_run
from test_asap7_finfet import _draw_device
from test_extract import _make_inverter_layout, _write_gds
from test_parasitics_file_pex import devices_document, make_nmos_layout
from test_pex import (
    _fake_three_leg_sim,
    _write_request,
    _write_schematic_dut,
    _write_testbench,
)

# --------------------------------------------------------------------------- #
# A modelled coupling term keeps its geometry and endpoints
# --------------------------------------------------------------------------- #


def _no_ground(doc: dict) -> None:
    for rc in [doc["poly"], *doc["metals"]]:
        rc["cap_area_ff_um2"] = rc["cap_perim_ff_um"] = 0.0


def _null_upper_metal(doc: dict) -> None:
    doc["metals"][1] = None


@pytest.mark.parametrize("mutate", [_no_ground, _null_upper_metal])
def test_overlap_capacitor_survives_without_ground_terms(tmp_path, mutate):
    """B and S overlap by 1 x 0.17 um: 0.17 x 0.02 fF/um^2 = 0.0034 fF."""
    doc = document()
    mutate(doc)
    report = run_wiring(tmp_path, doc)
    coupled = {entry["net"]: entry["coupled"] for entry in nets(report).values()}
    assert [c["capacitance_ff"] for c in coupled["S"]] == [pytest.approx(0.0034)]
    assert "B" in coupled
    cards = [
        line
        for line in (tmp_path / "w.spice").read_text().splitlines()
        if line.startswith("Ccc_B_S ")
    ]
    assert [float(card.split()[-1]) for card in cards] == [pytest.approx(3.4e-18)]


# --------------------------------------------------------------------------- #
# One snapshot: the digest identifies the coefficients used
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("compress", [False, True])
def test_digest_and_coefficients_come_from_one_read(tmp_path, compress):
    path = tmp_path / "coeff.json"
    raw = json.dumps(document()).encode()
    path.write_bytes(gzip.compress(raw) if compress else raw)
    first = path.read_bytes()
    changed = document()
    changed["metals"][0]["sheet_res_ohm_sq"] = 4.0
    with one_snapshot():
        before = load_parasitics_file(str(path), deck=None)
        path.write_text(json.dumps(changed))
        after = load_parasitics_file(str(path), deck=None)
    assert before.sha256 == after.sha256 == hashlib.sha256(first).hexdigest()
    assert after.parasitics.metals[0].sheet_res_ohm_sq == 1.0
    fresh = load_parasitics_file(str(path), deck=None)
    assert fresh.parasitics.metals[0].sheet_res_ohm_sq == 4.0
    assert fresh.sha256 != before.sha256


def test_new_parameters_keep_the_positional_slots():
    run = list(inspect.signature(run_extract).parameters)
    assert run[7] == "top_cell_pins_only" and run[-5] == "parasitics_file"
    assert run[-4] == "parasitics_exclude_mom_cap_metal"  # keyword-only from here
    assert run[-3:] == ["load_solve", "resistance_ports", "resistance_subcircuit"]
    inner = inspect.signature(extract_netlist_from_layout).parameters  # by position:
    pos = [n for n, p in inner.items() if p.kind == p.POSITIONAL_OR_KEYWORD]
    assert [pos.index("lvs_net_names"), pos.index("deck"), len(pos)] == [42, 48, 49]


def _device_cards(path) -> list[str]:
    return [
        line for line in path.read_text().splitlines() if line.startswith(("M", "R"))
    ]


def test_zero_ground_capacitance_keeps_the_terminal_resistors(tmp_path):
    gds = _write_gds(make_nmos_layout(), tmp_path / "nmos.gds")

    def run(name: str, doc: dict) -> tuple[dict, list[str]]:
        out = tmp_path / f"{name}.spice"
        file = str(write_file(tmp_path, doc, f"{name}.json"))
        report = run_extract(
            gds, None, output=str(out), parasitics=True, parasitics_file=file
        )
        return report["parasitics"], _device_cards(out)

    control, control_cards = run("control", devices_document())
    doc = devices_document()
    _no_ground(doc)
    zeroed, zeroed_cards = run("zeroed", doc)

    assert control["total_resistance_ohm"] > 0.0
    assert sum(card.startswith("R") for card in control_cards) >= 3
    assert zeroed_cards == control_cards
    assert zeroed["total_resistance_ohm"] == control["total_resistance_ohm"]
    assert zeroed["total_capacitance_ff"] == 0.0


def test_a_null_level_is_still_a_plate_for_the_overlap_diagnostic(tmp_path):
    """10 x 10 um plates on metal0 and metal2, metal1 drawn elsewhere."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for name, layer, x0 in (("A", METAL0, 0), ("B", METAL2, 0), ("C", METAL1, 20000)):
        box = kdb.Box(x0, 0, x0 + 10000, 10000)
        top.shapes(layout.layer(layer, 0)).insert(box)
        text = kdb.Text(name, kdb.Trans(box.center().x, box.center().y))
        top.shapes(layout.layer(layer, LABEL)).insert(text)
    doc = document()
    doc["layers"]["metal_labels"][2] = f"{METAL2}/{LABEL}"
    doc["metals"][0] = doc["metal_overlaps"][0] = None
    doc["metal_sidewalls"][0] = doc["metal_sidewall_lookback_um"][0] = None

    report = run_extract(
        _write_gds(layout, tmp_path / "p.gds"),
        None,
        parasitics=True,
        parasitics_file=str(write_file(tmp_path, doc)),
    )

    assert report["parasitics"]["unmodelled_overlap_by_layer_pair"] == {
        "0/2": {"count": 1, "area_um2": pytest.approx(100.0)}
    }


# --------------------------------------------------------------------------- #
# A FinFET deck extracts the metal stack only
# --------------------------------------------------------------------------- #

_CONDUCTOR = {"sheet_res_ohm_sq": 1.0, "cap_area_ff_um2": 0.1, "cap_perim_ff_um": 0.1}
_CUT = {"name": "X", "nominal_ohm": 1.0}


@pytest.mark.parametrize(
    "key, value",
    [
        ("poly", _CONDUCTOR),
        ("diffusion", _CONDUCTOR),
        ("poly_contact", _CUT),
        ("diffusion_contacts", {"nfet_sd": _CUT, "pfet_sd": None}),
        (
            "cross_layer_sidewalls",
            [{"role_a": 0, "role_b": "poly", "cap_ff_um": 0.05, "lookback_um": 0.3}],
        ),
    ],
)
def test_finfet_deck_refuses_roles_it_cannot_extract(tmp_path, key, value):
    file = str(write_file(tmp_path, curated_document("asap7", **{key: value})))
    with pytest.raises(ParasiticsFileError, match=f"'{key}'.*FinFET"):
        load_parasitics_file(file, deck=get_extraction_deck("asap7"))
    path = _write_gds(_draw_device(fins=2), tmp_path / "fin.gds")
    with pytest.raises(ExtractError, match=f"'{key}'.*FinFET"):
        run_extract(path, "asap7", parasitics=True, parasitics_file=file)


# --------------------------------------------------------------------------- #
# A linked coefficient file is one input: recorded, checked and replayed
# --------------------------------------------------------------------------- #


def _linked_report(repo, target) -> tuple[dict, str]:
    """A report of a run that selected ``repo/current.json -> target``."""
    link = repo / "current.json"
    link.symlink_to(target)
    gds = str(repo / "w.gds")
    make_wiring_layout().write(gds)
    report = run_extract(
        gds,
        None,
        output=str(repo / "w.spice"),
        parasitics=True,
        parasitics_file=str(link),
    )
    path = repo / "report.json"
    path.write_text(json.dumps(report))
    return report, str(path)


def test_a_linked_file_is_recorded_and_checked_as_the_link(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    write_file(tmp_path, document(), "a.json")
    report, path = _linked_report(tmp_path, "a.json")
    record = report["parasitics"]["coefficient_file"]
    assert record["name"] == "current.json"
    assert record["path"] == {"path": "current.json", "scope": "repo"}
    assert check_extract_report(path)["status"] == "match"
    assert rerun_extract_report(path)["status"] == "match"

    changed = document()
    changed["metals"][0]["sheet_res_ohm_sq"] = 4.0
    write_file(tmp_path, changed, "b.json")
    (tmp_path / "current.json").unlink()
    (tmp_path / "current.json").symlink_to("b.json")
    assert check_extract_report(path)["status"] == "drifted"
    assert rerun_extract_report(path)["status"] == "drifted"


def test_parent_after_a_directory_link_keeps_the_selected_file(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.chdir(tmp_path)
    models = tmp_path / "release" / "models"
    models.mkdir(parents=True)
    (tmp_path / "current").symlink_to(models)
    selected = "current/../coeff.json"
    doc = document()
    write_file(models.parent, doc)
    doc["metals"][0]["sheet_res_ohm_sq"] = 3.0
    write_file(tmp_path, doc)
    make_wiring_layout().write("w.gds")
    report = run_extract("w.gds", None, parasitics=True, parasitics_file=selected)
    assert report["parasitics"]["coefficient_file"]["path"] == {
        "path": selected,
        "scope": "repo",
    }
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    assert check_extract_report(str(path))["status"] == "match"
    assert rerun_extract_report(str(path))["status"] == "match"

    with one_snapshot():
        chosen = load_parasitics_file(selected, deck=None)
        other = load_parasitics_file("coeff.json", deck=None)
        assert chosen.sha256 == report["parasitics"]["coefficient_file"]["sha256"]
        assert other.sha256 != chosen.sha256

    (tmp_path / "current").unlink()
    (tmp_path / "current").symlink_to(models.parent)
    assert check_extract_report(str(path))["status"] == "drifted"


def test_a_link_leaving_the_checkout_is_external(tmp_path):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    target = write_file(tmp_path, document(), "outside.json")
    report, _path = _linked_report(repo, target)
    record = report["parasitics"]["coefficient_file"]
    assert record["path"] == {"path": None, "scope": "external"}


def test_a_link_no_clone_would_hold_is_external(tmp_path):
    """A tracked target reached from outside, or through an ignored directory."""
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("scratch/\n")
    (repo / "scratch").mkdir()
    target = write_file(repo, document(), "a.json")
    root = checkout_root_for(str(repo / "w.gds"))
    for link in (tmp_path / "outside.json", repo / "scratch" / "ignored.json"):
        link.symlink_to(target)
        record = load_parasitics_file(str(link), deck=None).report_block(repo_root=root)
        assert record["path"] == {"path": None, "scope": "external"}

    # In the checkout, but replaying this spelling needs a directory outside it.
    (repo / "outside").symlink_to(tmp_path)
    through_outside = repo / "outside" / repo.name / target.name
    record = load_parasitics_file(str(through_outside), deck=None).report_block(
        repo_root=root
    )
    assert record["path"] == {"path": None, "scope": "external"}


# --------------------------------------------------------------------------- #
# Loader diagnostics and names
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "name", ["analog bulk", "a=b", "vss\n.include x", "a(1)", ";x", "*x"]
)
def test_substrate_name_must_be_one_node(tmp_path, name):
    doc = document()
    doc["layers"]["substrate_net"] = name
    with pytest.raises(ParasiticsFileError, match="layers.substrate_net"):
        load_parasitics_file(str(write_file(tmp_path, doc)), deck=None)


def test_diffusion_contacts_object_needs_both_roles(tmp_path):
    doc = document()
    doc["layers"].update(active="9/0", nwell="10/0")
    doc["diffusion_contacts"] = {"nfet_sd": {"name": "ND", "nominal_ohm": 1.0}}
    with pytest.raises(ParasiticsFileError, match="pfet_sd"):
        load_parasitics_file(str(write_file(tmp_path, doc)), deck=None)


def test_a_written_null_lower_metal_index_is_refused(tmp_path):
    doc = document()
    doc["cuts"][0]["lower_metal_index"] = None
    with pytest.raises(ParasiticsFileError, match="lower_metal_index must be 0"):
        load_parasitics_file(str(write_file(tmp_path, doc)), deck=None)


def test_unpublished_corner_names_the_cuts_own_index(tmp_path):
    doc = document()
    doc["cuts"][0] = None
    for rc in [doc["poly"], *doc["metals"]]:
        rc["sheet_res_high_ohm_sq"] = rc["sheet_res_ohm_sq"]
    doc["poly_contact"]["high_ohm"] = 3.0
    with pytest.raises(ParasiticsFileError, match=r"'cuts\[1\]'"):
        load_parasitics_file(
            str(write_file(tmp_path, doc)),
            deck=None,
            deck_options={"parasitic_corner": "high"},
        )


def test_zero_sidewall_is_modelled_and_no_devices_means_no_classes(tmp_path):
    doc = document()
    doc["metal_sidewalls"] = [0.0, None, None]
    doc["metal_sidewall_lookback_um"] = [0.2, None, None]
    report = run_wiring(tmp_path, doc, critical_nets=["AGR"])
    assert report["parasitics"]["lateral_coupling"] == "computed"
    assert not any("no lateral" in w for w in report["warnings"])
    assert report["device_classes"] == []


def test_a_newline_in_the_filename_stays_in_the_comment(tmp_path):
    gds = str(tmp_path / "w.gds")
    make_wiring_layout().write(gds)
    file = write_file(tmp_path, document(), "c\nR1 a b 1.json")
    out = tmp_path / "w.spice"
    run_extract(gds, None, output=str(out), parasitics=True, parasitics_file=str(file))
    assert not any(line.startswith("R1 a b") for line in out.read_text().splitlines())


# --------------------------------------------------------------------------- #
# The corner is the file's, the device defaults the curated deck's
# --------------------------------------------------------------------------- #


def test_file_corner_keeps_the_curated_device_options():
    nominal = recorded_deck_options("gf180mcu", None)
    high = recorded_deck_options("gf180mcu", {"parasitic_corner": "high"})
    assert high == nominal | {"parasitic_corner": "high"}
    assert {"metal_top", "poly_res", "mim_cap"} <= set(high)
    block: dict = {}
    record_file_corner(block, "gf180mcu", {"parasitic_corner": "high"})
    assert block["options"] == high
    assert block["options_explicit"]["parasitic_corner"] is True
    assert block["options_explicit"]["poly_res"] is False


# --------------------------------------------------------------------------- #
# --check and --check --rerun
# --------------------------------------------------------------------------- #


def _committed(tmp_path) -> tuple[str, str]:
    # Inside a checkout, so the report records repo-relative paths to replay.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    report = run_wiring(tmp_path, document())
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    return str(path), str(tmp_path / "coeff.json")


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads anything"
)
def test_check_of_an_unreadable_file_is_unverifiable(tmp_path, capsys):
    report, file = _committed(tmp_path)
    os.chmod(file, 0)
    try:
        assert check_extract_report(report)["status"] == "unverifiable"
        assert main(["extract", "--check", report, "--format", "json"]) == 4
    finally:
        os.chmod(file, 0o644)


def test_rerun_replays_the_recorded_file(tmp_path):
    report, file = _committed(tmp_path)
    assert rerun_extract_report(report)["status"] == "match"
    changed = document()
    changed["metals"][0]["sheet_res_ohm_sq"] = 4.0
    write_file(tmp_path, changed)
    assert rerun_extract_report(report)["status"] == "drifted"


# --------------------------------------------------------------------------- #
# klt pex
# --------------------------------------------------------------------------- #


def _bench(tmp_path, tops):
    """A testbench request whose schematic DUT declares every name in ``tops``."""
    dut = _write_schematic_dut(tmp_path / "schematic_dut.spice")
    dut.write_text("".join(f".subckt {t} a b\nR1 a b 1\n.ends\n" for t in tops))
    bench = _write_testbench(tmp_path / "testbench.spice", dut)
    return str(_write_request(tmp_path / "request.json", bench))


def test_dry_run_names_the_file_for_every_top_count(tmp_path):
    repo = tmp_path / "layout_repo"
    models = tmp_path / "model_repo"
    for root in (repo, models):
        root.mkdir()
        subprocess.run(["git", "init", "-q", str(root)], check=True)
    layout = make_nmos_layout()
    top = layout.top_cell()
    other = layout.create_cell("OTHER")
    other.copy_tree(top)
    gds = _write_gds(layout, repo / "two.gds")
    file = str(write_file(models, devices_document()))
    tops = [top.name, "OTHER"]
    request = _bench(repo, tops)

    for selected in (tops[0], tops):
        report = run_pex_dry_run(
            gds, [request], None, top=selected, parasitics_file=file
        )
        record = report["parasitics_file"]
        assert record["name"] == "coeff.json"
        # Scoped to the *layout's* checkout, as the real run records it.
        assert record["path"] == {"scope": "external", "path": None}


@pytest.mark.parametrize("deck", [None, "sky130"])
def test_device_only_leg_with_a_coefficient_file(tmp_path, monkeypatch, deck):
    """Deck-less, the leg needs the file's layers; beside a curated deck the
    file is coefficients only, which a parasitic-free leg must not be given."""
    seen = []

    def spy(layout_path, deck_name, **kwargs):
        seen.append(kwargs)
        return run_extract(layout_path, deck_name, **kwargs)

    monkeypatch.setattr("klayout_tools.pex.run_extract", spy)
    _fake_three_leg_sim(monkeypatch)
    if deck is None:
        layout, doc = make_nmos_layout(), devices_document()
    else:
        layout, doc = _make_inverter_layout(), sky130_document()
    file = str(write_file(tmp_path, doc))
    report = run_pex(
        _write_gds(layout, tmp_path / "l.gds"),
        [_bench(tmp_path, [layout.top_cell().name])],
        deck,
        output=str(tmp_path / "out.spice"),
        device_only_leg=True,
        parasitics_file=file,
    )
    assert report["extraction"]["coefficient_file"]["name"] == "coeff.json"
    assert seen[-1]["parasitics"] is False
    assert seen[-1]["parasitics_file"] == (file if deck is None else None)
