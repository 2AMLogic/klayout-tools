"""Foundry-style valueless ``R`` cards (issue #4670)."""

from __future__ import annotations

from klayout_tools.netlist_normalize import convert_reference_netlist

CARD = "R_RCG NC GND_VCO GND_VCO ppolyf_u_3k W=1.0u L=5.6u"


def test_valueless_r_card_converted():
    result = convert_reference_netlist(CARD + "\n", deck="gf180mcu")
    out = result.text.strip()
    tokens = out.split()
    assert tokens[:4] == ["R_RCG", "NC", "GND_VCO", "GND_VCO"]
    assert tokens[4] == "0"
    assert tokens[5] == "ppolyf_u_3k"
    assert any(t.startswith("L=") for t in tokens)
    assert any(t.startswith("W=") for t in tokens)
    assert result.placeholder_value_classes == {"ppolyf_u_3k": "resistor"}


def test_model_name_case_insensitive():
    out = convert_reference_netlist(CARD.upper() + "\n", deck="gf180mcu").text
    assert " 0 ppolyf_u_3k " in out


def test_two_terminal_card():
    out = convert_reference_netlist(
        "R1 a b ppolyf_u_3k W=1u L=5u\n", deck="gf180mcu"
    ).text
    assert out.split()[:5] == ["R1", "a", "b", "0", "ppolyf_u_3k"]


def test_valued_card_unchanged():
    text = "R1 a b 1k\n"
    assert convert_reference_netlist(text, deck="gf180mcu").text == text


def test_valued_card_with_model_unchanged():
    for text in (
        "R1 a b 1k ppolyf_u_3k W=1u L=5u\n",
        "R2 B C 60000 ppolyf_u_3k L=24.1U W=1U\n",
        "R3 a b {rval} ppolyf_u_3k W=1u L=5u\n",
    ):
        assert convert_reference_netlist(text, deck="gf180mcu").text == text


def test_unknown_model_unchanged():
    text = "R1 a b c mymodel W=1u L=5u\n"
    assert convert_reference_netlist(text, deck="gf180mcu").text == text


def test_no_deck_unchanged():
    assert convert_reference_netlist(CARD + "\n").text == CARD + "\n"


def test_r_card_inside_subckt_converted():
    text = ".subckt top a\n" + CARD + "\n.ends\n"
    assert " 0 ppolyf_u_3k " in convert_reference_netlist(text, deck="gf180mcu").text


def _run(tmp_path, reference_text, **reference):
    import json

    from klayout_tools.lvs import run_lvs

    layout = tmp_path / "layout.spice"
    layout.write_text(".subckt top a b\nR1 a b 1k\n.ends\n")
    ref = tmp_path / "ref.spice"
    ref.write_text(".subckt top a b\n" + reference_text + "\n.ends\n")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": str(layout), "top": "top"},
                "reference": {"netlist": str(ref), "top": "top", **reference},
            }
        )
    )
    return run_lvs(str(request))


def test_plain_element_parse_failure_names_subckt_call_fix(tmp_path):
    import pytest

    from klayout_tools.lvs import LvsError

    with pytest.raises(LvsError) as exc_info:
        _run(tmp_path, CARD)
    message = str(exc_info.value)
    assert "Can't find a value for a R, C or L device" in message
    assert 'form: "subckt-call"' in message
    assert "reference.deck" in message


# Issue #9293: sky130's drawn metal resistors (`res_generic_m1`..`m5`) have
# no `.subckt` to bind, so a schematic instantiates one as a primitive `R`
# card carrying the `.model` name instead of the bare class token.
SKY130_CARD = "R1 a b sky130_fd_pr__res_generic_m1 W=0.14 L=1000 m=1"


def _sky130_resistor(name):
    from klayout_tools.decks import get_extraction_deck

    return next(r for r in get_extraction_deck("sky130").resistors if r.name == name)


