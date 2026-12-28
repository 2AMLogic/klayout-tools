"""``probe:<name>`` net selectors for ``--critical-net`` / ``--parasitics-net``
(issue #10207).

An unlabelled net's only name is the ``\\$N`` placeholder the extractor
assigns, which is unknown until an extraction has run. A named ``--probe``
already resolves "the net under this point" inside a run; these tests pin
that the same probe can *select* that net for the parasitics passes of the
same run -- no prior extraction, no caller-supplied placeholder -- for both
selector lists, through the CLI and the request document, and that a probe
which cannot resolve is an error raised before any parasitics is computed.

Errors, the ``literal:`` escape, CLI/request parity and the unit level live
in ``test_extract_probe_selector_errors.py``.
"""

from __future__ import annotations

import pytest

from _extract_probe_selector_support import _probe_by_name, _two_drain_run
from klayout_tools.extract import run_extract
from test_extract import _make_lateral_coupling_layout, _write_gds

_VIC = {"name": "vic", "layer": "metal1", "x": 3.1, "y": 0.5}
_AGR = {"name": "agr", "layer": "metal1", "x": 1.0, "y": 0.5}


def _lateral_run(tmp_path, name, **kwargs):
    path = _write_gds(_make_lateral_coupling_layout(), tmp_path / f"{name}.gds")
    return run_extract(
        path,
        "sky130",
        output=str(tmp_path / f"{name}.spice"),
        parasitics=True,
        probes=[_VIC, _AGR],
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Ground-pass scoping: --parasitics-net probe:<name>
# ---------------------------------------------------------------------------


def test_probe_selects_an_unlabelled_net_for_the_ground_pass(tmp_path):
    """The issue's gap: one run, a probe on an unlabelled net, and that net
    -- and not the layout's other unlabelled net -- is measured."""
    full = _two_drain_run(tmp_path, "full")
    scoped = _two_drain_run(tmp_path, "scoped", parasitics_nets=["probe:a_drain"])

    probes = _probe_by_name(scoped)
    a, b = probes["a_drain"], probes["b_drain"]
    assert a["found"] and b["found"]
    # Both targeted nets are genuinely unlabelled: placeholder names only.
    assert a["net"].startswith("\\$") and b["net"].startswith("\\$")
    assert a["cluster_id"] != b["cluster_id"]

    para = scoped["parasitics"]
    assert para["parasitics_nets"] == [a["net"]]
    assert [(e["net"], e["net_id"]) for e in para["nets"]] == [
        (a["net"], a["cluster_id"])
    ]
    assert b["net"] not in {e["net"] for e in para["nets"]}

    # Scoping changes which nets are measured, never how.
    full_a = next(
        e for e in full["parasitics"]["nets"] if e["net_id"] == a["cluster_id"]
    )
    assert para["nets"][0]["capacitance_ff"] == full_a["capacitance_ff"]
    assert para["nets"][0]["resistance_ohm"] == full_a["resistance_ohm"]
    assert para["c_count"] < full["parasitics"]["c_count"]

    # The written SPICE carries only the probed net's ground capacitor.
    c_lines = [
        ln
        for ln in (tmp_path / "scoped.spice").read_text().splitlines()
        if ln.startswith("C") and not ln.startswith("Ccc_")
    ]
    assert len(c_lines) == 1


def test_probe_selector_needs_no_prior_run_or_placeholder(tmp_path):
    """The caller never spells the placeholder: a `--parasitics-net` given
    the placeholder itself is the old two-pass workaround, and is not what
    selected the net here (the request echo carries the probe's net)."""
    report = _two_drain_run(tmp_path, "scoped", parasitics_nets=["probe:b_drain"])
    b = _probe_by_name(report)["b_drain"]
    assert report["parasitics"]["parasitics_nets"] == [b["net"]]
    assert report["parasitics"]["parasitics_net_probes"] == {
        "b_drain": {"net": b["net"], "net_id": b["cluster_id"]}
    }
    assert not any("--parasitics-net" in w for w in report["warnings"])


# ---------------------------------------------------------------------------
# Critical-net selection: --critical-net probe:<name>
# ---------------------------------------------------------------------------


def test_probe_selects_a_critical_net_through_the_lateral_pass(tmp_path):
    """A probe-selected critical net gets exactly the lateral coupling the
    same net named directly gets."""
    by_name = _lateral_run(tmp_path, "by_name", critical_nets=["VIC"])["parasitics"]
    by_probe = _lateral_run(tmp_path, "by_probe", critical_nets=["probe:vic"])[
        "parasitics"
    ]

    assert by_probe["critical_nets"] == ["VIC"]
    assert by_probe["lateral_coupling"] == by_name["lateral_coupling"] == "computed"
    assert by_probe["cc_count"] == by_name["cc_count"] == 1
    assert by_probe["total_coupling_capacitance_ff"] == pytest.approx(0.044)
    assert by_probe["total_coupling_capacitance_ff"] == pytest.approx(
        by_name["total_coupling_capacitance_ff"]
    )
    assert by_probe["nets"] == by_name["nets"]


def test_probe_critical_net_scoped_out_by_the_ground_pass_warns(tmp_path):
    """The existing flag-combination rule still applies to a probe-selected
    critical net: lateral coupling is measured from the ground pass, so a
    critical net the ground scope leaves out is called out by name."""
    report = _lateral_run(
        tmp_path,
        "scoped_out",
        critical_nets=["probe:vic"],
        parasitics_nets=["AGR"],
    )
    scoped_out = [
        w for w in report["warnings"] if "--critical-net" in w and "'VIC'" in w
    ]
    assert len(scoped_out) == 1
    assert "--parasitics-net" in scoped_out[0]
    assert report["parasitics"]["cc_count"] == 0


def test_probe_selects_both_sides_of_a_coupling_pair(tmp_path):
    """Critical-net selection combined with ground-pass scoping, both by
    probe: the pair couples exactly as when both sides are named."""
    report = _lateral_run(
        tmp_path,
        "both",
        critical_nets=["probe:vic"],
        parasitics_nets=["probe:vic", "probe:agr"],
    )
    para = report["parasitics"]
    assert para["parasitics_nets"] == ["AGR", "VIC"]
    assert para["critical_nets"] == ["VIC"]
    assert para["cc_count"] == 1
    assert para["total_coupling_capacitance_ff"] == pytest.approx(0.044)
    assert para["parasitics_net_probes"] == {
        "vic": {"net": "VIC", "net_id": _probe_by_name(report)["vic"]["cluster_id"]},
        "agr": {"net": "AGR", "net_id": _probe_by_name(report)["agr"]["cluster_id"]},
    }


def test_probe_selection_merges_with_exact_names_and_patterns(tmp_path):
    """Probe-resolved nets join the same set the exact names and the globs
    resolve to, with the echo conventions those already have."""
    para = _lateral_run(
        tmp_path,
        "merged",
        critical_nets=["probe:vic", "FAR"],
        critical_net_patterns=["A*"],
        parasitics_nets=["probe:vic", "FAR", "AGR"],
    )["parasitics"]
    assert para["critical_nets"] == ["AGR", "FAR", "VIC"]
    assert para["critical_net_patterns"] == ["A*"]
    assert para["parasitics_nets"] == ["AGR", "FAR", "VIC"]
    assert para["cc_count"] == 1


def test_probe_selected_unlabelled_net_is_critical(tmp_path):
    """An unlabelled net can be made critical by probe too: the set is the
    resolved net, and the ground pass is scoped to it."""
    report = _two_drain_run(
        tmp_path,
        "crit",
        critical_nets=["probe:a_drain"],
        parasitics_nets=["probe:a_drain"],
    )
    a = _probe_by_name(report)["a_drain"]
    para = report["parasitics"]
    assert para["critical_nets"] == [a["net"]]
    assert para["critical_net_probes"] == {
        "a_drain": {"net": a["net"], "net_id": a["cluster_id"]}
    }
    assert [e["net"] for e in para["nets"]] == [a["net"]]
    assert not any("--critical-net" in w for w in report["warnings"])


# ---------------------------------------------------------------------------
# Report: the association and its agreement with probes[] / nets[]
# ---------------------------------------------------------------------------


def test_probe_association_agrees_with_probe_result_and_net_identity(tmp_path):
    report = _two_drain_run(tmp_path, "assoc", parasitics_nets=["probe:a_drain"])
    a = _probe_by_name(report)["a_drain"]
    nets_by_id = {net["net_id"]: net["name"] for net in report["nets"]}

    association = report["parasitics"]["parasitics_net_probes"]["a_drain"]
    assert association["net"] == a["net"]
    assert association["net_id"] == a["cluster_id"]
    assert nets_by_id[association["net_id"]] == association["net"]
    row = next(e for e in report["parasitics"]["nets"] if e["net"] == a["net"])
    assert row["net_id"] == association["net_id"]


def test_probe_association_fields_are_absent_without_a_probe_selector(tmp_path):
    """Additive fields: a run that names its nets directly, or probes a net
    without selecting by it, carries neither association."""
    probed_only = _two_drain_run(tmp_path, "probed_only", parasitics_nets=["AG"])
    assert "parasitics_net_probes" not in probed_only["parasitics"]
    assert "critical_net_probes" not in probed_only["parasitics"]

    critical = _lateral_run(
        tmp_path, "critical_only", critical_nets=["probe:vic"], parasitics_nets=["VIC"]
    )
    assert "critical_net_probes" in critical["parasitics"]
    assert "parasitics_net_probes" not in critical["parasitics"]


def test_probes_are_reported_once_and_unchanged_under_selection(tmp_path):
    """Selecting by a probe does not alter the standalone `probes[]`
    contract: same rows as a run that only probes."""
    standalone = _two_drain_run(tmp_path, "standalone")
    selected = _two_drain_run(
        tmp_path,
        "selected",
        parasitics_nets=["probe:a_drain"],
        critical_nets=["probe:b_drain"],
    )
    assert selected["probes"] == standalone["probes"]
