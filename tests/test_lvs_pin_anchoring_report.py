"""The ``top_level_pin_anchoring`` report block of ``run_lvs`` (issue #8197).

``options.anchor_top_level_pins`` is deliberately the *request* echo (``null``
when omitted) so a committed report round-trips into ``--rerun``, which left
"did top-level pin anchoring run?" answerable only by pinning the informational
``topology.top_level_pins_anchored`` entry in ``mismatches[]``. The block names
the effective setting and the anchored-pin count instead. Lives apart from
``test_lvs.py`` to respect the file-size ratchet.
"""

from __future__ import annotations

import json

import pytest

import test_lvs as base
import test_lvs_repeated_label as repeated
from klayout_tools.lvs import rerun_lvs_report, run_lvs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_ANCHORED = "topology.top_level_pins_anchored"


@pytest.fixture
def tmp_path(tmp_path):
    """Seed a ``.git`` marker like ``test_lvs.py``'s own override (issue
    #2659), so a committed report records a ``scope: "repo"`` layout that
    ``--rerun`` can locate."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _disclosure(report: dict) -> dict | None:
    """The run's single ``topology.top_level_pins_anchored`` entry, or ``None``."""
    return next((m for m in report["mismatches"] if m["category"] == _ANCHORED), None)


def _assert_count_agrees_with_disclosure(report: dict) -> None:
    """The named count is the disclosure entry's own ``details.pin_count`` --
    the number every case below checks the block against, on either pass."""
    count = report["top_level_pin_anchoring"]["anchored_pin_count"]
    entry = _disclosure(report)
    assert count == (entry["details"]["pin_count"] if entry else 0)


def _plain_element_request(tmp_path) -> dict:
    layout = base._write(tmp_path / "layout.spice", base._INVERTER_SPICE)
    reference = base._write(tmp_path / "ref.spice", base._INVERTER_SPICE)
    return {
        "layout": {"netlist": layout, "top": "inv"},
        "reference": {"netlist": reference, "top": "inv"},
    }


def test_gate_level_default_reports_enabled_and_the_disclosure_count(tmp_path):
    """Issue #8197: the option omitted on a ``gate-level-verilog`` reference
    -- the form's default is on -- reports ``enabled: true`` and the count the
    disclosure entry carries, while ``options.anchor_top_level_pins`` stays
    the ``null`` request echo it was."""
    report = run_lvs(base._macro_bus_request(tmp_path))

    assert report["status"] == "match"
    assert report["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 5,
    }
    assert _disclosure(report)["details"]["pin_count"] == 5
    assert report["options"]["anchor_top_level_pins"] is None
    base._assert_lvs_report_conforms(report)


def test_gate_level_count_agrees_with_the_disclosure_on_a_mismatch(tmp_path):
    """Anchoring that *refuses* a pairing (the bit-reversed bus) still states
    what it asserted: the count is not a count of pins that agreed."""
    report = run_lvs(
        base._macro_bus_request(tmp_path, base._MACRO_BUS_LAYOUT_SPICE_REVERSED)
    )

    assert report["status"] == "mismatch"
    assert report["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 5,
    }
    _assert_count_agrees_with_disclosure(report)


def test_gate_level_explicit_false_reports_disabled_and_zero(tmp_path):
    report = run_lvs(base._macro_bus_request(tmp_path, anchor_top_level_pins=False))

    assert report["status"] == "match"
    assert report["top_level_pin_anchoring"] == {
        "enabled": False,
        "anchored_pin_count": 0,
    }
    assert report["options"]["anchor_top_level_pins"] is False
    assert _disclosure(report) is None
    assert _ANCHORED not in report["category_counts"]


def test_plain_element_reference_defaults_to_disabled_and_opts_in(tmp_path):
    """A SPICE form's default is off; an explicit ``true`` turns it on and the
    count follows the disclosure entry (``A``, ``VGND``, ``VPWR``, ``Y``)."""
    request = _plain_element_request(tmp_path)

    default = run_lvs(json.dumps(request))
    assert default["status"] == "match"
    assert default["top_level_pin_anchoring"] == {
        "enabled": False,
        "anchored_pin_count": 0,
    }
    assert default["options"]["anchor_top_level_pins"] is None

    request["options"] = {"anchor_top_level_pins": True}
    opted_in = run_lvs(json.dumps(request))
    assert opted_in["status"] == "match"
    assert opted_in["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 4,
    }
    assert _disclosure(opted_in)["details"]["pins"] == ["A", "VGND", "VPWR", "Y"]
    assert opted_in["options"]["anchor_top_level_pins"] is True


