"""``klt pex``'s ``instance_params_not_carried`` disclosure (issue #8196).

``model_mismatch`` names a device *model* the two legs disagree on. When both
legs instantiate the same models, it is ``null`` -- yet the reference
(schematic) cards may still set call-site parameters the extractor never
measures and so never writes (a sky130 symbol's ``nrd``/``nrs``, against the
PDK subcircuit's own default), and part of ``delta[]`` is then a parameter
default rather than parasitics. This field names those parameters, per
shared leaf model, by name only.

The companion mode tests exercise extraction, the simulation harness, and the CLI.
"""

from __future__ import annotations

import pytest

from klayout_tools.pex import _instance_params_not_carried

NFET = "sky130_fd_pr__nfet_01v8"
PFET = "sky130_fd_pr__pfet_01v8"

#: The two bound-MOS cards `klt extract --deck sky130 --pdk` writes for
#: `test_extract._make_inverter_layout` (pinned from a real run): exactly the
#: six measured call-site parameters, nothing a symbol derives.
EXTRACTED_CARDS = (
    f"X$1 Y A VGND vsubs {NFET} L=0.4 W=1 AS=0.8 AD=0.8 PS=3.6 PD=3.6\n"
    f"X$2 Y$1 A VPWR VPB {PFET} L=0.4 W=1 AS=0.8 AD=0.8 PS=3.6 PD=3.6\n"
)
EXTRACTED = f".SUBCKT TOP A VGND VPB VPWR Y Y$1 vsubs\n{EXTRACTED_CARDS}.ENDS TOP\n"

#: What the sky130 symbol computes from `W` and the subcircuit defaults
#: differently: written on the NFET alone, the PFET the unaffected control.
SYMBOL_PARAMS = "NRD=0.29 NRS=0.29"


def _compare(tmp_path, reference: str, extracted: str = EXTRACTED, top="TOP"):
    reference_path = tmp_path / "reference.spice"
    reference_path.write_text(reference)
    extracted_path = tmp_path / "extracted.spice"
    extracted_path.write_text(extracted)
    return _instance_params_not_carried(
        reference_netlist=str(reference_path),
        extracted_netlist=str(extracted_path),
        extracted_top=top,
    )


# --------------------------------------------------------------------------- #
# Unit: the parameter-name diff
# --------------------------------------------------------------------------- #


def test_symbol_derived_parameters_are_named_with_the_pfet_as_control(tmp_path):
    """The motivating case: same models the same number of times on both
    sides (`model_mismatch: null`), yet the reference NFET alone carries a
    series-resistance override nothing measured."""
    reference = (
        ".SUBCKT TOP A VGND VPB VPWR Y Y$1 vsubs\n"
        f"X$1 Y A VGND vsubs {NFET} L=0.4 W=1 AS=0.8 AD=0.8 PS=3.6 PD=3.6 "
        f"{SYMBOL_PARAMS}\n"
        f"X$2 Y$1 A VPWR VPB {PFET} L=0.4 W=1 AS=0.8 AD=0.8 PS=3.6 PD=3.6\n"
        ".ENDS TOP\n"
    )

    assert _compare(tmp_path, reference) == {NFET: ["nrd", "nrs"]}


def test_every_unmeasured_parameter_name_is_listed_sorted(tmp_path):
    reference = "XM1 d g s b nfet w=1 l=0.15 sa=0 sb=0 sd=0 nrs=0.5 nrd=0.5\n"

    assert _compare(tmp_path, reference, "XM1 d g s b nfet w=1 l=0.15\n") == {
        "nfet": ["nrd", "nrs", "sa", "sb", "sd"]
    }


def test_parameter_names_match_case_insensitively(tmp_path):
    """A hand-written reference's lower-case ``ad``/``as`` is the extracted
    card's ``AD``/``AS``; no PDK- or BSIM-specific list is hardcoded."""
    reference = (
        f"X$1 Y A VGND vsubs {NFET} l=0.4 w=1 ad=0.8 as=0.8 pd=3.6 ps=3.6\n"
        f"X$2 Y$1 A VPWR VPB {PFET} L=0.4 W=1 AS=0.8 AD=0.8 PS=3.6 PD=3.6\n"
    )

    assert _compare(tmp_path, reference) == {}


