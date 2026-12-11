"""``hints.short_nets.nets`` on the ``klayout-runset`` engine: the staged
reference, the report's echo and its replay (issue #9731).

The reference mirrors the reproducer: each of two leaf instances places its
device body terminal on ``body``, a net that is a port of no subcircuit and
is declared nowhere, while the layout draws those terminals on one rail,
labelled ``RAIL``, of the parent. Left alone the compare fails -- the rail
has no counterpart in the reference -- and the route that remained was a
hand-derived reference whose report then bound the copy. The join is pinned
here end to end, against the fake-runset rig of ``test_lvs_klayout_runset``
and, where the standalone binary exists, against the application itself.
The join as a function of the reference text is ``tests/test_lvs_runset_net_ties.py``;
the same reproducer on the pinned IHP runset is
``tests/test_lvs_runset_net_ties_sg13cmos5l.py``.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import jsonschema
import klayout.db as kdb
import pytest

import lvs_tmp_repo
import test_lvs_klayout_runset as base
from klayout_tools import lvs, runset_launch
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, check_lvs_report, rerun_lvs_report, run_lvs
from klayout_tools.lvs_source_cards import CATEGORY_REFERENCE_SOURCE_CARD_APPLIED
from test_lvs_klayout_runset_xschem_top import MINIMAL_ALIGN_DECK

fake_klayout = base.fake_klayout  # pytest collects the fixture by module-level name
tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

#: The reproducer's reference: two leaf instances, each with a body terminal
#: on the leaf-local ``body``, and a ``RAIL`` port the leaf never connects.
REFERENCE = """\
.subckt LEAF RAIL
M1 n1 n2 n3 body NMOS L=0.2u W=0.4u
.ends
.subckt TOP
X1 RAIL LEAF
X2 RAIL LEAF
.ends
"""

#: What a schematic flow had to export by hand instead: both terminals on
#: the leaf's ``RAIL`` port.
PRE_DERIVED = REFERENCE.replace("n3 body NMOS", "n3 RAIL NMOS")

HINT = {"short_nets": {"nets": [["RAIL", "body"]]}}
ROW = {"scope": "LEAF", "from": "body", "to": "RAIL"}

#: What the runset decided, as opposed to what the report echoes about it.
_VERDICT = (
    "status",
    "mismatches",
    "counts",
    "coverage",
    "device_census",
    "net_correspondence",
    "error_count",
)

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
    ).read_text()
)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def make_rail_gds(path: Path, leaves: int = 2) -> None:
    """``TOP`` with ``leaves`` cells of one NMOS each; the bulk terminal of
    every leaf sits on one rail of the parent's bulk layer, labelled."""
    ly = kdb.Layout()
    ly.dbu = 0.001
    leaf = ly.create_cell("LEAF")
    act, poly, bulk = ly.layer(1, 0), ly.layer(2, 0), ly.layer(9, 0)
    leaf.shapes(bulk).insert(kdb.Box(-1000, -1000, 3000, 2000))
    leaf.shapes(act).insert(kdb.Box(0, 0, 1000, 400))
    leaf.shapes(poly).insert(kdb.Box(400, -100, 600, 500))
    top = ly.create_cell("TOP")
    for index in range(leaves):
        top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans(index * 10000, 0)))
    top.shapes(bulk).insert(kdb.Box(-2000, -3000, (leaves - 1) * 10000 + 4000, 500))
    top.shapes(bulk).insert(kdb.Text("RAIL", 0, -2000))
    ly.write(str(path))


def _request(
    tmp_path: Path,
    text: str = REFERENCE,
    *,
    hints: dict | None = None,
    runset: str = "# runset\n",
    **reference,
) -> dict:
    """A runset request over the rail layout and the reference ``text``; the
    keyword ``runset`` is the runset deck file's own text."""
    gds = tmp_path / "l.gds"
    make_rail_gds(gds)
    ref = tmp_path / "ref.sp"
    ref.write_text(text)
    deck_file = tmp_path / "pdk.lvs"
    deck_file.write_text(runset)
    request: dict = {
        "engine": "klayout-runset",
        "layout": {"file": str(gds)},
        "reference": {"netlist": str(ref), **reference},
        "deck_file": str(deck_file),
    }
    if hints is not None:
        request["hints"] = hints
    return request


