"""``klayout_tools.spice_safe_names`` -- the pure renamer behind ``klt extract
--safe-spice-names`` (issue #9207).

``klt extract`` writes an anonymous net as ``\\$6``, a merged-label net as
``A|B`` and a device instance as ``M$1``. ngspice parses all three but its
control language cannot name any of them, so a hand-written ``.control``
testbench cannot measure an internal node voltage or a device current. The
renamer maps every node and instance token of the written deck onto
``[A-Za-z0-9_]+``, touching only *name positions* -- never a model name, a
parameter, a subcircuit name or a comment line. These tests pin the rule, the
collision suffix and that position awareness without loading KLayout.
"""

from __future__ import annotations

import re

import pytest

from klayout_tools.spice_safe_names import (
    apply_name_map,
    build_name_map,
    is_safe_spice_name,
    safe_spice_name,
)

SAFE_RE = re.compile(r"[A-Za-z0-9_]+\Z")

#: The issue's own probe, in the spelling ``NetlistSpiceWriter`` gives it:
#: one anonymous net, one merged-label net and a ``$<n>`` on every instance.
PROBE_NETS = ["\\$6", "\\$16", "A|B", "VDD|VDPWR", "0"]
PROBE_DECK = """\
* name addressability probe
* cell nfet_probe
* pin d
* pin g
* pin s
* pin b
.SUBCKT nfet_probe d g s b
* device instance $1 r0 *1 0,0 nch
M$1 d g s b nch W=10u L=0.28u
.ENDS nfet_probe
* cell top
* pin VDD|VDPWR
* pin $6
* pin $16
* pin A|B
.SUBCKT top VDD|VDPWR \\$6 \\$16 A|B
* cell instance $1 r0 *1 0,0 nfet_probe
X$1 \\$6 \\$16 A|B 0 nfet_probe
* device instance $2 r0 *1 0,0 R
R$2 VDD|VDPWR \\$6 1k
* device instance $3 r0 *1 0,0 R
R$3 A|B VDD|VDPWR 1k
* device instance $4 r0 *1 0,0 V
V$4 \\$16 0 1.5
.tran 1n 10n
.end
"""

#: Nodes per card prefix: the instance token, then that many node tokens.
_NODE_COUNT = {"M": 4, "X": 4, "R": 2, "V": 2}


def _lines(text: str) -> list[str]:
    return text.splitlines()


def _cards(text: str) -> list[list[str]]:
    """The element cards of ``text`` (non-blank, non-comment, non-dot)."""
    return [
        line.split()
        for line in _lines(text)
        if line.strip() and not line.startswith(("*", ".", "+"))
    ]


def _subckt_ports(text: str) -> list[str]:
    [header] = [line for line in _lines(text) if line.startswith(".SUBCKT top ")]
    return header.split()[2:]


def _name_tokens(text: str) -> list[str]:
    """Every node and instance token of a probe-shaped deck: the top
    ``.SUBCKT`` ports and, per card, its instance token and its nodes."""
    tokens = list(_subckt_ports(text))
    for card in _cards(text):
        count = _NODE_COUNT[card[0][0]]
        tokens.extend(card[: count + 1])
    return tokens


# --------------------------------------------------------------------------- #
# build_name_map / safe_spice_name: the rule
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("\\$6", "n_6"),
        ("$6", "n_6"),
        ("A|B", "A_B"),
        ("XBIAS.vb1", "XBIAS_vb1"),
        ("Y$1", "Y_1"),
        ("mid$dle", "mid_dle"),
        ("\\$3__t0", "n_3__t0"),
        ("a-b", "a_b"),
        ("naïve", "na_ve"),
        ("VDD|VDPWR", "VDD_VDPWR"),
    ],
)
def test_safe_spice_name_maps_the_unsafe_spellings(name, expected):
    assert safe_spice_name(name) == expected
    assert SAFE_RE.match(expected)


def test_a_name_of_only_disallowed_characters_still_gets_a_safe_spelling():
    assert safe_spice_name("$") == "n_"
    assert safe_spice_name("|") == "_"
    assert SAFE_RE.match(safe_spice_name("|"))


@pytest.mark.parametrize("name", ["VGND", "n_6", "A_B", "_1", "M_1", "0"])
def test_already_safe_names_are_absent_from_the_map(name):
    assert is_safe_spice_name(name)
    assert build_name_map([name]) == {}
    assert set(build_name_map([name, "Y$1"])) == {"Y$1"}