@pytest.mark.parametrize(
    "params",
    [
        "PARAMS: w=1 nrd=0.5",
        "PARAMS: {w=1 nrd=0.5}",
        "w = 1 nrd = 0.5",
        "w=1 nrd='int((nf+1)/2) * W/nf * 0.18u'",
        "w=1 nrd=(2 * 0.25)",
    ],
)
def test_every_parameter_spelling_is_read(tmp_path, params):
    reference = f"XM1 d g s b nfet {params}\n"

    assert _compare(tmp_path, reference, "XM1 d g s b nfet w=1\n") == {"nfet": ["nrd"]}


def test_parameterless_extracted_cards_record_an_empty_parameter_set(tmp_path):
    """A `klayout-runset` extraction without `--device-param`, and a bound
    bipolar, write `X` cards with no parameter tail at all: the model is the
    card's last token, and every reference parameter is left out."""
    reference = (
        "XM1 d g s b nmos w=1 l=1 nrd=0.5\nXQ1 c b e 0 npn area=2\nD1 a c dmodel\n"
    )
    extracted = "XM1 d g s b NMOS\nXQ1 c b e 0 NPN\nD1 a c dmodel\n"

    assert _compare(tmp_path, reference, extracted) == {
        "nmos": ["l", "nrd", "w"],
        "npn": ["area"],
    }


def test_raw_mos_and_diode_cards_are_read_too(tmp_path):
    reference = "M1 d g s b nfet L=0.15 W=1 NRD=1 NRS=1\nD1 a c dmod jp=1\n"
    extracted = "M1 d g s b nfet L=0.15 W=1\nD1 a c dmod\n"

    assert _compare(tmp_path, reference, extracted) == {
        "nfet": ["nrd", "nrs"],
        "dmod": ["jp"],
    }


def test_reference_spelling_keys_the_result(tmp_path):
    """Matched case-insensitively, reported as the reference writes it."""
    reference = f"XM1 d g s b {NFET.upper()} w=1 l=0.15 nrd=0.5\n"
    extracted = f"XM1 d g s b {NFET} w=1 l=0.15\n"

    assert _compare(tmp_path, reference, extracted) == {NFET.upper(): ["nrd"]}


def test_result_is_sorted_by_model_and_by_parameter(tmp_path):
    reference = "XZ d g s b zmodel w=1 z2=1 z1=1\nXA d g s b amodel w=1 a1=1 a0=1\n"
    extracted = "XZ d g s b zmodel w=1\nXA d g s b amodel w=1\n"

    assert _compare(tmp_path, reference, extracted) == {
        "amodel": ["a0", "a1"],
        "zmodel": ["z1", "z2"],
    }
    assert list(_compare(tmp_path, reference, extracted)) == ["amodel", "zmodel"]


def test_reference_includes_are_read_through(tmp_path):
    (tmp_path / "devices.spice").write_text(
        "XM1 d g s b nfet w=1 l=0.15 nrd=0.5 nrs=0.5\n"
    )
    reference = '.include "devices.spice"\n'

    assert _compare(tmp_path, reference, "XM1 d g s b nfet w=1 l=0.15\n") == {
        "nfet": ["nrd", "nrs"]
    }


def test_local_subckt_calls_are_not_leaf_models_on_the_reference_side(tmp_path):
    """A hierarchical reference: the `X` call into the local leaf is a
    hierarchy edge, so the leaf's *name* never appears, while the device
    inside it is compared as usual."""
    reference = (
        ".subckt leaf d g s b\n"
        "XM1 d g s b nfet w=1 l=0.15 nrd=0.5\n"
        ".ends\n"
        ".SUBCKT TOP a y\n"
        "XN a a y 0 leaf\n"
        ".ENDS TOP\n"
    )
    extracted = "XM1 a a y 0 nfet w=1 l=0.15\n"

    assert _compare(tmp_path, reference, extracted) == {"nfet": ["nrd"]}


