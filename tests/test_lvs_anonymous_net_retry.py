"""Anonymous ``$n`` net names in ``run_lvs`` (issue #10604).

The numbers follow extraction order, but KLayout's comparer takes equal names
as a tie-break between symmetric nets and does not backtrack, so two copies of
one circuit could mismatch only because their nets are numbered differently.
A mismatch with ``$n`` names on both sides is compared once more with those
nets renamed; only a real match there is reported, and it is disclosed.
"""

from __future__ import annotations

import copy
import itertools
import json
import multiprocessing
import re
import time
from pathlib import Path

import klayout.db as kdb
import pytest

import test_lvs_repeated_label as repeated
from klayout_tools import _provenance, lvs, lvs_anonymous_nets, lvs_pin_anchors
from klayout_tools.extract import run_extract
from klayout_tools.gen import generate
from klayout_tools.lvs_base import LvsError
from klayout_tools.lvs_pin_anchors import _retry_with_neutral_family_names
from test_gen import _make_install

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_DISCLOSURE = "topology.anonymous_net_names_ignored"
_INCONCLUSIVE = "compare.retry_inconclusive"

#: ``M1`` drain, gate, source, then ``M2``'s, as numbered by each side.
_REFERENCE_NUMBERS = (2, 3, 1, 5, 6, 4)
_LAYOUT_NUMBERS = (3, 4, 1, 6, 5, 2)


def _units(numbers) -> str:
    """Two separate transistors whose six nets are ``$n``-named."""
    d1, g1, s1, d2, g2, s2 = (f"\\${n}" for n in numbers)
    return (
        f"M1 {d1} {g1} {s1} vsubs nfet L=0.28U W=1U\n"
        f"M2 {d2} {g2} {s2} vsubs nfet L=0.28U W=1U\n"
    )


def _flat(numbers) -> str:
    return f"* flat\n.SUBCKT TOP\n{_units(numbers)}.ENDS TOP\n"


def _in_subcircuit(numbers) -> str:
    return (
        f"* hierarchical\n.SUBCKT UNIT A\n{_units(numbers)}"
        "M3 A A A vsubs nfet L=0.5U W=3U\n.ENDS UNIT\n"
        ".SUBCKT TOP IN\nX1 IN UNIT\nX2 IN UNIT\n.ENDS TOP\n"
    )


def _as_subcircuit_pins(numbers) -> str:
    """The six ``$n`` nets are also ``$n`` pins of the subcircuit."""
    ports = " ".join(f"\\${n}" for n in sorted(numbers))
    return (
        f"* pins\n.SUBCKT UNIT {ports}\n{_units(numbers)}.ENDS UNIT\n"
        ".SUBCKT TOP\nX1 N1 N2 N3 N4 N5 N6 UNIT\n.ENDS TOP\n"
    )


def _report(tmp_path: Path, layout: str, reference: str, **request) -> dict:
    return repeated._tolerance_report(tmp_path, layout, reference, top="TOP", **request)


def _entries(report: dict, category: str) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == category]


def _without_retry(monkeypatch, *args, **request) -> dict:
    """The report of the first compare alone."""
    with monkeypatch.context() as patch:
        patch.setattr(lvs_pin_anchors, "shared_anonymous_nets", lambda *_: None)
        return _report(*args, **request)


def _count_compares(monkeypatch) -> list[float | None]:
    """The time limit each compare is given, in order."""
    calls: list[float | None] = []
    real = lvs._guarded_compare

    def spy(*args, **kwargs):
        calls.append(args[3])
        return real(*args, **kwargs)

    monkeypatch.setattr(lvs, "_guarded_compare", spy)
    return calls


