"""Pin-pair scoring for ``klt lvs`` ``"engine": "klayout-runset"`` (issue
#5664).

KLayout's own comparer grades a reference pin with no layout counterpart
``Match`` -- the layout pin is *unlabelled*, not mismatched (the shape a
runset global like IHP sg13g2's ``ignore_top_ports_mismatch`` exists to
accept). ``_pin_findings`` must disclose such pairs as ``severity:
"warning"`` instead of scoring them as errors, so the wrapper's verdict
agrees with the engine it wraps. Split out of
``tests/test_lvs_klayout_runset.py`` (whose fixture preamble, shared from
``helpers/lvs_runset_fixtures.py``, this module reuses) for the file-size
ratchet.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

import lvs_tmp_repo
from helpers import lvs_runset_fixtures as fx
from helpers.lvs_runset_fixtures import (
    SPICE_PINNED,
    SPICE_PINNED_EXTRA_DEVICE,
)
from helpers.lvs_runset_fixtures import (
    request as _request,
)
from klayout_tools.cli import main
from klayout_tools.lvs import check_lvs_report, run_lvs
from klayout_tools.lvs_runset_findings import (
    _circuit_findings,
    _classify,
    _pin_findings,
)

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    return fx.install_fake_klayout(monkeypatch, tmp_path)


class _StubPinPair:
    """Minimal ``NetlistCrossReference.PinPair`` stand-in for ``_pin_findings``."""

    def __init__(self, first, second, status):
        self._first, self._second, self._status = first, second, status

    def first(self):
        return self._first

    def second(self):
        return self._second

    def status(self):
        return self._status


class _StubPin:
    def __init__(self, name):
        self.name = name


class _StubXref:
    def __init__(self, pin_pairs):
        self._pin_pairs = pin_pairs

    def each_pin_pair(self, _cp):
        return list(self._pin_pairs)


class _StubCircuitPair:
    """Minimal ``NetlistCrossReference.CircuitPair`` stand-in."""

    def __init__(self, first, second, status):
        self._first, self._second, self._status = first, second, status

    def first(self):
        return self._first

    def second(self):
        return self._second

    def status(self):
        return self._status


class _StubCircuitXref(_StubXref):
    """``_StubXref`` plus one circuit pair, for ``_circuit_findings`` /
    ``_classify``-level tests (no devices or nets beyond pins)."""

    def __init__(self, circuit_pair, pin_pairs):
        super().__init__(pin_pairs)
        self._circuit_pair = circuit_pair

    def each_circuit_pair(self):
        return [self._circuit_pair]

    def each_device_pair(self, _cp):
        return []

    def each_net_pair(self, _cp):
        return []


def _x_status(name):
    return getattr(kdb.NetlistCrossReference, name)


@pytest.mark.parametrize(
    "setting, declared, labelled, missing, warnings",
    [
        (True, "A B", "AB", "", ""),
        ("true", "A B", "A", "B", ""),
        (True, "A B", "", "AB", ""),
        (True, "A A B", "", "AAB", ""),
        (True, "A A B", "A", "AB", ""),
        (True, "", "", "", "ABCD"),
        (False, "A B", "", "", "AB"),
        (False, "A A B", "", "", "AAB"),
        (None, "A B", "", "", "AB"),
    ],
)
def test_requested_top_pin_completeness(
    tmp_path, fake_klayout, capsys, setting, declared, labelled, missing, warnings
):
    def make_pins(layout, reference):
        device = next(layout.top_circuit().each_device())
        for label, terminal in (("A", "G"), ("B", "B")):
            if label in labelled:
                device.net_for_terminal(terminal).name = label
        # Like GF180, synthesize pins on named nets of a pinless top.
        layout.make_top_level_pins()
        reference.make_top_level_pins()

    fake_klayout["netlist_options"]["configure_netlists"] = make_pins
    req = _request(
        tmp_path,
        1,
        spice=f".subckt TOP {declared}\nM1 C A D B NMOS L=0.2u W=0.4u\n.ends\n",
        **({"deck_vars": {"top_lvl_pins": setting}} if setting is not None else {}),
    )
    exit_code = main(["lvs", req, "--format", "json"])
    report = json.loads(capsys.readouterr().out)
    assert exit_code == (3 if missing else 0)
    assert report["status"] == ("mismatch" if missing else "match")
    assert report["error_count"] == len(missing)
    assert report["category_error_counts"].get("pin.unmatched", 0) == len(missing)
    reference_pins = declared.split() or list("ABCD")
    assert report["counts"]["pins"] == {
        "layout": len(labelled),
        "reference": len(reference_pins),
        "matched": len(labelled),
    }
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
    assert report["counts"]["nets"] == {"layout": 4, "reference": 4, "matched": 4}
    rows = report["net_correspondence"]
    assert {r["reference"] for r in rows if r["pin"]} == set(labelled)
    pins = [m for m in report["mismatches"] if m["category"] == "pin.unmatched"]
    assert sorted((m["severity"], m["net"]["reference"]) for m in pins) == sorted(
        [("error", pin) for pin in missing] + [("warning", pin) for pin in warnings]
    )


def test_requested_top_pins_leave_child_pairs_to_the_comparer(tmp_path, fake_klayout):
    def configure(layout, reference):
        top = layout.top_circuit()
        top.connect_pin(
            top.create_pin("A"), next(top.each_device()).net_for_terminal("G")
        )
        child = kdb.Circuit()
        child.name = "CHILD"
        layout.add(child)
        top.create_subcircuit(child, "1")
        # The deck leaves the child's unused A dangling. Its top-level namesake
        # has a successful layout pair.
        ref_child = reference.circuit_by_name("CHILD")
        ref_child.remove_net(ref_child.net_by_name("A"))
        next(reference.top_circuit().each_subcircuit()).disconnect_pin(0)

    fake_klayout["netlist_options"]["configure_netlists"] = configure
    report = run_lvs(
        _request(
            tmp_path,
            1,
            deck_vars={"top_lvl_pins": True},
            spice=".subckt CHILD A\n.ends\n.subckt TOP A\n"
            "M1 C A D B NMOS L=0.2u W=0.4u\nX1 C CHILD\n.ends\n",
        )
    )
    assert report["status"] == "match"
    assert report["counts"]["pins"] == {"layout": 1, "reference": 2, "matched": 1}
    assert [
        (m["category"], m["severity"], m["circuit"]["reference"])
        for m in report["mismatches"]
    ] == [("pin.unmatched", "warning", "CHILD")]


@pytest.mark.parametrize("declared, paired", [("A", 0), ("A A", 1), ("A A", 0)])
def test_required_pin_absent_from_comparison_database(
    tmp_path, fake_klayout, declared, paired
):
    def drop_pins(layout, reference):
        top = reference.top_circuit()
        for pin_id in reversed(range(paired, top.pin_count())):
            top.remove_pin(pin_id)
        if paired:
            device = next(layout.top_circuit().each_device())
            device.net_for_terminal("G").name = "A"
            layout.make_top_level_pins()

    fake_klayout["netlist_options"]["configure_netlists"] = drop_pins
    report = run_lvs(
        _request(
            tmp_path,
            1,
            deck_vars={"top_lvl_pins": True},
            spice=f".subckt TOP {declared}\nM1 C A D B NMOS L=0.2u W=0.4u\n.ends\n",
        )
    )
    assert report["status"] == "mismatch"
    assert report["counts"]["pins"] == {
        "layout": paired,
        "reference": paired,
        "matched": paired,
    }
    missing = len(declared.split()) - paired
    assert report["error_count"] == missing
    assert report["category_error_counts"] == {"pin.unmatched": missing}
    assert [m["net"] for m in report["mismatches"]] == [
        {"layout": None, "reference": "A"}
    ] * missing


def test_unlabelled_layout_pins_are_warnings_and_the_verdict_stays_match(
    tmp_path, fake_klayout
):
    """KLayout grades a reference pin with no layout counterpart ``Match``,
    so ``klt lvs`` must not override the runset's PASS with its own scoring."""
    report = run_lvs(_request(tmp_path, 1, spice=SPICE_PINNED))
    pins = [m for m in report["mismatches"] if m["category"] == "pin.unmatched"]
    assert len(pins) == 4, "one disclosed entry per reference pin"
    assert all(p["severity"] == "warning" for p in pins)
    assert all("graded" in p["description"] for p in pins)
    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert report["category_counts"]["pin.unmatched"] == 4
    assert "pin.unmatched" not in report["category_error_counts"]
    # Structural pin presence stays factual (unchanged by the demotion).
    assert report["counts"]["pins"] == {"layout": 0, "reference": 4, "matched": 0}


