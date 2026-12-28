"""A flat deck is screened on the node spellings it will carry (issue #9279
for a device-only deck, issue #9311 for ``--parasitics``): the writer's own
suffixes and escapes, the ports ``--tie-declared-pins`` adds, and the
``--safe-spice-names`` rename -- not on the physical net names the report
carries. A parasitic deck is screened after injection, on the finished deck;
only its parasitic card names are still judged on the physical names, after
the card writer's own unsafe-character substitution (issue #9359)."""

from __future__ import annotations

import re

import pytest

from test_extract_case_collision import _KNOWN, _relabel, _relabel_everywhere
from test_extract_top_cell_pins import _subckt_header

#: Declared pins for the ``--tie-declared-pins`` case: ``B`` is not a net name
#: (the gate net is ``A|B``), so the run adds it as a tied port.
_TIE_PINS = frozenset({"A", "B", "b", "VPWR", "VPB"})

#: Both persistent flat writes are screened alike, so every test that takes
#: ``deck`` runs once per deck.
_DECKS = [
    pytest.param({}, id="device-only"),
    pytest.param({"parasitics": True}, id="parasitics"),
]

#: ngspice folds ASCII letters only.
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _gds(tmp_path, layout, name="names.gds"):
    from test_extract import _write_gds

    return _write_gds(layout, tmp_path / name)


def _refused(gds, tmp_path, groups, **options):
    """Run to a fresh and to a pre-existing destination: the run is refused
    naming ``groups``, the fresh one stays absent, the existing one is
    byte-for-byte what it was. Returns the refusal's message."""
    from klayout_tools.extract import ExtractError, run_extract

    fresh = tmp_path / "fresh.spice"
    existing = tmp_path / "existing.spice"
    existing.write_text(_KNOWN)
    message = ""
    for target in (fresh, existing):
        with pytest.raises(ExtractError, match="differ only by case") as exc_info:
            run_extract(gds, "sky130", output=str(target), **options)
        message = str(exc_info.value)
        assert groups in message
        assert "case-insensitive SPICE reader" in message
        assert "relabel one net" in message and "--no-netlist" in message
    assert not fresh.exists()
    assert existing.read_text() == _KNOWN
    return message


def _written(gds, tmp_path, **options):
    from klayout_tools.extract import run_extract

    out = tmp_path / "written.spice"
    run_extract(gds, "sky130", output=str(out), **options)
    return out


def _assert_spelled_apart(out, *, parasitics):
    """No two ports -- and, on a parasitic deck, no two ``R``/``C``/``L`` cards
    -- are one name to a reader that folds ASCII case."""
    text = out.read_text()
    ports = _subckt_header(out).split()[2:]
    cards = re.findall(r"^[RCL](\S+)", text, flags=re.MULTILINE)
    assert bool(cards) == parasitics
    for names in (ports, cards):
        folded = {name.translate(_ASCII_LOWER) for name in names}
        assert len(folded) == len(names)


# --- KLayout's duplicate-name suffix -----------------------------------------


@pytest.mark.parametrize("deck", _DECKS)
def test_writer_duplicate_suffix_collides_with_a_drawn_label(tmp_path, deck):
    """Both drains stay ``Y``; the writer respells the second ``Y$1``. A drawn
    ``y$1`` (the source net) is the same node as that to a case-folding
    reader, which the physical names ``Y``/``Y``/``y$1`` never show."""
    layout = _relabel(_make_inverter(), {"VGND": "y$1"})
    _refused(_gds(tmp_path, layout), tmp_path, "'Y$1', 'y$1'", **deck)


@pytest.mark.parametrize("deck", _DECKS)
def test_safe_names_respell_the_duplicate_apart_and_still_write(tmp_path, deck):
    layout = _relabel(_make_inverter(), {"VGND": "y$1"})
    out = _written(_gds(tmp_path, layout), tmp_path, safe_spice_names=True, **deck)
    ports = _subckt_header(out).split()[2:]
    assert {"Y_2", "y_1"} <= set(ports)
    _assert_spelled_apart(out, parasitics=bool(deck.get("parasitics")))


