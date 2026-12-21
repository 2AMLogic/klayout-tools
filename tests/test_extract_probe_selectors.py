"""``probe:<name>`` net selectors for ``--critical-net`` / ``--parasitics-net``
(issue #10207).

An unlabelled net's only name is the ``\\$N`` placeholder the extractor
assigns, which is unknown until an extraction has run. A named ``--probe``
already resolves "the net under this point" inside a run; these tests pin
that the same probe can *select* that net for the parasitics passes of the
same run -- no prior extraction, no caller-supplied placeholder -- for both
selector lists, through the CLI and the request document, and that a probe
which cannot resolve is an error raised before any parasitics is computed.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import klayout_tools.extract as extract_module
from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.extract_netselect import (
    ExactNetSelectors,
    NetSelectors,
    split_exact_net_selectors,
)
from test_extract import (
    _extract_error_message,
    _extract_request_document,
    _make_lateral_coupling_layout,
    _run_extract_json,
    _write_gds,
)

_A_DRAIN = {"name": "a_drain", "layer": "metal0", "x": 1.8, "y": 0.5}
_B_DRAIN = {"name": "b_drain", "layer": "metal0", "x": 7.8, "y": 0.5}
_VIC = {"name": "vic", "layer": "metal1", "x": 3.1, "y": 0.5}
_AGR = {"name": "agr", "layer": "metal1", "x": 1.0, "y": 0.5}


def _make_two_drain_layout(drain_b_label: str | None = None) -> kdb.Layout:
    """Two sky130 NMOS devices whose drains are the two nets of interest.

    Device A's drain (li1 around x=1.8 um) is never labelled, so it keeps
    KLayout's ``\\$N`` placeholder; device B's drain (x=7.8 um) is labelled
    only when ``drain_b_label`` is given. Both drains carry a device
    terminal, so the purge keeps them; neither is addressable by a stable
    name unless labelled.
    """
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer, datatype, text, x, y):
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )

    def build_nmos(x0, gate_label, drain_label, source_label):
        draw(65, 20, kdb.Box(x0, 0, x0 + 2000, 1000))  # diff.drawing (active)
        draw(66, 20, kdb.Box(x0 + 800, -200, x0 + 1200, 1300))  # poly.drawing
        draw(66, 44, kdb.Box(x0 + 100, 300, x0 + 300, 700))  # licon1 (S)
        draw(67, 20, kdb.Box(x0, 200, x0 + 400, 800))  # li1 (S)
        draw(66, 44, kdb.Box(x0 + 1700, 300, x0 + 1900, 700))  # licon1 (D)
        draw(67, 20, kdb.Box(x0 + 1600, 200, x0 + 2000, 800))  # li1 (D)
        draw(66, 44, kdb.Box(x0 + 900, 1000, x0 + 1100, 1200))  # licon1 (G)
        draw(67, 20, kdb.Box(x0 + 850, 950, x0 + 1150, 1250))  # li1 (G)
        label(67, 5, source_label, x0 + 200, 500)
        if drain_label is not None:
            label(67, 5, drain_label, x0 + 1800, 500)
        label(67, 5, gate_label, x0 + 1000, 1100)

    build_nmos(0, "AG", None, "AS")
    build_nmos(6000, "BG", drain_b_label, "BS")
    return layout


def _probe_by_name(report):
    return {entry["name"]: entry for entry in report["probes"]}


def _two_drain_run(tmp_path, name, **kwargs):
    path = _write_gds(_make_two_drain_layout(), tmp_path / f"{name}.gds")
    return run_extract(
        path,
        "sky130",
        output=str(tmp_path / f"{name}.spice"),
        parasitics=True,
        probes=kwargs.pop("probes", [_A_DRAIN, _B_DRAIN]),
        **kwargs,
    )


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


# ---------------------------------------------------------------------------
# Errors: unknown probe, unresolved probe -- before parasitics computation
# ---------------------------------------------------------------------------


def test_probe_selector_without_parasitics_is_an_error():
    with pytest.raises(
        ExtractError, match=r"--critical-net probe:'nd'.*requires --parasitics"
    ):
        run_extract("/nonexistent.gds", "sky130", critical_nets=["probe:nd"])
    with pytest.raises(
        ExtractError, match=r"--parasitics-net probe:'nd'.*requires --parasitics"
    ):
        run_extract("/nonexistent.gds", "sky130", parasitics_nets=["probe:nd"])


def test_probe_selector_naming_no_probe_errors_before_any_extraction(tmp_path):
    """An unknown probe name is caught up front: the layout is never read,
    so a nonexistent path is not what the error is about."""
    with pytest.raises(ExtractError, match=r"probe:'nope' names no --probe") as excinfo:
        run_extract(
            "/nonexistent.gds",
            "sky130",
            parasitics=True,
            probes=[_A_DRAIN],
            parasitics_nets=["probe:nope"],
        )
    message = str(excinfo.value)
    assert "--probe 'name=nope" in message
    assert "'a_drain'" in message  # the probes this request does define

    with pytest.raises(ExtractError, match=r"no --probe was given"):
        run_extract(
            "/nonexistent.gds", "sky130", parasitics=True, critical_nets=["probe:x"]
        )


def test_probe_selector_finding_no_net_errors_before_parasitics_compute(
    tmp_path, monkeypatch
):
    """A probe on empty space selects nothing: an error, raised before the
    expensive pass starts -- never a silently broadened or re-targeted run."""
    computed = []
    monkeypatch.setattr(
        extract_module,
        "_compute_parasitics",
        lambda *args, **kwargs: computed.append(args),
    )
    void = {"name": "void", "layer": "metal0", "x": 50.0, "y": 50.0}
    with pytest.raises(ExtractError, match=r"probe:'void' found no net") as excinfo:
        _two_drain_run(
            tmp_path,
            "void",
            probes=[_A_DRAIN, void],
            parasitics_nets=["probe:a_drain", "probe:void"],
        )
    message = str(excinfo.value)
    assert "x=50.0" in message and "y=50.0" in message and "metal0" in message
    assert computed == []


def test_probe_on_a_purged_wire_cannot_select(tmp_path):
    """A probe over a wire the extractor dropped as floating is `found:
    false`, so naming it is the same unresolved-probe error -- it cannot
    fall back to some other net."""
    layout = _make_two_drain_layout()
    # A bare li1 stub touching nothing: no pin, terminal or label.
    layout.cell("TOP").shapes(layout.layer(67, 20)).insert(
        kdb.Box(20000, 0, 22000, 500)
    )
    path = _write_gds(layout, tmp_path / "floating.gds")
    with pytest.raises(ExtractError, match=r"probe:'stub' found no net"):
        run_extract(
            path,
            "sky130",
            output=str(tmp_path / "floating.spice"),
            parasitics=True,
            probes=[{"name": "stub", "layer": "metal0", "x": 21.0, "y": 0.25}],
            parasitics_nets=["probe:stub"],
        )


def test_unresolved_probe_selector_through_the_cli_exits_one(tmp_path, capsys):
    path = str(_write_gds(_make_two_drain_layout(), tmp_path / "two.gds"))
    message = _extract_error_message(
        capsys,
        [
            path,
            "--deck",
            "sky130",
            "-o",
            str(tmp_path / "two.spice"),
            "--parasitics",
            "--probe",
            "name=void,layer=metal0,x=50,y=50",
            "--parasitics-net",
            "probe:void",
        ],
    )
    assert "probe:'void'" in message and "found no net" in message


# ---------------------------------------------------------------------------
# A literal net whose name collides with the selector syntax
# ---------------------------------------------------------------------------


def test_literal_prefix_addresses_a_net_named_like_a_selector(tmp_path):
    """Device B's drain carries the label text ``probe:nd``; the probe ``nd``
    sits on device A's unlabelled drain. ``probe:nd`` selects A's drain,
    ``literal:probe:nd`` selects B's -- one spelling, one intent."""
    path = _write_gds(
        _make_two_drain_layout(drain_b_label="probe:nd"), tmp_path / "collide.gds"
    )

    by_probe = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "by_probe.spice"),
        parasitics=True,
        probes=[{"name": "nd", "layer": "metal0", "x": 1.8, "y": 0.5}],
        parasitics_nets=["probe:nd"],
    )
    a = _probe_by_name(by_probe)["nd"]
    assert a["net"] == "\\$2"
    assert [e["net"] for e in by_probe["parasitics"]["nets"]] == ["\\$2"]
    assert by_probe["parasitics"]["parasitics_net_probes"] == {
        "nd": {"net": "\\$2", "net_id": 2}
    }

    literal = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "literal.spice"),
        parasitics=True,
        probes=[{"name": "nd", "layer": "metal0", "x": 1.8, "y": 0.5}],
        parasitics_nets=["literal:probe:nd"],
    )
    assert [e["net"] for e in literal["parasitics"]["nets"]] == ["probe:nd"]
    # An escaped list is echoed as the concrete names it resolved to.
    assert literal["parasitics"]["parasitics_nets"] == ["probe:nd"]
    assert "parasitics_net_probes" not in literal["parasitics"]

    # Without the escape there is no probe called `probe:nd`: an error, not
    # a silent match on the label.
    with pytest.raises(ExtractError, match=r"probe:'probe:nd' names no --probe"):
        run_extract(
            path,
            "sky130",
            output=str(tmp_path / "x.spice"),
            parasitics=True,
            probes=[{"name": "nd", "layer": "metal0", "x": 1.8, "y": 0.5}],
            parasitics_nets=["probe:probe:nd"],
        )