def test_build_name_map_renames_every_unsafe_name_and_nothing_else():
    assert build_name_map(PROBE_NETS + ["VGND", "Y$1"]) == {
        "\\$6": "n_6",
        "\\$16": "n_16",
        "A|B": "A_B",
        "VDD|VDPWR": "VDD_VDPWR",
        "Y$1": "Y_1",
    }


def test_build_name_map_is_input_order_independent():
    names = ["\\$6", "A|B", "Y$1", "A_B", "a-b", "a.b"]
    assert build_name_map(names) == build_name_map(reversed(names))


# --------------------------------------------------------------------------- #
# collisions
# --------------------------------------------------------------------------- #


def test_a_rename_landing_on_an_existing_safe_name_gets_a_dup_suffix():
    """``A|B`` and an existing ``A_B``: the already-safe name keeps its
    spelling and the rename takes ``_dup<n>`` -- ``extract_parasitics.py``'s
    own convention (issue #765)."""
    assert build_name_map(["A|B", "A_B"]) == {"A|B": "A_B_dup1"}
    assert build_name_map(["\\$6", "n_6"]) == {"\\$6": "n_6_dup1"}


def test_two_names_that_sanitize_alike_are_split_by_sorted_order():
    assert build_name_map(["a.b", "a-b"]) == {"a-b": "a_b", "a.b": "a_b_dup1"}


def test_the_suffix_itself_walks_past_every_taken_spelling():
    names = ["A|B", "A_B", "A_B_dup1", "A_B_dup2"]
    assert build_name_map(names) == {"A|B": "A_B_dup3"}


def test_a_legit_dup_in_a_name_is_not_mistaken_for_a_collision():
    """A net genuinely labelled ``A|B_dup1`` renames to ``A_B_dup1`` with no
    collision -- the suffix on its own means nothing."""
    renames = build_name_map(["A|B_dup1"])
    assert renames == {"A|B_dup1": "A_B_dup1"}
    assert renames["A|B_dup1"] == safe_spice_name("A|B_dup1")


# --------------------------------------------------------------------------- #
# apply_name_map: position awareness
# --------------------------------------------------------------------------- #


def test_probe_deck_nodes_and_instances_all_become_addressable():
    text, renames = apply_name_map(PROBE_DECK, build_name_map(PROBE_NETS))

    assert [t for t in _name_tokens(text) if not SAFE_RE.match(t)] == []
    assert _subckt_ports(text) == ["VDD_VDPWR", "n_6", "n_16", "A_B"]
    assert "X$1" not in text
    assert "X_1 n_6 n_16 A_B 0 nfet_probe" in _lines(text)
    assert renames.nets == {
        "\\$6": "n_6",
        "\\$16": "n_16",
        "A|B": "A_B",
        "VDD|VDPWR": "VDD_VDPWR",
    }
    assert renames.instances == {
        "M$1": "M_1",
        "X$1": "X_1",
        "R$2": "R_2",
        "R$3": "R_3",
        "V$4": "V_4",
    }
    assert renames.devices == {"$1": "_1", "$2": "_2", "$3": "_3", "$4": "_4"}
    assert renames.suffixed == ()


def test_device_spice_name_is_the_card_token_minus_its_class_letter():
    """``devices[].name`` is the bare ``$<n>``; the card token is the class
    letter followed by ``spice_name`` (``R$2`` -> ``R_2``), exactly as the
    comment above the card names the device."""
    _, renames = apply_name_map(PROBE_DECK, build_name_map(PROBE_NETS))
    assert renames.instances["R$2"] == "R" + renames.devices["$2"]
    assert renames.instances["M$1"] == "M" + renames.devices["$1"]


def test_a_subcircuit_call_is_an_instance_but_never_a_devices_entry():
    deck = "* cell instance $1 r0 *1 0,0 nfet_probe\nX$1 a b nfet_probe\n"
    _, renames = apply_name_map(deck, {})
    assert renames.instances == {"X$1": "X_1"}
    assert renames.devices == {}