# --- ports added after the writer ran ----------------------------------------


@pytest.mark.parametrize("deck", _DECKS)
@pytest.mark.parametrize("safe_spice_names", [False, True], ids=["default", "safe"])
def test_tied_port_collides_with_an_existing_net(tmp_path, safe_spice_names, deck):
    """``--tie-declared-pins`` appends ``B`` to the header after the write; the
    source net is ``b``. Joined by a case-folding reader, ``Rtie_B B A 1u``
    would tie the NMOS source to the gate."""
    layout = _relabel(_make_inverter(extra_a_label="B"), {"VGND": "b"})
    _refused(
        _gds(tmp_path, layout),
        tmp_path,
        "'B', 'b'",
        declared_pins=_TIE_PINS,
        tie_declared_pins=True,
        safe_spice_names=safe_spice_names,
        **deck,
    )


@pytest.mark.parametrize("deck", _DECKS)
def test_tied_port_without_a_case_twin_still_writes(tmp_path, deck):
    out = _written(
        _gds(tmp_path, _make_inverter(extra_a_label="B")),
        tmp_path,
        declared_pins=frozenset({"A", "B", "VGND", "VPWR", "VPB"}),
        tie_declared_pins=True,
        **deck,
    )
    assert "Rtie_B B A 1u" in out.read_text()


# --- escaped spellings --------------------------------------------------------


def test_escaped_label_is_not_the_merged_label_it_differs_from(tmp_path):
    """``A,B`` is written ``A|B``; a literal ``a|b`` is written ``a\\x7cb``.
    Distinct tokens in a deck, so the device-only run writes both."""
    layout = _relabel(_make_inverter(extra_a_label="B"), {"VGND": "a|b"})
    out = _written(_gds(tmp_path, layout), tmp_path)
    ports = _subckt_header(out).split()[2:]
    assert "A|B" in ports and "a\\x7cb" in ports


@pytest.mark.parametrize("scope", [None, ("VPWR",)], ids=["full-rc", "rc-vpwr"])
def test_parasitic_cards_named_after_those_two_labels_collide(tmp_path, scope):
    """The nodes are spelled apart, but the parasitic cards take the layout's
    own names with every unsafe character replaced: ``RA_B_t0`` for ``A,B``
    and ``Ra_b_t0`` for ``a|b`` are one device to ngspice. Refused on the
    physical names (issue #7091), whichever nets the RC selection covers."""
    layout = _relabel(_make_inverter(extra_a_label="B"), {"VGND": "a|b"})
    options = {"parasitics": True}
    if scope is not None:
        options["parasitics_nets"] = scope
    message = _refused(_gds(tmp_path, layout), tmp_path, "'A|B', 'a|b'", **options)
    assert "parasitic cards" in message and "one node" not in message


@pytest.mark.parametrize("scope", [None, ("VPWR",)], ids=["full-rc", "rc-vpwr"])
def test_card_names_collide_though_the_layout_names_never_do(tmp_path, scope):
    """The card writer replaces every unsafe character with ``_``, so the
    merged ``A,B`` and a literal ``a_b`` take the card names ``A_B`` and
    ``a_b``: duplicate devices to ngspice, while ``A|B`` and ``a_b`` are
    spelled apart as nodes and differ by more than case as layout names
    (issue #9359). Refused on the names the cards take, naming both."""
    layout = _relabel(_make_inverter(extra_a_label="B"), {"VGND": "a_b"})
    options = {"parasitics": True}
    if scope is not None:
        options["parasitics_nets"] = scope
    message = _refused(_gds(tmp_path, layout), tmp_path, "'A|B', 'a_b'", **options)
    assert "card names 'A_B', 'a_b'" in message
    assert "parasitic cards" in message and "one node" not in message