def test_split_exact_net_selectors():
    plain = split_exact_net_selectors(["VIC", "\\$3"])
    assert plain == ExactNetSelectors(names=("VIC", "\\$3"), probes=(), resolved=False)
    mixed = split_exact_net_selectors(
        ["VIC", "probe:nd", "literal:probe:nd", "literal:literal:x", "probe:"]
    )
    assert mixed == ExactNetSelectors(
        names=("VIC", "probe:nd", "literal:x"),
        probes=("nd", ""),
        resolved=True,
    )
    assert split_exact_net_selectors(None) == ExactNetSelectors()
    assert not ExactNetSelectors() and bool(mixed)


# ---------------------------------------------------------------------------
# Interaction with the pattern selectors
# ---------------------------------------------------------------------------


def test_probe_selectors_do_not_satisfy_strict_net_patterns():
    """`--strict-net-patterns` governs globs; a probe selector is strict on
    its own and does not make the flag meaningful."""
    with pytest.raises(ExtractError, match=r"--strict-net-patterns requires"):
        run_extract(
            "/nonexistent.gds",
            "sky130",
            parasitics=True,
            probes=[_A_DRAIN],
            critical_nets=["probe:a_drain"],
            strict_net_patterns=True,
        )


def test_patterns_never_interpret_the_probe_prefix(tmp_path):
    """A glob is a glob: `probe:*` matches nets literally spelled that way,
    and never resolves a probe (the fixture has a probe named `nd`)."""
    path = _write_gds(
        _make_two_drain_layout(drain_b_label="probe:nd"), tmp_path / "glob.gds"
    )
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "glob.spice"),
        parasitics=True,
        probes=[{"name": "nd", "layer": "metal0", "x": 1.8, "y": 0.5}],
        parasitics_net_patterns=["probe:*"],
    )
    assert [e["net"] for e in report["parasitics"]["nets"]] == ["probe:nd"]
    assert "parasitics_net_probes" not in report["parasitics"]


