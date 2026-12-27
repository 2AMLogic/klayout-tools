"""``deck_drift`` under ``klt signoff --reproducible`` (issue #11337): a
committed record that does not depend on what the grading host has at a
cited ``klayout``-engine report's deck path.

A ``klt drc --engine klayout --deck-file <absolute script>`` report records
the producing host's path, and ``_running_drc_deck_hash`` hashed whatever
``resolve_report_deck`` found there: the cited bytes (``current``), other
bytes (``stale``) or nothing (``unverifiable``). The bytes of a
``--manifest`` render therefore differed across hosts with no evidence
changed. Under ``--reproducible`` (the record mode of issue #10106) every
``deck_drift`` entry reads ``not_recorded`` and no deck is hashed, so the
render is byte-identical on every host; the default mode still compares.

Each "host" is the same manifest and the same cited report, rendered after
only the file at the recorded deck path changes. Verifying such a record,
and the live comparison the mode leaves to ``klt drc --check``, is in
``test_signoff_deck_drift_reproducible_check``. Fixtures are imported from
``test_signoff_deck_drift`` and ``test_signoff_deck_drift_check`` (the
cross-module pattern the latter itself uses), and the LVS/ERC shapes from
``test_signoff_deck_drift_lvs_erc``.
"""

from __future__ import annotations

import json
import os
from unittest.mock import Mock

import pytest

import klayout_tools.signoff_deck_drift as module
from klayout_tools._digest import content_hash_bytes
from klayout_tools.cli import main
from klayout_tools.coverage_work import build_check_coverage
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_deck_drift import DECK_DRIFT_NOT_RECORDED
from klayout_tools.signoff_runset import reproducible_rendering
from test_signoff_deck_drift import (
    OTHER,
    RUNNING,
    _drc,
    _klayout_deck,
    _manifest,
    _provenance,
    _write,
)
from test_signoff_deck_drift_check import _crosscheck, _side
from test_signoff_deck_drift_lvs_erc import _inherited_evidence, _manifest_for

#: What the grading host has at the recorded deck path.
_HOSTS = ("cited-bytes", "other-bytes", "absent")

_STATE = "state"
_RUNNING = "running_deck_content_hash"
_CITED = "cited_deck_content_hash"

_NOT_RECORDED = {_STATE: DECK_DRIFT_NOT_RECORDED, _RUNNING: None}


_CITED_TEXT = b"# cited bytes\n"
#: What ``klt`` records for a deck script holding ``_CITED_TEXT``.
_CITED_HASH = content_hash_bytes(_CITED_TEXT)


def _leave_deck_as(host: str, deck: str) -> None:
    """Make the file at ``deck`` what ``host`` has there: the bytes the report
    hashed, other bytes, or nothing."""
    if host == "absent":
        os.unlink(deck)
    else:
        with open(deck, "wb") as handle:
            handle.write(_CITED_TEXT if host == "cited-bytes" else b"# edited\n")


def _klayout_report(tmp_path) -> tuple[dict, str]:
    """A ``klayout``-engine clean report naming an absolute deck path that
    holds the cited bytes -- the report and the path it records."""
    deck, report = _klayout_deck(tmp_path, "deck.drc", _CITED_TEXT.decode())
    assert report["deck"] == str(deck)
    assert report["provenance"]["deck"]["content_hash"] == _CITED_HASH
    return report, str(deck)


def _violating(report: dict) -> dict:
    """The same report, failing: its disclosure sits on ``detail.cited_evidence``."""
    return {
        **report,
        "status": "violations",
        "violation_count": 1,
        "rule_counts": {"m1.1": 1},
        "violations": [
            {"rule": "m1.1", "bbox": {"left": 0, "bottom": 0, "right": 1, "top": 1}}
        ],
    }


def _manifest_path(tmp_path, report: dict) -> str:
    return _write(
        tmp_path, "manifest.json", _manifest(_write(tmp_path, "d.json", report))
    )


