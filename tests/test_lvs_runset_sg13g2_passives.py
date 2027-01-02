"""Issue #7855: SG13G2 ``cap_cmim`` and poly-resistor ``X`` calls become native
``C``/``R`` cards, and the converted reference stays readable for the census
and the unresolved-call scan.

Deck-free: the text conversion and the reader need neither the standalone
``klayout`` binary nor the PDK. The same behaviour against the pinned
``sg13g2.lvs`` is in ``tests/test_lvs_runset_sg13g2_cards.py``.

Issue #8981: the native cards must also survive a request that sets
``reference.deck`` to the curated ``sg13g2`` deck, whose generic conversion
used to claim them right after the native pass wrote them.

Issue #8983: the same for an ``M``/``C``/``R`` card that is already native in
the source and never goes through the native pass."""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import test_lvs_runset_reference as reference_tests
from klayout_tools import lvs_runset_census
from klayout_tools.lvs import _unresolved_reference_subckt_calls
from klayout_tools.lvs_runset_reference import (
    _unresolved_reference_calls,
    reference_spice_reader,
)

_schem = reference_tests._schem
_sg13g2_text = reference_tests._sg13g2_text
tmp_path = reference_tests.tmp_path  # pytest collects the fixture by module-level name

#: ``reference.deck`` unset, and set to the curated deck: the native cards are
#: written the same way either way (issue #8981).
_REFERENCE_DECK = pytest.mark.parametrize("deck", [None, "sg13g2"])


@_REFERENCE_DECK
@pytest.mark.parametrize(
    ("call", "card"),
    [
        # The symbol's ``lvs_format``: ``C@name @pinlist @model w= l= m=``.
        (
            "XC1 plus minus cap_cmim w=6.99u l=6.99u m=2",
            "CXC1 plus minus cap_cmim w=6.99u l=6.99u m=2",
        ),
        # ``m`` omitted takes the symbol's default; keys fold to lower case.
        ("Xc2 a b cap_cmim W=7u L=8u", "CXc2 a b cap_cmim w=7u l=8u m=1"),
        ("XC3 a/b c / cap_cmim w=7u l=8u", "CXC3 a/b c cap_cmim w=7u l=8u m=1"),
        # Three terminals ``A B <body>``; ``b``/``ps`` are carried as written.
        (
            "XR1 n1 n2 sub rppd w=0.5u l=0.5u m=1 b=0",
            "RXR1 n1 n2 sub rppd w=0.5u l=0.5u m=1 b=0",
        ),
        (
            "XR2 n1 n2 sub rppd W=5.85u L=11.25u b=3 ps=0.2u",
            "RXR2 n1 n2 sub rppd w=5.85u l=11.25u m=1 b=3 ps=0.2u",
        ),
        # Never defaulted: no ``b``/``ps`` on the call, none on the card.
        ("XR3 n1 n2 nw rhigh w=0.5u l=0.96u", "RXR3 n1 n2 nw rhigh w=0.5u l=0.96u m=1"),
        (
            "XR4 n1 n2 sub rsil\n+ PARAMS: w=0.5u l=0.5u m=4 b=1",
            "RXR4 n1 n2 sub rsil w=0.5u l=0.5u m=4 b=1",
        ),
    ],
)
def test_passive_call_becomes_the_native_card(tmp_path, call, card, deck):
    converted = _sg13g2_text(tmp_path, _schem(call), deck=deck).splitlines()
    assert card in converted
    # None of what the generic conversion wrote: a split-by-``m`` card, an
    # ``A=``/``P=`` rewrite, a positional ``0`` before the model, or the call.
    for line in converted:
        assert not line.upper().startswith("X"), line
        assert " 0 " not in line and "A=" not in line.upper(), line
        assert "_m" not in line.split()[0], line


@_REFERENCE_DECK
@pytest.mark.parametrize(
    "call",
    [
        "XC1 a b cap_cmim l=7u",  # no w
        "XC1 a b cap_cmim w=7u",  # no l
        "XC1 a b cap_cmim w= l=7u",  # empty w
        "XC1 a b c cap_cmim w=7u l=7u",  # three terminals
        "XR1 a b rppd w=1u l=1u",  # two terminals
        "XR1 a b sub rppd w=1u",  # no l
        "XR1 a b c sub rhigh w=1u l=1u",  # four terminals
    ],
)
def test_unconvertible_passive_call_stays_a_call(tmp_path, call, deck):
    # No guessed ``w``/``l``/body: left as written, for the scan to name.
    assert call in _sg13g2_text(tmp_path, _schem(call), deck=deck).splitlines()


