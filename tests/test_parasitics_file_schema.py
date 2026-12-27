"""Validation of a parasitic coefficient file (``--parasitics-file``, issue
#11236): every misuse is an error naming the key, never a silent zero.

The end-to-end numbers are in ``tests/test_parasitics_file.py``; the CLI
surface in ``tests/test_parasitics_file_cli.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.parasitics_file_fixtures import document, sky130_document, write_file
from klayout_tools.decks import get_extraction_deck, get_parasitics_deck
from klayout_tools.parasitics_file import ParasiticsFileError, load_parasitics_file
from klayout_tools.parasitics_file_schema import UNBOUND_LAYER

SKY130 = get_extraction_deck("sky130")


def try_load(tmp_path: Path, doc: dict, **kwargs) -> str:
    """The error message ``load_parasitics_file`` raises for ``doc``, or
    ``""`` when it accepts the file."""
    try:
        load_parasitics_file(str(write_file(tmp_path, doc)), **kwargs)
    except ParasiticsFileError as exc:
        return str(exc)
    return ""


def error(tmp_path: Path, doc: dict, **kwargs) -> str:
    message = try_load(tmp_path, doc, **kwargs)
    assert message, "expected a ParasiticsFileError"
    return message


_CROSS = {"role_a": "poly", "role_b": 0, "cap_ff_um": 0.1, "lookback_um": 0.3}


@pytest.mark.parametrize(
    "rows, message",
    [
        ({}, "array"),
        ([None], "JSON object"),
        ([{}], "missing key"),
        ([_CROSS | {"typo": 1}], "unknown key"),
        ([_CROSS | {"role_a": "metal0"}], "role_a"),
        *[([_CROSS | {"role_b": v}], "role_b") for v in [-1, 3, True, 1.0]],
        ([_CROSS | {"role_a": 0}], "differ"),
        ([_CROSS, _CROSS | {"role_a": 0, "role_b": "poly"}], "duplicate"),
        ([_CROSS | {"cap_ff_um": -1}], "cap_ff_um"),
        ([_CROSS | {"lookback_um": None}], "lookback_um"),
    ],
)
def test_invalid_cross_layer_rows_name_the_key(tmp_path, rows, message):
    doc = document() | {"cross_layer_sidewalls": rows}
    reason = error(tmp_path, doc, deck=None)
    assert "cross_layer_sidewalls" in reason and message in reason


@pytest.mark.parametrize("rows", [None, []])
def test_empty_cross_layer_table(tmp_path, rows):
    doc = document() | {"cross_layer_sidewalls": rows}
    loaded = load_parasitics_file(str(write_file(tmp_path, doc)), deck=None)
    assert loaded.parasitics.cross_layer_sidewalls == ()


def test_a_complete_deckless_file_builds_both_decks(tmp_path):
    loaded = load_parasitics_file(str(write_file(tmp_path, document())), deck=None)
    assert loaded.extraction_deck is not None
    deck = loaded.extraction_deck
    assert deck.metals == ((102, 0), (103, 0), (106, 0))
    assert deck.vias == ((104, 0), (105, 0))
    assert (deck.poly, deck.contact) == ((100, 0), (101, 0))
    assert (deck.active, deck.nwell) == (UNBOUND_LAYER, UNBOUND_LAYER)
    assert deck.metal_labels == ((102, 10), (103, 10), None)
    assert deck.substrate_net == "vsubs"
    assert loaded.name == "coeff.json"
    assert loaded.path == str(tmp_path / "coeff.json")
    assert len(loaded.sha256) == 64
    assert [rc.sheet_res_ohm_sq for rc in loaded.parasitics.metals] == [1.0, 0.5, 0.25]
    assert [cut.nominal_ohm for cut in loaded.parasitics.cuts] == [5.0, 4.0]


def test_with_a_deck_the_file_supplies_only_coefficients(tmp_path):
    loaded = load_parasitics_file(
        str(write_file(tmp_path, sky130_document())),
        deck=SKY130,
        deck_options={"poly_res": "2k"},
    )
    assert loaded.extraction_deck is None


def test_sky130_tables_round_trip_through_the_file(tmp_path):
    """The curated sky130 deck, written in the file format, loads back as
    the same ``ParasiticsDeck`` -- the format covers every field."""
    loaded = load_parasitics_file(
        str(write_file(tmp_path, sky130_document())), deck=SKY130
    )
    assert loaded.parasitics == get_parasitics_deck("sky130")


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d.update(bogus=1), "unknown key(s) 'bogus'"),
        (lambda d: d.pop("cuts"), "missing key(s) 'cuts'"),
        (
            lambda d: d.update(metal_overlaps=[0.02, 0.01, 0.0]),
            "metal_overlaps must have 2 entries (got 3)",
        ),
        (lambda d: d["metals"].pop(), "metals must have 3 entries (got 2)"),
        (
            lambda d: d["metals"][1].update(sheet_res_ohm_sq=-0.5),
            "metals[1].sheet_res_ohm_sq must not be negative",
        ),
        (
            lambda d: d["metals"][1].update(cap_perim_ff_um="0.03"),
            "metals[1].cap_perim_ff_um must be a number",
        ),
        (
            lambda d: d["metals"][1].pop("cap_area_ff_um2"),
            "metals[1] is missing key(s) 'cap_area_ff_um2'",
        ),
        (
            lambda d: d["metals"][1].update(sheet_res_high_ohm_sq=True),
            "metals[1].sheet_res_high_ohm_sq must be a number",
        ),
        (
            lambda d: d["cuts"][0].update(lower_metal_index=1),
            "cuts[0].lower_metal_index must be 0",
        ),
        (
            lambda d: d["poly_contact"].update(lower_metal_index=0),
            "poly_contact has unknown key(s) 'lower_metal_index'",
        ),
        (lambda d: d["cuts"][1].pop("name"), "cuts[1] is missing key(s) 'name'"),
        (
            lambda d: d.update(metal_sidewalls=[0.06, None, None]),
            "metal_sidewalls[1] and metal_sidewall_lookback_um[1] must be "
            "given together",
        ),
        (
            lambda d: d.update(diffusion_contacts={"gate": None}),
            "diffusion_contacts has unknown key(s) 'gate'",
        ),
        (lambda d: d["layers"].update(tap="9/0"), "layers has unknown key(s) 'tap'"),
        (lambda d: d["layers"].pop("contact"), "layers is missing key(s) 'contact'"),
        (
            lambda d: d["layers"].update(cuts=["104/0", "x", "y"]),
            "layers.cuts must have 2 entries (got 3)",
        ),
        # ``vias`` is positional: a dropped entry would move the vias above it
        # down a level, so a hole is refused rather than skipped.
        (
            lambda d: d["layers"].update(cuts=[None, "105/0"]),
            "layers.cuts[0] must be a '<layer>/<datatype>' string (got None)",
        ),
        (
            lambda d: d["layers"].update(cuts=["104/0", None]),
            "layers.cuts[1] must be a '<layer>/<datatype>' string (got None)",
        ),
        (
            lambda d: d["layers"].update(metals=[]),
            "layers.metals must be a non-empty array",
        ),
        (
            lambda d: d["layers"].update(poly="100"),
            "layers.poly must be '<layer>/<datatype>'",
        ),
        (
            lambda d: d["layers"].update(contact="100/0"),
            "layers.contact duplicates layers.poly on 100/0",
        ),
        (
            lambda d: d["layers"].update(active="9/0"),
            "layers.active and layers.nwell must be given together "
            "(layers.nwell is missing)",
        ),
        (
            lambda d: d["layers"].update(substrate_net=""),
            "layers.substrate_net must be one SPICE node name",
        ),
        (
            lambda d: d.update(diffusion=document()["poly"]),
            "'diffusion' need(s) MOS source/drain geometry",
        ),
        (
            lambda d: d.update(
                diffusion_contacts={
                    "nfet_sd": {"name": "nd", "nominal_ohm": 1.0},
                    "pfet_sd": None,
                }
            ),
            "'diffusion_contacts' need(s) MOS source/drain geometry",
        ),
        (lambda d: d.update(poly="10.0"), "poly must be a JSON object (got '10.0')"),
    ],
)
def test_misuses_are_errors_naming_the_key(tmp_path, mutate, message):
    doc = document()
    mutate(doc)
    assert message in error(tmp_path, doc, deck=None)


def test_layers_with_a_deck_is_refused(tmp_path):
    message = error(tmp_path, document(), deck=SKY130)
    assert "'layers' is not allowed with --deck" in message


def test_a_deckless_file_needs_layers(tmp_path):
    doc = document()
    del doc["layers"]
    assert "without --deck the file needs a 'layers' block" in error(
        tmp_path, doc, deck=None
    )


def test_the_metal_lists_match_the_named_deck(tmp_path):
    doc = document()
    del doc["layers"]
    assert "metals must have 6 entries (got 3)" in error(tmp_path, doc, deck=SKY130)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("{", "is not valid JSON"),
        ("[1, 2]", "must be a JSON object"),
        ('{"poly": null, "poly": null}', "key 'poly' appears more than once"),
    ],
)
def test_unreadable_documents(tmp_path, text, message):
    path = tmp_path / "bad.json"
    path.write_text(text)
    with pytest.raises(ParasiticsFileError, match=message):
        load_parasitics_file(str(path), deck=None)


def test_missing_file_is_a_clean_error(tmp_path):
    with pytest.raises(ParasiticsFileError, match="file not found"):
        load_parasitics_file(str(tmp_path / "nope.json"), deck=None)


def test_bound_devices_unlock_the_diffusion_roles(tmp_path):
    """With ``active``/``nwell`` bound the file-built deck recognises
    generic MOS, so ``diffusion`` and ``diffusion_contacts`` are allowed."""
    doc = document()
    doc["layers"].update(active="9/0", nwell="10/0")
    doc["diffusion"] = {
        "sheet_res_ohm_sq": 50.0,
        "cap_area_ff_um2": 0.0,
        "cap_perim_ff_um": 0.0,
    }
    doc["diffusion_contacts"] = {
        "nfet_sd": {"name": "ND", "nominal_ohm": 10.0},
        "pfet_sd": None,
    }
    loaded = load_parasitics_file(str(write_file(tmp_path, doc)), deck=None)
    assert (loaded.extraction_deck.active, loaded.extraction_deck.nwell) == (
        (9, 0),
        (10, 0),
    )
    assert loaded.extraction_deck.device_classes == ("nfet", "pfet")
    assert loaded.parasitics.diffusion_contacts[0][0] == "nfet_sd"


def _publishing(corner: str) -> dict:
    """The fixture publishing every ``corner`` resistance but ``cuts[1]``'s."""
    doc = document()
    doc["poly"][f"sheet_res_{corner}_ohm_sq"] = 12.0 if corner == "high" else 8.0
    for metal in doc["metals"]:
        metal[f"sheet_res_{corner}_ohm_sq"] = metal["sheet_res_ohm_sq"] * 1.2
    doc["cuts"][0][f"{corner}_ohm"] = 7.0
    doc["poly_contact"][f"{corner}_ohm"] = 3.0
    return doc