def _render(
    source: str, *flags: str, capsys, mode: str = "--manifest"
) -> tuple[int, str]:
    """``klt signoff --manifest`` (or ``--fleet``) through the CLI:
    ``(exit, stdout bytes)``."""
    code = main(["signoff", mode, source, "--format", "json", *flags])
    return code, capsys.readouterr().out


def _on_each_host(deck: str, manifest: str, *flags: str, capsys) -> dict[str, str]:
    """The render on each host: one manifest, one cited report, only the
    file at ``deck`` changing between renders."""
    renders = {}
    for host in _HOSTS:
        _leave_deck_as(host, deck)
        renders[host] = _render(manifest, *flags, capsys=capsys)[1]
    return renders


def _item(report: dict, item_id: int) -> dict:
    return next(item for item in report["items"] if item["id"] == item_id)


def _cited_evidence(item: dict) -> dict:
    """The citation an item 3 renders: ``citation`` when met, else the
    ``detail.cited_evidence`` echo."""
    return (
        item["citation"]
        if item["status"] == "met"
        else item["detail"]["cited_evidence"]
    )


def _entries(value):
    """Every ``deck_drift`` entry in ``value``, ``engines`` and ``decks``
    members included."""
    if isinstance(value, dict):
        if _CITED in value and _STATE in value:
            yield value
        for item in value.values():
            yield from _entries(item)
    elif isinstance(value, list):
        for item in value:
            yield from _entries(item)


def _normalised(value):
    """``value`` with every entry's live comparison replaced by the mode's."""
    if isinstance(value, dict):
        replaced = {k: _normalised(v) for k, v in value.items()}
        if _CITED in replaced and _STATE in replaced:
            replaced.update(_NOT_RECORDED)
        return replaced
    if isinstance(value, list):
        return [_normalised(v) for v in value]
    return value


def _assert_not_recorded(entry: dict) -> None:
    assert {key: entry[key] for key in _NOT_RECORDED} == _NOT_RECORDED


# --------------------------------------------------------------------------- #
# AC 1: byte-identical across hosts, through the CLI
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("failing", [False, True], ids=["met-citation", "unmet-detail"])
def test_record_is_byte_identical_whatever_the_host_has_at_the_deck_path(
    tmp_path, capsys, failing
):
    """The reported defect, end to end: without the flag the three renders
    differ (``current`` / ``stale`` / ``unverifiable``); under it they are
    the same bytes -- on a met citation, and on the ``detail.cited_evidence``
    an unmet item renders alike."""
    report, deck = _klayout_report(tmp_path)
    if failing:
        report = _violating(report)
    manifest = _manifest_path(tmp_path, report)

    default = _on_each_host(deck, manifest, capsys=capsys)
    states = {
        host: _cited_evidence(_item(json.loads(text), 3))["deck_drift"][_STATE]
        for host, text in default.items()
    }
    assert states == {
        "cited-bytes": "current",
        "other-bytes": "stale",
        "absent": "unverifiable",
    }
    assert len(set(default.values())) == 3

    renders = _on_each_host(deck, manifest, "--reproducible", capsys=capsys)

    assert len(set(renders.values())) == 1
    for host, text in renders.items():
        item = _item(json.loads(text), 3)
        assert (item["status"], item["reason"]) == (
            ("unmet", "check_failed") if failing else ("met", None)
        ), host
        _assert_not_recorded(_cited_evidence(item)["deck_drift"])