def test_models_parameters_subcircuit_names_and_comments_are_untouched():
    """``nch`` and ``W=10u`` are safe spellings, so a net named either renames
    nothing and the model / parameter tokens on the card stay as written."""
    net_map = build_name_map(PROBE_NETS + ["nch", "W=10u"])
    text, _ = apply_name_map(PROBE_DECK, net_map, circuit_names=["nfet_probe"])

    lines = _lines(text)
    assert "* name addressability probe" in lines
    assert "* device instance $1 r0 *1 0,0 nch" in lines
    assert "* cell instance $1 r0 *1 0,0 nfet_probe" in lines
    assert ".SUBCKT nfet_probe d g s b" in lines
    assert ".ENDS nfet_probe" in lines
    assert ".tran 1n 10n" in lines
    assert ".end" in lines
    assert "X_1 n_6 n_16 A_B 0 nfet_probe" in lines


def test_a_parameter_token_is_never_rewritten_even_when_a_net_shares_its_name():
    """A net labelled ``L=1U`` is written ``L\\x3d1U`` (the writer escapes
    ``=``); the parameter ``L=1U`` on another card is a different token and
    must stay a parameter."""
    net_map = build_name_map(["L=1U", "\\$6"])
    deck = "M$1 \\$6 L\\x3d1U 0 nch L=1U\nR$2 \\$6 L\\x3d1U 1k\n"
    text, _ = apply_name_map(deck, net_map)
    assert _lines(text) == ["M_1 n_6 L_1U 0 nch L=1U", "R_2 n_6 L_1U 1k"]


def test_writer_hex_escapes_resolve_back_to_the_report_name():
    """``a-b`` and ``naïve`` reach the deck as ``a\\x2db`` / ``na\\xc3\\xafve``;
    the report spells them ``a-b`` / ``naïve``."""
    net_map = build_name_map(["a-b", "naïve"])
    deck = ".SUBCKT t a\\x2db na\\xc3\\xafve\nM$1 a\\x2db na\\xc3\\xafve 0 nch\n"
    text, _ = apply_name_map(deck, net_map)
    assert _lines(text) == [".SUBCKT t a_b na_ve", "M_1 a_b na_ve 0 nch"]


def test_dot_carrying_deck_tokens_resolve_to_the_underscore_report_name():
    net_map = build_name_map(["XBIAS_vb1"])
    deck = ".SUBCKT t XBIAS.vb1\nR$1 XBIAS.vb1 0 1k\n"
    text, _ = apply_name_map(deck, net_map)
    assert _lines(text) == [".SUBCKT t XBIAS_vb1", "R_1 XBIAS_vb1 0 1k"]


@pytest.mark.parametrize(
    ("label", "deck_token", "expected"),
    [
        ("!EN", "\\!EN", "_EN"),
        ("[EN]", "\\[EN]", "_EN_"),
        ("/EN", "\\/EN", "_EN"),
        ("#EN", "\\#EN", "_EN"),
        ("+5V", "\\+5V", "_5V"),
        ("-EN", "\\\\x2dEN", "_EN"),
        ("|EN", "\\\\x7cEN", "_EN"),
        ("=EN", "\\\\x3dEN", "_EN"),
    ],
)
def test_a_label_the_writer_backslash_escapes_takes_the_spellings_the_rule_gives(
    label, deck_token, expected
):
    """``NetlistSpiceWriter`` writes ``!EN`` as ``\\!EN`` and a leading ``-EN``
    as ``\\x2dEN`` (issue #9333). The pass used to read only the ``\\xHH``
    escape, miss these, and mint a second spelling (``__EN``) for a name the
    map already had -- so the deck carried a node ``nets[].spice_name`` never
    announced."""
    deck = f".SUBCKT t {deck_token}\nM$1 {deck_token} 0 nch\n"
    text, renames = apply_name_map(deck, build_name_map([label]))
    assert _lines(text) == [f".SUBCKT t {expected}", f"M_1 {expected} 0 nch"]
    assert renames.nets == {label: expected}
    assert renames.suffixed == ()


def test_an_escaped_label_and_its_duplicate_alias_keep_their_mapped_spellings():
    """Two nets labelled ``!EN`` reach the deck as ``\\!EN`` and ``\\!EN$1``:
    each takes the spelling the map gave its report name, so the block lists
    report spellings only and ``nets[].spice_name`` names a deck node."""
    net_map = build_name_map(["!EN", "!EN$1", "A"])
    deck = (
        ".SUBCKT top \\!EN \\!EN$1 A\n"
        "M$1 \\!EN A VGND vsubs nfet\n"
        "M$2 \\!EN$1 A VPWR VPB pfet\n"
    )
    text, renames = apply_name_map(deck, net_map)
    assert _lines(text) == [
        ".SUBCKT top _EN _EN_1 A",
        "M_1 _EN A VGND vsubs nfet",
        "M_2 _EN_1 A VPWR VPB pfet",
    ]
    assert renames.nets == {"!EN": "_EN", "!EN$1": "_EN_1"}


