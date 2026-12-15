"""``options.apply_resistor_fixed_offset``: recover the deck's resistor
devices from a pre-extracted ``layout.netlist`` and still compare the written
``r`` values as they stand (issue #9923, ask (a) and point 3).

Since #1157 a bulk-bearing drawn resistor is an ``X`` card that only
``layout.deck`` reads back as a resistor device, and that same field switches
the post-combine ``fixed_offset_ohm`` correction on (#585) -- so a
default-extracted series chain could recover its devices or compare ``R`` as
written, never both. Fixtures: ``tests/lvs_resistor_offset_support.py``.

Kept apart from ``tests/test_lvs.py`` by the per-file size ratchet
(``scripts/check_file_size_baseline.py``).
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

import lvs_resistor_offset_support as fx
import lvs_tmp_repo
from klayout_tools import lvs
from klayout_tools.lvs import LvsError, run_lvs
from test_lvs import _write, _write_request, _write_series_res_high_po_gds

tmp_path = lvs_tmp_repo.tmp_path

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
    ).read_text()
)
_OFF = {"combine_devices": True, "apply_resistor_fixed_offset": False}
_ON = {"combine_devices": True}
_DEFAULT_EXTRACTED = fx.x_card_chain(fx.SEGMENTS, deferred=False)
_DEFERRED = fx.x_card_chain(fx.SEGMENTS, deferred=True)


def test_option_compares_written_r_against_a_chained_value_reference(tmp_path):
    """AC: with the option off, a default-extracted chain's written ``r``
    values are compared as they stand, so a reference stating the chained
    value matches with ``R`` compared (the issue's table row 4 without
    ``compare_parameters``) and the devices are still recovered."""
    report = fx.run_fixture(
        tmp_path, "chained", _DEFAULT_EXTRACTED, fx.reference_card(fx.CHAINED_OHM), _OFF
    )
    assert report["status"] == "match"
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
    assert report["category_error_counts"] == {}
    assert not fx.entries(report, "device.parameter_excluded")
    assert "resistor" in report["device_classes"]
    jsonschema.validate(report, _SCHEMA, cls=jsonschema.Draft202012Validator)


def test_option_compares_written_r_against_a_deferred_netlist(tmp_path):
    """On a deferred-extracted netlist the written ``r`` values are body-only,
    so a body-only reference matches with the option off."""
    report = fx.run_fixture(
        tmp_path,
        "deferred",
        _DEFERRED,
        fx.reference_card(fx.SEGMENTS * fx.BODY_OHM),
        _OFF,
    )
    assert report["status"] == "match"
    assert report["counts"]["devices"]["matched"] == 1


def test_default_still_adds_one_head_term_to_a_default_extracted_chain(tmp_path):
    """Negative control: without the option the behaviour is unchanged. The
    post-combine correction adds one more head term to a chain whose written
    ``r`` values already carry theirs, so the chained-value reference fails
    ``r`` by exactly one head term."""
    report = fx.run_fixture(
        tmp_path, "default", _DEFAULT_EXTRACTED, fx.reference_card(fx.CHAINED_OHM), _ON
    )
    assert report["status"] == "mismatch"
    assert fx.r_property(report)["layout"] == pytest.approx(
        fx.CHAINED_OHM + fx.HEAD_OHM
    )
    assert fx.r_property(report)["reference"] == pytest.approx(fx.CHAINED_OHM)


def test_deferred_pairing_still_matches_a_one_element_reference(tmp_path):
    """The documented deferred pairing (the issue's table row 6) is unchanged:
    the fold sums body-only ``r`` values and the correction charges one head."""
    report = fx.run_fixture(
        tmp_path, "onehead", _DEFERRED, fx.reference_card(fx.ONE_HEAD_OHM), _ON
    )
    assert report["status"] == "match"
    (entry,) = fx.fold_entries(report)
    assert entry["details"]["folded_primitives"] == fx.SEGMENTS
    assert entry["details"]["absorbed_offset_ohm"] == pytest.approx(
        (fx.SEGMENTS - 1) * fx.HEAD_OHM
    )


def test_option_is_echoed_only_when_off(tmp_path):
    """The effective value is echoed when it is not the default, so a request
    without the option produces a byte-identical report and a reconstructed
    request without the key."""
    off = fx.run_fixture(
        tmp_path, "off", _DEFAULT_EXTRACTED, fx.reference_card(fx.CHAINED_OHM), _OFF
    )
    assert off["options"]["apply_resistor_fixed_offset"] is False
    default = fx.run_fixture(
        tmp_path, "default", _DEFAULT_EXTRACTED, fx.reference_card(fx.CHAINED_OHM), {}
    )
    assert "apply_resistor_fixed_offset" not in default["options"]
    replayed = lvs._reconstruct_lvs_request(off)["options"]
    assert replayed["apply_resistor_fixed_offset"] is False
    assert (
        "apply_resistor_fixed_offset"
        not in lvs._reconstruct_lvs_request(default)["options"]
    )


def test_rerun_replays_the_option_without_drift(tmp_path):
    """`--check --rerun` re-runs the uncorrected compare the report describes
    instead of a corrected one whose different verdict it would call drift."""
    report = fx.run_fixture(
        tmp_path, "rerun", _DEFAULT_EXTRACTED, fx.reference_card(fx.CHAINED_OHM), _OFF
    )
    assert report["status"] == "match"
    report_path = tmp_path / "lvs.json"
    report_path.write_text(json.dumps(report))
    result = lvs.rerun_lvs_report(str(report_path))
    assert result["status"] == "match", result["drift"]
    assert result["fresh"]["options"]["apply_resistor_fixed_offset"] is False


def test_option_must_be_a_json_boolean(tmp_path):
    with pytest.raises(
        LvsError, match=r"options\.apply_resistor_fixed_offset must be a JSON boolean"
    ):
        fx.run_fixture(
            tmp_path,
            "bad",
            _DEFAULT_EXTRACTED,
            fx.reference_card(fx.CHAINED_OHM),
            {"apply_resistor_fixed_offset": "no"},
        )


def test_option_typo_is_still_the_unknown_field_error(tmp_path):
    """A misspelt key is the unknown-field error, never a silent no-op."""
    with pytest.raises(LvsError, match="apply_resistor_fixed_offsets"):
        fx.run_fixture(
            tmp_path,
            "typo",
            _DEFAULT_EXTRACTED,
            fx.reference_card(fx.CHAINED_OHM),
            {"apply_resistor_fixed_offsets": False},
        )


def test_per_circuit_combine_also_skips_the_correction(tmp_path):
    """`options.combine_devices_per_circuit` carries the same netlist-wide
    correction; the option switches that call off too."""
    options = {"combine_devices_per_circuit": {"TOP": True}}
    off = fx.run_fixture(
        tmp_path,
        "percirc",
        _DEFAULT_EXTRACTED,
        fx.reference_card(fx.CHAINED_OHM),
        {**options, "apply_resistor_fixed_offset": False},
    )
    assert off["status"] == "match"
    on = fx.run_fixture(
        tmp_path,
        "percirc_on",
        _DEFAULT_EXTRACTED,
        fx.reference_card(fx.CHAINED_OHM),
        options,
    )
    assert on["status"] == "mismatch"


def _inline_run(tmp_path, options: dict) -> dict:
    """`layout.file` shape over the drawn three-primitive chain, against a
    reference stating the raw body resistance."""
    gds = _write_series_res_high_po_gds(
        tmp_path / "chain.gds", segments=fx.SEGMENTS, l_um=fx.SEGMENT_L_UM
    )
    request = {
        "layout": {"file": gds, "deck": "sky130"},
        "reference": {
            "netlist": _write(
                tmp_path / "inline_ref.spice",
                fx.reference_card(fx.SEGMENTS * fx.BODY_OHM),
            )
        },
        "options": options,
    }
    return run_lvs(_write_request(tmp_path / "inline.json", request))


def test_inline_extraction_honours_the_option(tmp_path):
    """`layout.file` shape: inline extraction is told to leave the head term
    out, and no post-combine correction adds it back, so the raw body
    resistance of the folded chain is what is compared."""
    report = _inline_run(tmp_path, _OFF)
    assert report["status"] == "match", report["mismatches"]
    assert report["counts"]["devices"]["matched"] == 1
    assert fx.fold_entries(report) == []


def test_inline_extraction_default_still_charges_one_head_term(tmp_path):
    """Negative control for the inline shape: without the option the folded
    chain carries exactly one head term (issue #559), so the raw-body
    reference mismatches by one head term."""
    report = _inline_run(tmp_path, _ON)
    assert report["status"] == "mismatch"
    assert fx.r_property(report)["layout"] == pytest.approx(
        fx.SEGMENTS * fx.BODY_OHM + fx.HEAD_OHM
    )


# ---------------------------------------------------------------------------
# `device.series_fold_offset_absorbed` describes the run it is emitted in
# ---------------------------------------------------------------------------


def test_fold_offset_warning_is_not_emitted_without_the_correction(tmp_path):
    """AC: no correction applied -> no head term charged -> nothing to
    disclose. The same fold with the correction on is disclosed."""
    off = fx.run_fixture(
        tmp_path, "off", _DEFAULT_EXTRACTED, fx.reference_card(fx.CHAINED_OHM), _OFF
    )
    assert fx.fold_entries(off) == []
    on = fx.run_fixture(
        tmp_path, "on", _DEFAULT_EXTRACTED, fx.reference_card(fx.CHAINED_OHM), _ON
    )
    assert len(fx.fold_entries(on)) == 1


def test_fold_offset_warning_states_both_extraction_pairings(tmp_path):
    """Issue point 3: on a default-extracted netlist the compared value is
    the chained value plus one more head term, not the chained value minus
    (N-1) head terms. The disclosure now says which value each pairing
    produces instead of asserting the deferred pairing's arithmetic for every
    run."""
    report = fx.run_fixture(
        tmp_path, "text", _DEFAULT_EXTRACTED, fx.reference_card(fx.CHAINED_OHM), _ON
    )
    (entry,) = fx.fold_entries(report)
    text = entry["description"]
    assert f"charged the head term ({fx.HEAD_OHM!r} ohm" in text
    assert "--defer-resistor-fixed-offset" in text
    assert "was not charged to the compare" in text
    assert "default-extracted" in text
    assert f"final layout R of {fx.CHAINED_OHM + fx.HEAD_OHM:.12g} ohm" in text
    assert "adding one more head term" in text
    assert "options.apply_resistor_fixed_offset" in text
    # The details keys keep their values.
    assert entry["details"]["folded_primitives"] == fx.SEGMENTS
    assert entry["details"]["absorbed_offset_ohm"] == pytest.approx(
        (fx.SEGMENTS - 1) * fx.HEAD_OHM
    )
    assert entry["details"]["fraction_of_r"] == pytest.approx(
        (fx.SEGMENTS - 1) * fx.HEAD_OHM / (fx.CHAINED_OHM + fx.HEAD_OHM)
    )


def test_fold_warning_accounts_for_sg13g2_width_correction(tmp_path):
    layout = (
        ".SUBCKT TOP A B BULK\n"
        "X$1 A MID BULK rsil r=999.099 L=10U W=1U\n"
        "X$2 MID B BULK rsil r=999.099 L=10U W=1U\n.ENDS\n"
    )
    reference = ".SUBCKT TOP A B BULK\nR1 A B BULK 1998.198 rsil L=20U W=1U\n.ENDS\n"
    report = fx.run_fixture(
        tmp_path, "rsil", layout, reference, _ON, layout_deck="sg13g2"
    )
    compared = fx.r_property(report)["layout"]
    assert compared == pytest.approx(1998.198 / 1.01 + 9)
    (entry,) = fx.fold_entries(report)
    assert "W / (W + width_offset_um)" in entry["description"]
    assert "width_offset_um = 0.01" in entry["description"]
    assert f"{compared:.12g} ohm" in entry["description"]
    assert entry["details"]["absorbed_offset_ohm"] == pytest.approx(9)
    uncorrected = fx.run_fixture(
        tmp_path, "written", layout, reference, _OFF, layout_deck="sg13g2"
    )
    assert uncorrected["status"] == "match"
    assert fx.fold_entries(uncorrected) == []