@pytest.mark.parametrize("corner", ["high", "low"])
def test_parasitic_corner_selects_the_published_resistances(tmp_path, corner):
    doc = _publishing(corner)
    doc["cuts"][1][f"{corner}_ohm"] = 3.0
    path = str(write_file(tmp_path, doc))
    nominal = load_parasitics_file(path, deck=None).parasitics
    at_corner = load_parasitics_file(
        path, deck=None, deck_options={"parasitic_corner": corner}
    ).parasitics
    assert nominal.poly.sheet_res_ohm_sq == 10.0
    assert at_corner.poly.sheet_res_ohm_sq == (12.0 if corner == "high" else 8.0)
    assert at_corner.metals[0].sheet_res_ohm_sq == pytest.approx(1.2)
    assert [cut.nominal_ohm for cut in at_corner.cuts] == [7.0, 3.0]
    # Capacitance has no corner axis in the file.
    assert at_corner.poly.cap_area_ff_um2 == nominal.poly.cap_area_ff_um2


@pytest.mark.parametrize("corner", ["high", "low"])
def test_a_corner_a_role_does_not_publish_is_an_error(tmp_path, corner):
    doc = _publishing(corner)
    message = error(tmp_path, doc, deck=None, deck_options={"parasitic_corner": corner})
    assert f"'cuts[1]' publishes no {corner}_ohm" in message
    del doc["poly"][f"sheet_res_{corner}_ohm_sq"]
    message = error(tmp_path, doc, deck=None, deck_options={"parasitic_corner": corner})
    assert f"'poly' publishes no sheet_res_{corner}_ohm_sq" in message


def test_deck_options(tmp_path):
    assert "parasitic_corner=hrhc" in error(
        tmp_path, document(), deck=None, deck_options={"parasitic_corner": "hrhc"}
    )
    assert "no selectable option(s) named 'poly_res'" in error(
        tmp_path, document(), deck=None, deck_options={"poly_res": "2k"}
    )
    # With --deck the device flavours are the curated deck's own.
    assert (
        try_load(
            tmp_path, sky130_document(), deck=SKY130, deck_options={"poly_res": "2k"}
        )
        == ""
    )


def test_the_fixture_round_trips_through_json(tmp_path):
    assert json.loads(json.dumps(document())) == document()