@pytest.mark.parametrize(
    ("extra_a_label", "mapping"),
    [
        ({}, {"A": "_", "VGND": "ß"}),
        ({"extra_a_label": "B"}, {"VGND": "A_B"}),
    ],
    ids=["sharp-s", "merged"],
)
def test_names_becoming_one_card_name_are_not_a_collision(
    tmp_path, extra_a_label, mapping
):
    """Two nets whose card names are the same string, not case twins: the
    writer's ``_dup<n>`` suffix keeps those cards apart, so the deck writes
    and no two ``R``/``C``/``L`` cards are one name to a case-folding
    reader."""
    layout = _relabel(_make_inverter(**extra_a_label), mapping)
    out = _written(_gds(tmp_path, layout), tmp_path, parasitics=True)
    _assert_spelled_apart(out, parasitics=True)


@pytest.mark.parametrize("deck", _DECKS)
def test_safe_names_join_those_two_spellings_so_that_mode_refuses(tmp_path, deck):
    layout = _relabel(_make_inverter(extra_a_label="B"), {"VGND": "a|b"})
    _refused(
        _gds(tmp_path, layout),
        tmp_path,
        "'A_B', 'a_b'",
        safe_spice_names=True,
        **deck,
    )


@pytest.mark.parametrize("deck", _DECKS)
@pytest.mark.parametrize("safe_spice_names", [False, True], ids=["default", "safe"])
def test_non_ascii_label_is_not_the_ascii_letters_it_casefolds_to(
    tmp_path, safe_spice_names, deck
):
    """``ß`` casefolds to ``ss``, but the writer spells it ``\\xc3\\x9f`` and
    the parasitic cards ``R__t0`` / ``C_``; ngspice folds only ASCII."""
    layout = _relabel(_make_inverter(), {"A": "SS", "VGND": "ß"})
    out = _written(
        _gds(tmp_path, layout), tmp_path, safe_spice_names=safe_spice_names, **deck
    )
    assert "SS" in _subckt_header(out).split()[2:]
    _assert_spelled_apart(out, parasitics=bool(deck.get("parasitics")))


# --- circuits and names the writer treats specially ---------------------------


def test_circuit_without_devices_is_screened(tmp_path):
    """With ``--hierarchical-cells`` the top circuit holds only subcircuit
    calls, so the writer never asks the delegate about one of its devices."""
    from test_extract import _make_hier_two_children_layout

    layout = _relabel_everywhere(
        _make_hier_two_children_layout(), {"OUT_A": "Out", "OUT_B": "out"}
    )
    _refused(
        _gds(tmp_path, layout, "hier.gds"),
        tmp_path,
        "'Out', 'out'",
        top_cell_pins_only=True,
        hierarchical_cells=("STAGE_A", "STAGE_B"),
    )


@pytest.mark.parametrize("deck", _DECKS)
def test_net_starting_with_nc_is_compared_under_its_real_spelling(tmp_path, deck):
    """The writer rejects a net named ``nc_...``, so it is written under a
    placeholder and restored afterwards; it still meets ``NC_a``."""
    layout = _relabel(_make_inverter(), {"A": "NC_a", "VGND": "nc_a"})
    _refused(_gds(tmp_path, layout), tmp_path, "'NC_a', 'nc_a'", **deck)


@pytest.mark.parametrize("deck", _DECKS)
def test_nc_nets_without_a_case_twin_still_write(tmp_path, deck):
    layout = _relabel(_make_inverter(), {"A": "nc_b", "VGND": "nc_a"})
    out = _written(_gds(tmp_path, layout), tmp_path, **deck)
    assert {"nc_a", "nc_b"} <= set(_subckt_header(out).split()[2:])


def _make_inverter(**kwargs):
    from test_extract import _make_inverter_layout

    return _make_inverter_layout(**kwargs)
