"""``klt pex``'s ``device_delta`` disclosure (issue #9409): the parameter
*value* comparison between the reference (schematic) and extracted netlists.

``model_mismatch`` compares device model names and instance counts, and
``instance_params_not_carried`` compares parameter names. Two cards of one
model and count whose parameters disagree under the compact model -- drawn
geometry and a schematic card following different conventions, each
well-formed on its own -- therefore read as a match with
``model_mismatch: null``. This field compares, per leaf model both netlists
instantiate, the multiset of each shared parameter's values.

The ``--device-equivalence`` hook is covered in
``tests/test_pex_device_delta_equivalence.py``, the ``klt pex`` modes and
the CLI in ``tests/test_pex_device_delta_modes.py``.
"""

from __future__ import annotations

import pytest

from klayout_tools.pex_device_delta import _device_delta

NFET = "sky130_fd_pr__nfet_01v8"
PFET = "sky130_fd_pr__pfet_01v8"

#: The two bound-MOS cards `klt extract --deck sky130 --pdk` writes for
#: `test_extract._make_inverter_layout` (pinned from a real run).
NFET_CARD = f"X$1 Y A VGND vsubs {NFET} L=0.4 W={{w}} AS=0.8 AD=0.8 PS=3.6 PD=3.6\n"
PFET_CARD = f"X$2 Y$1 A VPWR VPB {PFET} L=0.4 W=1 AS=0.8 AD=0.8 PS=3.6 PD=3.6\n"


def _compare(tmp_path, reference: str, extracted: str, top="TOP", **kwargs):
    reference_path = tmp_path / "reference.spice"
    reference_path.write_text(reference)
    extracted_path = tmp_path / "extracted.spice"
    extracted_path.write_text(extracted)
    return _device_delta(
        reference_netlist=str(reference_path),
        extracted_netlist=str(extracted_path),
        extracted_top=top,
        **kwargs,
    )


def _entry(parameter, reference, extracted, status, model=NFET):
    return {
        "model": model,
        "parameter": parameter,
        "reference": reference,
        "extracted": extracted,
        "status": status,
    }


# --------------------------------------------------------------------------- #
# Unit: the value comparison
# --------------------------------------------------------------------------- #


def test_a_shared_parameter_whose_values_differ_is_reported_with_both_value_sets(
    tmp_path,
):
    """The motivating case: the same models the same number of times on both
    sides (`model_mismatch: null`) and every parameter name carried, yet one
    value is not what the schematic says. The PFET, unchanged, is omitted."""
    reference = NFET_CARD.format(w=1) + PFET_CARD
    extracted = NFET_CARD.format(w=1.5) + PFET_CARD

    assert _compare(tmp_path, reference, extracted) == [
        _entry("w", ["1"], ["1.5"], "differs")
    ]


def test_identical_netlists_yield_an_empty_list(tmp_path):
    reference = "M1 d g s b nfet L=0.15 W=1 NRD=1\nD1 a c dmod jp=1 area=2\n"

    assert _compare(tmp_path, reference, reference) == []


def test_equal_values_spelled_differently_agree(tmp_path):
    """SPICE suffixes and case are notation, not value: `0.15u` is `150n`
    and `1e-6` is `1u`, while `1meg` is a billion times `1m`."""
    reference = f"XM1 d g s b {NFET} L=0.15u W=1e-6 NF=2.0 m=1k\n"

    assert (
        _compare(tmp_path, reference, f"XM1 d g s b {NFET} l=150n w=1u nf=2 M=1000\n")
        == []
    )
    assert _compare(
        tmp_path, reference, f"XM1 d g s b {NFET} l=150n w=1meg nf=2 m=1000\n"
    ) == [_entry("w", ["1e-6"], ["1meg"], "differs")]


def test_values_compare_as_a_multiset_not_per_instance(tmp_path):
    """Devices have no name correspondence across the legs: the same values
    in another card order agree, and a repeated one is a difference."""
    reference = "M1 d g s b nfet w=1 l=0.15\nM2 d g s b nfet w=2 l=0.15\n"

    assert (
        _compare(
            tmp_path,
            reference,
            "M1 d g s b nfet w=2 l=0.15\nM2 d g s b nfet w=1 l=0.15\n",
        )
        == []
    )
    assert _compare(
        tmp_path,
        reference,
        "M1 d g s b nfet w=1 l=0.15\nM2 d g s b nfet w=1 l=0.15\n",
    ) == [_entry("w", ["1", "2"], ["1", "1"], "differs", model="nfet")]


def test_each_side_is_listed_as_written_in_numeric_order(tmp_path):
    """`10` sorts after `2`, as a number rather than as text."""
    reference = "".join(
        f"M{n} d g s b nfet w={w} l=0.15\n" for n, w in enumerate((10, 2, 1))
    )
    extracted = "".join(
        f"M{n} d g s b nfet w={w} l=0.15\n" for n, w in enumerate((10, 2, 1.5))
    )

    (entry,) = _compare(tmp_path, reference, extracted)
    assert entry["reference"] == ["1", "2", "10"]
    assert entry["extracted"] == ["1.5", "2", "10"]