def test_unlabelled_layout_pin_report_matches_shipped_schema(tmp_path, fake_klayout):
    import jsonschema

    from klayout_tools.lvs import SCHEMA_VERSION

    schema = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "docs"
            / "schemas"
            / "lvs-response.schema.json"
        ).read_text()
    )
    report = run_lvs(_request(tmp_path, 1, spice=SPICE_PINNED))
    assert report["schema_version"] == SCHEMA_VERSION == 3
    # The demoted findings must conform to the shipped mismatches[] item
    # shape -- `severity` already admits "warning" (additive change only).
    mismatch_schema = {"$ref": "#/$defs/mismatch", "$defs": schema["$defs"]}
    for entry in report["mismatches"]:
        jsonschema.validate(entry, mismatch_schema)
    # ...and the report still round-trips through `klt lvs --check`'s
    # cheap path (hashes incl. the runset itself).
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    result = check_lvs_report(str(path))
    assert result["status"] == "match", [c for c in result["checks"] if not c["match"]]


def test_runset_report_states_that_anchoring_is_off_by_default(tmp_path, fake_klayout):
    """Issue #8197's ``top_level_pin_anchoring`` block reaches this engine
    since #11984 gave it ``options.anchor_top_level_pins``: omitted, it is
    present and says anchoring did not run, and the ``options`` echo carries
    no key the request did not give."""
    report = run_lvs(_request(tmp_path, 1, spice=SPICE_PINNED))

    assert report["engine"] == "klayout-runset"
    assert "anchor_top_level_pins" not in report["options"]
    assert report["top_level_pin_anchoring"] == {
        "enabled": False,
        "anchored_pin_count": 0,
    }
    assert not [
        m
        for m in report["mismatches"]
        if m["category"].startswith("topology.top_level_pin")
    ]


