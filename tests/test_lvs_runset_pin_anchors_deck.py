"""``options.anchor_top_level_pins`` on ``klt lvs --engine klayout-runset``
run on the real ``klayout`` binary against the issue's synthetic deck (issue
#11984): the foundry compare behind klt's comparison wrapper, end to end.

Two identical NFETs with a common source and body, each with its own drain
and gate label. The ``swap`` layout exchanges the two gate texts; the stock
``compare`` matches it with the two pins crossed, and the wrapper's
``same_nets!`` bindings turn that into a mismatch while the intact layout
still matches. Skipped when the binary is absent; the hermetic half is
``tests/test_lvs_runset_pin_anchors.py``.
"""

from __future__ import annotations

import json

import pytest

import lvs_tmp_repo
from helpers import lvs_runset_pin_anchor_fixtures as fx
from klayout_tools import lvs
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, run_lvs

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by name

needs_klayout = fx.needs_klayout
ANCHOR, ANCHOR_OPTION = fx.ANCHOR, "anchor_top_level_pins"
PINS, CROSSED = fx.PINS, "topology.top_level_pins_crossed"
ANCHORED, UNBOUND = "topology.top_level_pins_anchored", "topology.top_level_pin_unbound"


def _run(tmp_path, case, **extra):
    return run_lvs(json.dumps(fx.request(tmp_path, case, **extra)))


def _entries(report, category):
    return [m for m in report["mismatches"] if m["category"] == category]


def _gates(report):
    """The two gate nets' pairing: ``{layout net: reference net}``."""
    return {
        row["layout"]: row["reference"]
        for row in report["net_correspondence"]
        if row["layout"] in ("G1", "G2")
    }


# --- The fixture is shown to false-match before anything is proved ---------


@needs_klayout
def test_the_swapped_layout_matches_the_stock_compare(tmp_path):
    """Acceptance control: on the deck as installed the swap reads ``match``
    with the pins crossed, so the fixture proves the gap, and the intact
    layout reads ``match`` with every pin on its own name."""
    fx.write_inputs(tmp_path)
    swapped = _run(tmp_path, "swap")
    assert swapped["status"] == "match" and swapped["error_count"] == 0
    assert _gates(swapped) == {"G1": "G2", "G2": "G1"}
    assert swapped["top_level_pin_anchoring"] == {
        "enabled": False,
        "anchored_pin_count": 0,
    }
    assert swapped["provenance"]["runset"]["comparison_mode"] == "foundry_runset"
    intact = _run(tmp_path, "intact")
    assert intact["status"] == "match" and intact["mismatch_count"] == 0
    assert _gates(intact) == {"G1": "G1", "G2": "G2"}
    assert not _entries(intact, CROSSED)


# --- With the option ---------------------------------------------------------


@needs_klayout
def test_anchoring_turns_the_swap_into_a_mismatch_and_keeps_the_intact_match(
    tmp_path,
):
    fx.write_inputs(tmp_path)
    swapped = _run(tmp_path, "swap", options=ANCHOR)
    assert swapped["status"] == "mismatch"
    assert swapped["error_count"] == 2
    assert {
        m["category"] for m in swapped["mismatches"] if m["severity"] == "error"
    } == {"device.connectivity"}
    # The pins were held to their names; the devices' wiring then disagrees.
    assert _gates(swapped) == {"G1": "G1", "G2": "G2"}
    assert swapped["options"] == ANCHOR
    assert swapped["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 6,
    }
    assert swapped["provenance"]["runset"]["comparison_mode"] == (
        "foundry_runset_plus_overlay"
    )
    (anchored,) = _entries(swapped, ANCHORED)
    assert anchored["severity"] == "warning" and anchored["side"] == "both"
    assert anchored["details"] == {
        "pins": PINS,
        "pin_count": 6,
        "pins_truncated": False,
    }
    assert anchored["circuit"] == {"layout": "TOP", "reference": "TOP"}
    assert not _entries(swapped, CROSSED) and not _entries(swapped, UNBOUND)
    assert swapped["mismatch_count"] == 3
    assert swapped["category_counts"] == {
        "device.connectivity": 2,
        ANCHORED: 1,
    }

    intact = _run(tmp_path, "intact", options=ANCHOR)
    assert intact["status"] == "match" and intact["error_count"] == 0
    assert intact["mismatch_count"] == 1
    assert [m["category"] for m in intact["mismatches"]] == [ANCHORED]
    assert intact["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 6,
    }