def test_only_the_live_comparison_differs_from_the_default_record(tmp_path, capsys):
    """AC 2: the mode's record is the default one with each live comparison
    replaced and nothing else -- so grade, reason, input verification, the
    cited deck hash and the cited klt version are those of the default
    render, and are the same on every host in both modes."""
    report, deck = _klayout_report(tmp_path)
    manifest = _manifest_path(tmp_path, _violating(report))

    default = _on_each_host(deck, manifest, capsys=capsys)
    renders = _on_each_host(deck, manifest, "--reproducible", capsys=capsys)

    def cited(text: str) -> dict:
        item = _item(json.loads(text), 3)
        assert (item["status"], item["reason"]) == ("unmet", "check_failed")
        return _cited_evidence(item)

    mode = cited(next(iter(renders.values())))
    assert (
        len({tuple(cited(text)["deck_drift"].items()) for text in renders.values()})
        == 1
    )
    for text in default.values():
        graded = cited(text)
        for key in ("input_verified", "content_hash"):
            assert graded[key] == mode[key]
        for key in (_CITED, "cited_klt_version"):
            assert graded["deck_drift"][key] == mode["deck_drift"][key]

    assert mode["deck_drift"][_CITED] == _CITED_HASH
    assert mode["deck_drift"]["cited_klt_version"] == "0.8.0"
    # The default's cited-bytes host compared the cited hash with itself ...
    assert cited(default["cited-bytes"])["deck_drift"][_RUNNING] == _CITED_HASH
    # ... and the mode's bytes are that render with the comparison replaced.
    assert (
        next(iter(renders.values()))
        == json.dumps(_normalised(json.loads(default["cited-bytes"])), indent=2) + "\n"
    )


def test_a_drifted_deck_prints_no_text_line_under_the_mode(tmp_path, capsys):
    """``--format text`` prints a line only for a ``stale`` deck; the mode
    records none, so a drifted deck is silent there and named without it."""
    report, deck = _klayout_report(tmp_path)
    report["provenance"]["deck"]["content_hash"] = OTHER
    manifest = _manifest_path(tmp_path, report)

    assert main(["signoff", "--manifest", manifest, "--format", "text"]) == 3
    lines = [
        line for line in capsys.readouterr().out.splitlines() if "deck_drift:" in line
    ]
    assert lines and "stale" in lines[0]

    code = main(
        ["signoff", "--manifest", manifest, "--format", "text", "--reproducible"]
    )
    assert code == 3
    assert "deck_drift:" not in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# Every embedded entry: cross-check sides, inherited decks, compound parts
# --------------------------------------------------------------------------- #


def test_crosscheck_top_level_fields_no_longer_follow_the_native_deck(tmp_path, capsys):
    """Without the mode the deciding side flips with the native deck: a
    ``current`` native side ties (the curated side's fields), an absent one
    outranks the curated side (the native side's). Under it every side ties
    on ``not_recorded``, so the curated side is named on every host and the
    bytes do not move."""
    native_deck, native = _klayout_deck(tmp_path, "native.drc", _CITED_TEXT.decode())
    native["provenance"]["klt_version"] = "0.7.0"
    report = _crosscheck(_side(), native)
    manifest = _manifest_path(tmp_path, report)
    deck = str(native_deck)

    default = _on_each_host(deck, manifest, capsys=capsys)
    top = {
        host: _item(json.loads(text), 3)["citation"]["deck_drift"]
        for host, text in default.items()
    }
    assert top["cited-bytes"][_CITED] == RUNNING
    assert (top["absent"][_CITED], top["absent"]["cited_klt_version"]) == (
        _CITED_HASH,
        "0.7.0",
    )
    assert len(set(default.values())) == 3

    renders = _on_each_host(deck, manifest, "--reproducible", capsys=capsys)

    assert len(set(renders.values())) == 1
    drift = _item(json.loads(renders["absent"]), 3)["citation"]["deck_drift"]
    _assert_not_recorded(drift)
    assert (drift[_CITED], drift["cited_klt_version"]) == (RUNNING, "0.8.0")
    engines = drift["engines"]
    assert set(engines) == {"curated", "native"}
    assert (engines["curated"][_CITED], engines["curated"]["cited_klt_version"]) == (
        RUNNING,
        "0.8.0",
    )
    assert (engines["native"][_CITED], engines["native"]["cited_klt_version"]) == (
        _CITED_HASH,
        "0.7.0",
    )
    for entry in _entries(drift):
        _assert_not_recorded(entry)