def _capture(monkeypatch, request: dict) -> tuple[dict, dict]:
    """``(report, seen)`` with the reference the runset was handed."""
    seen: dict = {}
    real = runset_launch.run_runset

    def spy(**kw):
        seen["text"] = open(kw["reference"]).read()
        seen["path"] = kw["reference"]
        return real(**kw)

    monkeypatch.setattr(runset_launch, "run_runset", spy)
    return run_lvs(json.dumps(request)), seen


def _assert_everything_paired(report: dict) -> None:
    assert report["status"] == "match", [m["category"] for m in report["mismatches"]]
    assert report["error_count"] == 0
    for side in ("nets", "devices", "pins"):
        counts = report["counts"][side]
        assert counts["matched"] == counts["layout"] == counts["reference"], side
    assert not {
        "net.unmatched",
        "device.unmatched",
        "device.connectivity",
    } & {m["category"] for m in report["mismatches"]}


def _assert_conforms_to_shipped_schema(report: dict) -> None:
    """The two fields the join adds, against the shipped schema's own
    definitions (its top level requires the curated engine's fields)."""
    defs = {"$defs": _SCHEMA["$defs"]}
    for field in ("reference_conversion", "hints"):
        jsonschema.validate(
            report[field], {**defs, "allOf": [_SCHEMA["properties"][field]]}
        )


def _assert_verdict_is_the_controls(report: dict, control: dict) -> None:
    for key in _VERDICT:
        assert report[key] == control[key], key


# --------------------------------------------------------------------------- #
# The staged copy and the report
# --------------------------------------------------------------------------- #


def test_the_hint_joins_the_staged_reference_and_every_net_pairs(
    tmp_path, fake_klayout, monkeypatch
):
    report, seen = _capture(monkeypatch, _request(tmp_path, hints=HINT))

    # The runset read a work-dir copy carrying the join; the file on disk is
    # the schematic flow's own, and it is what the report binds.
    original = tmp_path / "ref.sp"
    assert seen["path"] != str(original) and not seen["path"].startswith(str(tmp_path))
    assert seen["text"] == PRE_DERIVED
    assert original.read_text() == REFERENCE
    assert report["reference"] == str(original)
    assert report["environment"]["reference_sha256"] == _sha256(REFERENCE)
    assert report["reference_conversion"] == {
        "form": "plain-element",
        "net_ties": [ROW],
    }
    assert report["hints"] == HINT
    _assert_everything_paired(report)
    _assert_conforms_to_shipped_schema(report)


@pytest.mark.parametrize(
    "comment", ["$ body sits on the rail", "; body sits on the rail"]
)
def test_a_full_line_comment_naming_a_member_leaves_the_report_unchanged(
    tmp_path, fake_klayout, monkeypatch, comment
):
    """A ``$``- or ``;``-led comment line that names ``body`` is a comment, not
    an element card: the run is the same report as without it, not a crash."""
    marker = ".subckt LEAF RAIL\n"
    commented = REFERENCE.replace(marker, f"{marker}{comment}\n")
    report, seen = _capture(monkeypatch, _request(tmp_path, commented, hints=HINT))
    # Read now: a second `_capture` chains onto this spy and rewrites `seen`.
    staged = seen["text"]
    control, _ = _capture(monkeypatch, _request(tmp_path, hints=HINT))

    assert staged == PRE_DERIVED.replace(marker, f"{marker}{comment}\n")
    assert report["reference_conversion"] == control["reference_conversion"]
    assert report["hints"] == HINT
    _assert_everything_paired(report)
    _assert_verdict_is_the_controls(report, control)
    assert report["environment"]["reference_sha256"] == _sha256(commented)


def test_without_the_hint_the_body_terminals_have_no_counterpart(
    tmp_path, fake_klayout, monkeypatch
):
    report, seen = _capture(monkeypatch, _request(tmp_path))

    # Each leaf keeps a body net of its own where the layout has one rail.
    assert seen["path"] == str(tmp_path / "ref.sp") and seen["text"] == REFERENCE
    assert report["status"] == "mismatch"
    assert "net.unmatched" in {m["category"] for m in report["mismatches"]}
    # No hint: no echo, and a report byte-identical to before the issue.
    assert "hints" not in report and "reference_conversion" not in report


