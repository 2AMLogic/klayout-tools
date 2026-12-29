"""``request.library.extract_deck`` (issue #11834): a custom cell library names
its own extract deck, so it can use ``post_route_spef``.

No real PDK or OpenROAD: the install is fabricated, the engine, the DEF->GDS
merge and ``klt extract`` are stubbed.
"""

from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import place_and_route
from klayout_tools.decks import get_parasitics_deck, known_extraction_deck_names
from klayout_tools.place_and_route import PlaceAndRouteError
from klayout_tools.place_and_route_extract_deck import check_extract_deck_family
from klayout_tools.place_and_route_request import _validate_library
from test_place_and_route import (
    _base_request,
    _make_pdk_install,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
    _write,
    _write_request,
)

_CUSTOM = "acme_fd_sc_hd"
_CORNER = "tt_025C_1v80"
_DECKS = ("asap7", "gf180mcu", "sg13cmos5l", "sg13g2", "sky130")
_ACCEPTED = "asap7, gf180mcu, sg13cmos5l, sg13g2, sky130"
#: What a library with no built-in tables must supply to reach `route`.
_INPUTS = {
    "cts_buffer": "BUF",
    "wire_rc": {"resistance_ohm_per_um": 0.01, "capacitance_pf_per_um": 0.0002},
    "route_layers": {"low": "met1", "high": "met5"},
    "antenna_diode": None,
}


def _request(tmp_path, monkeypatch, *, variant="sky130A", cell_library=_CUSTOM, **more):
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, variant, cell_library=cell_library)
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    monkeypatch.setenv("PDK", variant)
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    request = _base_request(
        pdk={"cell_library": cell_library, "corner": _CORNER}, **more
    )
    return _write_request(tmp_path / "request.json", request)


def _record_audit_decks(monkeypatch) -> list[str | None]:
    decks: list[str | None] = []
    audit = place_and_route.audit_pin_connectivity

    def record(def_path, gds_path, top, deck_name, cell_lef):
        decks.append(deck_name)
        return audit(def_path, gds_path, top, deck_name, cell_lef)

    monkeypatch.setattr(place_and_route, "audit_pin_connectivity", record)
    return decks


def _forbid_engines(monkeypatch) -> None:
    def launched(*args, **kwargs):
        raise AssertionError("a stage script was written before the refusal")

    monkeypatch.setattr(place_and_route, "write_script", launched)


# --------------------------------------------------------------------------- #
# Accepted
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("deck", _DECKS)
def test_every_registered_parasitics_deck_is_accepted(deck):
    assert _validate_library({"extract_deck": deck}, _CUSTOM) == {"extract_deck": deck}


def test_the_accepted_names_are_exactly_the_decks_with_parasitics():
    assert known_extraction_deck_names() == _DECKS
    for name in _DECKS:
        get_parasitics_deck(name)


def test_custom_library_reaches_post_route_spef_with_the_named_deck(
    tmp_path, monkeypatch
):
    request_path = _request(
        tmp_path,
        monkeypatch,
        library={**_INPUTS, "extract_deck": "sky130"},
        post_route_spef=True,
    )
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    extract_calls = _stub_run_extract_for_post_route_spef(monkeypatch)
    audit_decks = _record_audit_decks(monkeypatch)

    report = place_and_route.run_place_and_route(request_path)

    assert [call["deck_name"] for call in extract_calls] == ["sky130"]
    assert audit_decks == ["sky130"]
    assert report["spef_sta"]["annotation_complete"] is True


