"""Pinned SG13G2 controls for RF MOS alias counts, folding and signoff item 4."""

import shutil

import pytest

from klayout_tools.signoff_runset import unrecognised_device_gaps
from test_lvs_runset_cmos5l_cards import _RF_MOS, _control, _lvs, _pinned_runset
from test_signoff_runset import _item_4

pytestmark = pytest.mark.skipif(
    shutil.which("klayout") is None, reason="klayout binary absent"
)

#: ``RF_TO_BASE_MOS_MODEL`` of ``rule_decks/globals.lvs``: the class the
#: ``sg13g2.lvs`` reader gives each alias (issue #11213).
_RF_BASE = {
    "rfnmos": "sg13_lv_nmos",
    "rfnmoshv": "sg13_hv_nmos",
    "rfpmos": "sg13_lv_pmos",
    "rfpmoshv": "sg13_hv_pmos",
}


@pytest.mark.parametrize(("cls", "count"), _RF_MOS, ids=[c for c, _ in _RF_MOS])
def test_sg13g2_rf_mos_cards_are_counted_under_the_base_class(tmp_path, cls, count):
    """Each control mixes an RF alias with its explicit RF-mode base model.
    Both spellings count toward the same base class for signoff item 4."""
    runset = _pinned_runset("ihp-sg13g2")
    gds, cdl = _control(runset, tmp_path, "rfmos_devices", cls)
    assert "rfmode=1" in cdl
    # The control's port labels are not under test.
    ports = {"ignore_top_ports_mismatch": "true"}
    report = _lvs(runset, tmp_path, gds, cdl, deck_vars=ports)
    census = report["device_census"]
    base = _RF_BASE[cls]
    assert report["status"] == "match"
    assert census["layout"] == census["reference"] == {base: count}
    assert census["reference_source"] == {base.upper(): count}
    assert unrecognised_device_gaps(report) == []
    item = _item_4(tmp_path, report)
    assert item["status"] == "met", item


_RF_SPLIT_SHORTFALL = [
    "source class 'SG13_LV_NMOS' requires 16 converted device cards, but "
    "the reference accounts for 15. Devices may have been dropped on both "
    "sides or converted under an unverified class name"
]


@pytest.mark.parametrize(
    ("second", "source", "gaps"),
    [
        ("sg13_lv_nmos rfmode=1", 15, []),
        # The alias states no mode, which the reader turns on; a base card
        # stating off is another device to the source census (#11149). The
        # pinned deck folds the pair regardless, so this is the refusal that
        # stays (#11179): it fails closed and names a class the runset keeps.
        ("sg13_lv_nmos rfmode=0", 16, _RF_SPLIT_SHORTFALL),
        ("RFNMOS", 15, []),
    ],
    ids=["same_mode", "other_mode", "two_aliases"],
)
def test_sg13g2_folds_an_rf_alias_with_its_base_card_as_its_mode_allows(
    tmp_path, second, source, gaps
):
    """Split MN1 into two parallel cards. The deck combines them in every
    case. The source census combines them only when their RF modes agree."""
    runset = _pinned_runset("ihp-sg13g2")
    gds, cdl = _control(runset, tmp_path, "rfmos_devices", "rfnmos")
    original = "MN1 D1 G1 S1 sub rfnmos w=1.0u l=0.72u ng=1 m=1"
    assert original in cdl.splitlines()
    split = (
        "MN1 D1 G1 S1 sub rfnmos w={0.5u * 1} l=0.72u ng=1 m=1\n"
        f"MN1B D1 G1 S1 sub {second} w={{0.5u * 1}} l=0.72u ng=1 m=1"
    )
    # The control's port labels are not under test.
    report = _lvs(
        runset,
        tmp_path,
        gds,
        cdl.replace(original, split, 1),
        deck_vars={"ignore_top_ports_mismatch": "true"},
    )

    assert report["status"] == "match"
    census = report["device_census"]
    assert census["layout"] == census["reference"] == {"sg13_lv_nmos": 15}
    assert census["reference_source"] == {"SG13_LV_NMOS": source}
    assert unrecognised_device_gaps(report) == gaps
    item = _item_4(tmp_path, report)
    if gaps:
        assert item["status"] == "unmet", item
        assert item["reason"] == "runset_unrecognised_device", item
    else:
        assert item["status"] == "met", item