@_REFERENCE_DECK
@pytest.mark.parametrize(
    ("model", "pins"),
    [
        ("rppd", "a b sub"),
        ("rhigh", "a b sub"),
        ("rsil", "a b sub"),
        ("cap_cmim", "a b"),
        ("rppd", "a b"),
    ],
)
def test_backslash_on_a_passive_call_stays_unresolved(tmp_path, model, pins, deck):
    # Even with the body pin missing, the separator cannot become a terminal.
    call = rf"X1 {pins} \ {model} w=1u l=1u"
    text = _sg13g2_text(tmp_path, _schem(call), deck=deck)
    assert call in text.splitlines()
    path, deck_file = _read(tmp_path, text)
    found = _unresolved_reference_calls(
        path, "LAYOUT", {}, deck_file, _unresolved_reference_subckt_calls
    )
    assert [
        (m["instance"]["reference"], m["subcircuit"]["reference"]) for m in found
    ] == [("1", model.upper())]


@_REFERENCE_DECK
def test_passive_hierarchy_and_explicit_device_map_take_precedence(tmp_path, deck):
    text = (
        ".subckt SCHEM a b\n"
        "Xchild a b cap_cmim w=1u l=1u\n"
        "XR1 a b sub rppd w=1u l=1u\n"
        ".ends SCHEM\n"
        ".subckt cap_cmim a b w=1u l=1u\nR1 a b 0 rsil w=1u l=1u\n.ends cap_cmim\n"
    )
    # A circuit the file defines under the primitive's name is hierarchy.
    converted = _sg13g2_text(tmp_path, text, deck=deck).splitlines()
    assert "Xchild a b cap_cmim w=1u l=1u" in converted
    assert "RXR1 a b sub rppd w=1u l=1u m=1" in converted
    # A caller's own binding for the callee wins, as for the other primitives.
    mapped = _sg13g2_text(
        tmp_path,
        _schem("XR1 a b sub rppd w=1u l=1u"),
        deck=deck,
        device_map={"rppd": {"kind": "resistor", "class": "my_res"}},
    )
    assert "RXR1 a b sub rppd" not in mapped
    assert "my_res" in mapped


@_REFERENCE_DECK
def test_a_top_named_like_the_primitive_still_converts_its_own_call(tmp_path, deck):
    # The PDK's ``cap_devices/cap_cmim`` unit circuit is called ``cap_cmim``.
    text = ".subckt cap_cmim\nXC1 a b cap_cmim w=1u l=1u m=3\n.ends cap_cmim\n"
    assert "CXC1 a b cap_cmim w=1u l=1u m=3" in _sg13g2_text(tmp_path, text, deck=deck)


def test_reference_deck_leaves_the_native_cards_as_written(tmp_path):
    # The issue's reproducer: with ``reference.deck`` set, the curated binding
    # used to claim the cards the native pass had just written, so the ``R``
    # card lost ``m``/``b`` and the ``C`` card became ``A=``/``P=`` with a
    # positional ``0`` -- the shape IHP's reader purges through ``min_caps``.
    text = _schem(
        "XR1 n1 n2 sub rsil w=0.5e-6 l=0.5e-6 m=1 b=0\n"
        "XC1 a b cap_cmim w=6.99e-6 l=6.99e-6 m=1"
    )
    with_deck = _sg13g2_text(tmp_path, text, deck="sg13g2")
    assert with_deck == _sg13g2_text(tmp_path, text)
    assert "RXR1 n1 n2 sub rsil w=0.5e-6 l=0.5e-6 m=1 b=0" in with_deck.splitlines()
    assert "CXC1 a b cap_cmim w=6.99e-6 l=6.99e-6 m=1" in with_deck.splitlines()


# --- Issue #8983: cards already native in the source ------------------------


