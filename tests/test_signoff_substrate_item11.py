"""Item 11 substrate-path grading (issue #5346).

Split out of ``test_signoff.py`` to respect the per-file size ratchet.
"""

from __future__ import annotations

from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_power_delivery_substrate import (
    erc_ties_checked_by_assertion,
)
from test_signoff import (
    ERC_CLEAN_ENVELOPE,
    _erc_coverage_block,
    _item_11,
    _manifest,
    _power_delivery_evidence,
    _write,
)


def _substrate_erc(**overrides) -> dict:
    return {**ERC_CLEAN_ENVELOPE, **overrides}


def _grade_item_11(tmp_path, erc):
    return _item_11(
        build_tier_report(
            _manifest(
                kind="digital",
                evidence={
                    "11": _power_delivery_evidence(
                        tmp_path, kind="digital", erc_envelope=erc
                    )
                },
            )
        )
    )


def test_item_11_unmet_for_a_real_substrate_path_supply_short(tmp_path):
    """Issue #5346: a `via: "substrate"` `erc.supply_short` is never `met`."""
    erc = _substrate_erc(
        status="violations",
        erc_findings=[
            {
                "rule": "erc.supply_short",
                "description": "'VPWR' and 'VGND' share a substrate body",
                "net": "VGND",
                "other_net": "VPWR",
                "gate_id": None,
                "layer": None,
                "bbox": None,
                "via": "substrate",
                "body": {"kind": "substrate", "id": "vsubs", "ties": ["a", "b"]},
            }
        ],
        erc_finding_count=1,
    )

    item = _grade_item_11(tmp_path, erc)

    assert item["status"] == "unmet"
    assert item["reason"] == "supply_not_continuous"


def test_item_11_unmet_when_substrate_isolation_is_disclosed_undecidable(tmp_path):
    """Issue #5346: a disclosed-undecidable substrate path is not `met`, and
    the `missing` list reaches `detail.power_delivery`."""
    erc = _substrate_erc(
        erc_coverage=_erc_coverage_block(
            checked=['erc.missing_tie:["nwell_tie"]'],
            inapplicable=[
                {
                    "id": "erc.supply_short",
                    "reason": "substrate_isolation_undecidable",
                    "missing": ["substrate_isolation layer for sky130"],
                }
            ],
        )
    )

    item = _grade_item_11(tmp_path, erc)

    assert item["status"] == "unmet"
    assert item["reason"] == "substrate_isolation_undecidable"
    assert item["detail"]["power_delivery"]["substrate_isolation_missing"] == [
        "substrate_isolation layer for sky130"
    ]


def test_item_11_met_when_the_substrate_path_was_evaluated_clean(tmp_path):
    """Issue #5346: evaluated-clean stays `met` and states how it was
    evaluated; a run without the substrate pass carries no such key."""
    erc = _substrate_erc(
        erc_coverage=_erc_coverage_block(
            checked=[
                'erc.missing_tie:["nwell_tie"]',
                "erc.supply_short",
                "erc.supply_short.substrate",
            ],
            checked_by_assertion=["erc.supply_short.substrate"],
        )
    )

    item = _grade_item_11(tmp_path, erc)

    assert item["status"] == "met"
    assert item["citation"]["power_delivery"]["substrate_continuity"] == {
        "checked": True,
        "by_assertion": True,
    }
    plain = _grade_item_11(tmp_path, ERC_CLEAN_ENVELOPE)
    assert "substrate_continuity" not in plain["citation"]["power_delivery"]


_NWELL_TIE = 'erc.missing_tie:["nwell_tie"]'
_SUBSTRATE = "erc.supply_short.substrate"


def _item_11_text(tmp_path, capsys, erc) -> str:
    manifest_path = _write(
        tmp_path,
        "manifest.json",
        _manifest(
            kind="digital",
            evidence={
                "11": _power_delivery_evidence(
                    tmp_path, kind="digital", erc_envelope=erc
                )
            },
        ),
    )

    main(["signoff", "--manifest", manifest_path])

    return capsys.readouterr().out


def test_erc_ties_checked_by_assertion_keeps_tie_identities_only():
    """Issue #9102: only identities that *start* with `erc.missing_tie:` are
    ties, kept in the run's own order; the substrate identity and every
    non-string stay out."""
    assert erc_ties_checked_by_assertion(
        {
            "erc_coverage": {
                "checked_by_assertion": [
                    _SUBSTRATE,
                    _NWELL_TIE,
                    7,
                    None,
                    'erc.missing_tie:["substrate_tie"]',
                    f"not {_NWELL_TIE}",
                ]
            }
        }
    ) == [_NWELL_TIE, 'erc.missing_tie:["substrate_tie"]']