def test_sky130_foundry_model_name_converted():
    for level in range(1, 6):
        result = convert_reference_netlist(
            f"R1 a b sky130_fd_pr__res_generic_m{level} W=0.14 L=1000 m=1\n",
            deck="sky130",
        )
        tokens = result.text.split()
        assert tokens[:5] == ["R1", "a", "b", "0", f"res_generic_m{level}"]
        assert "L=1000U" in tokens
        assert "W=0.14U" in tokens
        assert result.placeholder_value_classes == {f"res_generic_m{level}": "resistor"}


def test_sky130_foundry_model_name_converts_like_the_bare_class():
    foundry = convert_reference_netlist(SKY130_CARD + "\n", deck="sky130")
    bare = convert_reference_netlist(
        SKY130_CARD.replace("sky130_fd_pr__", "") + "\n", deck="sky130"
    )
    assert foundry.text == bare.text
    assert foundry.placeholder_value_classes == bare.placeholder_value_classes


def test_sky130_foundry_model_name_case_insensitive():
    tokens = convert_reference_netlist(
        SKY130_CARD.upper() + "\n", deck="sky130"
    ).text.split()
    assert tokens[:5] == ["R1", "A", "B", "0", "res_generic_m1"]


def test_sky130_foundry_model_three_terminal_card():
    tokens = convert_reference_netlist(
        "R1 a b w sky130_fd_pr__res_high_po W=1 L=5\n", deck="sky130"
    ).text.split()
    assert tokens[:6] == ["R1", "a", "b", "w", "0", "res_high_po"]


def test_sky130_foundry_model_card_inside_subckt_converted():
    text = ".subckt top a b\n" + SKY130_CARD + "\n.ends\n"
    assert " 0 res_generic_m1 " in convert_reference_netlist(text, deck="sky130").text


def test_sky130_foundry_model_card_takes_the_deck_resistance():
    from klayout_tools.extract import resistor_r_ohm_for_geometry

    resistor = _sky130_resistor("res_generic_m1")
    result = convert_reference_netlist(
        SKY130_CARD + "\n", deck="sky130", resistor_value_classes=["res_generic_m1"]
    )
    assert result.text.split()[3] == repr(
        resistor_r_ohm_for_geometry(resistor, 1000.0, 0.14)
    )
    assert result.placeholder_value_classes == {}


def test_sky130_foundry_model_of_an_undeclared_class_unchanged():
    # `res_generic_l1` is a documented gap (decks/sky130.py), not a class.
    text = "R1 a b sky130_fd_pr__res_generic_l1 W=0.14 L=1000 m=1\n"
    assert convert_reference_netlist(text, deck="sky130").text == text


def test_identity_bound_decks_gain_no_foundry_alias():
    # gf180mcu's `gf180mcu_fd_pr__rm1` is its LVS device name, not a name any
    # netlist instantiates (the `.subckt` is `rm1`): no prefix is derived from
    # a deck whose bindings are identity names, so the card is left alone.
    text = "R1 a b gf180mcu_fd_pr__rm1 W=1 L=5\n"
    assert convert_reference_netlist(text, deck="gf180mcu").text == text


def test_sg13g2_bare_class_card_converted():
    # IHP's own reference CDL shape: a model-reference card naming the class.
    tokens = convert_reference_netlist(
        "Rm2 net3 net4 res_metal1 l=1.5u w=5u\n", deck="sg13g2"
    ).text.split()
    assert tokens[:5] == ["Rm2", "net3", "net4", "0", "res_metal1"]


def _read_devices(tmp_path, text, **options):
    from klayout_tools.lvs import read_reference_netlist

    ref = tmp_path / "ref.spice"
    ref.write_text(text)
    netlist = read_reference_netlist(
        str(ref), form="subckt-call", deck="sky130", **options
    )
    return [
        (
            device.device_class().name,
            [t.name for t in device.device_class().terminal_definitions()],
            device.parameter("R"),
        )
        for circuit in netlist.each_circuit()
        for device in circuit.each_device()
    ]