# ---------------------------------------------------------------------------
# CLI / request-document parity
# ---------------------------------------------------------------------------


def test_probe_selector_cli_flag_and_request_document_match(tmp_path, capsys):
    path = str(_write_gds(_make_two_drain_layout(), tmp_path / "two.gds"))
    output = tmp_path / "two.spice"

    argv_code, argv_report = _run_extract_json(
        capsys,
        [
            path,
            "--deck",
            "sky130",
            "-o",
            str(output),
            "--parasitics",
            "--probe",
            "name=a_drain,layer=metal0,x=1.8,y=0.5",
            "--probe",
            "name=b_drain,layer=metal0,x=7.8,y=0.5",
            "--parasitics-net",
            "probe:a_drain",
            "--critical-net",
            "probe:b_drain",
        ],
    )
    request = _extract_request_document(path, output)
    request.update(
        {
            "parasitics": True,
            "probes": [_A_DRAIN, _B_DRAIN],
            "parasitics_nets": ["probe:a_drain"],
            "critical_nets": ["probe:b_drain"],
        }
    )
    request_path = tmp_path / "extract.request.json"
    request_path.write_text(json.dumps(request))
    request_code, request_report = _run_extract_json(capsys, [str(request_path)])

    assert argv_code == request_code == 0
    assert argv_report["parasitics"]["parasitics_nets"] == ["\\$2"]
    assert argv_report["parasitics"]["critical_nets"] == ["\\$4"]
    argv_report.pop("timing"), request_report.pop("timing")
    assert request_report == argv_report


