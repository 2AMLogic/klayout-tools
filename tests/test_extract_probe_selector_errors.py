"""Errors, the ``literal:`` escape, CLI/request parity and unit-level
resolution for the ``probe:<name>`` net selectors (issue #10207).

Selection behaviour and the report association are pinned in
``test_extract_probe_selectors.py``.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import klayout_tools.extract as extract_module
from _extract_probe_selector_support import (
    _A_DRAIN,
    _B_DRAIN,
    _make_two_drain_layout,
    _probe_by_name,
    _two_drain_run,
)
from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.extract_netselect import (
    ExactNetSelectors,
    NetSelectors,
    split_exact_net_selectors,
)
from test_extract import (
    _extract_error_message,
    _extract_request_document,
    _run_extract_json,
    _write_gds,
)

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
