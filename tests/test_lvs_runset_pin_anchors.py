"""``options.anchor_top_level_pins`` on ``klt lvs --engine klayout-runset``
(issue #11984): the hermetic half.

The foundry runset's stock ``compare`` pairs nets by topology and never by
top-level pin name, so a layout with two interchangeable halves matches with
its pins crossed. With the option the deck runs behind klt's comparison
wrapper, which binds each top-level pin name declared on both sides with
``same_nets!`` before the foundry compare; without it the report still
discloses a crossed pairing the compare accepted.

Here: the request validation and the wrapper's text and placement, with the
standalone ``klayout`` mocked at the ``subprocess.run`` boundary. The record's
reading, the disclosures and the rerun exclusion are
``tests/test_lvs_runset_pin_anchors_disclosures.py``; the same deck on the real
binary is ``tests/test_lvs_runset_pin_anchors_deck.py``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import lvs_tmp_repo
from helpers import lvs_runset_fixtures as fx
from helpers.lvs_runset_pin_anchor_fixtures import RECORD
from klayout_tools import lvs
from klayout_tools.lvs import LvsError, run_lvs
from klayout_tools.lvs_runset_pin_anchors import (
    ANCHOR_OPTION,
    CATEGORY_PIN_UNBOUND,
    PIN_ANCHORS_RECORD,
    parse_anchor_top_level_pins,
    pin_anchor_section,
)

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by name

ANCHORED = "topology.top_level_pins_anchored"
OVERLAY = "compare_overlay.lvs"


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    return fx.install_fake_klayout(monkeypatch, tmp_path)


def _request(tmp_path, **extra) -> dict:
    request = json.loads(fx.request(tmp_path, 1, spice=fx.SPICE_PINNED))
    return {**request, **extra}


def _script(fake_klayout) -> str:
    cmd = fake_klayout["cmd"]
    return cmd[cmd.index("-r") + 1]


def _entries(report, category):
    return [m for m in report["mismatches"] if m["category"] == category]


# --- Request validation: hermetic, before the runset is launched ------------


@pytest.mark.parametrize("value", ["true", 1, None, [True]])
def test_a_non_boolean_is_an_application_error_before_the_launch(
    tmp_path, fake_klayout, value
):
    request = _request(tmp_path, options={ANCHOR_OPTION: value})
    with pytest.raises(LvsError, match=f"options.{ANCHOR_OPTION} must be a boolean"):
        run_lvs(json.dumps(request))
    assert "cmd" not in fake_klayout


@pytest.mark.parametrize(
    "options", [{}, {ANCHOR_OPTION: False}], ids=["omitted", "false"]
)
def test_without_a_true_the_deck_runs_as_installed(tmp_path, fake_klayout, options):
    """Omitted and ``false`` run the deck itself (no wrapper), echo the
    caller's value only when given, and state that anchoring did not run."""
    request = _request(tmp_path, options=options)
    report = run_lvs(json.dumps(request))
    deck = str(tmp_path / "pdk.lvs")
    assert _script(fake_klayout) == deck
    assert report["options"] == options
    assert report["top_level_pin_anchoring"] == {
        "enabled": False,
        "anchored_pin_count": 0,
    }
    assert report["provenance"]["runset"]["comparison_mode"] == "foundry_runset"
    assert not _entries(report, ANCHORED) and not _entries(report, CATEGORY_PIN_UNBOUND)


def test_the_key_is_no_longer_refused_and_stays_off_the_runset_only_list():
    from klayout_tools import lvs_runset

    assert ANCHOR_OPTION in lvs_runset._ALLOWED_OPTIONS
    assert ANCHOR_OPTION in lvs_runset._ECHOED_OPTIONS
    # The ``klayout`` engine reads it too, so the other engines' refusal
    # list (``RUNSET_ONLY_OPTIONS``) must not sweep it in.
    assert ANCHOR_OPTION not in lvs_runset.RUNSET_ONLY_OPTIONS
    assert parse_anchor_top_level_pins({}) is False
    assert parse_anchor_top_level_pins({ANCHOR_OPTION: False}) is False
    assert parse_anchor_top_level_pins({ANCHOR_OPTION: True}) is True


# --- The wrapper: hermetic, through the fake runset -------------------------


def _snapshot_scripts(monkeypatch) -> list[str]:
    """Capture the text of every ``-r`` script the fake is handed, before
    the engine's work dir (which holds the overlay) is removed."""
    real_run = subprocess.run
    scripts: list[str] = []

    def snapshot(cmd, *a, **kw):
        if isinstance(cmd, list) and "-r" in cmd:
            scripts.append(Path(cmd[cmd.index("-r") + 1]).read_text())
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "run", snapshot)
    return scripts