def test_explicit_zero_on_a_two_terminal_metal_resistor_is_its_value(tmp_path):
    # `R1 a b 0 <model> ..` is `n1 n2 <value> <model>` for a class with no bulk
    # terminal: it stays two-terminal (issue #9293, regression of the alias).
    for level in range(1, 6):
        card = f"R1 a b 0 sky130_fd_pr__res_generic_m{level} W=1 L=6\n"
        assert convert_reference_netlist(card, deck="sky130").text == card
        [(_, terminals, resistance)] = _read_devices(
            tmp_path, card, resistor_value_classes=[f"res_generic_m{level}"]
        )
        assert terminals == ["A", "B"]
        assert resistance == 0.0


def test_explicit_zero_on_a_two_terminal_class_is_valued_for_the_bare_name_too():
    for deck, card in (
        ("sky130", "R1 a b 0 res_generic_m2 L=6U W=1U\n"),
        ("sg13g2", "Rm1 a b 0 res_metal1 l=1.5u w=5u\n"),
        ("sg13g2", "Rm1 a b 0 sky130_fd_pr__res_metal1 l=1.5u w=5u\n"),
    ):
        assert convert_reference_netlist(card, deck=deck).text == card


def test_grounded_bulk_pin_on_a_class_with_a_bulk_terminal_is_converted():
    # The same `0` slot is a bulk pin on a class a `.subckt` can give one.
    for model in ("res_high_po", "res_xhigh_po", "res_generic_po"):
        for name in (model, "sky130_fd_pr__" + model):
            tokens = convert_reference_netlist(
                f"R1 a b 0 {name} W=1 L=5\n", deck="sky130"
            ).text.split()
            assert tokens[:6] == ["R1", "a", "b", "0", "0", model]
    tokens = convert_reference_netlist(
        "R1 a b 0 ppolyf_u_3k W=1u L=5u\n", deck="gf180mcu"
    ).text.split()
    assert tokens[:6] == ["R1", "a", "b", "0", "0", "ppolyf_u_3k"]


def test_grounded_bulk_pin_reads_as_a_three_terminal_resistor(tmp_path):
    [(name, terminals, _)] = _read_devices(
        tmp_path, "R1 a b 0 sky130_fd_pr__res_high_po W=1 L=5\n"
    )
    assert name == "RES_HIGH_PO"
    assert terminals == ["A", "B", "W"]


def test_two_terminal_resistor_classes_come_from_the_deck_bindings():
    from klayout_tools.netlist_plain_r_cards import deck_two_terminal_resistor_classes

    assert deck_two_terminal_resistor_classes("sky130") == {
        f"res_generic_m{level}" for level in range(1, 6)
    }
    assert deck_two_terminal_resistor_classes("sg13g2") == {
        "res_metal1",
        "res_metal2",
    }
    # every gf180mcu class is bound to a `.subckt` that can carry a bulk pin
    assert deck_two_terminal_resistor_classes("gf180mcu") == frozenset()
    assert deck_two_terminal_resistor_classes(None) == frozenset()
    assert deck_two_terminal_resistor_classes("no-such-deck") == frozenset()


def test_lvs_sky130_foundry_model_resistor_compares(tmp_path):
    # The issue's reproduction: a real `klt extract --deck sky130` netlist of
    # a marked Metal1 resistor against the schematic's model-only card.
    from klayout_tools.extract import run_extract
    from klayout_tools.lvs import run_lvs
    from test_extract import _make_sky130_metal_resistor_layout, _write_gds

    gds = _write_gds(_make_sky130_metal_resistor_layout(68), tmp_path / "res.gds")
    layout = tmp_path / "res.spice"
    run_extract(gds, "sky130", output=str(layout))
    # The extracted card carries the bare class token; the reference does not.
    assert "R$1 RA RB 0.72 res_generic_m1 L=6U W=1U" in layout.read_text()
    ref = tmp_path / "top.spice"
    ref.write_text(
        ".subckt RES RA RB\nR1 RA RB sky130_fd_pr__res_generic_m1 W=1 L=6 m=1\n.ends\n"
    )

    def run(**options):
        import json

        request = tmp_path / "request.json"
        request.write_text(
            json.dumps(
                {
                    "layout": {"netlist": str(layout), "deck": "sky130", "top": "RES"},
                    "reference": {
                        "netlist": str(ref),
                        "top": "RES",
                        "form": "subckt-call",
                        "deck": "sky130",
                    },
                    "options": options,
                }
            )
        )
        return run_lvs(str(request))

    # Default: the `0` placeholder is excluded from the compare and disclosed.
    report = run()
    assert report["status"] == "match", report
    placeholder = [
        e for e in report["mismatches"] if e["category"] == "device.placeholder_value"
    ]
    assert [e["device"]["class"] for e in placeholder] == ["RES_GENERIC_M1"]

    # Opting the class into an `R` compare fills it from `rsh * L / W`, the
    # same value the extractor computed: 0.120 ohm/sq * 6 squares.
    report = run(compare_parameters={"res_generic_m1": ["R", "L", "W"]})
    assert report["status"] == "match", report
    assert not [
        e for e in report["mismatches"] if e["category"] == "device.placeholder_value"
    ]