def test_named_deck_reaches_the_audit_without_post_route_spef(tmp_path, monkeypatch):
    request_path = _request(
        tmp_path,
        monkeypatch,
        library={**_INPUTS, "extract_deck": "sky130"},
        dont_touch={"nets": ["clk"]},
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    audit_decks = _record_audit_decks(monkeypatch)

    report = place_and_route.run_place_and_route(request_path)

    assert audit_decks == ["sky130"]
    assert report["applied"]["dont_touch"] == {"instances": [], "nets": ["clk"]}


def test_custom_library_without_the_field_still_has_no_audit_deck(
    tmp_path, monkeypatch
):
    request_path = _request(tmp_path, monkeypatch, library=_INPUTS)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    audit_decks = _record_audit_decks(monkeypatch)

    place_and_route.run_place_and_route(request_path)

    assert audit_decks == [None]


@pytest.mark.parametrize("library", [None, {"extract_deck": "sky130"}])
def test_built_in_library_keeps_its_deck_with_the_field_omitted_or_repeated(
    tmp_path, monkeypatch, library
):
    more = {} if library is None else {"library": library}
    request_path = _request(
        tmp_path,
        monkeypatch,
        cell_library="sky130_fd_sc_hd",
        post_route_spef=True,
        **more,
    )
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    extract_calls = _stub_run_extract_for_post_route_spef(monkeypatch)
    audit_decks = _record_audit_decks(monkeypatch)

    place_and_route.run_place_and_route(request_path)

    assert [call["deck_name"] for call in extract_calls] == ["sky130"]
    assert audit_decks == ["sky130"]


# --------------------------------------------------------------------------- #
# Refused
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", ["tsmc65", "SKY130", "", None, 130, ["sky130"]])
def test_unregistered_or_non_string_deck_is_refused_before_any_engine(
    tmp_path, monkeypatch, value
):
    request_path = _request(
        tmp_path, monkeypatch, library={**_INPUTS, "extract_deck": value}
    )
    _forbid_engines(monkeypatch)

    with pytest.raises(PlaceAndRouteError) as caught:
        place_and_route.run_place_and_route(request_path)

    message = str(caught.value)
    assert message.startswith("request.library.extract_deck must be one of: ")
    assert _ACCEPTED in message


def test_post_route_spef_without_any_deck_names_the_field(tmp_path, monkeypatch):
    request_path = _request(
        tmp_path, monkeypatch, library=_INPUTS, post_route_spef=True
    )
    _forbid_engines(monkeypatch)

    with pytest.raises(PlaceAndRouteError) as caught:
        place_and_route.run_place_and_route(request_path)

    message = str(caught.value)
    assert f"known klt extract deck for cell_library '{_CUSTOM}'" in message
    assert "request.library.extract_deck" in message


def test_deck_contradicting_a_built_in_entry_is_refused(tmp_path, monkeypatch):
    request_path = _request(
        tmp_path,
        monkeypatch,
        cell_library="sky130_fd_sc_hd",
        library={"extract_deck": "gf180mcu"},
    )
    _forbid_engines(monkeypatch)

    with pytest.raises(
        PlaceAndRouteError,
        match=r"extract_deck is 'gf180mcu', but cell_library 'sky130_fd_sc_hd' "
        r"has the built-in extract deck 'sky130'",
    ):
        place_and_route.run_place_and_route(request_path)


@pytest.mark.parametrize("variant", ["sky130A", "acmeA"])
@pytest.mark.parametrize("post_route_spef", [True, False])
def test_deck_of_another_process_family_is_refused_before_any_engine(
    tmp_path, monkeypatch, variant, post_route_spef
):
    """A different family, and a variant name that states no family at all."""
    request_path = _request(
        tmp_path,
        monkeypatch,
        variant=variant,
        library={**_INPUTS, "extract_deck": "gf180mcu"},
        post_route_spef=post_route_spef,
    )
    _forbid_engines(monkeypatch)

    with pytest.raises(
        PlaceAndRouteError,
        match=rf"extract_deck is 'gf180mcu', but the resolved PDK variant "
        rf"'{variant}' is not of the 'gf180mcu' process family",
    ):
        place_and_route.run_place_and_route(request_path)


# --------------------------------------------------------------------------- #
# The family check on its own
# --------------------------------------------------------------------------- #


def test_family_check_accepts_an_aliased_install_name(tmp_path, monkeypatch):
    _request(tmp_path, monkeypatch, variant="ihp-sg13g2")

    check_extract_deck_family(
        {"extract_deck": "sg13g2"}, _CUSTOM, _CORNER, variant=None, root=None
    )


@pytest.mark.parametrize("cell_library", ["not_installed", _CUSTOM])
def test_family_check_leaves_an_unresolvable_pdk_to_the_flow(
    tmp_path, monkeypatch, cell_library
):
    """A batch submitter may lack the library, or any PDK at all."""
    _isolate_pdk(monkeypatch, tmp_path)
    if cell_library != _CUSTOM:
        _request(tmp_path, monkeypatch)

    check_extract_deck_family(
        {"extract_deck": "gf180mcu"}, cell_library, _CORNER, variant=None, root=None
    )
