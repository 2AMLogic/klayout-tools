"""Connectivity-derived net anchors for the ``klayout`` engine's compare
(issue #9146).

``options.derive_net_anchors: true`` asserts, before comparing, every net
pair a joint connectivity refinement of the two prepared top circuits finds
unique on both sides -- the automatic counterpart of a hand-written
``hints.same_nets`` entry, derived where both circuits are already in
memory. KLayout still decides the verdict; the report discloses the method
and the asserted pairs apart from the caller's own declarations, and
``--check --rerun`` replays the opt-in so each extraction supplies its own
net identities. Lives apart from ``test_lvs.py`` to respect the file-size
ratchet.
"""

from __future__ import annotations

import multiprocessing
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

import test_lvs as base
import test_lvs_regular_array as ra
import test_lvs_repeated_label as repeated
import test_lvs_same_nets_replay as replay
from klayout_tools import lvs
from klayout_tools.cli import lvs_cmd
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_DERIVED = "topology.net_anchors_derived"
_DERIVE = {"derive_net_anchors": True}

_PARALLEL_BUFFER_REFERENCE = (
    ".SUBCKT SC_BUF A Y\n.ENDS SC_BUF\n"
    ".SUBCKT TOP IN OUT\n"
    "X1 IN W1 SC_BUF\nX2 W1 OUT SC_BUF\n"
    "X3 IN W2 SC_BUF\nX4 W2 OUT SC_BUF\n.ENDS TOP\n"
)

#: ``P`` and ``Q`` are internal nets. Each touches one terminal of the
#: two-terminal ``R1``/``M1``/``X1`` and the ``A`` pin of one ``buf`` whose
#: ``Y`` side hangs on a resistor to ground. The two resistors differ in value
#: only, which the refinement cannot see, so a terminal swapped at
#: ``R1``/``M1``/``X1`` is the only structural thing that could tell ``P``
#: from ``Q`` and ``S`` from ``T``.
_TWO_TERMINAL_CELL = (
    ".subckt top\n{card}\nXa P S buf\nXb Q T buf\n"
    "Rs S 0 1k\nRt T 0 2k\n.ends top\n"
    ".subckt buf A Y\n.ends buf\n{extra}\n"
)


def _parallel_buffer_gds(path: Path, *, cut: bool = False) -> str:
    """Two parallel two-buffer branches on one ``TOP`` (issue #9146): ``IN``
    feeds the first instance of each branch and ``OUT`` leaves the second,
    so the two unlabelled met1 wires joining each branch have identical
    neighbourhoods. Each branch's second instance is mirrored, which keeps
    every wire on met1 without a crossing. ``cut`` breaks the lower
    branch's wire with a gap (issue #9179)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_extract as te

    layout = kdb.Layout()
    leaf = te._make_abstract_leaf_cell(layout, "SC_BUF")
    top = layout.create_cell("TOP")
    licon1 = top.shapes(layout.layer(67, 44))
    met1 = top.shapes(layout.layer(68, 20))
    labels = top.shapes(layout.layer(68, 5))
    for dy in (0, 10000):
        left = kdb.Trans(kdb.Vector(0, dy))
        right = kdb.Trans(kdb.Trans.M90, kdb.Vector(5000, dy))
        for trans in (left, right):
            top.insert(kdb.CellInstArray(leaf.cell_index(), trans))
            for licon, metal in (ra._A_SIDE, ra._Y_SIDE):
                licon1.insert(licon.transformed(trans))
                met1.insert(metal.transformed(trans))
    for box in (
        kdb.Box(1600, 200, 2000, 10800),
        kdb.Box(4600, 200, 5000, 10800),
        kdb.Box(0, -800, 400, 800),
        kdb.Box(3000, -800, 3400, 800),
        kdb.Box(0, 10200, 400, 12400),
        kdb.Box(0, 12000, 3400, 12400),
        kdb.Box(3000, 10300, 3400, 12400),
    ):
        met1.insert(box)
    lower = (
        (kdb.Box(0, -800, 1200, -400), kdb.Box(2200, -800, 3400, -400))
        if cut
        else (kdb.Box(0, -800, 3400, -400),)
    )
    for box in lower:
        met1.insert(box)
    labels.insert(kdb.Text("IN", kdb.Trans(kdb.Vector(1800, 5500))))
    labels.insert(kdb.Text("OUT", kdb.Trans(kdb.Vector(4800, 5500))))
    return te._write_gds(layout, path)


def _run(tmp_path, layout_text: str, reference_text: str, *, top: str, **extra) -> dict:
    request = {
        "layout": {"netlist": base._write(tmp_path / "layout.spice", layout_text)},
        "reference": {"netlist": base._write(tmp_path / "ref.spice", reference_text)},
    }
    request["layout"]["top"] = request["reference"]["top"] = top
    request.update(extra)
    return run_lvs(base._write_request(tmp_path / "request.json", request))


def _derived_block(report: dict) -> dict:
    return report["derived_net_anchors"]


def _anonymous_pairs(report: dict) -> list[list[str]]:
    return [pair for pair in _derived_block(report)["pairs"] if pair[0].startswith("$")]


def _rejected(report: dict) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == "hints.rejected"]


@pytest.fixture
def extractions(monkeypatch):
    """Count inline extractions in the worker through the name ``klt lvs``
    itself calls -- the pre-extraction the ``hints.same_nets`` tests need to
    learn a wire's name would show up here as a second call."""
    calls = multiprocessing.Value("i", 0)
    real = lvs.extract_netlist_from_layout

    def spy(*args, **kwargs):
        calls.value += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(lvs, "extract_netlist_from_layout", spy)
    return calls