def test_an_escaped_label_obeys_the_collision_suffix_of_its_report_name():
    """``!EN`` beside an existing ``_EN``: the rename is the map's
    ``_EN_dup1``, never a fresh spelling minted from the writer's token."""
    text, renames = apply_name_map(
        ".SUBCKT t _EN \\!EN\nM$1 \\!EN _EN 0 nch\n", build_name_map(["_EN", "!EN"])
    )
    assert _lines(text) == [".SUBCKT t _EN _EN_dup1", "M_1 _EN_dup1 _EN 0 nch"]
    assert renames.nets == {"!EN": "_EN_dup1"}
    assert renames.suffixed == ("!EN",)


def test_a_label_that_carries_a_leading_backslash_keeps_its_own_spelling():
    """A label may itself start with a backslash, which the writer doubles:
    ``\\x2dEN``, ``\\x41`` and ``\\x41-b`` are written ``\\\\x2dEN``,
    ``\\\\x41`` and ``\\\\x41\\x2db``, and the first is also how ``-EN`` is
    written. Each resolves to the spelling the map gave its own report name,
    whichever of the two the map holds."""
    deck = ".SUBCKT t \\\\x2dEN\nM$1 \\\\x2dEN 0 nch\n"
    text, renames = apply_name_map(deck, build_name_map(["\\x2dEN"]))
    assert _lines(text) == [".SUBCKT t _x2dEN", "M_1 _x2dEN 0 nch"]
    assert renames.nets == {"\\x2dEN": "_x2dEN"}
    text, renames = apply_name_map(deck, build_name_map(["-EN", "\\x2dEN"]))
    assert _lines(text) == [".SUBCKT t _EN", "M_1 _EN 0 nch"]
    assert renames.nets == {"-EN": "_EN", "\\x2dEN": "_x2dEN"}
    for label, deck_token in (("\\x41", "\\\\x41"), ("\\x41-b", "\\\\x41\\x2db")):
        text, renames = apply_name_map(
            f".SUBCKT t {deck_token}\n", build_name_map([label])
        )
        assert _lines(text) == [f".SUBCKT t {safe_spice_name(label)}"]
        assert renames.nets == {label: safe_spice_name(label)}


def test_subckt_header_continuation_lines_rename_their_ports():
    net_map = build_name_map(["A|B", "\\$6"])
    deck = ".SUBCKT t A|B\n+ \\$6\nM$1 \\$6 A|B 0 nch\n"
    text, _ = apply_name_map(deck, net_map)
    assert _lines(text) == [".SUBCKT t A_B", "+ n_6", "M_1 n_6 A_B 0 nch"]


def test_a_plus_glued_to_a_continuation_line_stays_a_continuation():
    net_map = build_name_map(["\\$6", "A|B"])
    deck = ".SUBCKT t A|B\n+\\$6\nR$1 \\$6 A|B 1k\n"
    text, _ = apply_name_map(deck, net_map)
    assert _lines(text) == [".SUBCKT t A_B", "+n_6", "R_1 n_6 A_B 1k"]


def test_device_card_continuation_lines_rename_only_known_nodes():
    net_map = build_name_map(["\\$6", "A|B"])
    deck = "M$1 \\$6 A|B 0 nch L=0.5U W=8U AS=3.36P\n+ PD=16.84U \\$6\n+ AD=3.36P\n"
    text, _ = apply_name_map(deck, net_map)
    assert _lines(text) == [
        "M_1 n_6 A_B 0 nch L=0.5U W=8U AS=3.36P",
        "+ PD=16.84U n_6",
        "+ AD=3.36P",
    ]


def test_global_cards_rename_their_nets():
    net_map = build_name_map(["\\$6", "vsubs"])
    text, _ = apply_name_map(".GLOBAL vsubs \\$6\n", net_map)
    assert text == ".GLOBAL vsubs n_6\n"