@_REFERENCE_DECK
@pytest.mark.parametrize(
    "source",
    [
        "M1 d g s b sg13_lv_nmos w=0.15u l=0.2u m=1 ng=1",
        "M2 d g s b SG13_HV_PMOS w=1u l=0.45u",
        "C1 a b cap_cmim w=7u l=7u m=1",
        "R1 a b sub rppd w=1u l=1u m=1 b=0",
        "R2 c d nw rhigh w=0.5u l=0.96u ps=0.2u",
        "R3 e f 0 rppd",  # grounded body
        "R4 e f 0 RSIL w=1u l=1u",  # the model in upper case
        "R5 g h sub rsil\n+ w=0.5u l=0.5u m=4 b=1",  # a continued card
        "R6 g h 2.5k rsil w=1u l=1u",  # a valued card
    ],
)
def test_native_source_card_is_kept_as_written(tmp_path, deck, source):
    # ``reference.deck: "sg13g2"`` used to send the card through the generic
    # conversion: ``nfet``/``pfet``, ``A=``/``P=`` with no ``w``/``l``, and a
    # positional ``0`` before the model with ``m``/``b``/``ps`` dropped. A
    # continued card is restored folded, as the deck-omitted conversion folds it.
    converted = _sg13g2_text(tmp_path, _schem(source), deck=deck).splitlines()
    assert source.replace("\n+ ", " ") in converted
    for element in converted:
        assert "nfet" not in element and "pfet" not in element, element
        assert "A=" not in element.upper(), element


def test_native_source_cards_convert_the_same_with_and_without_the_reference_deck(
    tmp_path,
):
    # The issue's reproducer.
    text = _schem(
        "M1 d g s b sg13_lv_nmos w=1u l=0.13u ng=1 m=1\n"
        "C1 a b cap_cmim w=7u l=7u m=1\n"
        "R1 a b sub rppd w=1u l=1u m=1 b=0\n"
        "R2 c d 2.5k $SUB=sub $[rppd] w=1u l=1u\n"
        "R3 e f 0 rppd"
    )
    with_deck = _sg13g2_text(tmp_path, text, deck="sg13g2").splitlines()
    assert with_deck == _sg13g2_text(tmp_path, text).splitlines()
    for line in (
        "M1 d g s b sg13_lv_nmos w=1u l=0.13u ng=1 m=1",
        "C1 a b cap_cmim w=7u l=7u m=1",
        "R1 a b sub rppd w=1u l=1u m=1 b=0",
        "R2 c d 2.5k $SUB=sub $[rppd] w=1u l=1u",
        "R3 e f 0 rppd",
    ):
        assert line in with_deck


@_REFERENCE_DECK
def test_explicit_device_map_still_converts_a_native_source_card(tmp_path, deck):
    # A caller's own binding for the card's model wins, as for a call.
    mapped = _sg13g2_text(
        tmp_path,
        _schem("C1 a b cap_cmim w=7u l=7u m=1"),
        deck=deck,
        device_map={"cap_cmim": {"kind": "capacitor", "class": "my_cap"}},
    ).splitlines()
    assert "C1 a b cap_cmim w=7u l=7u m=1" not in mapped
    assert any("my_cap" in line for line in mapped), mapped


@pytest.mark.parametrize(
    ("card", "device_map", "generic"),
    [
        ("M1 d g s b sg13_lv_nmos w=1u l=0.13u", {"sg13_lv_nmos": "my_nmos"}, " nfet "),
        (
            "R1 a b sub rppd w=1u l=1u m=1",
            {"rppd": {"kind": "resistor", "class": "my_res"}},
            " sub 0 rppd ",
        ),
    ],
)
def test_explicit_device_map_lets_the_deck_reach_a_native_mos_or_resistor_card(
    tmp_path, card, device_map, generic
):
    # An ``M``/``R`` card's generic conversion reads the deck's classes, not
    # the caller's: the explicit entry only stops the card being kept as
    # written, which leaves it to that conversion, as before this issue.
    mapped = _sg13g2_text(
        tmp_path, _schem(card), deck="sg13g2", device_map=device_map
    ).splitlines()
    assert card not in mapped
    assert any(generic in line for line in mapped), mapped


def test_only_native_source_cards_are_kept(tmp_path):
    # A native card, a call and another deck's card convert each as before:
    # the call is still written natively and the foreign ``M`` card still
    # gets the class rewrite of the deck the request names.
    text = _schem(
        "M1 d g s b sg13_lv_nmos w=0.15u l=0.2u m=1 ng=1\n"
        "XR2 a b sub rhigh w=1u l=1u\n"
        "M5 p q r t sky130_fd_pr__nfet_01v8 w=0.42u l=0.15u"
    )
    converted = _sg13g2_text(tmp_path, text, deck="sky130").splitlines()
    assert "M1 d g s b sg13_lv_nmos w=0.15u l=0.2u m=1 ng=1" in converted
    assert "RXR2 a b sub rhigh w=1u l=1u m=1" in converted
    assert "M5 p q r t nfet w=0.42u l=0.15u" in converted