def test_the_join_equals_a_pre_derived_reference(tmp_path, fake_klayout, monkeypatch):
    report, _ = _capture(monkeypatch, _request(tmp_path, hints=HINT))
    control, _ = _capture(monkeypatch, _request(tmp_path, PRE_DERIVED))

    # The compare klt stages for the hint is the one the hand edit staged.
    _assert_verdict_is_the_controls(report, control)
    # The difference is what the two reports bind: the copy's digest against
    # the schematic flow's own file.
    assert control["environment"]["reference_sha256"] == _sha256(PRE_DERIVED)
    assert report["environment"]["reference_sha256"] == _sha256(REFERENCE)
    assert "hints" not in control and "net_ties" not in control.get(
        "reference_conversion", {}
    )


def test_subckt_call_conversion_sees_the_joined_text(
    tmp_path, fake_klayout, monkeypatch
):
    converted = {
        "form": "subckt-call",
        "deck": "sky130",
        "device_map": {"sky130_fd_pr__nfet_01v8": "NMOS"},
    }
    call = REFERENCE.replace(
        "M1 n1 n2 n3 body NMOS L=0.2u W=0.4u",
        "XM1 n1 n2 n3 body sky130_fd_pr__nfet_01v8 W=0.4u L=0.2u",
    )
    report, seen = _capture(
        monkeypatch, _request(tmp_path, call, hints=HINT, **converted)
    )

    # The join reached the call before the conversion wrote the MOS card.
    assert "body" not in seen["text"] and "sky130_fd_pr__nfet_01v8" not in seen["text"]
    assert "M1 n1 n2 n3 RAIL NMOS" in seen["text"]
    assert report["reference_conversion"] == {
        **converted,
        "net_ties": [ROW],
        "passthrough_callees": [],
        "passthrough_cards": 0,
        "native_cards": False,
    }
    assert report["hints"] == HINT
    _assert_everything_paired(report)
    _assert_conforms_to_shipped_schema(report)


def test_source_cards_and_the_hint_combine(tmp_path, fake_klayout, monkeypatch):
    """``"open"`` removes the short the runset's reader rejects; the hint
    then joins the two nodes the card named."""
    with_source = REFERENCE.replace("M1 n1 n2 n3", "Vbody body RAIL dc 0\nM1 n1 n2 n3")
    policy = {"V": "open"}
    report, seen = _capture(
        monkeypatch,
        _request(tmp_path, with_source, hints=HINT, source_cards=policy),
    )

    assert "Vbody" not in seen["text"] and "n3 RAIL NMOS" in seen["text"]
    assert report["reference_conversion"] == {
        "form": "plain-element",
        "source_cards": policy,
        "net_ties": [ROW],
    }
    removed = [
        m
        for m in report["mismatches"]
        if m["category"] == CATEGORY_REFERENCE_SOURCE_CARD_APPLIED
    ]
    assert len(removed) == 1 and all(m["severity"] == "warning" for m in removed)
    assert report["error_count"] == 0
    _assert_conforms_to_shipped_schema(report)


# --------------------------------------------------------------------------- #
# --check / --rerun
# --------------------------------------------------------------------------- #


def test_check_binds_the_original_and_rerun_replays_the_join(
    tmp_path, fake_klayout, capsys
):
    report = run_lvs(json.dumps(_request(tmp_path, hints=HINT)))
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    assert check_lvs_report(str(committed))["status"] == "match"

    replay = rerun_lvs_report(str(committed))

    assert replay["status"] == "match", replay["drift"]
    assert replay["drift"] == []
    assert replay["fresh"]["hints"] == HINT
    assert replay["fresh"]["reference_conversion"] == {
        "form": "plain-element",
        "net_ties": [ROW],
    }
    # The same two answers through the CLI, on an unchanged tree.
    assert main(["lvs", "--check", str(committed), "--format", "json"]) == 0
    capsys.readouterr()
    assert main(["lvs", "--check", str(committed), "--rerun", "--format", "json"]) == 0