def test_inherited_decks_and_compound_parts_read_not_recorded(tmp_path):
    """An LVS report over a pre-extracted netlist (issue #11045) recording
    both decks: the default names the worse deck; the mode records
    ``not_recorded`` on every entry -- item 4's citation, each ``decks``
    member, and item 11's LVS and ERC parts alike."""
    erc, lvs = _inherited_evidence(tmp_path, OTHER, RUNNING)
    manifest = _manifest_for(erc, lvs)

    default = build_tier_report(manifest)
    item_4 = _item(default, 4)["citation"]["deck_drift"]
    assert item_4[_STATE] == "stale"
    assert {side: entry[_STATE] for side, entry in item_4["decks"].items()} == {
        "lvs": "current",
        "extraction": "stale",
    }
    assert {
        part["deck_drift"][_STATE] for part in _item(default, 11)["citation"]["parts"]
    } == {"stale", "current"}

    with reproducible_rendering():
        report = build_tier_report(manifest)

    assert _item(report, 4)["status"] == _item(default, 4)["status"] == "met"
    assert _item(report, 11)["status"] == _item(default, 11)["status"] == "met"
    entries = [entry for item in report["items"] for entry in _entries(item)]
    assert len(entries) >= 5
    for entry in entries:
        _assert_not_recorded(entry)


def test_two_deck_lvs_uses_extraction_provenance_when_states_tie(tmp_path):
    erc, lvs = _inherited_evidence(tmp_path, RUNNING, OTHER)
    manifest = _manifest_for(erc, lvs)

    live = _item(build_tier_report(manifest), 4)["citation"]["deck_drift"]
    assert live[_CITED] == live["decks"]["lvs"][_CITED] == OTHER
    with reproducible_rendering():
        drift = _item(build_tier_report(manifest), 4)["citation"]["deck_drift"]
    assert drift[_CITED] == drift["decks"]["extraction"][_CITED] == RUNNING
    assert drift["decks"]["lvs"][_CITED] == OTHER


def test_installed_deck_citations_do_not_depend_on_what_this_install_hashes(
    tmp_path, monkeypatch
):
    """The installed-deck leg (LVS and ERC hash ``provenance.deck.name``) is
    normalised too: a host that cannot hash the deck renders the same bytes
    as one that can, where the default renders differ."""
    erc, lvs = _inherited_evidence(tmp_path, OTHER)
    manifest = _manifest_for(erc, lvs)
    unhashable = Mock(side_effect=OSError("no deck"))

    with reproducible_rendering(), monkeypatch.context() as patched:
        able = json.dumps(build_tier_report(manifest), sort_keys=True)
        patched.setattr(module, "deck_content_hash", unhashable)
        assert json.dumps(build_tier_report(manifest), sort_keys=True) == able

    able = json.dumps(build_tier_report(manifest), sort_keys=True)
    with monkeypatch.context() as patched:
        patched.setattr(module, "deck_content_hash", unhashable)
        assert json.dumps(build_tier_report(manifest), sort_keys=True) != able


