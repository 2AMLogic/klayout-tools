"""Unnamed device classes in the ``klayout-runset`` census (issue #5407)."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools import lvs_runset_census
from klayout_tools.coverage import coverage_validation_error
from klayout_tools.lvs_runset_reference import reference_spice_reader


def _netlist_with_classes(*names: str) -> kdb.Netlist:
    nl = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    nl.add(circuit)
    for name in names:
        dc = kdb.DeviceClassMOS4Transistor()
        dc.name = name
        nl.add(dc)
        circuit.create_device(dc, "D")
    return nl


def test_unnamed_device_class_is_reported_not_raised():
    layout = _netlist_with_classes("NMOS", "")
    ref = _netlist_with_classes("NMOS")
    ld, lc, lu = lvs_runset_census._class_census(layout)
    rd, rc, ru = lvs_runset_census._class_census(ref)
    assert (lc, lu, ru) == ({"NMOS": 1}, 1, 0)
    assert "" not in ld
    cov = lvs_runset_census._build_coverage(ld, rd, lc, rc, lu + ru)
    assert coverage_validation_error(cov) in (None, "")
    assert cov["checked"] == ["NMOS"]
    assert {"id": "<unnamed>", "reason": "unnamed_device_class"} in cov["skipped"]
    assert cov["unnamed_device_instances"] == 1


def test_all_unnamed_classes_still_nothing_checked():
    nl = _netlist_with_classes("")
    d, c, u = lvs_runset_census._class_census(nl)
    assert (d, c, u) == ([], {}, 1)
    cov = lvs_runset_census._build_coverage(d, d, c, c, u)
    assert cov["nothing_checked"] is True
    assert coverage_validation_error(cov) in (None, "")


def _write_spice(path, text: str) -> str:
    path.write_text(text)
    return str(path)


_DECK_TEXT = 'DEVICE_LIST = ["pdk__fet", "pdk__res"]\n'


def test_reference_source_census_counts_in_scope_cards_per_definition(tmp_path):
    """Issue #6902: the evidence counts, upper-cased, every ``DEVICE_LIST``
    subcircuit call plus every device card the plain reader keeps, over
    every circuit definition -- the same unit ``_class_census`` counts, so
    the totals compare."""
    deck = _write_spice(tmp_path / "pdk.lvs", _DECK_TEXT)
    ref = _write_spice(
        tmp_path / "ref.spice",
        "*.subckt top\n"
        "XM1 a b c pdk__fet L=0.5 W=2\n"
        "XR1 a b pdk__res L=2\n"
        "C1 a b pdk__cap_mim C=1\n"
        "XSUB a b helper\n"
        "*.subckt helper\n"
        "XM2 d e f pdk__fet L=0.5 W=1\n"
        "*.ends helper\n"
        "*.ends top\n",
    )

    counts = lvs_runset_census._reference_source_census(ref, deck)

    # XSUB is out of scope (helper is not in DEVICE_LIST); the two in-scope
    # fet calls count one each per definition; the modelled C card counts
    # under its model name.
    assert counts == {
        "PDK__FET": 2,
        "PDK__RES": 1,
        "PDK__CAP_MIM": 1,
    }


def test_reference_source_census_folds_case_like_the_census_sides(tmp_path):
    deck = _write_spice(tmp_path / "pdk.lvs", _DECK_TEXT)
    ref = _write_spice(
        tmp_path / "ref.spice",
        "XM1 a b c PDK__FET L=0.5 W=2\n",
    )

    assert lvs_runset_census._reference_source_census(ref, deck) == {"PDK__FET": 1}


def test_reference_source_census_folds_the_cdl_model_wrapper(tmp_path):
    """Issue #7855: the PDK's native CDL spells a few cards ``$[model]``. The
    reader strips that wrapper from the converted reference, so the source
    census counts those cards under the plain model -- never as a class of
    their own, which signoff would report as devices the reference lacks."""
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _write_spice(
        tmp_path / "ref.spice",
        "Rp1 n1 n2 260 $SUB=sub $[pdk__res] m=1 l=0.5u w=0.5u\n"
        "Rp2 n3 n4 260 $SUB=sub pdk__res m=1 l=0.5u w=0.5u\n"
        "C0 p m 74f $[pdk__cap] w=7u l=7u m=1\n"
        "C1 p m 74f pdk__cap w=7u l=7u m=1\n",
    )

    assert lvs_runset_census._reference_source_census(ref, deck) == {
        "PDK__CAP": 2,
        "PDK__RES": 2,
    }
    other_deck = _write_spice(tmp_path / "gf180mcu.lvs", _DECK_TEXT)
    assert lvs_runset_census._reference_source_census(ref, other_deck) == {
        "PDK__CAP": 1,
        "$[PDK__CAP]": 1,
        "PDK__RES": 1,
        "$[PDK__RES]": 1,
    }


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("rppd", "RPPD"),
        ("$[rppd]", "RPPD"),
        ("$[RPPD]", "RPPD"),
        ("$[cap_cmim]", "CAP_CMIM"),
        ("", ""),
        (None, ""),
        # Only a whole-name wrapper is CDL notation; anything else is a name.
        ("a$[b]", "A$[B]"),
        ("$[]", "$[]"),
    ],
)
def test_device_class_key_folds_case_and_the_cdl_wrapper(name, key):
    assert lvs_runset_census._device_class_key(name) == key


def test_reference_source_census_is_none_when_unreadable(tmp_path):
    deck = _write_spice(tmp_path / "pdk.lvs", _DECK_TEXT)
    assert lvs_runset_census._reference_source_census(None, deck) is None
    assert (
        lvs_runset_census._reference_source_census(str(tmp_path / "absent.spice"), deck)
        is None
    )
    assert (
        lvs_runset_census._reference_source_census(str(tmp_path / "ref.spice"), None)
        is None
    )


def test_source_subcircuit_count_excludes_primitive_with_same_model(tmp_path):
    deck = _write_spice(tmp_path / "pdk.lvs", _DECK_TEXT)
    ref = _write_spice(
        tmp_path / "ref.spice",
        "* reference\nXM1 d g s b pdk__fet L=0.5 W=2\nM2 d g s b pdk__fet L=0.5 W=2\n",
    )
    verdict = {"device_census": {}}
    lvs_runset_census._attach_reference_source(verdict, ref, deck)
    assert verdict["device_census"] == {
        "reference_source": {"PDK__FET": 2},
        "reference_source_subcircuits": {"PDK__FET": 1},
    }


# --- Issue #9753: parallel unit cards the runset folds into one device ------

# Two identical unit cards in parallel (``p``/``m``) and one on nets of its
# own (``q``/``r``). Valued, so the plain reader of the non-IHP control
# accepts them.
_PARALLEL_UNITS = (
    "C1a p m 74f cap_cmim w=6.99u l=6.99u m=1\n"
    "C1b p m 74f cap_cmim w=6.99u l=6.99u m=1\n"
    "C2 q r 74f cap_cmim w=6.99u l=6.99u m=1\n"
)


@pytest.mark.parametrize(
    ("deck_name", "deck_vars", "expected"),
    [
        # sg13g2.lvs / sg13cmos5l.lvs simplify the schematic unless told not to.
        ("sg13g2.lvs", None, 2),
        ("sg13g2.lvs", {}, 2),
        ("sg13g2.lvs", {"no_simplify": "false"}, 2),
        ("sg13cmos5l.lvs", {}, 2),
        # ...so the unit cards stay separate when the runset leaves them so,
        # and the deck's own ``bool_check?`` ignores case.
        ("sg13g2.lvs", {"no_simplify": "true"}, 3),
        ("sg13g2.lvs", {"no_simplify": "TRUE"}, 3),
        # An explicit ``combine_devices`` folds them even without ``simplify``.
        ("sg13g2.lvs", {"no_simplify": "true", "combine_devices": "true"}, 2),
        ("sg13g2.lvs", {"no_simplify": "true", "combine_devices": "false"}, 3),
        # A deck whose reference handling is not modelled keeps the plain
        # one-count-per-card evidence (fail closed).
        ("gf180mcu.lvs", {}, 3),
    ],
)
def test_reference_source_census_folds_parallel_cards_as_the_runset_does(
    tmp_path, deck_name, deck_vars, expected
):
    deck = _write_spice(tmp_path / deck_name, _DECK_TEXT)
    ref = _write_spice(tmp_path / "ref.spice", _PARALLEL_UNITS)

    counts = lvs_runset_census._reference_source_census(ref, deck, deck_vars=deck_vars)

    assert counts == {"CAP_CMIM": expected}


@pytest.mark.parametrize(
    ("cards", "expected"),
    [
        # Identical cards fold whatever the class...
        ("R1 a b 1k\nR2 a b 1k\n", {"RES": 1}),
        ("M1 d g s b nmod W=1u L=1u\nM2 d g s b nmod W=1u L=1u\n", {"NMOD": 1}),
        # ...and the two terminals of a passive are interchangeable.
        ("C1 p m 74f cap_cmim\nC2 m p 74f cap_cmim\n", {"CAP_CMIM": 1}),
        # A series chain is not a duplicate: IHP's resistor combiner leaves
        # unequal-length segments apart, as its own ``rhigh`` control shows.
        ("R1 a mid 1k\nR2 mid b 1k\n", {"RES": 2}),
        # A parameter that differs keeps the cards apart.
        ("C1 p m 74f cap_cmim\nC2 p m 80f cap_cmim\n", {"CAP_CMIM": 2}),
        ("R1 a b 1k\nR2 a b 2k\n", {"RES": 2}),
        # ...but not on a MOS card, which the deck merges at any ``W``.
        ("M1 d g s b nmod W=1u L=1u\nM2 d g s b nmod W=2u L=1u\n", {"NMOD": 1}),
        # A directed device has no interchangeable terminals (antiparallel).
        ("D1 a b dmod\nD2 b a dmod\n", {"DMOD": 2}),
        ("D1 a b dmod\nD2 a b dmod\n", {"DMOD": 1}),
        # The reader keeps no ``w``/``l`` of a valueless card, so the card's
        # own tokens (continuation lines joined) tell two unit cards apart.
        (
            "C1 p m cap_cmim w=6.99u l=6.99u m=1\n"
            "C2 p m cap_cmim w=6.99u l=6.99u m=1\n",
            {"CAP_CMIM": 1},
        ),
        (
            "C1 p m cap_cmim w=6.99u\n+ l=6.99u m=1\n"
            "C2 p m cap_cmim w=6.99u l=6.99u m=1\n",
            {"CAP_CMIM": 1},
        ),
        (
            "C1 p m cap_cmim w=6.99u l=6.99u m=1\nC2 p m cap_cmim w=3.5u l=6.99u m=1\n",
            {"CAP_CMIM": 2},
        ),
        # The reader's generic fallback class (RF varactors and inductors) is
        # never folded: the runset keeps identical cards of it apart.
        (
            "C1 g w g2 sub sg13_hv_svaricap l=0.3u w=3.74u Nx=1\n"
            "C2 g w g2 sub sg13_hv_svaricap l=0.3u w=3.74u Nx=1\n",
            {"SG13_HV_SVARICAP": 2},
        ),
        # KLayout drops the element letter, so ``C1`` and ``R1`` would both
        # read as ``1``: the census keeps it, and they do not shadow each
        # other (issue #11168).
        (
            "C1 p m 74f cap_cmim\nR1 a b 1k\nCdup p m 74f cap_cmim\n",
            {"CAP_CMIM": 1, "RES": 1},
        ),
        # Two cards of one name in one circuit cannot be told apart.
        ("C1 p m 74f cap_cmim\nc1 p m 74f cap_cmim\n", {"CAP_CMIM": 2}),
        (
            "M1 d g s b nmod W=1u L=1u\nM1 d g s b nmod W=1u L=1u\n"
            "C1 p m 74f cap_cmim\n",
            {"CAP_CMIM": 1, "NMOD": 2},
        ),
    ],
)
def test_only_identical_parallel_cards_fold(tmp_path, cards, expected):
    """The fold credits no more than the runset folds: it is narrower than
    ``Netlist#combine_devices``, which would also merge series chains and
    resistors that differ in value (the ``rhigh`` control then counted 88
    source cards against the runset's 89)."""
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _write_spice(tmp_path / "ref.spice", cards)

    assert lvs_runset_census._reference_source_census(ref, deck) == expected


def test_cards_in_separate_definitions_do_not_fold(tmp_path):
    """The census counts per circuit definition, so identical cards in two
    definitions are two cards -- as in ``device_census.reference``."""
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _write_spice(
        tmp_path / "ref.spice",
        ".subckt top a b\nR1 a b 1k\nXC a b child\n.ends top\n"
        ".subckt child a b\nR2 a b 1k\n.ends child\n",
    )

    assert lvs_runset_census._reference_source_census(ref, deck) == {"RES": 2}


def test_folding_parallel_cards_never_hides_a_lost_subcircuit_call(tmp_path):
    """The fold never edits the netlist: ``Netlist#simplify`` also purges a
    call to a subcircuit nothing defines, which is the card the delegate lost
    (issue #7836), and would zero its count."""
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _write_spice(
        tmp_path / "ref.spice",
        _PARALLEL_UNITS + "XM1 a b c pdk__fet L=0.5 W=2\n",
    )
    verdict = {"device_census": {}}

    lvs_runset_census._attach_reference_source(verdict, ref, deck, {})

    assert verdict["device_census"] == {
        "reference_source": {"CAP_CMIM": 2, "PDK__FET": 1},
        "reference_source_subcircuits": {"PDK__FET": 1},
    }


def _clamp_reference(tmp_path, *cards: str, pins: str = "vdd pad vss") -> str:
    """A pad cell holding ``cards``, as the issue's ``* SG13G2 clamp`` file."""
    body = "".join(card + "\n" for card in cards)
    return _write_spice(
        tmp_path / "ref.spice",
        f"* SG13G2 clamp\n.subckt pad_cell {pins}\n{body}.ends\n",
    )


@pytest.mark.parametrize("deck_name", ["sg13g2.lvs", "sg13cmos5l.lvs"])
@pytest.mark.parametrize(
    ("cards", "expected"),
    [
        (["D1 vdd pad vss diodevdd_2kv m=1"], {"DIODEVDD_2KV": 1}),
        (["D1 vdd pad vss diodevss_2kv m=1"], {"DIODEVSS_2KV": 1}),
        (
            ["D1 vdd pad vss diodevdd_2kv m=1", "D2 vdd pad vss diodevss_2kv m=1"],
            {"DIODEVDD_2KV": 1, "DIODEVSS_2KV": 1},
        ),
        # CDL spells the pin/model separator as a standalone slash, and SPICE
        # is case-insensitive; neither changes the class.
        (["D1 Vdd PAD vss / DiodeVdd_2kV m=1"], {"DIODEVDD_2KV": 1}),
        (["D1 Vdd PAD vss / $[DiodeVdd_2kV] m=1"], {"DIODEVDD_2KV": 1}),
        (["D1 vdd pad vss $[diodevss_2kv] m=1"], {"DIODEVSS_2KV": 1}),
    ],
)
def test_native_three_terminal_esd_clamps_count_as_their_own_class(
    tmp_path, deck_name, cards, expected
):
    """Issue #9814: the foundry reader keeps these cards; the source census
    used to raise ``'D' element must have two nodes`` and report ``None``."""
    deck = _write_spice(tmp_path / deck_name, _DECK_TEXT)
    ref = _clamp_reference(tmp_path, *cards)

    assert lvs_runset_census._reference_source_census(ref, deck) == expected


def test_esd_clamp_keeps_all_three_nets_on_the_circuits_own_pins(tmp_path):
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _clamp_reference(tmp_path, "D1 Vdd pad vss diodevdd_2kv m=1")
    netlist = kdb.Netlist()

    netlist.read(ref, reference_spice_reader(deck))

    circuit = netlist.circuit_by_name("PAD_CELL")
    (device,) = circuit.each_device()
    terminals = device.device_class().terminal_definitions()
    assert device.device_class().name == "DIODEVDD_2KV"
    assert [device.net_for_terminal(t.id()).expanded_name() for t in terminals] == [
        "VDD",
        "PAD",
        "VSS",
    ]
    assert sorted(net.expanded_name() for net in circuit.each_net()) == [
        "PAD",
        "VDD",
        "VSS",
    ]


@pytest.mark.parametrize("model", ["diodevdd_2kv", "diodevss_2kv"])
@pytest.mark.parametrize(
    ("deck_name", "deck_vars", "expected"),
    [
        ("sg13g2.lvs", {}, 4),
        ("sg13cmos5l.lvs", {}, 4),
        ("sg13g2.lvs", {"no_simplify": "true"}, 5),
        ("sg13g2.lvs", {"no_simplify": "true", "combine_devices": "true"}, 4),
    ],
)
def test_only_identical_parallel_clamps_fold(
    tmp_path, model, deck_name, deck_vars, expected
):
    deck = _write_spice(tmp_path / deck_name, _DECK_TEXT)
    ref = _clamp_reference(
        tmp_path,
        f"D1 vdd pad vss {model} m=1",
        f"D2 vdd pad vss $[{model}] m=1",
        f"D3 vdd other vss {model} m=1",
        f"D4 vss pad vdd {model} m=1",
        f"D5 vdd pad vss {model} m=2",
        pins="vdd pad vss other",
    )

    counts = lvs_runset_census._reference_source_census(ref, deck, deck_vars=deck_vars)

    assert counts == {model.upper(): expected}


@pytest.mark.parametrize(
    ("cards", "expected"),
    [
        (["D1 pad vss control_diode"], {"CONTROL_DIODE": 1}),
        # Two nodes make an ordinary diode whatever the model is called.
        (["D1 pad vss diodevdd_2kv"], {"DIODEVDD_2KV": 1}),
        (
            ["D1 pad vss control_diode", "D2 vdd pad vss diodevss_2kv m=1"],
            {"CONTROL_DIODE": 1, "DIODEVSS_2KV": 1},
        ),
    ],
)
def test_ordinary_two_terminal_diode_still_counts_beside_a_clamp(
    tmp_path, cards, expected
):
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _clamp_reference(tmp_path, *cards)

    assert lvs_runset_census._reference_source_census(ref, deck) == expected


@pytest.mark.parametrize(
    "card",
    [
        # An unknown model is not guessed at, whatever its terminal count.
        "D1 vdd pad vss diodefoo m=1",
        "D1 vdd pad vss $[diodefoo] m=1",
        # A known model on another terminal count is not the clamp shape.
        "D1 vdd pad vss x diodevdd_2kv m=1",
        # A card KLayout cannot split still raises its own error.
        "D1 a b dmod area={",
    ],
)
def test_unsupported_d_card_still_fails_closed(tmp_path, card):
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _clamp_reference(
        tmp_path, "D0 vdd pad vss diodevdd_2kv m=1", card, pins="vdd pad vss x a b"
    )

    assert lvs_runset_census._reference_source_census(ref, deck) is None
    with pytest.raises(RuntimeError):
        kdb.Netlist().read(ref, reference_spice_reader(deck))


def test_other_decks_keep_refusing_the_clamp_card(tmp_path):
    """Only the SG13G2-family reader knows the clamp shape."""
    deck = _write_spice(tmp_path / "other.lvs", _DECK_TEXT)
    ref = _clamp_reference(tmp_path, "D1 vdd pad vss diodevdd_2kv m=1")

    assert lvs_runset_census._reference_source_census(ref, deck) is None
