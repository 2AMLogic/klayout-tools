"""The ``if``/``unless``-gated half of the option reader (#10341).

gf180mcu gates ``rm2``..``rm5`` on ``METAL_LEVEL`` rather than switching them
by a ``case``; the ``case`` shapes are ``test_pdk_option_devices.py``. The
fixtures are ``helpers.pdk_option_fixtures``.
"""

from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.pdk_option_fixtures import (
    GATED_METAL_RESISTORS,
    MIMCAP_EXTRACTION,
    RES_EXTRACTION,
    deck_with,
    runner_with,
)
from klayout_tools import pdk
from klayout_tools.pdk_option_devices import option_device_families
from test_pdk_option_devices import (
    _HOST_PREFIXES,
    _HOST_SHARED_ROOTS,
    _HOST_STORES,
    _option,
    _resolve,
    _warnings_for,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_RES_DECK = "libs.tech/klayout/tech/lvs/rule_decks/res_extraction.lvs"

#: The stacks the installed ``layers_definitions.lvs`` lists for ``METAL_LEVEL``
#: while naming no device: the values a gate's "every other stack" ranges over.
_STACKS = (
    "case METAL_LEVEL\n"
    "when '2LM'\n"
    "  top = met2\n"
    "when '3LM'\n"
    "  top = met3\n"
    "when '4LM'\n"
    "  top = met4\n"
    "when '5LM'\n"
    "  top = met5\n"
    "else\n"
    "  top = nil\n"
    "end\n\n"
)


def _gated(tmp_path, res_deck: str, **kwargs):
    """The fixture install whose resistor deck is ``res_deck``."""
    return _resolve(
        tmp_path,
        rule_decks={
            "res_extraction.lvs": res_deck,
            "mimcap_extraction.lvs": MIMCAP_EXTRACTION,
        },
        **kwargs,
    )


def test_an_unless_gated_family_excludes_what_the_selected_metal_level_does_not_build(
    tmp_path,
):
    """gf180mcuA's shape: ``rm2``..``rm5`` are gated on ``METAL_LEVEL``, not
    switched by a ``case``, so a 3LM variant is shown to build neither ``rm3``
    nor ``rm4`` (#10341)."""
    info = _gated(
        tmp_path,
        RES_EXTRACTION + GATED_METAL_RESISTORS,
        runner=runner_with(metal_level="3LM"),
    )

    families = option_device_families(info)
    metal = _option(families, "metal_level")
    assert (metal["selected"], metal["selected_from"]) == ("3LM", "runner")
    assert metal["constant"] == "METAL_LEVEL"
    assert (metal["status"], metal["reason"]) == ("known", None)
    assert metal["values"] == {}
    assert metal["excluded"] == {
        "rm3": ["4LM", "5LM", "6LM"],
        "rm4": ["5LM", "6LM"],
        "rm5": ["6LM"],
    }
    assert metal["undecided"] == []
    assert metal["rule_decks"] == [_RES_DECK]

    metal_warning, poly_warning = _warnings_for(families, "rm4", "ppolyf_u_2k_6p0")
    assert metal_warning["model"] == "rm4"
    assert metal_warning["option"] == "metal_level"
    assert metal_warning["selected"] == "3LM"
    assert metal_warning["required"] == ["5LM", "6LM"]
    # `rm2` is built at 3LM, `rm1` unconditionally, the poly resistors by their
    # own option: none of them is the metal level's to exclude.
    assert _warnings_for(families, "rm1", "rm2") == []
    assert poly_warning["model"] == "ppolyf_u_2k_6p0"
    assert poly_warning["option"] == "poly_res"


@pytest.mark.parametrize(
    "level, excluded",
    [
        ("4LM", {"rm4": ["5LM", "6LM"], "rm5": ["6LM"]}),
        ("5LM", {"rm5": ["6LM"]}),
    ],
)
def test_an_unless_gated_family_excludes_nothing_the_selected_metal_level_builds(
    tmp_path, level, excluded
):
    """gf180mcuB builds ``rm3`` and gf180mcuC/D build ``rm3`` and ``rm4``: no
    warning for a model the variant has."""
    info = _gated(
        tmp_path,
        RES_EXTRACTION + GATED_METAL_RESISTORS,
        runner=runner_with(metal_level=level),
    )

    families = option_device_families(info)
    assert _option(families, "metal_level")["excluded"] == excluded
    assert _warnings_for(families, "rm3", "rm1") == []


def test_a_gate_that_declares_no_device_is_no_family(tmp_path):
    """The installed ``res_derivations.lvs`` gates its layer derivations the
    same way; with no ``extract_devices`` inside, that says nothing about models."""
    derivations = "\n".join(
        line
        for line in GATED_METAL_RESISTORS.splitlines()
        if "extract_devices" not in line
    )

    families = option_device_families(
        _gated(tmp_path, RES_EXTRACTION + "\n" + derivations)
    )

    assert [entry["option"] for entry in families["options"]] == ["mim_cap", "poly_res"]


def test_an_if_gate_and_its_else_branch_are_read_together(tmp_path):
    """``if`` names the values that build its body and its ``else`` the rest,
    over the stacks the deck lists in a ``case`` that names no device."""
    gate = (
        "if METAL_LEVEL == '5LM'\n"
        "  extract_devices(resistor('rm_top', 0.09, NResistor), { 'R' => r })\n"
        "else\n"
        "  extract_devices(resistor('rm_low', 0.09, NResistor), { 'R' => r })\n"
        "end\n"
    )
    deck = _STACKS + RES_EXTRACTION + gate
    high = _gated(tmp_path / "high", deck)
    low = _gated(tmp_path / "low", deck, runner=runner_with(metal_level="3LM"))

    assert _option(option_device_families(high), "metal_level")["excluded"] == {
        "rm_low": ["2LM", "3LM", "4LM", "6LM"]
    }
    assert _option(option_device_families(low), "metal_level")["excluded"] == {
        "rm_top": ["5LM"]
    }


def test_an_elsif_leaves_the_option_unknown(tmp_path):
    """sky130A's fuse extraction shape: an ``elsif`` condition is not read, so
    nothing is presumed about which value builds which model."""
    chain = (
        "if METAL_LEVEL == '5LM'\n"
        "  extract_devices(resistor('fuse_a', 1, NResistor), { 'R' => r })\n"
        "elsif METAL_LEVEL == '4LM'\n"
        "  extract_devices(resistor('fuse_b', 1, NResistor), { 'R' => r })\n"
        "else\n"
        "  extract_devices(resistor('fuse_c', 1, NResistor), { 'R' => r })\n"
        "end\n"
    )
    metal = _option(
        option_device_families(_gated(tmp_path, RES_EXTRACTION + chain)), "metal_level"
    )

    assert (metal["status"], metal["reason"]) == (
        "unknown",
        "branch_values_not_literal",
    )
    assert metal["excluded"] == {}
    assert metal["undecided"] == ["fuse_a", "fuse_b", "fuse_c"]


@pytest.mark.parametrize(
    "condition",
    [
        "METAL_LEVEL == '5LM' && CONSIDER_DN_DW_FEATURES",
        "METAL_LEVEL != '5LM' || METAL_LEVEL != '4LM'",
        "METAL_LEVEL == '5LM' || METAL_LEVEL != '4LM'",
        "METAL_LEVEL == '5LM' || METAL_LEVEL == '4LM' && POLY_RES == '1k'",
        "METAL_LEVEL == \"#{stack}\" || METAL_LEVEL == '4LM'",
        "METAL_LEVEL.start_with?('5')",
        "defined?(METAL_LEVEL)",
        "METAL_LEVEL == '5LM' || POLY_RES == '1k'",
    ],
)
def test_a_condition_on_an_option_that_is_not_read_leaves_it_unknown(
    tmp_path, condition
):
    """A gate on a bound option whose shape is not read may run under any
    value: the option is unknown and its models unjudged, never excluded."""
    gate = (
        f"if {condition}\n"
        "  extract_devices(resistor('rm_gated', 0.09, NResistor), { 'R' => r })\n"
        "end\n"
    )
    info = _gated(tmp_path, RES_EXTRACTION + gate)
    families = option_device_families(info)
    metal = _option(families, "metal_level")

    assert (metal["status"], metal["reason"]) == (
        "unknown",
        "branch_values_not_literal",
    )
    assert metal["excluded"] == {}
    assert metal["undecided"] == ["rm_gated"]
    assert _warnings_for(families, "rm_gated") == []


def test_an_unread_gate_naming_two_options_leaves_both_unknown(tmp_path):
    """What the block declares may depend on either option, so neither is
    read for the selection, every model of either is unjudged and none is
    excluded."""
    gate = (
        "if POLY_RES == '5LM' && METAL_LEVEL == '4LM'\n"
        "  extract_devices(resistor('rm_both', 0.09, NResistor), { 'R' => r })\n"
        "end\n"
    )
    info = _gated(tmp_path, RES_EXTRACTION + GATED_METAL_RESISTORS + gate)
    families = option_device_families(info)

    # The gate's model is each option's it names; every model of either is
    # then unjudged and none excluded.
    poly, metal = (_option(families, name) for name in ("poly_res", "metal_level"))
    for option in (poly, metal):
        assert (option["status"], option["reason"]) == (
            "unknown",
            "branch_values_not_literal",
        )
        assert option["excluded"] == {}
    assert {"ppolyf_u_2k_6p0", "rm_both"} <= set(poly["undecided"])
    assert {"rm2", "rm3", "rm4", "rm5", "rm_both"} <= set(metal["undecided"])
    assert _warnings_for(families, "rm_both") == []


@pytest.mark.parametrize(
    "condition",
    [
        "POLY_RES == '1k' && METAL_LEVEL == '4LM'",
        "METAL_LEVEL == '4LM' && POLY_RES == '1k'",
    ],
)
def test_an_option_only_an_unread_two_option_gate_names_is_disclosed(
    tmp_path, condition
):
    """``metal_level`` has no other branch here, so the gate is all that shows
    the deck depends on it: it is reported ``unknown`` whichever side of the
    condition names it, not left out of the options."""
    gate = (
        f"if {condition}\n"
        "  extract_devices(resistor('rm_both', 0.09, NResistor), { 'R' => r })\n"
        "else\n"
        "  extract_devices(resistor('rm_neither', 0.09, NResistor), { 'R' => r })\n"
        "end\n"
    )
    info = _gated(tmp_path, RES_EXTRACTION + gate)
    families = option_device_families(info)

    for name in ("poly_res", "metal_level"):
        option = _option(families, name)
        assert (option["status"], option["reason"]) == (
            "unknown",
            "branch_values_not_literal",
        )
        assert option["excluded"] == {}
        assert {"rm_both", "rm_neither"} <= set(option["undecided"])
        assert option["rule_decks"] == [_RES_DECK]
    assert _warnings_for(families, "rm_both", "rm_neither") == []


def test_a_gate_on_a_name_bound_to_no_option_is_no_family(tmp_path):
    """``CONSIDER_DN_DW_FEATURES`` is bound by a function call, not to a
    ``-rd`` switch, so what it gates is not an option's to exclude (the
    installed ``nplus_u_dw``)."""
    deck = (
        deck_with()
        + "CONSIDER_DN_DW_FEATURES = bool_check?($consider_dn_dw_features)\n"
    )
    gate = (
        "if CONSIDER_DN_DW_FEATURES\n"
        "  extract_devices(resistor('nplus_u_dw', 60, NResistor), { 'R' => r })\n"
        "else\n"
        "  extract_devices(resistor('nplus_u', 60, NResistor), { 'R' => r })\n"
        "end\n"
    )
    info = _gated(tmp_path, RES_EXTRACTION + gate, deck=deck)

    families = option_device_families(info)
    assert [entry["option"] for entry in families["options"]] == ["mim_cap", "poly_res"]
    assert _warnings_for(families, "nplus_u_dw", "nplus_u") == []


def test_a_gate_inside_a_case_arm_keeps_its_models_undecided(tmp_path):
    """Inside a ``when`` the gate is that arm's code, as any other ``if``:
    the model may or may not run with the arm."""
    deck = RES_EXTRACTION.replace(
        "when '1k'\n",
        "when '1k'\n"
        "  unless METAL_LEVEL == '2LM'\n"
        "    extract_devices(resistor('rm_in_arm', 0.09, NResistor), { 'R' => r })\n"
        "  end\n",
    )

    info = _gated(tmp_path, deck)
    families = option_device_families(info)
    poly = _option(families, "poly_res")

    assert poly["excluded"]["ppolyf_u_2k_6p0"] == ["2k"]
    assert "rm_in_arm" in poly["undecided"]
    assert _warnings_for(families, "rm_in_arm") == []


def test_a_selection_a_gate_only_option_does_not_list_is_unknown(tmp_path):
    """Runner and deck disagree on what the option can be: no gate is read
    for a value the deck never names."""
    info = _gated(
        tmp_path,
        RES_EXTRACTION + GATED_METAL_RESISTORS,
        runner=runner_with(metal_level="7LM"),
    )

    metal = _option(option_device_families(info), "metal_level")
    assert (metal["status"], metal["reason"]) == ("unknown", "selection_not_in_deck")
    assert metal["excluded"] == {}


def test_a_gate_condition_wrapped_across_lines_is_read(tmp_path):
    wrapped = GATED_METAL_RESISTORS.replace(
        "unless METAL_LEVEL == '4LM' || METAL_LEVEL == '3LM' || METAL_LEVEL == '2LM'",
        "unless METAL_LEVEL == '4LM' ||\n"
        "           METAL_LEVEL == '3LM' ||\n"
        "           METAL_LEVEL == '2LM'",
    )
    info = _gated(
        tmp_path, RES_EXTRACTION + wrapped, runner=runner_with(metal_level="3LM")
    )

    assert _option(option_device_families(info), "metal_level")["excluded"]["rm4"] == [
        "5LM",
        "6LM",
    ]


def test_a_gate_condition_ending_in_then_is_read(tmp_path):
    gate = (
        "unless METAL_LEVEL == '2LM' then\n"
        "  extract_devices(resistor('rm2', 0.09, NResistor), { 'R' => r })\n"
        "end\n"
    )
    info = _gated(
        tmp_path,
        _STACKS + RES_EXTRACTION + gate,
        runner=runner_with(metal_level="2LM"),
    )

    metal = _option(option_device_families(info), "metal_level")
    assert metal["status"] == "known"
    assert metal["excluded"] == {"rm2": ["3LM", "4LM", "5LM", "6LM"]}


def test_a_declaration_under_a_further_guard_inside_a_gate_is_undecided(tmp_path):
    """The gate is read; the ``if`` inside it is not, so the model is neither
    built nor excluded under a value that takes the gate -- and excluded under
    one that does not, since then nothing builds it."""
    gate = (
        "unless METAL_LEVEL == '2LM'\n"
        "  if CONSIDER_DN_DW_FEATURES\n"
        "    extract_devices(resistor('rm2_dw', 0.09, NResistor), { 'R' => r })\n"
        "  end\n"
        "end\n"
    )
    deck = _STACKS + RES_EXTRACTION + gate
    taken = _gated(tmp_path / "taken", deck)
    skipped = _gated(
        tmp_path / "skipped",
        deck,
        runner=runner_with(metal_level="2LM"),
    )

    metal = _option(option_device_families(taken), "metal_level")
    assert metal["excluded"] == {} and metal["undecided"] == ["rm2_dw"]
    assert _option(option_device_families(skipped), "metal_level")["excluded"] == {
        "rm2_dw": ["3LM", "4LM", "5LM", "6LM"]
    }


def test_a_model_declared_both_plainly_and_in_a_gate_is_never_excluded(tmp_path):
    gate = (
        "unless METAL_LEVEL == '2LM'\n"
        "  extract_devices(resistor('rm1', 0.09, NResistor), { 'R' => r })\n"
        "end\n"
    )
    info = _gated(
        tmp_path, RES_EXTRACTION + gate, runner=runner_with(metal_level="2LM")
    )

    assert _warnings_for(option_device_families(info), "rm1") == []


@pytest.mark.parametrize(
    "variant, excluded",
    [
        ("gf180mcuA", {"rm3": ["4LM", "5LM", "6LM"], "rm4": ["5LM", "6LM"]}),
        ("gf180mcuB", {"rm4": ["5LM", "6LM"]}),
    ],
)
def test_the_installed_gf180mcu_a_and_b_exclude_their_unbuilt_metal_resistors(
    monkeypatch, variant, excluded
):
    """Live pin on the issue's own probes (skipped where the variant is not
    installed): A selects ``metal_level=3LM`` and B ``4LM``, and the decks
    gate ``rm3``/``rm4`` on the stacks below them."""
    monkeypatch.setattr(pdk, "STORE_DIRS", _HOST_STORES)
    monkeypatch.setattr(pdk, "SHARED_ROOTS", _HOST_SHARED_ROOTS)
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", _HOST_PREFIXES)
    try:
        info = pdk.find_pdk(variant=variant)
    except pdk.PdkNotFoundError:
        pytest.skip(f"{variant} is not installed on this host")

    metal = _option(option_device_families(info), "metal_level")

    assert metal["status"] == "known"
    assert {model: metal["excluded"][model] for model in excluded} == excluded
    assert metal["undecided"] == []
