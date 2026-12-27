"""The netlist scan behind the option-exclusion check (issue #10314).

`klt sim` reads what the resolved PDK variant builds from the variant's own
LVS runner bindings and option-controlled extraction declarations (that read
is `klayout_tools.pdk_option_devices`, tested in
`tests/test_pdk_option_devices.py`), then scans the request's netlist for the
models it instantiates. This module covers that scan -- which card positions
name a model, and which text never does -- and the `model_option_excluded`
record it produces. The sweep itself is `tests/test_sim_pdk_option_check.py`;
the netlist-only entry point is `tests/test_sim_check_models_cli.py`.
"""

from __future__ import annotations

from helpers.pdk_option_fixtures import VARIANT
from helpers.pdk_option_sim_fixtures import (
    MIM_DECK,
    ONE_K,
    RES_DECK,
    RUNNER,
    TWO_K,
    store,
    write_body,
)
from klayout_tools.sim_pdk_option_check import (
    MODEL_OPTION_EXCLUDED_CODE,
    exclusion_diagnostics,
)
from klayout_tools.sim_pdk_option_netlist import instance_models

_CODE = MODEL_OPTION_EXCLUDED_CODE

# --------------------------------------------------------------------------- #
# The netlist scan: instance cards and their model position
# --------------------------------------------------------------------------- #


def test_instance_models_reads_subcircuit_and_primitive_model_positions():
    text = "\n".join(
        [
            "XR1 a b c ppolyf_u_2k_6p0 r_length=10u r_width=2u",
            "XDUT vdd out in pfet_03v3 W = 1 L=0.15",
            "M1 d g s b nfet_03v3 w=1 l=0.15",
            "D1 a c diode_model",
            "Q1 c b e bjt_model",
            "R1 a b ppolyf_u_1k 1k",
            "V1 in 0 1",
            "R2 in out 1k",
            "C1 out 0 1p",
        ]
    )

    assert instance_models(text) == [
        ("XR1", "ppolyf_u_2k_6p0"),
        ("XDUT", "pfet_03v3"),
        ("M1", "nfet_03v3"),
        ("D1", "diode_model"),
        ("Q1", "bjt_model"),
        ("R1", "ppolyf_u_1k"),
    ]


def test_instance_models_joins_continuations_and_strips_inline_comments():
    text = (
        "* a full-line comment naming ppolyf_u_2k_6p0\n"
        "XR1 a b c ppolyf_u_2k_6p0 ; trailing comment\n"
        "X2 a b c ppolyf_u_2k_6p0 $ another comment\n"
        "X3 a b c\n"
        "+ ppolyf_u_1k_6p0\n"
        "+ r_length=10u\n"
        "X4 a b c ppolyf_u_2k_6p0 w='1u \n"
        "+ 2u'\n"
    )

    assert instance_models(text) == [
        ("XR1", "ppolyf_u_2k_6p0"),
        ("X2", "ppolyf_u_2k_6p0"),
        ("X3", "ppolyf_u_1k_6p0"),
        ("X4", "ppolyf_u_2k_6p0"),
    ]


def test_instance_models_handles_parameters_around_the_model_name():
    text = "\n".join(
        [
            "X2 a b c ppolyf_u_2k_6p0 params: w=1 l=2",
            "X3 a b c ppolyf_u_2k_6p0 l = 1u w = {2 * 1u}",
        ]
    )

    assert instance_models(text) == [
        ("X2", "ppolyf_u_2k_6p0"),
        ("X3", "ppolyf_u_2k_6p0"),
    ]


def test_instance_models_skips_declarations_control_cards_and_control_blocks():
    text = "\n".join(
        [
            ".subckt ppolyf_u_2k_6p0 1 2 3",
            ".model ppolyf_u_2k_6p0 r",
            ".param model=ppolyf_u_2k_6p0",
            ".control",
            "echo ppolyf_u_2k_6p0",
            ".endc",
            ".include ppolyf_u_2k_6p0.spice",
        ]
    )

    assert instance_models(text) == []


def test_instance_models_reads_cards_inside_a_subcircuit_definition():
    text = "\n".join(
        [
            ".subckt divider in out",
            "XR1 in mid 0 ppolyf_u_2k_6p0 r_length=10u",
            "XR2 mid out 0 ppolyf_u_1k_6p0 r_length=10u",
            ".ends divider",
            "X1 vin vout 0 divider",
        ]
    )

    assert instance_models(text) == [
        ("XR1", "ppolyf_u_2k_6p0"),
        ("XR2", "ppolyf_u_1k_6p0"),
        ("X1", "divider"),
    ]