def test_a_count_difference_lists_every_shared_parameter(tmp_path):
    """`model_mismatch` names the count (`count_only`); each value multiset
    differs with it, which is what this field then says."""
    reference = "M1 d g s b nfet w=1 l=0.15\nM2 d g s b nfet w=1 l=0.15\n"

    assert _compare(tmp_path, reference, "M1 d g s b nfet w=1 l=0.15\n") == [
        _entry("l", ["0.15", "0.15"], ["0.15"], "differs", model="nfet"),
        _entry("w", ["1", "1"], ["1"], "differs", model="nfet"),
    ]


@pytest.mark.parametrize(
    "value", ["{2*w}", "'int(nf/2)'", "(1 + 2)", "(1)*2", "w", "temp"]
)
def test_a_value_that_is_not_a_plain_number_is_unevaluated_never_guessed(
    tmp_path, value
):
    """A `.param` reference, a function call, a product: reported as written,
    with no value guessed for it."""
    reference = f"XM1 d g s b {NFET} W=1 L={value} NF=1\n"
    extracted = f"XM1 d g s b {NFET} W=1 L=0.15 NF=1\n"

    assert _compare(tmp_path, reference, extracted) == [
        _entry("l", [value], ["0.15"], "unevaluated")
    ]


@pytest.mark.parametrize("value", ["{0.15u}", "'0.15u'", "(0.15u)", "((0.15u))"])
def test_a_number_in_braces_quotes_or_parentheses_is_still_a_number(tmp_path, value):
    reference = f"XM1 d g s b {NFET} W=1 L={value} NF=1\n"
    extracted = f"XM1 d g s b {NFET} W=1 L=0.15u NF=1\n"

    assert _compare(tmp_path, reference, extracted) == []


def test_an_unevaluable_value_outranks_a_partial_comparison(tmp_path):
    """One side's value cannot be read, so no verdict is given for the
    parameter, even where the other values visibly differ (the readable
    value is still listed, ahead of the unreadable one)."""
    reference = f"XM1 d g s b {NFET} W={{2*wf}} L=0.15\nXM2 d g s b {NFET} W=3 L=0.15\n"
    extracted = f"XM1 d g s b {NFET} W=1 L=0.15\nXM2 d g s b {NFET} W=1 L=0.15\n"

    assert _compare(tmp_path, reference, extracted) == [
        _entry("w", ["3", "{2*wf}"], ["1", "1"], "unevaluated")
    ]


def test_parameters_and_models_only_one_side_has_are_not_reported(tmp_path):
    """A one-sided parameter is `instance_params_not_carried`'s to name; a
    one-sided model is `model_mismatch`'s. Neither direction is a value
    comparison."""
    reference = (
        f"XM1 d g s b {NFET} W=1 L=0.15 NRD=0.5\nXQ1 c b e 0 pnp_missing area=2\n"
    )
    extracted = f"XM1 d g s b {NFET} W=1 L=0.15 SA=0.29\n"

    assert _compare(tmp_path, reference, extracted) == []
    assert _compare(tmp_path, extracted, reference) == []


def test_matched_case_insensitively_keyed_by_the_reference_spelling(tmp_path):
    shown = NFET.upper()
    reference = f"XM1 d g s b {shown} W=1 L=0.15\n"

    assert _compare(tmp_path, reference, f"XM1 d g s b {NFET} w=1 l=0.15\n") == []
    assert _compare(tmp_path, reference, f"XM1 d g s b {NFET} w=2 l=0.15\n") == [
        _entry("w", ["1"], ["2"], "differs", model=shown)
    ]


def test_entries_are_sorted_by_model_then_parameter(tmp_path):
    reference = (
        "XZ d g s b zmodel w=1 l=1 z0=1 z1=1\nXA d g s b amodel w=1 l=1 a0=1 a1=1\n"
    )
    extracted = (
        "XZ d g s b zmodel w=2 l=2 z0=2 z1=2\nXA d g s b amodel w=2 l=2 a0=2 a1=2\n"
    )

    assert [
        (item["model"], item["parameter"])
        for item in _compare(tmp_path, reference, extracted)
    ] == [
        ("amodel", "a0"),
        ("amodel", "a1"),
        ("amodel", "l"),
        ("amodel", "w"),
        ("zmodel", "l"),
        ("zmodel", "w"),
        ("zmodel", "z0"),
        ("zmodel", "z1"),
    ]


