"""``klt signoff --attest 9``: a ``pins`` key klt does not interpret is visible
in the output instead of absent from it (issue #9694).

Only ``pins.pdk`` and ``pins.tools`` are read. Any other key -- ``exceptions``
included -- is passthrough: never validated, never compared to cited evidence.
It used to leave no trace, so a green ``[PASS] pin ...`` block sat beside an
object klt had never looked at.
"""

from __future__ import annotations

import json
from pathlib import Path

from helpers.signoff_item9 import OK_ARGV, PINS, make_inventory, make_repo
from klayout_tools.cli import main
from klayout_tools.signoff_attest import build_attestation, render_envelope
from klayout_tools.signoff_attest_text import attestation_check_line

_NG_REF = {"from": "config/toolchain.json", "key": "tools.ngspice.commit"}
_EXCEPTIONS = [{"models_lib_sha256": "ab" * 32}, {"stamp_scoep": "x", "bogus": 1}]


def _inventory(tmp_path, **pins) -> tuple[Path, str]:
    repo = make_repo(tmp_path)
    return repo, make_inventory(
        repo,
        pins={**PINS, **pins},
        testbenches=["tb/a.spice"],
        cold_start={"argv": OK_ARGV},
    )


def _pin_roles(envelope: dict) -> list[str]:
    return [c["role"] for c in envelope["attestation"]["checks"] if c["check"] == "pin"]


def _unrecognized(envelope: dict) -> list[dict]:
    return [
        c
        for c in envelope["attestation"]["checks"]
        if c["check"] == "pin" and c["role"] == "unrecognized"
    ]


def test_an_extra_pins_key_emits_exactly_one_unrecognized_check(tmp_path):
    _, inventory = _inventory(tmp_path, exceptions=_EXCEPTIONS)

    envelope = build_attestation(9, inventory)

    assert _unrecognized(envelope) == [
        {
            "check": "pin",
            "role": "unrecognized",
            "key": "exceptions",
            "passed": True,
            "ignored": True,
        }
    ]
    # It reports; it never fails the attestation.
    assert envelope["status"] == "pass"


def test_unrecognized_checks_are_sorted_by_key_not_inventory_order(tmp_path):
    _, inventory = _inventory(tmp_path, zeta=1, exceptions=[], alpha={})

    envelope = build_attestation(9, inventory)

    assert [c["key"] for c in _unrecognized(envelope)] == [
        "alpha",
        "exceptions",
        "zeta",
    ]
    assert _pin_roles(envelope) == ["pdk", "tools"] + ["unrecognized"] * 3


def test_a_misspelled_pins_key_is_named_not_swallowed(tmp_path):
    # The shape in the issue: a typo'd key under ``pins`` used to disable the
    # declaration it was written to make while the attestation stayed green.
    _, inventory = _inventory(tmp_path, exceptoins=_EXCEPTIONS)

    envelope = build_attestation(9, inventory)

    assert [c["key"] for c in _unrecognized(envelope)] == ["exceptoins"]


def test_exceptions_as_list_or_object_each_get_one_check(tmp_path):
    for value in (_EXCEPTIONS, {"models_lib_sha256": "ab" * 32}):
        _, inventory = _inventory(
            tmp_path / str(type(value).__name__), exceptions=value
        )

        envelope = build_attestation(9, inventory)

        assert [c["key"] for c in _unrecognized(envelope)] == ["exceptions"]


def test_the_value_is_not_echoed_into_the_envelope(tmp_path):
    # klt did not interpret it, so it must not read as though klt vouched for it.
    _, inventory = _inventory(tmp_path, exceptions=_EXCEPTIONS)

    check = _unrecognized(build_attestation(9, inventory))[0]

    assert set(check) == {"check", "role", "key", "passed", "ignored"}


def test_pdk_and_tools_only_pins_add_no_check(tmp_path):
    _, inventory = _inventory(tmp_path)  # the default PINS fixture

    envelope = build_attestation(9, inventory)

    assert _unrecognized(envelope) == []
    assert _pin_roles(envelope) == ["pdk", "tools"]
    assert "unrecognized" not in render_envelope(envelope)
    assert "ignored" not in render_envelope(envelope)


def test_an_extra_key_changes_the_envelope_only_by_its_own_checks(tmp_path):
    plain = build_attestation(9, _inventory(tmp_path / "plain")[1])
    extra = build_attestation(
        9, _inventory(tmp_path / "extra", exceptions=_EXCEPTIONS)[1]
    )

    kept = [c for c in extra["attestation"]["checks"] if c["role"] != "unrecognized"]

    assert kept == plain["attestation"]["checks"]
    assert (
        extra["attestation"]["check_count"] == plain["attestation"]["check_count"] + 1
    )
    assert extra["attestation"]["passed_count"] == (
        plain["attestation"]["passed_count"] + 1
    )