def _same_nets_per_comparer(monkeypatch) -> list[int]:
    """``same_nets`` assertions per comparer, in the order the comparers were
    first seen: one entry per compare pass, since the first pass, the
    ``parameter_tolerance`` re-pass and the repeated-label retry each build
    their own (issue #8811)."""
    comparers: list[object] = []
    counts: list[int] = []
    real = kdb.NetlistComparer.same_nets

    def spy(comparer, *args, **kwargs):
        index = next((i for i, seen in enumerate(comparers) if seen is comparer), None)
        if index is None:
            comparers.append(comparer)
            counts.append(0)
            index = len(counts) - 1
        counts[index] += 1
        return real(comparer, *args, **kwargs)

    monkeypatch.setattr(kdb.NetlistComparer, "same_nets", spy)
    return counts


def test_derived_anchors_bind_the_unnamed_wire_in_one_extraction(
    tmp_path, capsys, extractions
):
    """The intact two-buffer array, with no prior layout and no
    ``hints.same_nets``: the request extracts once and discloses the
    anonymous layout net paired with the reference ``WIRE``. The native
    comparer matches this fixture as well, so the disclosure is what tells
    the anchored match from a native one."""
    gds = ra._two_buffer_gds(tmp_path / "two.gds")

    exit_code, report = ra._two_buffer_lvs(tmp_path, capsys, gds, extra_options=_DERIVE)

    assert exit_code == lvs_cmd.EXIT_MATCH == 0
    assert report["status"] == "match"
    assert extractions.value == 1
    block = _derived_block(report)
    assert block["enabled"] is True
    assert block["method"] == "connectivity_refinement"
    (anonymous,) = _anonymous_pairs(report)
    assert anonymous[1] == "WIRE"
    assert int(anonymous[0][1:]) > 0
    assert sorted(reference for _, reference in block["pairs"]) == [
        "IN",
        "OUT",
        "WIRE",
    ]
    assert block["pair_count"] == len(block["pairs"]) == 3
    assert "same_nets_applied" not in report
    assert report["options"]["derive_net_anchors"] is True
    (entry,) = [m for m in report["mismatches"] if m["category"] == _DERIVED]
    assert entry["severity"] == "warning"
    assert entry["side"] == "both"
    assert entry["details"]["pairs"] == block["pairs"]
    base._assert_lvs_report_conforms(report)


def test_derived_anchors_leave_interchangeable_internal_wires_unasserted(
    tmp_path, capsys, extractions
):
    """Two internal wires with identical neighbourhoods end in one class of
    two members per side, so neither is asserted: the refinement leaves the
    symmetric pair to KLayout, which matches the array on its own."""
    gds = _parallel_buffer_gds(tmp_path / "parallel.gds")

    exit_code, report = ra._two_buffer_lvs(
        tmp_path,
        capsys,
        gds,
        reference_text=_PARALLEL_BUFFER_REFERENCE,
        extra_options=_DERIVE,
    )

    assert exit_code == lvs_cmd.EXIT_MATCH == 0
    assert report["status"] == "match"
    assert extractions.value == 1
    assert (
        report["counts"]["nets"]["layout"] == report["counts"]["nets"]["reference"] == 4
    )
    block = _derived_block(report)
    assert block["pairs"] == [["IN", "IN"], ["OUT", "OUT"]]
    assert block["ambiguous_class_count"] == 1
    assert block["unmatched_class_count"] == 0
    assert not _rejected(report)