_READ_PATH = "/tmp/klt-read.spice"
_REJECTED_TEXT = (
    ".subckt t a b\n"
    "R1 a b 0 res_generic_m1 L=6U W=1U\n"
    "* a comment\n"
    "R3 a b w sky130_fd_pr__res_generic_l1 W=1 L=1\n"
    "C1 a b mycap W=1u L=5u\n"
    "L1 a b myind\n"
    ".ends\n"
)


def _reader_error(line, file=_READ_PATH):
    return (
        "Can't find a value for a R, C or L device in "
        f"{file}, line {line} in Netlist.read"
    )


def test_rejected_card_is_the_card_at_the_readers_location():
    from klayout_tools.lvs_reference_parse_hint import rejected_card

    def found(line):
        return rejected_card(_reader_error(line), _REJECTED_TEXT, _READ_PATH)

    # The converter's own rewritten card (line 2, `0` placeholder) is never
    # blamed unless the reader names it; the card at the location is.
    assert found(4) == ("R", "sky130_fd_pr__res_generic_l1")
    assert found(5) == ("C", "mycap")
    assert found(6) == ("L", "myind")


def test_rejected_card_is_none_when_the_location_is_not_trustworthy():
    from klayout_tools.lvs_reference_parse_hint import rejected_card

    text = _REJECTED_TEXT
    assert (
        rejected_card("Can't find a value for a R, C or L device", text, None) is None
    )
    assert rejected_card(_reader_error(4), None, _READ_PATH) is None
    # a location in another file (an `.include`) is not a line of `text`
    assert rejected_card(_reader_error(4, "/other.spice"), text, _READ_PATH) is None
    # past the end, a comment, a directive: no card to blame
    assert rejected_card(_reader_error(99), text, _READ_PATH) is None
    assert rejected_card(_reader_error(3), text, _READ_PATH) is None
    assert rejected_card(_reader_error(1), text, _READ_PATH) is None


def test_parse_message_without_a_trustworthy_location_blames_no_model():
    from klayout_tools.lvs_reference_parse_hint import reference_parse_message

    message = reference_parse_message(
        "ref.spice",
        Exception(_reader_error(4, "/other.spice")),
        form="subckt-call",
        deck="sky130",
        text=_REJECTED_TEXT,
        read_path=_READ_PATH,
    )
    assert "its model is not covered" in message
    assert "sky130_fd_pr__res_generic_l1" not in message
    assert "`mycap`" not in message


def test_uncovered_model_card_with_both_settings_names_the_class(tmp_path):
    # The request already carries the two settings the old hint recommended,
    # so the hint must say the class is not covered instead (issue #9293).
    import pytest

    from klayout_tools.lvs import LvsError

    with pytest.raises(LvsError) as exc_info:
        _run(
            tmp_path,
            "R1 a b sky130_fd_pr__res_generic_l1 W=0.14 L=1000 m=1",
            form="subckt-call",
            deck="sky130",
        )
    message = str(exc_info.value)
    assert "Can't find a value for a R, C or L device" in message
    assert "sky130_fd_pr__res_generic_l1" in message
    assert "res_generic_m1" in message
    assert "not covered" in message
    assert 'needs `reference.form: "subckt-call"`' not in message