def test_circuit_mismatch_keeps_pin_warnings_from_overriding_the_verdict(
    tmp_path, fake_klayout
):
    """A genuinely failed compare (extra reference device -> circuit pair not
    Match) keeps its verdict even though its pin pairs are graded Match."""
    report = run_lvs(_request(tmp_path, 1, spice=SPICE_PINNED_EXTRA_DEVICE))
    pins = [m for m in report["mismatches"] if m["category"] == "pin.unmatched"]
    assert report["status"] == "mismatch"
    assert report["error_count"] > 0
    assert pins, "pin pairs still disclosed"
    assert all(p["severity"] == "warning" for p in pins)
    other_errors = {
        m["category"]
        for m in report["mismatches"]
        if m["severity"] == "error" and m["category"] != "pin.unmatched"
    }
    assert other_errors, "the real mismatch must still carry errors"


def test_genuine_pin_mismatch_stays_error(tmp_path):
    """A pin pair whose own ``status()`` is not Match/MatchWithWarning keeps
    ``severity: "error"`` -- no regression in failure detection."""
    xref = _StubXref(
        [
            # layout-side pin with no reference counterpart, graded NoMatch:
            _StubPinPair(_StubPin("X"), None, _x_status("NoMatch")),
            # both sides present but graded Mismatch:
            _StubPinPair(_StubPin("A"), _StubPin("B"), _x_status("Mismatch")),
        ]
    )
    cname = {"layout": "SUB", "reference": "SUB"}  # not the top circuit
    out = _pin_findings(xref, None, cname)
    assert [m["severity"] for m in out] == ["error", "error"]
    assert all(m["category"] == "pin.unmatched" for m in out)
    assert out[0]["circuit"] == cname


def test_reference_side_absent_pin_graded_matched_is_also_a_warning(tmp_path):
    """The demotion is by pair grade, not by which side is missing."""
    xref = _StubXref([_StubPinPair(_StubPin("X"), None, _x_status("MatchWithWarning"))])
    out = _pin_findings(xref, None, {"layout": "TOP", "reference": "TOP"})
    assert len(out) == 1
    assert out[0]["severity"] == "warning"
    assert "MatchWithWarning" in out[0]["description"]


def test_no_match_circuit_with_only_pin_warnings_stays_mismatch(tmp_path):
    """A circuit pair graded ``NoMatch`` whose only finer-grained findings
    are demoted pin warnings must keep the ``topology`` fallback error --
    a non-empty list of warnings never silences a NoMatch circuit (#5664).
    Regression guard for the severity-blind ``found`` check."""
    cp = _StubCircuitPair(_StubPin("TOP"), _StubPin("TOP"), _x_status("NoMatch"))
    xref = _StubCircuitXref(
        cp,
        [
            _StubPinPair(_StubPin("A"), None, _x_status("Match")),
            _StubPinPair(_StubPin("B"), None, _x_status("Match")),
        ],
    )
    found, skipped = _circuit_findings(xref, cp)
    assert not skipped
    severities = {(m["category"], m["severity"]) for m in found}
    assert ("pin.unmatched", "warning") in severities
    assert ("topology", "error") in severities, (
        "a NoMatch circuit must keep its topology fallback even when the "
        "only pair findings are demoted warnings"
    )
    mismatches, any_error, not_compared = _classify(xref)
    assert not not_compared
    assert any_error, "the verdict must stay mismatch (any_error True)"