def test_derived_anchors_compare_a_cut_wire_without_the_intact_extraction(
    tmp_path, capsys, extractions
):
    """A physical gap in the bridge: the request stands alone -- no endpoint
    list from an intact extraction. The tear stays local (issue #9179): the
    two cut fragments and the instances they touch are left to KLayout,
    while ``IN`` and ``OUT`` keep their pairs. KLayout's own verdict is the
    native ``mismatch`` (exit 3), not a refused assertion."""
    gds = ra._two_buffer_gds(tmp_path / "cut.gds", cut=True)

    exit_code, report = ra._two_buffer_lvs(tmp_path, capsys, gds, extra_options=_DERIVE)

    assert extractions.value == 1
    assert exit_code == lvs_cmd.EXIT_MISMATCH == 3
    assert report["status"] == "mismatch"
    assert report["error_count"] >= 1
    block = _derived_block(report)
    assert block["pairs"] == [["IN", "IN"], ["OUT", "OUT"]]
    assert block["pair_count"] == 2
    assert block["unmatched_class_count"] > 0
    assert not _rejected(report)
    assert _DERIVED in report["category_counts"]


def test_derived_anchors_leave_a_wrong_declared_pair_to_its_declared_refusal(
    tmp_path, capsys
):
    """The caller's declaration is the authority on the nets it names: the
    automatic pairs skip both of its endpoints, and the refusal that follows
    names the declared endpoints with no derivation provenance."""
    gds = ra._two_buffer_gds(tmp_path / "two.gds")
    wire = ra._unnamed_wire_name(gds)

    exit_code, report = ra._two_buffer_lvs(
        tmp_path, capsys, gds, same_nets=[[wire, "OUT"]], extra_options=_DERIVE
    )

    assert exit_code == lvs_cmd.EXIT_MISMATCH == 3
    assert report["same_nets_applied"] == [[wire, "OUT"]]
    assert _derived_block(report)["pairs"] == [["IN", "IN"]]
    assert _derived_block(report)["skipped_occupied_count"] == 2
    (rejected,) = _rejected(report)
    assert rejected["severity"] == "error"
    assert [rejected["net"][k] for k in ("layout", "reference")] == [wire, "OUT"]
    assert rejected["details"] is None


def test_omitted_option_preserves_the_report(tmp_path, capsys):
    gds = ra._two_buffer_gds(tmp_path / "two.gds")

    exit_code, report = ra._two_buffer_lvs(tmp_path, capsys, gds)

    assert exit_code == lvs_cmd.EXIT_MATCH == 0
    assert "derived_net_anchors" not in report
    assert "derive_net_anchors" not in report["options"]
    assert _DERIVED not in report["category_counts"]
    assert "derive_net_anchors" not in lvs._reconstruct_lvs_request(report)["options"]


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_derive_net_anchors_rejects_a_non_boolean(tmp_path, value):
    with pytest.raises(LvsError, match="options.derive_net_anchors must be a boolean"):
        _run(
            tmp_path,
            replay._LADDER,
            replay._LADDER,
            top="ladder",
            options={"derive_net_anchors": value},
        )


def test_derive_net_anchors_is_rejected_on_the_netgen_engine(tmp_path):
    with pytest.raises(LvsError, match="only supported for engine 'klayout'"):
        _run(
            tmp_path,
            replay._LADDER,
            replay._LADDER,
            top="ladder",
            engine="netgen",
            options=_DERIVE,
        )


def test_tolerance_repass_reasserts_the_derived_pairs(tmp_path, monkeypatch):
    """The ``parameter_tolerance`` re-pass builds a fresh comparer, which
    must receive the derived assertions again: without them the rounded
    ladder's series resistors stay unpaired and the re-pass mismatches."""
    assertions = _same_nets_per_comparer(monkeypatch)

    report = _run(
        tmp_path,
        replay._LADDER,
        replay._LADDER_ROUNDED,
        top="ladder",
        options={**_DERIVE, "parameter_tolerance": 0.001},
    )

    assert report["status"] == "match"
    assert sorted(reference for _, reference in _derived_block(report)["pairs"]) == [
        "A",
        "B",
        "T0",
        "T1",
    ]
    assert len(assertions) == 2
    assert assertions[0] == assertions[1] == 4


def test_repeated_label_retry_carries_the_derivation(tmp_path, monkeypatch):
    """The repeated-label retry's fresh comparer goes through the same
    derivation, and the report carries the retry pass's outcome -- the pass
    that supplies the verdict."""
    from klayout_tools import lvs_derived_anchors

    per_pass: list[tuple[object, list]] = []
    real = lvs_derived_anchors.apply_derived_net_anchors

    def spy(comparer, *args, **kwargs):
        derived = real(comparer, *args, **kwargs)
        per_pass.append((comparer, derived.pairs, derived.skipped_occupied))
        return derived

    monkeypatch.setattr(lvs_derived_anchors, "apply_derived_net_anchors", spy)

    report = repeated._tolerance_report(
        tmp_path,
        repeated._REPEATED_LABEL_LAYOUT_SPICE,
        repeated._REPEATED_LABEL_REFERENCE_SPICE,
        top="top",
        options={"anchor_top_level_pins": True, **_DERIVE},
    )

    assert report["status"] == "match"
    assert any(
        "repeated_label_pin_families" in (m.get("details") or {})
        for m in report["mismatches"]
    )
    assert len(per_pass) == 2
    assert per_pass[0][0] is not per_pass[1][0]
    assert per_pass[0][1] == per_pass[1][1] == _derived_block(report)["pairs"]
    assert per_pass[1][2] == _derived_block(report)["skipped_occupied_count"] == 1