def test_uncovered_capacitor_model_card_names_the_capacitor_classes(tmp_path):
    # The same reader diagnostic for a `C` card: the covered set is the
    # deck's capacitor bindings, not its resistor classes.
    import pytest

    from klayout_tools.lvs import LvsError

    with pytest.raises(LvsError) as exc_info:
        _run(
            tmp_path,
            "C1 a b mycap W=1u L=5u",
            form="subckt-call",
            deck="sky130",
        )
    message = str(exc_info.value)
    assert "`mycap`" in message
    assert "sky130_fd_pr__cap_mim_m3_1" in message
    assert "res_generic_m1" not in message


def test_subckt_call_without_deck_keeps_the_missing_settings_hint(tmp_path):
    # Only `reference.deck` is missing, so recommending it is still right.
    import pytest

    from klayout_tools.lvs import LvsError

    with pytest.raises(LvsError) as exc_info:
        _run(
            tmp_path,
            "R1 a b sky130_fd_pr__res_generic_m1 W=0.14 L=1000 m=1",
            form="subckt-call",
        )
    message = str(exc_info.value)
    assert 'needs `reference.form: "subckt-call"`' in message
    assert "reference.deck" in message
    assert "already carries" not in message


def test_uncovered_card_without_a_model_still_drops_the_settings_hint(tmp_path):
    # An `L` card has no model slot to name; the note still must not
    # recommend the two settings the request already carries.
    import pytest

    from klayout_tools.lvs import LvsError

    with pytest.raises(LvsError) as exc_info:
        _run(tmp_path, "L1 a b myind", form="subckt-call", deck="sky130")
    message = str(exc_info.value)
    assert "already carries" in message
    assert "is not covered" in message
    assert 'needs `reference.form: "subckt-call"`' not in message


def _mixed_message(tmp_path, *cards):
    import pytest

    from klayout_tools.lvs import LvsError

    with pytest.raises(LvsError) as exc_info:
        _run(tmp_path, "\n".join(cards), form="subckt-call", deck="sky130")
    return str(exc_info.value)


REWRITTEN = "R1 a b sky130_fd_pr__res_generic_m1 W=1 L=6 m=1"


def test_mixed_reference_blames_the_unsupported_resistor_not_the_rewritten_one(
    tmp_path,
):
    # The rewritten card carries the `0` placeholder the old scan read as a
    # bulk node, so it was listed -- and then called a covered class.
    for cards in (
        (REWRITTEN, "R2 a b unknown_model W=1 L=6"),
        ("R2 a b unknown_model W=1 L=6", REWRITTEN),
    ):
        message = _mixed_message(tmp_path, *cards)
        assert "model `unknown_model` is not covered" in message
        assert "`res_generic_m1`" not in message
        assert "sky130_fd_pr__res_generic_m1" not in message
        assert "`unknown_model`, " not in message
        # the covered classes it lists are still the deck's
        assert "res_generic_m1, res_generic_m2" in message


def test_mixed_reference_blames_the_unsupported_inductor_not_the_resistor(tmp_path):
    message = _mixed_message(tmp_path, REWRITTEN, "L2 a b myind")
    assert "its model is not covered" in message
    assert "`res_generic_m1`" not in message
    assert "sky130_fd_pr__res_generic_m1" not in message
    assert "res_generic_m1, res_generic_m2" not in message


def test_mixed_reference_blames_the_unsupported_capacitor_not_the_resistor(tmp_path):
    message = _mixed_message(tmp_path, REWRITTEN, "C2 a b unknown_cap W=1u L=5u")
    assert "model `unknown_cap` is not covered" in message
    assert "`res_generic_m1`" not in message
    assert "sky130_fd_pr__res_generic_m1" not in message
    assert "sky130_fd_pr__cap_mim_m3_1" in message
