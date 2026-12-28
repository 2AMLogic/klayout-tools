"""The XSPICE bridge node-vector width pre-flight (issue #8279,
`src/klayout_tools/sim_xspice_bridge.py`).

Above a certain vector width ngspice does not refuse a `dac_bridge` /
`adc_bridge` card -- it corrupts its own heap, so a batch run fails minutes
later with only `engine_killed`. These tests pin the local refusal that
replaces it: the bound, the lexical scan's edge cases, the include closure
each request path walks, and the message. The end-to-end wiring into
`klt sim` (both request paths, every backend, `--dry-run` and the
`--batch-set` preflight) is covered by
`tests/test_sim_xspice_bridge_wiring.py`. No engine ever runs here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import sim_xspice_bridge as xb
from klayout_tools.sim import SimError


def _nodes(prefix: str, count: int, start: int = 0) -> str:
    return " ".join(f"{prefix}{index}" for index in range(start, start + count))


def _card(
    count: int,
    *,
    name: str = "adac",
    model: str = "d2a",
    model_kind: str | None = "dac_bridge",
    in_prefix: str = "d",
    out_prefix: str = "a",
) -> str:
    head = f".model {model} {model_kind}\n" if model_kind else ""
    return (
        f"{head}{name} [{_nodes(in_prefix, count)}] "
        f"[{_nodes(out_prefix, count)}] {model}\n"
    )


def _wide_deck(count: int = 160, **kwargs) -> str:
    return "* caller-composed deck\n" + _card(count, **kwargs)


def _write(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


def _refusal(**kwargs) -> SimError:
    with pytest.raises(SimError) as raised:
        xb._refuse(**kwargs)
    return raised.value


def _scan(text: str, label: str = "body.spice") -> list[xb.BridgeViolation]:
    return xb.scan_texts([(label, text)])


# --------------------------------------------------------------------------- #
# The bound
# --------------------------------------------------------------------------- #


def test_bound_is_the_documented_constant():
    assert xb.MAX_XSPICE_BRIDGE_WIDTH == 128
    assert xb.XSPICE_BRIDGE_WIDTH_ENGINE == "ngspice-47"
    assert xb.XSPICE_BRIDGE_WIDTH_CODE == "xspice_bridge_width_exceeded"
    assert xb.BRIDGE_MODEL_KINDS == ("dac_bridge", "adc_bridge")


@pytest.mark.parametrize("kind", ["dac_bridge", "adc_bridge"])
@pytest.mark.parametrize("count", [1, 2, 64, 128])
def test_width_at_or_under_the_bound_passes(kind, count):
    assert _scan(_card(count, model_kind=kind)) == []


@pytest.mark.parametrize("kind", ["dac_bridge", "adc_bridge"])
@pytest.mark.parametrize("count", [129, 456])
def test_width_over_the_bound_is_a_violation(kind, count):
    (violation,) = _scan(_card(count, model_kind=kind))
    assert violation.file == "body.spice"
    assert violation.card == "adac"
    assert violation.model == "d2a"
    assert violation.kind == kind
    assert violation.width == count
    assert violation.unit is None


def test_the_widest_vector_of_a_card_decides():
    text = f".model d2a dac_bridge\nadac [{_nodes('d', 8)}] [{_nodes('a', 129)}] d2a\n"
    (violation,) = _scan(text)
    assert violation.width == 129


# --------------------------------------------------------------------------- #
# Lexical edge cases: every shape below still names the one wide card
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            ".model d2a dac_bridge\n"
            f"adac [{_nodes('d', 64)}\n+ {_nodes('d', 65, 64)}] "
            f"[{_nodes('a', 129)}] d2a\n",
            id="plus-continuation",
        ),
        pytest.param(
            "* adac [commented out] x\n"
            ".model d2a dac_bridge\n"
            f"adac [{_nodes('d', 129)}] [{_nodes('a', 129)}] d2a ; inline\n",
            id="star-and-semicolon-comments",
        ),
        pytest.param(
            ".model d2a dac_bridge\n"
            f"adac [{_nodes('d', 129)}] [{_nodes('a', 129)}] d2a $ inline\n",
            id="token-dollar-comment",
        ),
        pytest.param(
            ".subckt bench vdd\n"
            f"adac [{_nodes('d', 129)}] [{_nodes('a', 129)}] d2a\n"
            ".ends bench\n"
            ".model d2a dac_bridge\n",
            id="card-inside-subckt-model-declared-after",
        ),
        pytest.param(
            ".MODEL D2A DAC_BRIDGE\n"
            f"ADAC [{_nodes('d', 129)}] [{_nodes('a', 129)}] D2A\n",
            id="case-insensitive",
        ),
        pytest.param(
            ".model d2a dac_bridge(out_low=0 out_high=1.8)\n"
            f"adac [{_nodes('d', 129)}] [{_nodes('a', 129)}] d2a\n",
            id="model-params-glued",
        ),
        pytest.param(
            ".model d2a dac_bridge (out_low=0 out_high=1.8)\n"
            f"adac [{_nodes('d', 129)}] [{_nodes('a', 129)}] d2a\n",
            id="model-params-spaced",
        ),
        pytest.param(
            f"adac [ {_nodes('d', 129)} ] [ {_nodes('a', 129)} ] d2a\n"
            ".model d2a dac_bridge\n",
            id="interior-bracket-spaces-card-before-model",
        ),
        pytest.param(
            ".model d2a dac_bridge\n"
            "adac [%v " + _nodes("d", 129) + "] [%d " + _nodes("a", 129) + "] d2a\n",
            id="port-modifiers-are-not-nodes",
        ),
        pytest.param(
            ".model d2a dac_bridge\n"
            "adac %v[" + _nodes("d", 129) + "] %d[" + _nodes("a", 129) + "] d2a\n",
            id="modifier-before-the-bracket",
        ),
    ],
)
def test_lexical_shapes_that_still_refuse(text):
    (violation,) = _scan(text)
    assert (violation.card.lower(), violation.model.lower(), violation.kind) == (
        "adac",
        "d2a",
        "dac_bridge",
    )
    assert violation.width == 129


def test_port_modifiers_do_not_count_towards_the_bound():
    text = (
        ".model d2a dac_bridge\n"
        "adac [%v " + _nodes("d", 128) + "] [%d " + _nodes("a", 128) + "] d2a\n"
    )
    assert _scan(text) == []


def test_control_block_is_ignored():
    text = (
        f".control\necho adac [{_nodes('d', 200)}] d2a\n.endc\n.model d2a dac_bridge\n"
    )
    assert _scan(text) == []


def test_a_card_without_a_bracketed_vector_is_left_alone():
    assert _scan(".model d2a dac_bridge\nadac d0 a0 d2a\n") == []


def test_non_bridge_a_cards_are_ignored():
    text = (
        ".model d2a dac_bridge\n"
        ".model lut1 d_lut(lut=[0 1])\n"
        f"a1 [{_nodes('d', 200)}] [out] lut1\n"
        f"a2 [{_nodes('d', 200)}] [out] undeclared_model\n"
    )
    assert _scan(text) == []


def test_a_non_bridge_model_whose_name_mentions_a_bridge_is_ignored():
    text = f".model dac_bridge_src nmos\na1 [in] [{_nodes('a', 200)}] dac_bridge_src\n"
    assert _scan(text) == []


def test_every_offending_card_is_reported_in_order():
    text = (
        ".model d2a dac_bridge\n"
        ".model a2d adc_bridge\n"
        f"a_first [{_nodes('d', 130)}] [out] d2a\n"
        f"a_ok [{_nodes('d', 128)}] [out] d2a\n"
        f"a_second [in] [{_nodes('a', 456)}] a2d\n"
    )
    violations = _scan(text)
    assert [(v.card, v.kind, v.width) for v in violations] == [
        ("a_first", "dac_bridge", 130),
        ("a_second", "adc_bridge", 456),
    ]


def test_sources_are_scanned_in_order_and_models_are_shared_across_them():
    violations = xb.scan_texts(
        [
            ("top.spice", f"a_top [{_nodes('d', 129)}] [out] d2a\n"),
            ("models.spice", ".model d2a dac_bridge\n"),
        ]
    )
    assert [(v.file, v.card) for v in violations] == [("top.spice", "a_top")]


def test_an_ordinary_netlist_takes_the_fast_path():
    assert _scan("V1 vdd 0 1.8\nR1 vdd out 1k\nC1 out 0 1n\n") == []
    assert xb.bridge_width("adac d0 a0 d2a") == 0


# --------------------------------------------------------------------------- #
# The refusal message
# --------------------------------------------------------------------------- #


def test_message_names_card_model_width_bound_engine_and_remedy():
    text = _card(160)
    error = _refusal(violations=_scan(text))
    assert error.code == xb.XSPICE_BRIDGE_WIDTH_CODE
    message = str(error)
    assert "body.spice" in message
    assert "'adac'" in message
    assert "dac_bridge model 'd2a'" in message
    assert "160-node vector" in message
    assert "bound of 128 nodes" in message
    assert "ngspice-47" in message
    assert "at most 128 nodes" in message
    assert "engine_killed" in message


def test_message_lists_many_offending_cards_and_names_both_kinds():
    cards = [f"a{i} [{_nodes('d', 200)}] [out] d2a" for i in range(xb._MAX_LISTED + 3)]
    text = ".model d2a dac_bridge\n.model a2d adc_bridge\n" + "\n".join(
        cards + ["a_adc [in] [" + _nodes("a", 200) + "] a2d"]
    )
    message = str(_refusal(violations=_scan(text)))
    assert message.count("\n  ") == xb._MAX_LISTED + 1
    assert "... and 4 more" in message
    assert "adc_bridge/dac_bridge cards" in message


def test_no_violation_raises_nothing():
    xb._refuse([])


# --------------------------------------------------------------------------- #
# Corner requests: validate_netlist and the include closure
# --------------------------------------------------------------------------- #


def test_netlist_at_the_bound_passes(tmp_path):
    path = _write(tmp_path / "body.spice", _card(128))
    xb.validate_netlist(path, engine="ngspice")


def test_netlist_over_the_bound_is_refused(tmp_path):
    path = _write(tmp_path / "body.spice", _card(129))
    error = _refusal(violations=xb.scan_texts(xb.netlist_closure(path)))
    assert error.code == xb.XSPICE_BRIDGE_WIDTH_CODE
    assert str(tmp_path / "body.spice") in str(error)
    with pytest.raises(SimError) as raised:
        xb.validate_netlist(path, engine="ngspice")
    assert raised.value.code == xb.XSPICE_BRIDGE_WIDTH_CODE


@pytest.mark.parametrize("engine", ["xyce", "XYCE", "spectre"])
def test_non_ngspice_engines_skip_the_check(tmp_path, engine):
    path = _write(tmp_path / "body.spice", _card(456))
    xb.validate_netlist(path, engine=engine)


@pytest.mark.parametrize(
    "directive",
    [
        ".include bridges.spice",
        ".inc bridges.spice",
        '.INC "./bridges.spice"',
        ".include bridges.spice ; a comment",
        ".lib bridges.lib tt",
    ],
)
def test_model_in_an_included_file_is_found(tmp_path, directive):
    if directive.startswith(".lib"):
        _write(tmp_path / "bridges.lib", ".lib tt\n.model d2a dac_bridge\n.endl tt\n")
    else:
        _write(tmp_path / "bridges.spice", ".model d2a dac_bridge\n")
    card = f"adac [{_nodes('d', 150)}] [out] d2a\n"
    path = _write(tmp_path / "body.spice", f"{directive}\n{card}")
    with pytest.raises(SimError) as raised:
        xb.validate_netlist(path, engine="ngspice")
    assert raised.value.code == xb.XSPICE_BRIDGE_WIDTH_CODE
    assert "'adac'" in str(raised.value)


def test_card_in_an_included_file_is_found(tmp_path):
    _write(
        tmp_path / "bench.spice",
        f".subckt bench\nadac [{_nodes('d', 150)}] [out] d2a\n.ends\n",
    )
    path = _write(
        tmp_path / "body.spice", ".model d2a dac_bridge\n.include bench.spice\n"
    )
    with pytest.raises(SimError) as raised:
        xb.validate_netlist(path, engine="ngspice")
    assert raised.value.code == xb.XSPICE_BRIDGE_WIDTH_CODE
    assert "bench.spice" in str(raised.value)


def test_include_targets_are_followed_relative_to_their_own_file(tmp_path):
    (tmp_path / "lib").mkdir()
    _write(tmp_path / "lib" / "bridges.spice", ".model d2a dac_bridge\n")
    _write(tmp_path / "top.spice", ".include lib/bridges.spice\n")
    path = _write(
        tmp_path / "body.spice",
        ".include top.spice\nadac [in] [" + _nodes("a", 150) + "] d2a\n",
    )
    with pytest.raises(SimError, match="'adac'"):
        xb.validate_netlist(path, engine="ngspice")


def test_unresolvable_includes_are_skipped_without_a_false_error(tmp_path):
    text = (
        ".include does_not_exist.spice\n"
        ".include $PDK_ROOT/sky130A/models.spice\n"
        ".lib $SKY130/models.spice tt\n"
        ".lib tt\n"
        "* .include commented_out.spice\n"
        "V1 vdd 0 1.8\n"
    )
    path = _write(tmp_path / "body.spice", text)
    xb.validate_netlist(path, engine="ngspice")
    assert [label for label, _ in xb.netlist_closure(path)] == [path]


def test_an_unreadable_closure_does_not_hide_a_top_level_violation(tmp_path):
    path = _write(
        tmp_path / "body.spice",
        ".include missing.spice\n"
        ".model d2a dac_bridge\n"
        f"adac [{_nodes('d', 456)}] [out] d2a\n",
    )
    with pytest.raises(SimError) as raised:
        xb.validate_netlist(path, engine="ngspice")
    assert "456-node vector" in str(raised.value)


def test_closure_files_are_read_once(tmp_path):
    _write(tmp_path / "bridges.spice", ".model d2a dac_bridge\n")
    path = _write(
        tmp_path / "body.spice",
        ".include bridges.spice\n.inc bridges.spice\n.include ./bridges.spice\n",
    )
    assert len(xb.netlist_closure(path)) == 2


# --------------------------------------------------------------------------- #
# Deck-list requests: validate_deck_units
# --------------------------------------------------------------------------- #


def _unit(tmp_path: Path, deck: str, *, unit_id="tt_27c", includes=None) -> dict:
    deck_path = _write(tmp_path / f"{unit_id}.spice", deck)
    unit = {"id": unit_id, "deck": {"staged": deck_path, "name": f"{unit_id}.spice"}}
    unit["includes"] = [
        {"staged": _write(tmp_path / name, text), "name": name}
        for name, text in (includes or {}).items()
    ]
    return unit


def test_deck_unit_at_the_bound_passes(tmp_path):
    xb.validate_deck_units([_unit(tmp_path, _wide_deck(128))])


def test_deck_unit_over_the_bound_is_refused_naming_the_unit(tmp_path):
    with pytest.raises(SimError) as raised:
        xb.validate_deck_units([_unit(tmp_path, _wide_deck(160))])
    error = raised.value
    assert error.code == xb.XSPICE_BRIDGE_WIDTH_CODE
    assert "deck unit 'tt_27c', tt_27c.spice" in str(error)


def test_deck_units_validate_directly(tmp_path):
    with pytest.raises(SimError) as raised:
        xb.validate_deck_units([_unit(tmp_path, _wide_deck(129))])
    assert raised.value.code == xb.XSPICE_BRIDGE_WIDTH_CODE


def test_only_the_offending_unit_is_named(tmp_path):
    units = [
        _unit(tmp_path, _wide_deck(64), unit_id="ok_unit"),
        _unit(tmp_path, _wide_deck(456), unit_id="bad_unit"),
    ]
    with pytest.raises(SimError) as raised:
        xb.validate_deck_units(units)
    message = str(raised.value)
    assert "deck unit 'bad_unit', bad_unit.spice: A-card 'adac'" in message
    assert "ok_unit" not in message


def test_a_staged_include_is_scanned_under_its_unit_name(tmp_path):
    unit = _unit(
        tmp_path,
        ".include models/bridges.spice\nadac [" + _nodes("d", 150) + "] [out] d2a\n",
        includes={"models/bridges.spice": ".model d2a dac_bridge\n"},
    )
    message = r"deck unit 'tt_27c', tt_27c\.spice: A-card 'adac'"
    with pytest.raises(SimError, match=message):
        xb.validate_deck_units([unit])
    unit = _unit(
        tmp_path,
        ".model d2a dac_bridge\n.include models/bench.spice\n",
        includes={"models/bench.spice": "adac [" + _nodes("d", 150) + "] [out] d2a\n"},
    )
    with pytest.raises(SimError, match="models/bench.spice: A-card"):
        xb.validate_deck_units([unit])


def test_osdi_binaries_are_skipped(tmp_path):
    (tmp_path / "models").mkdir()
    binary = tmp_path / "models" / "diode.osdi"
    binary.write_bytes(bytes(range(256)) * 64)
    unit = _unit(tmp_path, ".include models/bridges.spice\n")
    unit["includes"].append({"staged": str(binary), "name": "models/diode.osdi"})
    xb.validate_deck_units([unit])
    assert [label for label, _ in xb.deck_unit_closure(unit)] == ["tt_27c.spice"]