def test_a_changed_reference_drifts_on_its_digest_and_its_renames(
    tmp_path, fake_klayout
):
    report = run_lvs(json.dumps(_request(tmp_path, hints=HINT)))
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    (tmp_path / "ref.sp").write_text(REFERENCE + "R9 body 0 1k\n")

    check = check_lvs_report(str(committed))
    assert check["status"] == "drifted"
    assert [c["field"] for c in check["checks"] if not c["match"]] == [
        "environment.reference_sha256"
    ]
    # A rerun recomputes the join: the new card renames a second scope, and
    # the recomputed evidence is itself compared.
    replay = rerun_lvs_report(str(committed))
    assert replay["status"] == "drifted"
    assert "reference_conversion.net_ties" in {d["field"] for d in replay["drift"]}
    assert replay["fresh"]["reference_conversion"]["net_ties"] == [
        {"scope": None, "from": "body", "to": "RAIL"},
        ROW,
    ]


def test_a_rerun_needs_the_echoed_hints(tmp_path, fake_klayout):
    """The replay reads the top-level ``hints``, not the ``net_ties``
    evidence: a report stripped of them reruns untied and reports drift."""
    report = run_lvs(json.dumps(_request(tmp_path, hints=HINT)))
    assert lvs._reconstruct_runset_request(report)["hints"] == HINT
    untied = {key: value for key, value in report.items() if key != "hints"}
    stripped = tmp_path / "stripped.json"
    stripped.write_text(json.dumps(untied))

    replay = rerun_lvs_report(str(stripped))

    assert replay["status"] == "drifted"
    assert "hints" not in replay["fresh"]
    assert "reference_conversion" not in replay["fresh"]


def test_a_report_without_a_hint_reconstructs_without_one(tmp_path, fake_klayout):
    report = run_lvs(json.dumps(_request(tmp_path)))
    assert "hints" not in report
    assert "hints" not in lvs._reconstruct_runset_request(report)


# --------------------------------------------------------------------------- #
# Refusals, before the launch
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("hints", "message"),
    [
        ({"short_nets": {"nets": [["RAIL", "nope"]]}}, r"'nope'.*names no node"),
        (
            {"short_nets": {"nets": [["body", "RAIL"]]}},
            r"'RAIL'.*port of subckt 'LEAF'",
        ),
    ],
)
def test_a_reference_the_join_cannot_make_fails_before_the_launch(
    tmp_path, fake_klayout, hints, message
):
    with pytest.raises(LvsError, match=message):
        run_lvs(json.dumps(_request(tmp_path, hints=hints)))
    assert "cmd" not in fake_klayout  # the runset was never launched


@pytest.mark.parametrize(
    ("field", "message"),
    [
        ({"hints": {"same_nets": [["a", "b"]]}}, "request.hints.same_nets is only"),
        (
            {"hints": {"short_nets": {"nets": [["RAIL"]]}}},
            "two or more reference net names",
        ),
        (
            {"hints": {"short_nets": {"nets": [["RAIL", "body"]], "devices": ["M1"]}}},
            "request.hints.short_nets.devices is only",
        ),
    ],
)
def test_unsupported_shapes_fail_before_the_files_are_read(
    tmp_path, fake_klayout, field, message
):
    request = _request(tmp_path)
    request.update(field)
    request["deck_file"] = str(tmp_path / "missing.lvs")
    with pytest.raises(LvsError, match=message):
        run_lvs(json.dumps(request))
    assert "cmd" not in fake_klayout


# --------------------------------------------------------------------------- #
# The application itself
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout binary absent")
def test_real_runset_compares_the_joined_reference(tmp_path):
    """The standalone application, reading the staged copy with KLayout's own
    reader: the rail pairs, devices and connectivity intact -- where the
    caller's file, unjoined, does not."""
    report = run_lvs(
        json.dumps(_request(tmp_path, hints=HINT, runset=MINIMAL_ALIGN_DECK))
    )
    assert report["status"] == "match", report["mismatches"]
    assert report["counts"]["devices"] == {"layout": 2, "reference": 2, "matched": 2}
    assert report["counts"]["nets"] == {"layout": 7, "reference": 7, "matched": 7}
    assert report["reference_conversion"] == {
        "form": "plain-element",
        "net_ties": [ROW],
    }

    control = run_lvs(json.dumps(_request(tmp_path, runset=MINIMAL_ALIGN_DECK)))
    assert control["status"] == "mismatch"