def test_instance_models_judges_only_the_model_position_never_a_node():
    """A node named like an excluded model is not an instantiation, and a
    bare passive's value token is not read as a model."""
    text = "\n".join(
        [
            "X1 ppolyf_u_2k_6p0 0 0 divider",
            "M1 ppolyf_u_2k_6p0 g s b nfet_03v3",
            "R1 ppolyf_u_2k_6p0 0 1k",
        ]
    )

    assert instance_models(text) == [("X1", "divider"), ("M1", "nfet_03v3")]


# --------------------------------------------------------------------------- #
# The diagnostic
# --------------------------------------------------------------------------- #


def test_exclusion_diagnostic_names_variant_model_option_values_and_evidence(
    tmp_path, monkeypatch
):
    info = store(tmp_path, monkeypatch)
    path = write_body(tmp_path, TWO_K + "X2 in 0 0 PPOLYF_U_2K_6P0\n")

    (warning,) = exclusion_diagnostics(path, info)

    assert warning["severity"] == "warning"
    assert warning["code"] == _CODE
    assert warning["variant"] == VARIANT
    assert warning["model"] == "ppolyf_u_2k_6p0"
    assert warning["instances"] == ["Xr", "X2"]
    assert warning["option"] == "poly_res"
    assert warning["selected"] == "1k"
    assert warning["required"] == ["2k"]
    assert warning["evidence"] == [RUNNER, RES_DECK]
    assert warning["source"] == "pdk_lvs_runset"
    message = warning["message"]
    assert "ppolyf_u_2k_6p0" in message
    assert "gf180mcuD" in message
    assert "poly_res=1k" in message and "poly_res=2k" in message
    assert RUNNER in message and RES_DECK in message
    assert "Xr" in message and "X2" in message


def test_one_diagnostic_per_excluded_model_in_netlist_order(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)
    body = (
        "XC1 a b cap_mim_1f0fF c_length=10u c_width=10u\n"
        "XR1 in 0 0 ppolyf_u_2k_6p0 r_length=10u\n"
        "XC2 a b cap_mim_2f0fF c_length=10u c_width=10u\n"
    )
    path = write_body(tmp_path, body)

    warnings = exclusion_diagnostics(path, info)

    assert [(w["model"], w["option"], w["required"]) for w in warnings] == [
        ("cap_mim_1f0fF", "mim_cap", ["1"]),
        ("ppolyf_u_2k_6p0", "poly_res", ["2k"]),
    ]
    assert warnings[0]["evidence"] == [RUNNER, MIM_DECK]


def test_the_selected_options_own_model_is_never_warned(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)

    assert exclusion_diagnostics(write_body(tmp_path, ONE_K), info) == []


def test_a_model_under_a_comment_or_declaration_only_is_never_warned(
    tmp_path, monkeypatch
):
    """Negative control: the excluded name occurs only where nothing is
    instantiated."""
    info = store(tmp_path, monkeypatch)
    body = (
        "* Xr in 0 0 ppolyf_u_2k_6p0 r_length=10u\n"
        ".subckt ppolyf_u_2k_6p0 1 2 3\n"
        ".ends ppolyf_u_2k_6p0\n"
        "R1 in 0 1k $ was ppolyf_u_2k_6p0\n"
        "Xkeep in 0 0 ppolyf_u_1k_6p0\n"
    )

    assert exclusion_diagnostics(write_body(tmp_path, body), info) == []


def test_an_unmatched_model_name_is_presumed_nothing(tmp_path, monkeypatch):
    """A model the deck never declares (the SPICE library's own MiM wrapper
    spelling) is not presumed excluded."""
    info = store(tmp_path, monkeypatch)
    body = "XC1 a b cap_mim_1f0_m2m3_noshield c_length=10u\n"

    assert exclusion_diagnostics(write_body(tmp_path, body), info) == []


def test_an_unknown_capability_emits_nothing(tmp_path, monkeypatch):
    """No readable runset means no claim either way -- and never a claim of
    compatibility."""
    info = store(tmp_path, monkeypatch, runner=None, deck=None, rule_decks=None)

    assert exclusion_diagnostics(write_body(tmp_path, TWO_K), info) == []
    assert exclusion_diagnostics(write_body(tmp_path, TWO_K), None) == []


def test_an_unreadable_netlist_emits_nothing(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)
    (tmp_path / "body.spice").write_bytes(b"\xff\xfe\x00X\x00r\x00")

    assert exclusion_diagnostics(str(tmp_path / "body.spice"), info) == []


def test_the_evidence_names_the_deck_default_when_no_runner_selects(
    tmp_path, monkeypatch
):
    info = store(tmp_path, monkeypatch, runner=None)

    (warning,) = exclusion_diagnostics(write_body(tmp_path, TWO_K), info)

    assert warning["evidence"] == [
        "libs.tech/klayout/tech/lvs/gf180mcu.lvs",
        RES_DECK,
    ]
    assert "gf180mcu.lvs" in warning["message"]