@_REFERENCE_DECK
def test_a_circuit_named_like_the_primitive_does_not_claim_a_native_card(
    tmp_path, deck
):
    # For a call, a circuit the file defines under the primitive's name is
    # hierarchy; a card cannot instantiate it, so the card is still kept.
    text = (
        ".subckt cap_cmim a b w=1u l=1u\nR1 a b 0 rsil w=1u l=1u\n.ends cap_cmim\n"
        + _schem("XC1 a b cap_cmim w=1u l=1u\nC2 a b cap_cmim w=1u l=1u m=1")
    )
    converted = _sg13g2_text(tmp_path, text, deck=deck).splitlines()
    assert "XC1 a b cap_cmim w=1u l=1u" in converted
    assert "C2 a b cap_cmim w=1u l=1u m=1" in converted


# --- The reader the census and the unresolved-call scan share -------------

VALUELESS = (
    ".subckt top a b c d sub\n"
    "CXC1 a b cap_cmim w=6.99u l=6.99u m=2\n"
    "RXR1 a b sub rppd w=0.5u l=0.5u m=1 b=0\n"
    "LXL1 a b sub inductor w=5.3u s=8.9u\n"
    "LXL2 a b c sub inductor3 w=2u s=2.1u d=25.35u nr_r=2\n"
    "CXC2 a b c sub sg13_hv_svaricap w=3.74u l=0.3u Nx=2\n"
    ".ends top\n"
)


def _read(tmp_path, text, deck_name="sg13g2.lvs"):
    source = tmp_path / "reference_converted.sp"
    source.write_text(text)
    deck = tmp_path / deck_name
    deck.write_text("# runset\n")
    return str(source), str(deck)


def test_plain_reader_still_refuses_the_valueless_cards_for_other_decks(tmp_path):
    # sky130.lvs has its own value-supplying reader since issue #12562.
    path, deck = _read(tmp_path, VALUELESS, "gf180mcu.lvs")
    with pytest.raises(RuntimeError, match="find a value"):
        kdb.Netlist().read(path, reference_spice_reader(deck))


def test_sg13g2_reader_keeps_the_valueless_cards_as_devices(tmp_path):
    path, deck = _read(tmp_path, VALUELESS)
    netlist = kdb.Netlist()
    netlist.read(path, reference_spice_reader(deck))
    (top,) = netlist.each_circuit()
    shapes = sorted(
        (d.device_class().name, len(d.device_class().terminal_definitions()))
        for d in top.each_device()
    )
    assert shapes == [
        ("CAP_CMIM", 2),
        ("INDUCTOR", 3),
        ("INDUCTOR3", 4),
        ("RPPD", 3),
        ("SG13_HV_SVARICAP", 4),
    ]


@pytest.mark.parametrize(
    ("element", "pins", "model"),
    [
        ("R", "1 2", "rppd"),
        ("R", "1 2", "rhigh"),
        ("R", "1 2", "rsil"),
        ("L", "1 2", "inductor"),
        ("L", "1 2 3", "inductor3"),
        ("C", "1 2 3", "sg13_hv_svaricap"),
        ("C", "1", "cap_cmim"),
    ],
)
@pytest.mark.parametrize("bodies", [("0", "sub"), ("sub", "0"), ("sub", "7")])
@pytest.mark.parametrize("separator", ["", "/"])
def test_numeric_passive_terminals_retain_their_connections(
    tmp_path, element, pins, model, bodies, separator
):
    cards = [
        f"{element}{i} {pins} {body} {separator} {model} w=1u"
        for i, body in enumerate(bodies, 1)
    ]
    path, deck = _read(tmp_path, ".subckt top\n" + "\n".join(cards) + "\n.ends\n")
    netlist = kdb.Netlist()
    netlist.read(path, reference_spice_reader(deck))
    connections = {
        d.name: [
            d.net_for_terminal(t.id()).name
            for t in d.device_class().terminal_definitions()
        ]
        for d in netlist.circuit_by_name("TOP").each_device()
        if d.device_class().name == model.upper()
    }
    assert connections == {
        str(i): [*pins.split(), body.upper()] for i, body in enumerate(bodies, 1)
    }