def test_replay_reasserts_the_opt_in_and_derives_its_own_pairs(tmp_path, capsys):
    """A committed report replays the opt-in, not the pairs: they name nets
    of one extraction, so the rerun derives them again from its own."""
    (tmp_path / ".git").mkdir()
    gds = ra._two_buffer_gds(tmp_path / "two.gds")
    _, report = ra._two_buffer_lvs(tmp_path, capsys, gds, extra_options=_DERIVE)
    (anonymous,) = _anonymous_pairs(report)

    rebuilt = lvs._reconstruct_lvs_request(report)
    assert rebuilt["options"]["derive_net_anchors"] is True
    assert "hints" not in rebuilt

    result = rerun_lvs_report(base._write_report(tmp_path / "report.json", report))

    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []
    fresh = result["fresh"]
    assert _derived_block(fresh)["pairs"] == _derived_block(report)["pairs"]
    assert _anonymous_pairs(fresh) == [anonymous]
    assert "same_nets_applied" not in fresh


def test_replay_returns_only_the_callers_declaration_as_a_hint(tmp_path, capsys):
    (tmp_path / ".git").mkdir()
    gds = ra._two_buffer_gds(tmp_path / "two.gds")
    wire = ra._unnamed_wire_name(gds)
    declared = [[wire, "WIRE"]]
    _, report = ra._two_buffer_lvs(
        tmp_path, capsys, gds, same_nets=declared, extra_options=_DERIVE
    )
    assert report["same_nets_applied"] == declared
    assert _derived_block(report)["pairs"] == [["IN", "IN"], ["OUT", "OUT"]]

    rebuilt = lvs._reconstruct_lvs_request(report)
    assert rebuilt["hints"] == {"same_nets": declared}
    assert rebuilt["options"]["derive_net_anchors"] is True

    result = rerun_lvs_report(base._write_report(tmp_path / "report.json", report))

    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []
    assert result["fresh"]["same_nets_applied"] == declared
    assert _derived_block(result["fresh"])["pairs"] == [["IN", "IN"], ["OUT", "OUT"]]


@pytest.mark.parametrize(
    ("layout_card", "reference_card", "extra", "hints"),
    [
        ("R1 P Q 1k", "R1 Q P 1k", "", None),
        (
            "M1 P G Q QB nfet W=1 L=0.15",
            "M1 Q G P QB nfet W=1 L=0.15",
            "",
            None,
        ),
        (
            "X1 P Q pair",
            "X1 Q P pair",
            ".subckt pair A B\n.ends pair\n",
            {"equivalent_pins": {"PAIR": [["A", "B"]]}},
        ),
    ],
    ids=["resistor", "mos-source-drain", "equivalent-pins"],
)
def test_derived_anchors_merge_terminals_klayout_exchanges_freely(
    tmp_path, layout_card, reference_card, extra, hints
):
    """KLayout exchanges a resistor's terminals, a MOS source and drain, and
    the pins of an ``equivalent_pins`` group. The refinement merges each the
    same way, so a terminal swapped on one side leaves ``P``/``Q`` and
    ``S``/``T`` each in one ambiguous class instead of asserting a pairing
    that forces the two different resistors together."""
    report = _run(
        tmp_path,
        _TWO_TERMINAL_CELL.format(card=layout_card, extra=extra),
        _TWO_TERMINAL_CELL.format(card=reference_card, extra=extra),
        top="top",
        options=_DERIVE,
        hints=hints,
    )

    assert report["status"] == "match", report["mismatches"]
    pairs = _derived_block(report)["pairs"]
    assert all({"P", "Q", "S", "T"}.isdisjoint(pair) for pair in pairs)
    assert _derived_block(report)["ambiguous_class_count"] == 2
    assert not _rejected(report)


def test_a_refused_derived_assertion_is_reported_against_the_option():
    (entry,) = lvs._build_mismatches(base._FakeLogger(), derived_pairs=[("A", "Y")])

    assert entry["category"] == "hints.rejected"
    assert entry["severity"] == "error"
    assert [entry["net"][k] for k in ("layout", "reference")] == ["A", "Y"]
    assert entry["details"] == {"derived_net_anchor": "connectivity_refinement"}
    assert "options.derive_net_anchors" in entry["description"]
    assert "hints.same_nets declared" not in entry["description"]