def test_raw_mos_bipolar_and_diode_cards_are_compared_too(tmp_path):
    reference = "M1 d g s b nfet L=0.15 W=1\nQ1 c b e 0 npn area=1\nD1 a c dmod jp=1\n"
    extracted = "M1 d g s b nfet L=0.15 W=1\nQ1 c b e 0 npn area=2\nD1 a c dmod jp=1\n"

    assert _compare(tmp_path, reference, extracted) == [
        _entry("area", ["1"], ["2"], "differs", model="npn")
    ]


def test_reference_includes_are_read_through(tmp_path):
    (tmp_path / "devices.spice").write_text(f"XM1 d g s b {NFET} W=1 L=0.15\n")

    assert _compare(
        tmp_path, '.include "devices.spice"\n', f"XM1 d g s b {NFET} W=1 L=0.2\n"
    ) == [_entry("l", ["0.15"], ["0.2"], "differs")]


def test_a_hierarchical_reference_counts_a_nested_device_once_per_call(tmp_path):
    """The `X` call into a local leaf is a hierarchy edge: its device is
    compared once per instantiation, like the flat extraction's cards."""
    flat = f"XM1 a a y 0 {NFET} W=1 L=0.15\n"

    def reference(calls: int) -> str:
        instances = "XN a a y 0 leaf\n" * calls
        return (
            f".subckt leaf d g s b\nXM1 d g s b {NFET} W=1 L=0.15\n.ends\n"
            f".SUBCKT TOP a y\n{instances}.ENDS TOP\n"
        )

    assert _compare(tmp_path, reference(2), flat * 2) == []
    assert _compare(tmp_path, reference(3), flat * 2) == [
        _entry("l", ["0.15"] * 3, ["0.15"] * 2, "differs"),
        _entry("w", ["1"] * 3, ["1"] * 2, "differs"),
    ]


def test_extracted_hierarchy_is_expanded_from_the_extracted_top(tmp_path):
    """The `klayout-runset` shape: a device inside a local cell counts once
    per call from the top, and a cell the top does not call is not the
    extracted side."""
    reference = (
        f"XM1 a a y 0 {NFET} W=1 L=0.15\nXM2 a a y 0 {NFET} W=1 L=0.15\n"
        "XM9 d g s b sparefet W=5 L=5\n"
    )

    def extracted(calls_spare: bool, spare_l: str) -> str:
        spare_call = "XN2 a a y 0 spare\n" if calls_spare else ""
        return (
            f".SUBCKT cell d g s b\nXM1 d g s b {NFET} W=1 L=0.15\n.ENDS cell\n"
            f".SUBCKT spare d g s b\nXM9 d g s b sparefet W=5 L={spare_l}\n"
            ".ENDS spare\n.SUBCKT TOP a y\nXN1 a a y 0 cell\nXN2 a a y 0 cell\n"
            f"{spare_call}.ENDS TOP\n"
        )

    # Not instantiated from the top: `spare`'s device is left out, as for a
    # spare cell the layout draws but nothing uses.
    assert _compare(tmp_path, reference, extracted(False, "5.1"), top="TOP") == []
    assert _compare(tmp_path, reference, extracted(True, "5"), top="TOP") == []
    assert _compare(tmp_path, reference, extracted(True, "5.1"), top="TOP") == [
        _entry("l", ["5"], ["5.1"], "differs", model="sparefet")
    ]


def test_multi_top_combines_every_tops_cards(tmp_path):
    """Two `--top` cells in one extracted file: both tops' devices are the
    extracted side against the one reference, whatever `--top` order lists."""

    def pair(second_w: str) -> str:
        return (
            f".SUBCKT INVA a y\nXM1 a y y 0 {NFET} W=1 L=0.15\n.ENDS INVA\n"
            f".SUBCKT INVB a y\nXM2 a y y 0 {NFET} W={second_w} L=0.15\n.ENDS INVB\n"
        )

    assert _compare(tmp_path, pair(1), pair(1), extracted_tops=["INVA", "INVB"]) == []
    assert _compare(tmp_path, pair(2), pair(1), extracted_tops=["INVA", "INVB"]) == [
        _entry("w", ["1", "2"], ["1", "1"], "differs")
    ]
    assert _compare(tmp_path, pair(1), pair(1), extracted_tops=["INVB", "INVA"]) == []
    # Reading one top alone would leave the other top's cards out of the count.
    assert _compare(tmp_path, pair(1), pair(1), top="INVA") == [
        _entry("l", ["0.15", "0.15"], ["0.15"], "differs"),
        _entry("w", ["1", "1"], ["1"], "differs"),
    ]


def test_none_without_a_reference(tmp_path):
    extracted = tmp_path / "extracted.spice"
    extracted.write_text(NFET_CARD.format(w=1))

    assert (
        _device_delta(reference_netlist=None, extracted_netlist=str(extracted)) is None
    )
    assert _device_delta(reference_netlist="", extracted_netlist=str(extracted)) is None