def test_an_unknown_unsafe_port_is_renamed_and_its_cards_follow():
    """A ``--tie-declared-pins`` port is a declared name, not a net the report
    knows; it is still a node token, so the header renames it on the spot and
    the ``Rtie_`` card that names it later in the deck follows."""
    text, renames = apply_name_map(
        ".SUBCKT t A|B\nRtie_A|B A|B A 1u\n.ENDS t\n", build_name_map(["A"])
    )
    assert _lines(text) == [".SUBCKT t A_B", "Rtie_A_B A_B A 1u", ".ENDS t"]
    assert renames.nets == {"A|B": "A_B"}
    assert renames.instances == {"Rtie_A|B": "Rtie_A_B"}


def test_an_unknown_unsafe_element_card_token_is_never_guessed_at():
    """Without arity the pass cannot tell a node from a parameter on an
    element card, so a token no header or ``.GLOBAL`` introduced is left."""
    text, _ = apply_name_map(
        "X$1 \\$6 n1 ota-5t\nR$2 ota-5t \\$6 1k\n",
        build_name_map(["\\$6"]),
        circuit_names=["ota-5t"],
    )
    assert _lines(text) == ["X_1 n_6 n1 ota-5t", "R_2 ota-5t n_6 1k"]


def test_a_subcircuit_name_matching_an_unsafe_net_is_protected_on_x_cards():
    text, _ = apply_name_map(
        "X$1 n1 n2 ota-5t\nR$2 ota-5t n1 1k\n",
        build_name_map(["ota-5t"]),
        circuit_names=["ota-5t"],
    )
    assert _lines(text) == ["X_1 n1 n2 ota-5t", "R_2 ota_5t n1 1k"]


def test_instance_tokens_collide_in_their_own_namespace():
    """``M$1`` -> ``M_1`` against an existing ``M_1`` card: the rename takes
    ``_dup<n>`` and the device's ``spice_name`` follows the card."""
    deck = (
        "* device instance _1 r0 *1 0,0 nch\n"
        "M_1 a 0 0 nch\n"
        "* device instance $1 r0 *1 0,0 nch\n"
        "M$1 a 0 0 nch\n"
    )
    text, renames = apply_name_map(deck, build_name_map(["a"]))
    assert _lines(text) == [
        "* device instance _1 r0 *1 0,0 nch",
        "M_1 a 0 0 nch",
        "* device instance $1 r0 *1 0,0 nch",
        "M_1_dup1 a 0 0 nch",
    ]
    assert renames.instances == {"M$1": "M_1_dup1"}
    assert renames.devices == {"$1": "_1_dup1"}
    assert renames.suffixed == ("M$1",)


def test_net_and_instance_namespaces_do_not_collide_with_each_other():
    """A node ``$1`` and a device ``$1`` are different SPICE namespaces: both
    rename, neither suffixes."""
    text, renames = apply_name_map("M$1 \\$1 0 0 nch\n", build_name_map(["\\$1"]))
    assert text == "M_1 n_1 0 0 nch\n"
    assert renames.suffixed == ()


def test_a_deck_with_nothing_to_rename_is_returned_byte_for_byte():
    deck = "* c\n.SUBCKT t a  b\nM1 a b 0 nch L=1U\n+ W=2U\n.ENDS t\n\n"
    text, renames = apply_name_map(deck, build_name_map(["\\$6"]))
    assert text == deck
    assert renames.nets == {"\\$6": "n_6"}
    assert renames.instances == {}
    assert renames.devices == {}


def test_spacing_on_a_rewritten_line_is_preserved():
    text, _ = apply_name_map("R$2  a   \\$6\t1k\n", build_name_map(["\\$6"]))
    assert text == "R_2  a   n_6\t1k\n"


def test_report_block_lists_renames_and_collision_suffixes():
    net_map = build_name_map(PROBE_NETS + ["A_B"])
    text, renames = apply_name_map(PROBE_DECK, net_map)
    assert text
    assert renames.report_block() == {
        "nets": {
            "A|B": "A_B_dup1",
            "VDD|VDPWR": "VDD_VDPWR",
            "\\$6": "n_6",
            "\\$16": "n_16",
        },
        "devices": {"$1": "_1", "$2": "_2", "$3": "_3", "$4": "_4"},
        "instances": {
            "M$1": "M_1",
            "R$2": "R_2",
            "R$3": "R_3",
            "V$4": "V_4",
            "X$1": "X_1",
        },
        "collisions": ["A|B"],
    }
