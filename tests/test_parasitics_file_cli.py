"""The ``klt extract`` CLI surface of ``--parasitics-file`` (issue #11236):
exit codes, messages naming the key, and the flag's usage rules.

The numbers are in ``tests/test_parasitics_file.py``, the loader's
validation in ``tests/test_parasitics_file_schema.py``.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.parasitics_file_fixtures import (
    CONTACT,
    LABEL,
    METAL0,
    METAL1,
    POLY,
    curated_document,
    document,
    make_wiring_layout,
    sky130_document,
    write_file,
)
from klayout_tools.cli import main
from klayout_tools.extract import ExtractError, run_extract
from test_extract import _make_inverter_layout, _write_gds


def _run(capsys, argv: list[str], code: int) -> dict | str:
    """``klt extract <argv> --format json``: the parsed stdout report for a
    success, else the ``error.message``; the exit code is asserted."""
    capsys.readouterr()
    assert main(["extract", *argv, "--format", "json"]) == code
    if code == 0:
        return json.loads(capsys.readouterr().out)
    return json.loads(capsys.readouterr().err)["error"]["message"]


def _wiring(tmp_path) -> tuple[str, str]:
    return _write_gds(make_wiring_layout(), tmp_path / "w.gds"), str(
        write_file(tmp_path, document())
    )


def test_deckless_cli_run(tmp_path, capsys):
    """The issue's reproduction, with ``--parasitics-file`` in place of a
    deck name: ``--deck`` is optional and the report says so."""
    path, file = _wiring(tmp_path)
    report = _run(
        capsys,
        [
            path,
            "--parasitics",
            "--parasitics-file",
            file,
            "-o",
            str(tmp_path / "x.spice"),
        ],
        0,
    )
    assert report["deck"] is None
    assert report["parasitics"]["coefficient_file"]["name"] == "coeff.json"
    assert report["parasitics"]["nets"]


@pytest.mark.parametrize("other_role, other_layer", [("poly", POLY), (1, METAL1)])
def test_file_prices_cross_layer_facing_edges(
    tmp_path, capsys, other_role, other_layer
):
    # Two 10 um edges on separate conductors, 0.2 um apart, with no plate overlap.
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for name, layer, y in [("A", METAL0, 0), ("B", other_layer, 400)]:
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(0, y, 10000, y + 200))
        top.shapes(layout.layer(layer, LABEL)).insert(
            kdb.Text(name, kdb.Trans(100, y + 100))
        )
    doc = document()
    doc["layers"]["poly_label"] = f"{POLY}/{LABEL}"
    doc["poly"] = doc["metals"][0] = None
    doc["cross_layer_sidewalls"] = [
        {"role_a": other_role, "role_b": 0, "cap_ff_um": 0.05, "lookback_um": 0.3}
    ]
    netlist = tmp_path / "coupled.spice"
    report = _run(
        capsys,
        [
            _write_gds(layout, tmp_path / "coupled.gds"),
            "--parasitics",
            "--parasitics-file",
            str(write_file(tmp_path, doc)),
            "--critical-net",
            "A",
            "-o",
            str(netlist),
        ],
        0,
    )
    para = report["parasitics"]
    assert para["total_coupling_capacitance_ff"] == pytest.approx(10 * 0.05)
    pair = ["poly", 0] if other_role == "poly" else [0, 1]
    gaps = [
        [g["role_a"], g["role_b"]]
        for g in para["cross_layer_pairs_without_coefficient"]
    ]
    assert pair not in gaps
    assert [0, 2] in gaps
    a = next(net for net in para["nets"] if net["net"] == "A")
    assert a["coupled"][0]["cross_layer_pairs"] == [pair]
    cards = [
        s.split() for s in netlist.read_text().splitlines() if s.startswith("Ccc_")
    ]
    assert [float(card[-1]) for card in cards] == [pytest.approx(0.5e-15, abs=1e-20)]


def test_reproduction_without_the_flag_is_still_refused(tmp_path, capsys):
    """A file path in ``--deck`` stays an unknown deck; the file is its own
    flag."""
    path, file = _wiring(tmp_path)
    message = _run(capsys, [path, "--deck", file, "-o", str(tmp_path / "x.spice")], 1)
    assert message.startswith("unknown deck ")


def test_parasitics_file_requires_parasitics(tmp_path, capsys):
    path, file = _wiring(tmp_path)
    message = _run(
        capsys, [path, "--parasitics-file", file, "-o", str(tmp_path / "x.spice")], 2
    )
    assert message == "--parasitics-file requires --parasitics"


def test_deck_is_still_required_without_the_file(tmp_path, capsys):
    path, _ = _wiring(tmp_path)
    assert "argument --deck is required" in _run(
        capsys, [path, "--parasitics", "-o", str(tmp_path / "x.spice")], 1
    )


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda d: d.update(bogus=1), "the file has unknown key(s) 'bogus'"),
        (lambda d: d.pop("cuts"), "the file is missing key(s) 'cuts'"),
        (
            lambda d: d.update(metal_overlaps=[0.02, 0.01, 0.0]),
            "metal_overlaps must have 2 entries (got 3)",
        ),
        (
            lambda d: d.update(diffusion=d["poly"]),
            "'diffusion' need(s) MOS source/drain geometry",
        ),
    ],
)
def test_file_errors_exit_1_naming_the_key(tmp_path, capsys, mutate, expected):
    """An unknown key, a missing key, a wrong list length and ``diffusion``
    without ``active``/``nwell``: exit 1, naming the file and the key."""
    path, _ = _wiring(tmp_path)
    doc = document()
    mutate(doc)
    file = write_file(tmp_path, doc)
    message = _run(capsys, [path, "--parasitics", "--parasitics-file", str(file)], 1)
    assert message.startswith(f"--parasitics-file '{file}': {expected}")


def test_layers_with_a_deck_is_an_error(tmp_path, capsys):
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    message = _run(
        capsys,
        [
            path,
            "--deck",
            "sky130",
            "--parasitics",
            "--parasitics-file",
            str(write_file(tmp_path, document())),
        ],
        1,
    )
    assert "'layers' is not allowed with --deck" in message


def test_request_document_field(tmp_path, capsys):
    """``parasitics_file`` is a request-document field, its relative path
    resolved against the document's own directory."""
    _write_gds(make_wiring_layout(), tmp_path / "w.gds")
    write_file(tmp_path, document(), "rc.json")
    request = tmp_path / "extract.request.json"
    request.write_text(
        json.dumps(
            {
                "file": "w.gds",
                "parasitics": True,
                "parasitics_file": "rc.json",
                "output": "req.spice",
            }
        )
    )
    report = _run(capsys, [str(request)], 0)
    assert report["deck"] is None
    assert report["parasitics"]["coefficient_file"]["name"] == "rc.json"