def test_two_transistors_match_and_the_retry_is_disclosed(tmp_path, monkeypatch):
    compares = _count_compares(monkeypatch)

    report = _report(tmp_path, _flat(_LAYOUT_NUMBERS), _flat(_REFERENCE_NUMBERS))

    assert report["status"] == "match"
    assert report["error_count"] == 0
    (entry,) = _entries(report, _DISCLOSURE)
    assert entry["severity"] == "warning"
    assert entry["side"] == "both"
    assert entry["details"] == {
        "layout_net_count": 6,
        "reference_net_count": 6,
        "shared_name_count": 6,
    }
    assert len(compares) == 2
    # The report names and identifies the nets as each netlist does, never by
    # the names the retry compared them under.
    assert "__RLF_" not in json.dumps(report)
    for row in report["net_correspondence"]:
        assert row["layout_id"] is not None
        assert row["reference_id"] is not None


def test_every_renumbering_of_two_transistors_matches(tmp_path, monkeypatch):
    # The provenance block probes Git on every run, which is nearly all of a
    # small compare's time. It is the same each time here, so build it once.
    built: list[dict] = []
    real = _provenance.build_provenance

    def build_once(*args, **kwargs):
        if not built:
            built.append(real(*args, **kwargs))
        return copy.deepcopy(built[0])

    monkeypatch.setattr(_provenance, "build_provenance", build_once)
    reference = _flat(_REFERENCE_NUMBERS)
    statuses = [
        _report(tmp_path, _flat(numbers), reference)["status"]
        for numbers in itertools.permutations(range(1, 7))
    ]
    assert len(statuses) == 720
    assert set(statuses) == {"match"}


@pytest.mark.parametrize("wrap", [_in_subcircuit, _as_subcircuit_pins])
def test_anonymous_nets_inside_a_subcircuit_match(tmp_path, wrap):
    report = _report(tmp_path, wrap(_LAYOUT_NUMBERS), wrap(_REFERENCE_NUMBERS))

    assert report["status"] == "match"
    assert len(_entries(report, _DISCLOSURE)) == 1


def test_anonymous_nets_of_every_circuit_are_renamed(tmp_path):
    """Both circuits need the retry: renaming one circuit's nets is not
    enough."""

    def text(numbers) -> str:
        return _in_subcircuit(numbers).replace("X1 IN", _units(numbers) + "X1 IN")

    report = _report(tmp_path, text(_LAYOUT_NUMBERS), text(_REFERENCE_NUMBERS))

    assert report["status"] == "match"
    (entry,) = _entries(report, _DISCLOSURE)
    assert entry["details"]["layout_net_count"] == 12


def test_anonymous_nets_prefixed_by_a_flatten_match(tmp_path):
    """Flattening both sides spells the nets ``1.$3``, ``2.$3``, ..."""
    report = _report(
        tmp_path,
        _in_subcircuit(_LAYOUT_NUMBERS),
        _in_subcircuit(_REFERENCE_NUMBERS),
        options={"flatten_layout": True, "flatten_reference": True},
    )

    assert report["status"] == "match"
    (entry,) = _entries(report, _DISCLOSURE)
    assert entry["details"]["layout_net_count"] == 12


@pytest.mark.parametrize("wrap", [_flat, _in_subcircuit])
def test_gate_moved_onto_the_other_units_gate_net_still_mismatches(tmp_path, wrap):
    d1, _, s1, d2, g2, s2 = _LAYOUT_NUMBERS
    report = _report(tmp_path, wrap((d1, g2, s1, d2, g2, s2)), wrap(_REFERENCE_NUMBERS))

    assert report["status"] == "mismatch"
    assert report["error_count"] >= 1
    assert not _entries(report, _DISCLOSURE)
    assert "__RLF_" not in json.dumps(report)


def test_correct_hint_on_an_anonymous_net_is_not_reported_as_rejected(tmp_path):
    report = _report(
        tmp_path,
        _flat(_LAYOUT_NUMBERS),
        _flat(_REFERENCE_NUMBERS),
        hints={"same_nets": [["$1", "$1"]]},
    )

    assert report["status"] == "match"
    assert not _entries(report, "hints.rejected")
    assert report["error_count"] == 0