@needs_klayout
def test_false_gives_the_verdict_of_omitting_it(tmp_path):
    fx.write_inputs(tmp_path)
    omitted = _run(tmp_path, "swap")
    off = _run(tmp_path, "swap", options={ANCHOR_OPTION: False})
    assert off["status"] == omitted["status"] == "match"
    assert off["mismatches"] == omitted["mismatches"]
    assert off["net_correspondence"] == omitted["net_correspondence"]
    assert off["options"] == {ANCHOR_OPTION: False}
    assert off["top_level_pin_anchoring"] == omitted["top_level_pin_anchoring"]
    assert off["provenance"]["runset"] == omitted["provenance"]["runset"]


@needs_klayout
def test_without_the_option_the_crossed_pair_is_disclosed_and_status_stands(tmp_path):
    fx.write_inputs(tmp_path)
    swapped = _run(tmp_path, "swap")
    crossed = _entries(swapped, CROSSED)
    assert [(m["severity"], m["net"]) for m in crossed] == [
        ("warning", {"layout": "G1", "reference": "G2"}),
        ("warning", {"layout": "G2", "reference": "G1"}),
    ]
    assert all(m["side"] == "both" for m in crossed)
    assert "options.anchor_top_level_pins: true" in crossed[0]["description"]
    assert swapped["mismatch_count"] == 2 and swapped["error_count"] == 0
    assert swapped["category_counts"] == {CROSSED: 2}


# --- The echo and the replay -------------------------------------------------


@needs_klayout
def test_rerun_replays_the_option_to_the_same_verdict(tmp_path):
    fx.write_inputs(tmp_path)
    for case, status in (("swap", "mismatch"), ("intact", "match")):
        report = _run(tmp_path, case, options=ANCHOR)
        path = tmp_path / f"{case}.json"
        path.write_text(json.dumps(report))
        assert lvs._reconstruct_runset_request(report)["options"] == ANCHOR
        checked = lvs.check_lvs_report(str(path))
        assert checked["status"] == "match", [
            c for c in checked["checks"] if not c["match"]
        ]
        result = lvs.rerun_lvs_report(str(path))
        assert result["drift"] == []
        assert result["fresh"]["status"] == status
        assert result["fresh"]["mismatches"] == report["mismatches"]
        assert result["fresh"]["provenance"]["runset"] == report["provenance"]["runset"]


@needs_klayout
def test_a_report_committed_before_the_option_reruns_without_drift(tmp_path):
    """A runset report predating the feature carries neither the block nor
    the crossed-pin disclosure; a rerun must not report the disclosure the
    old report could not hold as drift."""
    fx.write_inputs(tmp_path)
    report = _run(tmp_path, "swap")
    predating = {
        **report,
        "mismatches": [],
        "mismatch_count": 0,
        "category_counts": {},
    }
    predating.pop("top_level_pin_anchoring")
    path = tmp_path / "old.json"
    path.write_text(json.dumps(predating))
    result = lvs.rerun_lvs_report(str(path))
    assert result["drift"] == []
    assert result["fresh"]["status"] == "match"
    assert len(_entries(result["fresh"], CROSSED)) == 2


# --- Pins that cannot be bound are reported, never dropped ------------------