def test_backend_batch_refuses_the_flag_by_name(tmp_path, capsys, monkeypatch):
    path, file = _wiring(tmp_path)
    monkeypatch.setenv("KLT_EXTRACT_BACKEND", "batch")
    message = _run(capsys, [path, "--parasitics", "--parasitics-file", file], 1)
    assert "--parasitics-file cannot be used with --backend batch" in message


def test_backend_batch_refuses_the_request_field_by_name(tmp_path, capsys, monkeypatch):
    path = _write_gds(make_wiring_layout(), tmp_path / "w.gds")
    file = write_file(tmp_path, document())
    request = tmp_path / "extract.request.json"
    request.write_text(
        json.dumps(
            {
                "file": path,
                "parasitics": True,
                "parasitics_file": str(file),
            }
        )
    )
    monkeypatch.setenv("KLT_EXTRACT_BACKEND", "batch")
    message = _run(capsys, [str(request)], 1)
    assert "parasitics_file cannot be used with --backend batch" in message


def test_runset_engine_refuses_the_flag_by_name(tmp_path, capsys):
    path, file = _wiring(tmp_path)
    message = _run(
        capsys,
        [
            path,
            "--engine",
            "klayout-runset",
            "--deck-file",
            str(tmp_path / "p.lvs"),
            "--parasitics-file",
            file,
        ],
        1,
    )
    assert "engine 'klayout-runset' cannot honour --parasitics-file" in message


# --------------------------------------------------------------------------- #
# Library-level flag rules of a deck-less run
# --------------------------------------------------------------------------- #


def test_deckless_refuses_pdk_and_substrate_spreading(tmp_path):
    path, file = _wiring(tmp_path)
    with pytest.raises(ExtractError, match="--pdk/--pdk-root requires --deck"):
        run_extract(
            path, None, parasitics=True, parasitics_file=file, pdk_variant="sky130A"
        )
    with pytest.raises(ExtractError, match="--substrate-spreading requires --deck"):
        run_extract(
            path,
            None,
            parasitics=True,
            parasitics_file=file,
            substrate_spreading_net="S",
        )
    with pytest.raises(ExtractError, match="file not found"):
        run_extract(path, None, parasitics=True, parasitics_file=file + ".missing")