def test_mismatch_without_a_shared_anonymous_name_runs_no_extra_compare(
    tmp_path, monkeypatch
):
    """An extracted layout has ``$n`` nets; a schematic reference does not."""
    compares = _count_compares(monkeypatch)
    schematic = re.sub(r"\\\$(\d)", r"net\1", _flat(_REFERENCE_NUMBERS))

    report = _report(
        tmp_path, _flat(_LAYOUT_NUMBERS), schematic.replace("W=1U", "W=2U")
    )

    assert report["status"] == "mismatch"
    assert len(compares) == 1


def test_names_that_only_resemble_anonymous_ones_run_no_extra_compare(
    tmp_path, monkeypatch
):
    """``A$1``, ``$1A`` and ``1.A$2`` are user names, or carry one: they say
    which net is meant, so they keep deciding the compare."""
    compares = _count_compares(monkeypatch)
    names = {1: "A$1", 2: "$1A", 3: "A$2", 4: "$2A", 5: "1.A$2", 6: "$"}

    def named(numbers) -> str:
        return re.sub(
            r"\\\$(\d)",
            lambda number: names[int(number[1])].replace("$", "\\$"),
            _flat(numbers),
        )

    report = _report(
        tmp_path,
        named(_REFERENCE_NUMBERS),
        named(_REFERENCE_NUMBERS).replace("W=1U", "W=2U"),
    )

    assert report["status"] == "mismatch"
    assert len(compares) == 1


def _drawn_array(
    tmp_path: Path, variant: str, *, rows: int, cols: int, fingers: int
) -> Path:
    """The GDS of an unlabelled array of identical transistors."""
    root = tmp_path / "pdk"
    _make_install(root, variant)
    drawn = tmp_path / "drawn.gds"
    generate(
        {
            "generator": "mos_array",
            "pdk": {"variant": variant, "root": str(root)},
            "params": {
                "rows": rows,
                "cols": cols,
                "fingers": fingers,
                "dummy": 0,
                "gate_contact": True,
            },
            "options": {"output": str(drawn), "cell_name": "TOP"},
        }
    )
    return drawn


def _extracted(gds: Path, deck: str) -> str:
    netlist = gds.with_suffix(".spice")
    run_extract(str(gds), deck, output=str(netlist))
    return netlist.read_text()


def test_fault_in_a_large_symmetric_array_returns_within_the_default_limit(
    tmp_path, monkeypatch, capsys
):
    """512 transistors with one wrong width: the first compare finds it at
    once, the retry would take half a minute. The limit cuts the retry off and
    the first compare's findings are the report."""
    drawn = _drawn_array(tmp_path, "sky130A", rows=16, cols=16, fingers=2)
    layout = _extracted(drawn, "sky130")
    reference = re.sub(r" W=([\d.]+)U", " W=9U", layout, count=1)
    assert reference != layout
    first = _without_retry(monkeypatch, tmp_path, layout, reference)
    assert capsys.readouterr().err == ""

    monkeypatch.setattr(lvs_anonymous_nets, "RETRY_LIMIT_FLOOR_S", 1.0)
    monkeypatch.setattr(lvs_anonymous_nets, "RETRY_LIMIT_FACTOR", 0.0)
    compares = _count_compares(monkeypatch)
    started = time.monotonic()
    report = _report(tmp_path, layout, reference)
    elapsed = time.monotonic() - started

    assert compares == [None, 1.0]
    # Far below the unlimited retry, with room for a loaded machine.
    assert elapsed < 10
    assert report["status"] == "mismatch"
    (entry,) = _entries(report, _INCONCLUSIVE)
    assert [m for m in report["mismatches"] if m != entry] == first["mismatches"]
    assert report["error_count"] == first["error_count"]
    assert report["net_correspondence"] == first["net_correspondence"]
    assert "exceeded 1s" in capsys.readouterr().err


def test_default_limit_follows_the_time_already_spent_with_a_floor():
    limit = lvs_anonymous_nets.default_retry_limit_s

    assert limit(0.0) == limit(0.5) == 30.0
    assert limit(60.0) == 300.0