@needs_klayout
def test_an_ambiguous_pin_name_is_reported_not_dropped(tmp_path):
    """Two layout pins whose names differ only in case (``G1``/``g1``) are
    one name to the reference, so the wrapper cannot say which one ``G1``
    is: it binds the other four and reports the one it left alone."""
    fx.write_inputs(tmp_path)
    report = _run(tmp_path, "case_swap", options=ANCHOR)
    (unbound,) = _entries(report, UNBOUND)
    assert unbound["severity"] == "warning"
    assert unbound["details"] == {
        "circuit": "TOP",
        "pin": "G1",
        "reason": "ambiguous_pin_name",
    }
    assert "two pins of one circuit carry this name" in unbound["description"]
    (anchored,) = _entries(report, ANCHORED)
    assert anchored["details"]["pins"] == ["B", "D1", "D2", "S"]
    assert report["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 4,
    }
    assert report["status"] == "match" and report["error_count"] == 0


@needs_klayout
def test_a_deck_that_makes_no_top_level_pins_anchors_nothing(tmp_path):
    """Without ``make_top_level_pins`` the layout top has no pin to anchor:
    the run says so through ``anchored_pin_count`` rather than pretending."""
    fx.write_inputs(tmp_path, fx.DECK_NO_PINS)
    report = _run(tmp_path, "intact", options=ANCHOR)
    assert report["status"] == "match"
    assert report["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 0,
    }
    assert not _entries(report, ANCHORED) and not _entries(report, UNBOUND)
    assert report["provenance"]["runset"]["comparison_mode"] == (
        "foundry_runset_plus_overlay"
    )


# --- A JSON report, never a crash -------------------------------------------


@needs_klayout
@pytest.mark.parametrize(
    ("case", "reference", "status", "exit_code"),
    [
        ("swap", fx.REFERENCE, "mismatch", 3),
        ("intact", fx.REFERENCE, "match", 0),
        # A mismatch for a reason of its own beside the anchoring.
        (
            "intact",
            fx.REFERENCE.replace(".ends\n", "M3 D1 G1 S B NFET L=0.5U W=1U\n.ends\n"),
            "mismatch",
            3,
        ),
    ],
    ids=["swap", "intact", "extra-device"],
)
def test_an_anchored_run_reports_through_the_cli(
    tmp_path, capsys, case, reference, status, exit_code
):
    """Issue #10590's ask for the ``klayout`` engine holds here too: a
    swapped or otherwise mismatched pair with anchoring on is a JSON report
    on stdout and the usual exit code, not a native crash."""
    fx.write_inputs(tmp_path)
    (tmp_path / "pair.spice").write_text(reference)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(fx.request(tmp_path, case, options=ANCHOR)))

    assert main(["lvs", str(path), "--format", "json"]) == exit_code

    captured = capsys.readouterr()
    assert captured.err == ""
    report = json.loads(captured.out)
    assert report["status"] == status
    assert report["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 6,
    }
    assert len(_entries(report, ANCHORED)) == 1


@needs_klayout
def test_a_non_boolean_is_a_json_error_not_a_launch(tmp_path, capsys):
    fx.write_inputs(tmp_path)
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(fx.request(tmp_path, "intact", options={ANCHOR_OPTION: "yes"}))
    )
    assert main(["lvs", str(path), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        "options.anchor_top_level_pins must be a boolean"
        in json.loads(captured.err)["error"]["message"]
    )


@needs_klayout
def test_another_engine_still_refuses_a_true(tmp_path):
    """The option is shared with the ``klayout`` engine; on ``netgen`` the
    runset path is never reached and the standing refusal is unchanged."""
    request = fx.request(tmp_path, "intact", options=ANCHOR)
    request["engine"] = "netgen"
    request.pop("deck_file")
    request["layout"] = {"netlist": str(tmp_path / "pair.spice"), "top": "TOP"}
    with pytest.raises(LvsError, match="only supported for engine 'klayout'"):
        run_lvs(json.dumps(request))