def test_probe_selector_unknown_probe_through_the_cli_exits_one(tmp_path, capsys):
    path = str(_write_gds(_make_two_drain_layout(), tmp_path / "two.gds"))
    message = _extract_error_message(
        capsys,
        [
            path,
            "--deck",
            "sky130",
            "--parasitics",
            "--probe",
            "name=a_drain,layer=metal0,x=1.8,y=0.5",
            "--parasitics-net",
            "probe:typo",
        ],
    )
    assert "probe:'typo'" in message and "'a_drain'" in message


# ---------------------------------------------------------------------------
# Unit level: `NetSelectors.resolve` against the evaluated probe rows
# ---------------------------------------------------------------------------


class _Net:
    def __init__(self, name, cluster_id):
        self._name = name
        self.cluster_id = cluster_id

    def expanded_name(self):
        return self._name


class _Circuit:
    def __init__(self, *nets):
        self._nets = nets

    def each_net(self):
        return iter(self._nets)


class _Deck:
    substrate_net = "VSS"


def _found(name, net, cluster_id):
    return {
        "name": name,
        "found": True,
        "net": net,
        "cluster_id": cluster_id,
        "x_um": 0.0,
        "y_um": 0.0,
        "layer": "metal1",
    }


def test_resolve_translates_probe_cluster_ids_to_the_selector_spelling():
    """The association is keyed on the probe's ``cluster_id`` and reports the
    escaped identity spelling the selector lists compare against."""
    circuit = _Circuit(_Net("$7", 7), _Net("out", 9))
    selectors = NetSelectors(
        critical_exact=ExactNetSelectors(probes=("n",), resolved=True),
        parasitics_exact=ExactNetSelectors(probes=("o",), resolved=True),
    )
    critical, parasitics = selectors.resolve(
        circuit,
        _Deck(),
        None,
        None,
        probe_results=[_found("n", "$7", 7), _found("o", "out", 9)],
    )
    assert critical == frozenset({"\\$7"})
    assert parasitics == frozenset({"out"})
    assert selectors.critical_probe_nets == {"n": {"net": "\\$7", "net_id": 7}}
    assert selectors.parasitics_probe_nets == {"o": {"net": "out", "net_id": 9}}
    assert selectors.echo() == {
        "critical_net_probes": {"n": {"net": "\\$7", "net_id": 7}},
        "parasitics_net_probes": {"o": {"net": "out", "net_id": 9}},
    }


def test_resolve_refuses_an_ineligible_probe_net():
    """A probe on the deck's substrate net finds a net the passes never
    select: an error naming it, not a silent skip."""
    circuit = _Circuit(_Net("VSS", 1), _Net("out", 9))
    selectors = NetSelectors(
        critical_exact=ExactNetSelectors(probes=("sub",), resolved=True)
    )
    with pytest.raises(ValueError, match=r"probe:'sub'.*'VSS'.*substrate"):
        selectors.resolve(
            circuit,
            _Deck(),
            None,
            None,
            probe_results=[_found("sub", "VSS", 1)],
        )


def test_resolve_warns_when_same_named_islands_share_the_probed_spelling():
    """Two distinct nets labelled alike share one identity spelling, so a
    probe on either selects both -- said out loud, as naming it would."""
    circuit = _Circuit(_Net("Y", 2), _Net("Y", 5), _Net("other", 8))
    selectors = NetSelectors(
        parasitics_exact=ExactNetSelectors(probes=("y",), resolved=True)
    )
    _, parasitics = selectors.resolve(
        circuit, _Deck(), None, None, probe_results=[_found("y", "Y", 5)]
    )
    assert parasitics == frozenset({"Y"})
    assert len(selectors.warnings) == 1
    assert "probe:'y'" in selectors.warnings[0]
    assert "2 distinct nets" in selectors.warnings[0]
    assert "net_id 5" in selectors.warnings[0]


def test_resolve_without_the_needed_probe_row_is_an_error():
    selectors = NetSelectors(
        parasitics_exact=ExactNetSelectors(probes=("gone",), resolved=True)
    )
    with pytest.raises(ValueError, match=r"probe:'gone' names no --probe"):
        selectors.resolve(_Circuit(), _Deck(), None, None, probe_results=[])