@pytest.mark.parametrize("model", ["rppd", "rhigh", "rsil"])
@pytest.mark.parametrize("native_first", [True, False])
@pytest.mark.parametrize(
    ("native_fields", "substrate"),
    [
        ("$SUB=sub {model}", "SUB"),
        ("sub=007 $[{model}]", "007"),
        (r"$SUB=sub/007 \ $[{model}]", "SUB/007"),
        ("$SUB=sub/007 ${model}", "SUB/007"),
    ],
)
def test_valued_poly_resistor_keeps_its_substrate_and_resistance(
    tmp_path, model, native_first, native_fields, substrate
):
    native = f"R1 a b 2.5k {native_fields.format(model=model)}"
    converted = f"R2 c d 0 {model} R=17"
    cards = [native, converted] if native_first else [converted, native]
    path, deck = _read(tmp_path, ".subckt top\n" + "\n".join(cards) + "\n.ends\n")
    netlist = kdb.Netlist()
    netlist.read(path, reference_spice_reader(deck))
    devices = {}
    for device in netlist.circuit_by_name("TOP").each_device():
        cls = device.device_class()
        pins = [
            device.net_for_terminal(t.id()).name for t in cls.terminal_definitions()
        ]
        devices[device.name] = (cls.name, pins, device.parameter("R"))
    assert devices == {
        "1": (model.upper(), ["A", "B", substrate], 2500),
        "2": (model.upper(), ["C", "D", "0"], 17),
    }


@pytest.mark.parametrize("model", ["$[rppd]", "$rppd"])
def test_grounded_resistor_beside_native_valued_cdl(tmp_path, model):
    path, deck = _read(
        tmp_path,
        f".subckt top\nR1 a b 0 {model} w=1u l=1u\n"
        "R2 c d sub $[rppd] w=1u l=1u\n"
        "R3 e f 260 $SUB=sub $[rppd] w=1u l=1u\n.ends\n",
    )
    assert lvs_runset_census._reference_source_census(path, deck) == {"RPPD": 3}


def test_dollar_prefixed_capacitor_keeps_its_model_name(tmp_path):
    path, deck = _read(
        tmp_path, ".subckt top\nC1 a b 74.620f $cap_cmim w=6.99u l=6.99u\n.ends\n"
    )
    assert lvs_runset_census._reference_source_census(path, deck) == {"$CAP_CMIM": 1}


def test_census_counts_the_converted_passives(tmp_path):
    path, deck = _read(tmp_path, VALUELESS)
    verdict = {"device_census": {}}
    lvs_runset_census._attach_reference_source(verdict, path, deck)
    assert verdict["device_census"] == {
        "reference_source": {
            "CAP_CMIM": 1,
            "INDUCTOR": 1,
            "INDUCTOR3": 1,
            "RPPD": 1,
            "SG13_HV_SVARICAP": 1,
        },
        "reference_source_subcircuits": {},
    }


def test_census_stays_none_for_a_card_nothing_can_read(tmp_path):
    # One net: no stand-in value makes this a device. Fail closed, as before.
    path, deck = _read(tmp_path, ".subckt top a\nRXR1 a w=1u l=1u\n.ends\n")
    assert lvs_runset_census._reference_source_census(path, deck) is None
    assert (
        _unresolved_reference_calls(
            path, "top", {}, deck, _unresolved_reference_subckt_calls
        )
        == []
    )


def test_unresolved_call_is_reported_beside_a_valueless_card(tmp_path):
    # The scan used to return ``[]`` here: the reader raised on the cap card
    # before it reached the call.
    text = (
        ".subckt top a b c sub\n"
        "CXC1 a b cap_cmim w=6.99u l=6.99u m=1\n"
        "XQ9 a b c sub npn13G2v Nx=1\n"
        ".ends top\n"
    )
    path, deck = _read(tmp_path, text)
    found = _unresolved_reference_calls(
        path, "top", {}, deck, _unresolved_reference_subckt_calls
    )
    assert [
        (m["instance"]["reference"], m["subcircuit"]["reference"]) for m in found
    ] == [("Q9", "NPN13G2V")]
    assert json.dumps(found)  # JSON-contract: a plain, serialisable finding list
    # Another deck's reader is unchanged: it still reads the file as unreadable.
    path, deck = _read(tmp_path, text, "gf180mcu.lvs")
    assert (
        _unresolved_reference_calls(
            path, "top", {}, deck, _unresolved_reference_subckt_calls
        )
        == []
    )