def test_a_non_object_pins_block_is_graded_as_before(tmp_path):
    repo = make_repo(tmp_path)
    inventory = make_inventory(
        repo,
        pins=["exceptions"],
        testbenches=["tb/a.spice"],
        cold_start={"argv": OK_ARGV},
    )

    envelope = build_attestation(9, inventory)

    assert _unrecognized(envelope) == []
    assert envelope["status"] == "fail"
    assert _pin_roles(envelope) == ["pdk", "tools"]


def test_reference_form_pins_keep_their_provenance_beside_an_extra_key(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "config").mkdir()
    (repo / "config" / "toolchain.json").write_text(
        json.dumps({"tools": {"ngspice": {"commit": "a1b2c3d4e5f6"}}})
    )
    inventory = make_inventory(
        repo,
        pins={**PINS, "tools": {"ngspice": _NG_REF}, "exceptions": _EXCEPTIONS},
        testbenches=["tb/a.spice"],
        cold_start={"argv": OK_ARGV},
    )

    envelope = build_attestation(9, inventory)

    tools = next(c for c in envelope["attestation"]["checks"] if c["role"] == "tools")
    assert tools["resolved_from"] == {"ngspice": _NG_REF}
    assert tools["value"] == {"ngspice": "a1b2c3d4e5f6"}
    (note,) = _unrecognized(envelope)
    assert "resolved_from" not in note


def test_a_failing_pin_still_fails_beside_an_unrecognized_key(tmp_path):
    _, inventory = _inventory(tmp_path, pdk={"name": "sky130A"}, exceptions=[])

    envelope = build_attestation(9, inventory)

    assert envelope["status"] == "fail"
    assert [
        c["passed"] for c in envelope["attestation"]["checks"] if c["role"] == "pdk"
    ] == [False]
    assert [c["key"] for c in _unrecognized(envelope)] == ["exceptions"]


def test_text_line_is_a_note_not_a_pass():
    check = {
        "check": "pin",
        "role": "unrecognized",
        "key": "exceptions",
        "passed": True,
        "ignored": True,
    }

    assert (
        attestation_check_line(check) == "[NOTE] pin exceptions: not interpreted by klt"
    )


def test_attest_text_output_prints_the_note_and_exits_zero(tmp_path, capsys):
    _, inventory = _inventory(tmp_path, exceptions=_EXCEPTIONS)

    code = main(["signoff", "--attest", "9", "--inventory", inventory])

    out = capsys.readouterr().out
    assert code == 0
    assert "[NOTE] pin exceptions: not interpreted by klt" in out
    assert "[PASS] pin exceptions" not in out
    assert "[PASS] pin pdk" in out
    assert "[PASS] pin tools" in out


def test_attest_json_output_carries_the_check(tmp_path, capsys):
    _, inventory = _inventory(tmp_path, exceptions=_EXCEPTIONS)

    code = main(
        ["signoff", "--attest", "9", "--inventory", inventory, "--format", "json"]
    )

    assert code == 0
    assert [c["key"] for c in _unrecognized(json.loads(capsys.readouterr().out))] == [
        "exceptions"
    ]


def test_check_round_trips_an_envelope_that_carries_the_note(tmp_path, capsys):
    repo, inventory = _inventory(tmp_path, exceptions=_EXCEPTIONS)
    committed = repo / "evidence" / "item9.json"
    committed.parent.mkdir()
    committed.write_text(render_envelope(build_attestation(9, inventory)))
    capsys.readouterr()

    code = main(
        ["signoff", "--attest", "9", "--inventory", inventory]
        + ["--check", str(committed), "--format", "json"]
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 0
    assert report["status"] == "match"


def test_check_of_an_envelope_minted_before_the_change_reports_drift(tmp_path, capsys):
    # An envelope committed by an earlier klt, from an inventory that already
    # carried ``pins.exceptions``, has no ``unrecognized`` check. ``--check``
    # reports the added check as the whole-list ``attestation.checks`` drift an
    # inventory that gained a check always produces; a re-attest clears it.
    repo, inventory = _inventory(tmp_path, exceptions=_EXCEPTIONS)
    old = build_attestation(9, inventory)
    old["attestation"]["checks"] = [
        c for c in old["attestation"]["checks"] if c["role"] != "unrecognized"
    ]
    old["attestation"]["check_count"] -= 1
    old["attestation"]["passed_count"] -= 1
    committed = repo / "evidence" / "item9.json"
    committed.parent.mkdir()
    committed.write_text(render_envelope(old))
    capsys.readouterr()

    code = main(
        ["signoff", "--attest", "9", "--inventory", inventory]
        + ["--check", str(committed), "--format", "json"]
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 3
    assert report["status"] == "drifted"
    assert report["fresh_status"] == "pass"
    assert "attestation.checks" in {entry["field"] for entry in report["drift"]}

    # Re-attesting is the documented cure.
    committed.write_text(render_envelope(build_attestation(9, inventory)))
    code = main(
        ["signoff", "--attest", "9", "--inventory", inventory]
        + ["--check", str(committed), "--format", "json"]
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"