def test_default_limit_is_given_the_first_compares_time(tmp_path, monkeypatch):
    monkeypatch.setattr(lvs_anonymous_nets, "RETRY_LIMIT_FLOOR_S", 0.0)
    monkeypatch.setattr(lvs_anonymous_nets, "RETRY_LIMIT_FACTOR", 1e6)
    compares = _count_compares(monkeypatch)

    report = _report(tmp_path, _flat(_LAYOUT_NUMBERS), _flat(_REFERENCE_NUMBERS))

    assert report["status"] == "match"
    first, retry = compares
    assert first is None
    assert retry > 0


def test_requested_timeout_replaces_the_default_limit(tmp_path, monkeypatch):
    compares = _count_compares(monkeypatch)

    report = _report(
        tmp_path,
        _flat(_LAYOUT_NUMBERS),
        _flat(_REFERENCE_NUMBERS),
        options={"compare_timeout_s": 77},
    )

    assert report["status"] == "match"
    assert compares == [77.0, 77.0]


def test_repeated_labels_alone_get_no_default_limit(tmp_path, monkeypatch):
    compares = _count_compares(monkeypatch)

    report = repeated._repeated_label_report(
        tmp_path,
        repeated._REPEATED_LABEL_LAYOUT_SPICE,
        repeated._REPEATED_LABEL_REFERENCE_SPICE,
        anchor_top_level_pins=False,
    )

    assert report["status"] == "match"
    assert compares == [None, None]


def test_retry_that_fails_inside_klayout_keeps_the_first_result(
    tmp_path, monkeypatch, capsys
):
    real = lvs._guarded_compare
    calls: list[None] = []

    def fails_second(*args, **kwargs):
        calls.append(None)
        if len(calls) == 2:
            raise LvsError("internal comparer error")
        return real(*args, **kwargs)

    monkeypatch.setattr(lvs, "_guarded_compare", fails_second)

    report = _report(tmp_path, _flat(_LAYOUT_NUMBERS), _flat(_REFERENCE_NUMBERS))

    assert len(calls) == 2
    assert report["status"] == "mismatch"
    assert report["error_count"] >= 1
    assert "__RLF_" not in json.dumps(report)
    assert "internal comparer error" in capsys.readouterr().err
    (entry,) = _entries(report, _INCONCLUSIVE)
    assert entry["severity"] == "warning"
    assert entry["details"] == {"reason": "compare_failed"}
    assert "internal comparer error" in entry["description"]
    # More time would not have helped.
    assert "compare_timeout_s" not in entry["description"]


def test_report_says_when_the_retry_ran_out_of_time(tmp_path, monkeypatch, capsys):
    """These two netlists are the same circuit: without the entry the JSON
    could not be told from a real mismatch. Neither the limit nor the time
    spent is in it, so a rerun on another machine shows no drift."""
    netlists = _flat(_LAYOUT_NUMBERS), _flat(_REFERENCE_NUMBERS)
    monkeypatch.setattr(lvs_anonymous_nets, "RETRY_LIMIT_FACTOR", 0.0)
    reports = []
    for floor in (0.0, 1e-9):
        monkeypatch.setattr(lvs_anonymous_nets, "RETRY_LIMIT_FLOOR_S", floor)
        reports.append(_report(tmp_path, *netlists))
        assert "reached no verdict" in capsys.readouterr().err
    report, rerun = reports

    assert report["status"] == "mismatch"
    (entry,) = _entries(report, _INCONCLUSIVE)
    assert entry["severity"] == "warning"
    assert entry["side"] == "both"
    assert entry["details"] == {"reason": "time_limit"}
    assert "numbering" in entry["description"]
    assert "options.compare_timeout_s" in entry["description"]
    assert report["mismatches"] == rerun["mismatches"]

    first = _without_retry(monkeypatch, tmp_path, *netlists)
    assert [m for m in report["mismatches"] if m != entry] == first["mismatches"]
    assert report["error_count"] == first["error_count"]