@pytest.mark.parametrize("leg", ["curated", "packaged-basename", "pdk-root-token"])
def test_every_resolver_leg_reads_not_recorded_under_the_mode(
    tmp_path, monkeypatch, leg
):
    """The mode covers each way ``resolve_report_deck`` places a deck, not
    only the literal path: a curated deck name, a packaged basename (issue
    #5709) and a ``$PDK_ROOT/`` token (issue #8493). Each compares live
    without the flag."""
    if leg == "curated":
        report = _drc()
    elif leg == "packaged-basename":
        report = _drc(
            _provenance(deck_hash=OTHER, deck_name="asap7.drc"),
            engine="klayout",
            deck="asap7.drc",
            coverage=build_check_coverage(checked=["m1.1"]),
        )
    else:
        deck, report = _klayout_deck(tmp_path, "deck.drc", "# rule\n")
        placed = tmp_path / "sky130A" / "tech"
        placed.mkdir(parents=True)
        (placed / "deck.drc").write_text("# rule\n")
        monkeypatch.setenv("PDK_ROOT", str(tmp_path))
        report["deck"] = "$PDK_ROOT/sky130A/tech/deck.drc"
    manifest = _manifest(_write(tmp_path, "m.json", report))

    live = _item(build_tier_report(manifest), 3)["citation"]["deck_drift"]
    assert live[_STATE] == ("stale" if leg == "packaged-basename" else "current")
    assert live[_RUNNING] is not None

    with reproducible_rendering():
        drift = _item(build_tier_report(manifest), 3)["citation"]["deck_drift"]
    _assert_not_recorded(drift)
    assert drift[_CITED] == report["provenance"]["deck"]["content_hash"]
    assert (
        drift[_CITED] == live[_CITED]
        and drift["cited_klt_version"] == live["cited_klt_version"]
    )


# --------------------------------------------------------------------------- #
# What the mode checks, and what it leaves alone
# --------------------------------------------------------------------------- #


def test_no_deck_is_hashed_under_the_mode(tmp_path, monkeypatch):
    """``deck_drift`` is report-only, so the mode skips the comparison
    altogether: neither the DRC nor the installed-deck hasher runs, where
    the default resolves and hashes once per citation."""
    report, _ = _klayout_report(tmp_path)
    manifest = _manifest(_write(tmp_path, "m.json", report))
    running = Mock(wraps=module._running_deck_hash)
    installed = Mock(wraps=module._installed_deck_hash)
    monkeypatch.setattr(module, "_running_deck_hash", running)
    monkeypatch.setattr(module, "_installed_deck_hash", installed)

    with reproducible_rendering():
        item = _item(build_tier_report(manifest), 3)
    assert (item["status"], item["reason"]) == ("met", None)
    _assert_not_recorded(item["citation"]["deck_drift"])
    running.assert_not_called()
    installed.assert_not_called()

    live = _item(build_tier_report(manifest), 3)["citation"]["deck_drift"]
    running.assert_called_once()
    installed.assert_not_called()
    assert (live[_STATE], live[_RUNNING]) == ("current", live[_CITED])


def test_the_mode_ends_with_its_scope(tmp_path):
    """A grading after the scope compares live again."""
    report, _ = _klayout_report(tmp_path)
    manifest = _manifest(_write(tmp_path, "m.json", report))

    with reproducible_rendering():
        build_tier_report(manifest)
    drift = _item(build_tier_report(manifest), 3)["citation"]["deck_drift"]

    assert drift[_STATE] == "current"
    assert drift[_RUNNING] == drift[_CITED]


def test_a_fleet_roll_up_renders_the_same_with_the_flag(tmp_path, capsys):
    """``--fleet`` takes the flag; a roll-up's reduced item views carry no
    ``deck_drift``, so a block citing the deck-path report rolls up to the
    same bytes with or without it, whatever the host has at the path."""
    report, deck = _klayout_report(tmp_path)
    fleet = _write(
        tmp_path,
        "fleet.json",
        {
            "blocks": [
                {
                    "block": "b",
                    "kind": "analog",
                    "evidence": {"3": _write(tmp_path, "d.json", report)},
                }
            ]
        },
    )
    _leave_deck_as("cited-bytes", deck)
    code, default = _render(fleet, capsys=capsys, mode="--fleet")
    _leave_deck_as("absent", deck)
    code_absent, without = _render(fleet, capsys=capsys, mode="--fleet")
    _, with_flag = _render(fleet, "--reproducible", capsys=capsys, mode="--fleet")

    assert code == code_absent
    assert default == without == with_flag
    assert "deck_drift" not in with_flag and DECK_DRIFT_NOT_RECORDED not in with_flag