def test_true_runs_the_deck_behind_the_overlay_and_reads_its_record(
    tmp_path, fake_klayout, monkeypatch
):
    """The deck is included, not copied: the ``-r`` script is klt's overlay,
    whose ``compare`` anchors the pins, records what it bound, then calls the
    foundry compare. The report echoes the option, names the mode, states how
    many pins were held and lists the disclosures -- all warnings, so the
    fake's own verdict stands."""
    plain = run_lvs(json.dumps(_request(tmp_path)))
    fake_klayout["pin_anchors"] = RECORD
    scripts = _snapshot_scripts(monkeypatch)
    report = run_lvs(json.dumps(_request(tmp_path, options={ANCHOR_OPTION: True})))
    assert Path(_script(fake_klayout)).name == OVERLAY
    assert Path(_script(fake_klayout)).parent != tmp_path
    (text,) = scripts
    deck = json.dumps(str((tmp_path / "pdk.lvs").resolve()))
    assert text.rstrip("\n").splitlines()[-1] == f"# %include {deck}"
    assert "anchored = []" in text and "same_nets!(" in text
    assert report["options"] == {ANCHOR_OPTION: True}
    assert report["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 3,
    }
    runset = report["provenance"]["runset"]
    assert runset["comparison_mode"] == "foundry_runset_plus_overlay"
    assert "abstract_cell_name_binding" not in runset
    assert runset["content_hash"] == report["provenance"]["deck"]["content_hash"]
    anchored = _entries(report, ANCHORED)
    assert [(e["circuit"]["layout"], e["details"]["pins"]) for e in anchored] == [
        ("LEAF", ["A"]),
        ("TOP", ["G1", "G2"]),
    ]
    assert all(e["severity"] == "warning" and e["side"] == "both" for e in anchored)
    assert all(e["details"]["pins_truncated"] is False for e in anchored)
    (unbound,) = _entries(report, CATEGORY_PIN_UNBOUND)
    assert unbound["severity"] == "warning"
    assert unbound["details"] == {
        "circuit": "TOP",
        "pin": "VDD",
        "reason": "ambiguous_pin_name",
    }
    assert report["error_count"] == 0 and report["status"] == plain["status"]
    assert report["mismatch_count"] == len(report["mismatches"])
    # The fake's own findings stand exactly as without the option.
    assert [
        m
        for m in report["mismatches"]
        if m["category"] not in (ANCHORED, CATEGORY_PIN_UNBOUND)
    ] == plain["mismatches"]
    assert report["category_counts"] == {
        **plain["category_counts"],
        ANCHORED: 2,
        CATEGORY_PIN_UNBOUND: 1,
    }


def test_the_wrapper_anchors_pins_and_never_patches_the_deck(tmp_path):
    section = pin_anchor_section(True)
    assert pin_anchor_section(False) == ""
    assert section.startswith("  anchored = []\n  unbound = []\n")
    assert section.rstrip("\n").endswith(
        f'File.write("{PIN_ANCHORS_RECORD}", JSON.generate('
        '{"anchored" => anchored, "unbound" => unbound}))'
    )
    assert "netlist.top_circuits.each" in section
    assert "schematic.circuit_by_name(layout_circuit.name)" in section
    assert "same_nets!(layout_circuit, net, reference_circuit, ref_net)" in section
    assert "net_for_pin(" in section
    deck = tmp_path / "pdk.lvs"
    deck.write_text("compare\n")
    before = deck.read_bytes()
    from klayout_tools.lvs_runset_name_binding import (
        OVERLAY_SCRIPT,
        name_binding_script,
    )

    script = Path(
        name_binding_script(str(tmp_path), str(deck), {}, {}, pre_compare=section)
    )
    assert script.name == OVERLAY_SCRIPT
    assert deck.read_bytes() == before
    assert script.read_text().count("def compare") == 1


def test_the_anchors_run_after_the_layout_ties(tmp_path):
    """A tie restores the rail's pin names; the anchors must read the pins
    the foundry compare sees, so the tie section comes first."""
    from helpers import lvs_layout_tie_fixtures as ties
    from klayout_tools.lvs_runset_layout_ties import layout_tie_section
    from klayout_tools.lvs_runset_name_binding import name_binding_script

    section = layout_tie_section(str(tmp_path), ties.TIE["layout_short_nets"]["nets"])
    deck = tmp_path / "pdk.lvs"
    deck.write_text("compare\n")
    text = Path(
        name_binding_script(
            str(tmp_path),
            str(deck),
            {},
            {},
            pre_compare=section + pin_anchor_section(True),
        )
    ).read_text()
    order = [
        text.index(s) for s in ("ties = JSON.parse", "anchored = []", "super(*args)")
    ]
    assert order == sorted(order)


def test_a_wrapper_that_left_no_record_is_an_error(tmp_path, fake_klayout):
    """The option was on and the deck ran behind the wrapper, yet nothing
    says which pins were bound: an option believed in force but absent is
    worse than an error."""
    with pytest.raises(LvsError, match="left no usable record of the pins"):
        run_lvs(json.dumps(_request(tmp_path, options={ANCHOR_OPTION: True})))


def test_the_option_is_echoed_and_replayed(tmp_path, fake_klayout):
    fake_klayout["pin_anchors"] = RECORD
    report = run_lvs(json.dumps(_request(tmp_path, options={ANCHOR_OPTION: True})))
    assert lvs._reconstruct_runset_request(report)["options"] == {ANCHOR_OPTION: True}
    off = run_lvs(json.dumps(_request(tmp_path, options={ANCHOR_OPTION: False})))
    assert lvs._reconstruct_runset_request(off)["options"] == {ANCHOR_OPTION: False}
    plain = run_lvs(json.dumps(_request(tmp_path)))
    assert "options" not in lvs._reconstruct_runset_request(plain)