def test_enabled_with_no_shared_pin_name_reports_zero_and_no_disclosure(tmp_path):
    """``enabled`` and the count are independent: anchoring ran but found no
    name present on both sides, so nothing was asserted and -- as before --
    no entry is emitted. A boolean-only field could not tell this from a
    run that anchored."""
    renamed = base._MACRO_BUS_LAYOUT_SPICE.replace(
        ".subckt top din[3] din[2] din[1] din[0] dout", ".subckt top a3 a2 a1 a0 z"
    ).replace("X1 din[0] din[1] din[2] din[3] dout", "X1 a0 a1 a2 a3 z")
    report = run_lvs(base._macro_bus_request(tmp_path, renamed))

    assert report["status"] == "match"
    assert report["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 0,
    }
    assert _disclosure(report) is None
    assert report["mismatches"] == []


def test_netgen_engine_reports_disabled_and_zero(tmp_path, monkeypatch):
    """The netgen engine has no ``same_nets`` hook to anchor through, so it
    never reports anchoring whatever the request or form resolved to."""
    base._stub_netgen_subprocess(monkeypatch, log_text=base._NETGEN_MATCH_LOG)
    report = run_lvs(base._netgen_request(tmp_path))

    assert report["engine"] == "netgen"
    assert report["status"] == "match"
    assert report["top_level_pin_anchoring"] == {
        "enabled": False,
        "anchored_pin_count": 0,
    }
    base._assert_lvs_report_conforms(report)


def test_netgen_engine_does_not_inherit_the_gate_level_default(tmp_path, monkeypatch):
    """The ``gate-level-verilog`` form's default-on is resolved before the
    engine branches, so it is ``true`` for a netgen request too -- the block
    must still say the engine did not anchor."""
    base._stub_netgen_subprocess(monkeypatch, log_text=base._NETGEN_MATCH_LOG)
    request = json.loads(base._macro_bus_request(tmp_path))
    request["engine"] = "netgen"

    report = run_lvs(base._write_request(tmp_path / "netgen.json", request))

    assert report["engine"] == "netgen"
    assert report["options"]["anchor_top_level_pins"] is None
    assert report["top_level_pin_anchoring"] == {
        "enabled": False,
        "anchored_pin_count": 0,
    }
    assert _disclosure(report) is None


def test_rerun_of_a_report_committed_before_the_block_does_not_drift(tmp_path):
    """``--rerun`` on a committed report that predates the block: the fresh
    run's richer report is not drift, and the fresh report carries the block."""
    committed = run_lvs(base._macro_bus_request(tmp_path))
    del committed["top_level_pin_anchoring"]
    report_path = tmp_path / "lvs.json"
    base._write_report(report_path, committed)

    result = rerun_lvs_report(str(report_path))

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 5,
    }


def test_repeated_label_retry_pass_count_agrees_with_the_disclosure(tmp_path):
    """Issue #4798's retry reports the *retry's* anchors with the retry's
    disclosure: with anchoring on, the one non-family pin is counted; with it
    off, the retry-only entry (``pin_count: 0``) agrees with the ``0``."""
    (tmp_path / "on").mkdir()
    anchored = repeated._repeated_label_report(
        tmp_path / "on",
        repeated._REPEATED_LABEL_LAYOUT_SPICE,
        repeated._REPEATED_LABEL_REFERENCE_SPICE,
    )
    assert anchored["status"] == "match"
    assert anchored["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 1,
    }
    entry = _disclosure(anchored)
    assert entry["details"]["pin_count"] == 1
    assert entry["details"]["pins"] == ["VSS"]
    assert entry["details"]["repeated_label_pin_families"] == ["DOUT", "PAD"]

    (tmp_path / "off").mkdir()
    unanchored = repeated._repeated_label_report(
        tmp_path / "off",
        repeated._REPEATED_LABEL_LAYOUT_SPICE,
        repeated._REPEATED_LABEL_REFERENCE_SPICE,
        anchor_top_level_pins=False,
    )
    assert unanchored["status"] == "match"
    assert unanchored["top_level_pin_anchoring"] == {
        "enabled": False,
        "anchored_pin_count": 0,
    }
    assert _disclosure(unanchored)["details"]["pin_count"] == 0


def test_tolerance_repass_count_agrees_with_the_disclosure(tmp_path):
    """The ``options.parameter_tolerance`` second pass re-declares the
    anchors on a fresh comparer; the reported count is that pass's own."""
    report = base._tolerance_report(
        tmp_path,
        base._PASSIVE_ONLY_CAPS_SPICE,
        base._PASSIVE_ONLY_CAPS_REFERENCE_SPICE,
        top="caps",
        options={"parameter_tolerance": 0.001, "anchor_top_level_pins": True},
    )

    assert report["status"] == "match"
    assert report["category_counts"][base.lvs.CATEGORY_DEVICE_PARAMETER_TOLERATED] == 3
    assert report["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 2,
    }
    _assert_count_agrees_with_disclosure(report)