def test_no_deck_and_no_file_is_still_an_unknown_deck(tmp_path):
    """Without ``--deck`` or a file the registry lookup names the error, as
    it always did."""
    path, _ = _wiring(tmp_path)
    with pytest.raises(ExtractError, match="unknown deck"):
        run_extract(path, None, parasitics=True)
    with pytest.raises(ExtractError, match="unknown deck"):
        run_extract(path, None)


def test_deckless_file_without_parasitics_is_a_clean_error(tmp_path):
    """With a deck, the file needs ``--parasitics``; without one the file is
    the deck, so a parasitic-free extraction is legitimate (``klt pex
    --device-only-leg`` runs it)."""
    path, file = _wiring(tmp_path)
    with pytest.raises(ExtractError, match="--parasitics-file requires --parasitics"):
        run_extract(
            _write_gds(_make_inverter_layout(), tmp_path / "inv.gds"),
            "sky130",
            parasitics=False,
            parasitics_file=str(write_file(tmp_path, sky130_document(), "s.json")),
        )
    report = run_extract(path, None, parasitics=False, parasitics_file=file)
    assert report["parasitics"] is None
    assert report["provenance"]["deck"]["name"] == "coeff.json"


def test_label_layer_override_applies_to_a_file_deck(tmp_path):
    """``--label-layer`` redirects a file-built deck's label roles the same
    way it does a curated deck's."""
    layout = make_wiring_layout()
    top = layout.top_cell()
    for shape in list(top.shapes(layout.layer(METAL0, LABEL)).each()):
        top.shapes(layout.layer(METAL0, 20)).insert(shape)
    top.shapes(layout.layer(METAL0, LABEL)).clear()
    path = _write_gds(layout, tmp_path / "w.gds")
    file = str(write_file(tmp_path, document()))
    plain = run_extract(path, None, parasitics=True, parasitics_file=file)
    assert {net["name"] for net in plain["nets"] if net["pin"]} == {"B"}
    moved = run_extract(
        path,
        None,
        parasitics=True,
        parasitics_file=file,
        label_layers={"metal0": (METAL0, 20)},
    )
    assert sorted(net["name"] for net in moved["nets"] if net["pin"]) == [
        "AGR",
        "B",
        "FAR",
        "S",
        "VIC",
    ]
    assert moved["label_layers"] == {"metal0": [METAL0, 20]}


def test_bound_devices_extract_generic_mos(tmp_path):
    """With ``active``/``nwell`` bound a file-built deck recognises generic
    MOS: one NMOS (active outside every well) with its source, drain and
    gate as nets."""
    doc = document()
    doc["layers"].update(active="9/0", nwell="10/0")
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")

    def box(layer: int, x0: int, y0: int, x1: int, y1: int) -> None:
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(x0, y0, x1, y1))

    box(9, 0, 0, 1000, 1000)  # active
    box(POLY, 400, -200, 600, 1200)  # gate
    for x0 in (100, 700):  # source/drain contacts and their metal0 pads
        box(CONTACT, x0, 400, x0 + 200, 600)
        box(METAL0, x0 - 100, 300, x0 + 300, 700)
    path = _write_gds(layout, tmp_path / "nmos.gds")
    report = run_extract(
        path, None, parasitics=True, parasitics_file=str(write_file(tmp_path, doc))
    )
    assert report["device_counts"] == {"nfet": 1}
    assert report["device_classes"] == ["nfet", "pfet"]
    assert report["net_count"] == 4  # source, drain, gate and the body net


def test_file_deck_ignores_layers_it_does_not_bind(tmp_path):
    path, file = _wiring(tmp_path)
    report = run_extract(path, None, parasitics=True, parasitics_file=file)
    assert report["ignored_layers"] == []


def test_a_file_replaces_a_finfet_decks_coefficients_too(tmp_path):
    """The FinFET recogniser reads the same ``ParasiticsDeck``: asap7's own
    tables, written as a file, reproduce the no-file run."""
    from test_asap7_finfet import _draw_device, _write

    path = _write(_draw_device(fins=2), tmp_path)
    file = str(write_file(tmp_path, curated_document("asap7"), "asap7.json"))
    plain = run_extract(
        path, "asap7", output=str(tmp_path / "a.spice"), parasitics=True
    )
    filed = run_extract(
        path,
        "asap7",
        output=str(tmp_path / "b.spice"),
        parasitics=True,
        parasitics_file=file,
    )
    assert filed["device_counts"] == {"nmos_rvt": 1}
    assert filed["parasitics"].pop("coefficient_file")["name"] == "asap7.json"
    assert filed["parasitics"] == plain["parasitics"]