def test_report_says_when_no_limit_can_be_enforced(tmp_path, monkeypatch):
    def no_fork(method=None):
        raise ValueError(f"cannot find context for {method!r}")

    monkeypatch.setattr(multiprocessing, "get_context", no_fork)

    report = _report(tmp_path, _flat(_LAYOUT_NUMBERS), _flat(_REFERENCE_NUMBERS))

    assert report["status"] == "mismatch"
    (entry,) = _entries(report, _INCONCLUSIVE)
    assert entry["details"] == {"reason": "compare_failed"}
    assert "'fork' start method" in entry["description"]


def test_retry_that_also_mismatches_adds_no_entry(tmp_path):
    report = _report(
        tmp_path,
        _flat(_LAYOUT_NUMBERS),
        _flat(_REFERENCE_NUMBERS).replace("W=1U", "W=2U", 1),
    )

    assert report["status"] == "mismatch"
    assert not _entries(report, _INCONCLUSIVE)


def test_repeated_labels_and_anonymous_nets_share_one_retry(tmp_path, monkeypatch):
    compares = _count_compares(monkeypatch)

    def text(spice: str, numbers) -> str:
        return spice.replace(".ends", _units(numbers) + ".ends")

    report = repeated._repeated_label_report(
        tmp_path,
        text(repeated._REPEATED_LABEL_LAYOUT_SPICE, _LAYOUT_NUMBERS),
        text(repeated._REPEATED_LABEL_REFERENCE_SPICE, _REFERENCE_NUMBERS),
        anchor_top_level_pins=False,
    )

    assert report["status"] == "match"
    assert len(compares) == 2
    (families,) = _entries(report, "topology.top_level_pins_anchored")
    assert families["details"]["repeated_label_pin_families"] == ["DOUT", "PAD"]
    assert len(_entries(report, _DISCLOSURE)) == 1


def test_net_that_is_both_a_family_member_and_anonymous_gets_its_name_back():
    """A pin's name can differ from its net's in a netlist built through the
    API, so one net can be renamed both as a ``PAD`` pin and as a ``$n`` net."""

    def netlist() -> kdb.Netlist:
        built = kdb.Netlist()
        circuit = kdb.Circuit()
        circuit.name = "TOP"
        built.add(circuit)
        for number, pin_name in enumerate(("PAD", "PAD$1"), start=1):
            pin = circuit.create_pin(pin_name)
            circuit.connect_pin(pin, circuit.create_net(f"${number}"))
        return built

    layout, reference = netlist(), netlist()
    first_pass = (False, *[None] * 8)
    _retry_with_neutral_family_names(
        {},
        layout.circuit_by_name("TOP"),
        reference.circuit_by_name("TOP"),
        layout,
        reference,
        first_pass=first_pass,
        first_pass_timeout=None,
        anchor_top_level_pins=False,
        derive_net_anchors=False,
        compare_timeout_s=None,
        compared_for_s=0.0,
        compare_context={},
    )

    for side in (layout, reference):
        names = [net.name for net in side.circuit_by_name("TOP").each_net()]
        assert names == ["$1", "$2"]


@pytest.mark.parametrize("quarter_turns", [1, 2])
@pytest.mark.parametrize(
    ("variant", "deck"), [("sky130A", "sky130"), ("gf180mcuD", "gf180mcu")]
)
def test_rotated_mos_array_matches_the_array_as_drawn(
    tmp_path, variant, deck, quarter_turns
):
    drawn = _drawn_array(tmp_path, variant, rows=2, cols=3, fingers=4)
    layout = kdb.Layout()
    layout.read(str(drawn))
    layout.top_cell().transform(kdb.Trans(quarter_turns, False, 0, 0))
    rotated = tmp_path / "rotated.gds"
    layout.write(str(rotated))

    report = _report(tmp_path, _extracted(rotated, deck), _extracted(drawn, deck))

    assert report["status"] == "match"
    assert len(_entries(report, _DISCLOSURE)) == 1
