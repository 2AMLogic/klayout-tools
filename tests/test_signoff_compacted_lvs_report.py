"""Item 11 on an LVS report compacted with ``klt lvs
--omit-net-correspondence`` (issue #11147).

Split out of ``test_signoff.py`` to respect the per-file size ratchet (the
precedent of ``test_signoff_finfet_power_delivery.py``).

The analog branch proves the supplies through the report's
``net_correspondence`` rows; the compaction drops them, and the report's
``net_correspondence_omitted`` echo is what says so. These tests pin that
the grader reads that echo -- never the resulting ``[]`` as "the supplies
never paired" -- and that the digital (PDN) branch, which reads
``power_connectivity`` instead, is unaffected.
"""

from __future__ import annotations

from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_power_delivery_supply_pairing import (
    _lvs_net_correspondence_omitted,
    _lvs_reference_carries_supplies,
)
from test_signoff import (
    LVS_MATCH_POWER_MATCH_ENVELOPE,
    LVS_MATCH_POWER_UNCHECKED_ENVELOPE,
    _item_11,
    _manifest,
    _power_delivery_evidence,
)

#: An LVS report produced with `klt lvs --omit-net-correspondence`. Its
#: `net_correspondence` is `[]` because the rows were dropped -- the report's
#: own echo says so -- not because the compare paired nothing, which is what
#: `test_signoff.LVS_MATCH_SIGNAL_ONLY_CORRESPONDENCE_ENVELOPE` and every
#: `netgen` report look like.
LVS_MATCH_COMPACTED_CORRESPONDENCE_ENVELOPE = {
    **LVS_MATCH_POWER_UNCHECKED_ENVELOPE,
    "net_correspondence": [],
    "net_correspondence_omitted": True,
    "net_correspondence_count": 3,
}


def test_item_11_analog_refuses_a_compacted_lvs_report_naming_the_omission(
    tmp_path,
):
    """The analog branch cannot read the pairing, so the item is `unmet` --
    under its own reason, not `lvs_supply_unproven`, whose remedy (fix the
    reference netlist) is not the fix -- and with the report's own dropped-row
    count in `detail`."""
    result = build_tier_report(
        _manifest(
            kind="analog",
            evidence={
                "11": _power_delivery_evidence(
                    tmp_path,
                    kind="analog",
                    lvs_envelope=LVS_MATCH_COMPACTED_CORRESPONDENCE_ENVELOPE,
                )
            },
        )
    )

    item = _item_11(result)
    assert item["status"] == "unmet"
    assert item["reason"] == "lvs_net_correspondence_omitted"
    assert item["detail"] == {
        "net_correspondence_omitted": True,
        "net_correspondence_count": 3,
    }
    assert item["citation"] is None


def test_item_11_full_custom_digital_refuses_a_compacted_lvs_report_too(tmp_path):
    """The doc's full-custom digital sub-case has no P&R citation and falls
    into the analog branch, so it is refused the same way."""
    result = build_tier_report(
        _manifest(
            kind="digital",
            evidence={
                "11": _power_delivery_evidence(
                    tmp_path,
                    kind="digital",
                    lvs_envelope=LVS_MATCH_COMPACTED_CORRESPONDENCE_ENVELOPE,
                    par_envelope=None,
                )
            },
        )
    )

    item = _item_11(result)
    assert item["status"] == "unmet"
    assert item["reason"] == "lvs_net_correspondence_omitted"


def test_item_11_digital_pdn_branch_is_unaffected_by_a_compacted_lvs_report(
    tmp_path,
):
    """The PDN branch reads `power_connectivity`, which the compaction keeps
    (it is derived from the full list before the blanking), so a compacted
    report still proves the digital branch exactly as an uncompacted one."""
    result = build_tier_report(
        _manifest(
            kind="digital",
            evidence={
                "11": _power_delivery_evidence(
                    tmp_path,
                    kind="digital",
                    lvs_envelope={
                        **LVS_MATCH_POWER_MATCH_ENVELOPE,
                        "net_correspondence": [],
                        "net_correspondence_omitted": True,
                        "net_correspondence_count": 12,
                    },
                )
            },
        )
    )

    item = _item_11(result)
    assert item["status"] == "met"
    assert item["reason"] is None


def test_supply_pairing_reads_nothing_into_a_compacted_report():
    """The pairing predicate is ``False`` for a compacted report whatever the
    rows would have proven -- never a reading of ``[]``, which with no
    declared supply would otherwise pass vacuously -- and the omission is
    read off the echo only, never inferred from an empty list."""
    report = {
        "options": {"power_connectivity": True},
        "net_correspondence": [],
        "net_correspondence_omitted": True,
        "net_correspondence_count": 3,
    }
    assert _lvs_net_correspondence_omitted(report) is True
    assert _lvs_reference_carries_supplies(report, ["VDD"]) is False
    assert _lvs_reference_carries_supplies(report, []) is False

    genuine = {
        "net_correspondence": [{"layout": "VDD", "reference": "VDD"}],
        "net_correspondence_omitted": False,
        "net_correspondence_count": 1,
    }
    assert _lvs_net_correspondence_omitted(genuine) is False
    assert _lvs_reference_carries_supplies(genuine, ["VDD"]) is True
    del genuine["net_correspondence_omitted"]
    assert _lvs_reference_carries_supplies(genuine, ["VDD"]) is True
    assert _lvs_net_correspondence_omitted({"net_correspondence": []}) is False