def test_local_subckt_calls_are_not_leaf_models_on_the_extracted_side(tmp_path):
    """The `klayout-runset` shape: devices written inside a local cell the
    top calls. Without a top every definition is read once, local calls
    dropped -- the cell name is never a key and never a false omission."""
    extracted = (
        ".SUBCKT cell d g s b\n"
        "XM1 d g s b nfet l=0.15 w=1\n"
        ".ENDS cell\n"
        ".SUBCKT TOP a y vss vdd\n"
        "XN a a y vss cell\n"
        ".ENDS TOP\n"
    )
    reference = "XM1 d g s b nfet l=0.15 w=1 nrd=0.5\nXN a a y vss cell\n"

    assert _compare(tmp_path, reference, extracted, top=None) == {"nfet": ["nrd"]}


def test_extracted_hierarchy_is_expanded_from_the_extracted_top(tmp_path):
    """Two local cells; the top named by ``extracted_top`` instantiates one
    of them, and only that one's devices are the extracted side."""
    extracted = (
        ".SUBCKT used d g s b\n"
        "XM1 d g s b nfet l=0.15 w=1\n"
        ".ENDS used\n"
        ".SUBCKT spare d g s b\n"
        "XM2 d g s b sparefet l=0.15 w=1 nrd=0.5\n"
        ".ENDS spare\n"
        ".SUBCKT TOP a y\n"
        "XN a a y 0 used\n"
        ".ENDS TOP\n"
    )
    reference = "XM1 d g s b nfet l=0.15 w=1 nrd=0.5\n"

    assert _compare(tmp_path, reference, extracted, top="TOP") == {"nfet": ["nrd"]}


def test_no_extracted_top_reads_a_parameter_only_the_second_top_carries(tmp_path):
    """A multi-top run's combined file (issue #9422): one flat root per
    `--top`, so with no single extracted top every root's cards are the
    extracted side and a parameter only the second top carries is carried.
    The first `--top` alone, the combined report's ``top``, names it."""
    extracted = (
        ".SUBCKT INVA a y\nXM1 a y y 0 nfet w=1 l=0.4\n.ENDS INVA\n"
        ".SUBCKT INVB a y\nXM2 a y y 0 nfet w=1 l=0.4 sa=0.5\n.ENDS INVB\n"
    )
    reference = "XM1 a y y 0 nfet w=1 l=0.4 sa=0.5\n"

    assert _compare(tmp_path, reference, extracted, top="INVA") == {"nfet": ["sa"]}
    assert _compare(tmp_path, reference, extracted, top=None) == {}


def test_no_extracted_top_unions_the_parameter_names_across_tops(tmp_path):
    """Each top contributes its own cards' names: one carrying the same
    parameter as another adds nothing, a parameterless card and a top
    without the model add nothing either, and none hides another top's."""
    extracted = (
        ".SUBCKT INVA a y\nXM1 a y y 0 nfet w=1 l=0.4 sa=0.5\n.ENDS INVA\n"
        ".SUBCKT INVB a y\nXM2 a y y 0 nfet w=1 l=0.4\n.ENDS INVB\n"
        ".SUBCKT INVC a y\nXM3 a y y 0 nfet\n.ENDS INVC\n"
        ".SUBCKT INVD a y\nXM4 a y y 0 pfet w=1 l=0.4\n.ENDS INVD\n"
    )
    reference = "XM1 a y y 0 nfet w=1 l=0.4 sa=0.5 sb=0.5\n"

    assert _compare(tmp_path, reference, extracted, top=None) == {"nfet": ["sb"]}


def test_a_model_only_the_reference_instantiates_is_not_reported(tmp_path):
    """`reference_only` stays `model_mismatch`'s to report (issue #5477);
    there is no extracted card of that model to leave a parameter out of."""
    reference = f"{EXTRACTED_CARDS}XQ1 c b e 0 pnp_missing area=2\n"

    assert _compare(tmp_path, reference) == {}


def test_none_without_a_reference(tmp_path):
    extracted = tmp_path / "extracted.spice"
    extracted.write_text(EXTRACTED)

    assert (
        _instance_params_not_carried(
            reference_netlist=None, extracted_netlist=str(extracted)
        )
        is None
    )
    assert (
        _instance_params_not_carried(
            reference_netlist="", extracted_netlist=str(extracted)
        )
        is None
    )