def test_item_11_lists_no_asserted_tie_for_a_substrate_path_assertion(tmp_path):
    """Issue #9102: a run whose only caller assertion was the substrate path
    reports an empty `ties_checked_by_assertion`, and states that assertion
    where it belongs: `substrate_continuity.by_assertion`."""
    erc = _substrate_erc(
        erc_coverage=_erc_coverage_block(
            checked=[_NWELL_TIE, "erc.supply_short", _SUBSTRATE],
            checked_by_assertion=[_SUBSTRATE],
        )
    )

    item = _grade_item_11(tmp_path, erc)

    assert item["status"] == "met"
    power_delivery = item["citation"]["power_delivery"]
    assert power_delivery["ties_checked_by_assertion"] == []
    assert power_delivery["substrate_continuity"] == {
        "checked": True,
        "by_assertion": True,
    }


def test_item_11_lists_only_the_tie_beside_a_substrate_path_assertion(tmp_path):
    """Issue #9102: an asserted tie and an asserted substrate path in one
    run leave the tie alone in the list; the verdict and every other
    `power_delivery` key are as they were."""
    erc = _substrate_erc(
        erc_coverage=_erc_coverage_block(
            checked=[_NWELL_TIE, "erc.supply_short", _SUBSTRATE],
            checked_by_assertion=[_NWELL_TIE, _SUBSTRATE],
        )
    )

    item = _grade_item_11(tmp_path, erc)

    assert item["status"] == "met"
    assert item["citation"]["power_delivery"] == {
        "partition_kind": "digital",
        "supply_nets": ["VPWR", "VGND"],
        "pdn": True,
        "strap_layers": ["met1", "met4"],
        "tapcell_master": "sky130_fd_sc_hd__tapvpwrvgnd_1",
        "power_connectivity_status": "match",
        "ties_checked_by_assertion": [_NWELL_TIE],
        "ties_checked_by_well_assertion": [],
        "supply_unlabelled_islands": {},
        "substrate_continuity": {"checked": True, "by_assertion": True},
    }


def test_item_11_power_delivery_is_unchanged_without_a_substrate_path_assertion(
    tmp_path,
):
    """Issue #9102: a run that asserted no substrate path reports exactly
    what it did before the filter -- its asserted ties, verbatim -- and no
    `substrate_continuity` key."""
    erc = _substrate_erc(
        erc_coverage=_erc_coverage_block(
            checked=[_NWELL_TIE],
            checked_by_assertion=[_NWELL_TIE],
        )
    )

    item = _grade_item_11(tmp_path, erc)

    assert item["status"] == "met"
    assert item["citation"]["power_delivery"] == {
        "partition_kind": "digital",
        "supply_nets": ["VPWR", "VGND"],
        "pdn": True,
        "strap_layers": ["met1", "met4"],
        "tapcell_master": "sky130_fd_sc_hd__tapvpwrvgnd_1",
        "power_connectivity_status": "match",
        "ties_checked_by_assertion": [_NWELL_TIE],
        "ties_checked_by_well_assertion": [],
        "supply_unlabelled_islands": {},
    }


def test_cli_item_11_text_output_names_no_asserted_tie_for_a_substrate_path_assertion(
    tmp_path, capsys
):
    """Issue #9102: the text line counts asserted *ties*. A run whose only
    assertion was the substrate path printed
    `... asserted by the caller: 1 (erc.supply_short.substrate)`; it prints
    no tie line now. The substrate claim stays reachable in the JSON."""
    erc = _substrate_erc(
        erc_coverage=_erc_coverage_block(
            checked=[_NWELL_TIE, "erc.supply_short", _SUBSTRATE],
            checked_by_assertion=[_SUBSTRATE],
        )
    )

    out = _item_11_text(tmp_path, capsys, erc)

    assert "Power delivery (structural)" in out
    assert "power delivery: supplies=VPWR, VGND" in out
    assert "asserted by the caller" not in out


def test_cli_item_11_text_output_names_the_tie_alone_beside_a_substrate_assertion(
    tmp_path, capsys
):
    """Issue #9102: with a tie and the substrate path both asserted, the tie
    line names the tie alone."""
    erc = _substrate_erc(
        erc_coverage=_erc_coverage_block(
            checked=[_NWELL_TIE, "erc.supply_short", _SUBSTRATE],
            checked_by_assertion=[_NWELL_TIE, _SUBSTRATE],
        )
    )

    out = _item_11_text(tmp_path, capsys, erc)

    tie_lines = [line for line in out.splitlines() if "asserted by the caller" in line]
    assert len(tie_lines) == 1
    assert _NWELL_TIE in tie_lines[0]
    assert _SUBSTRATE not in tie_lines[0]
