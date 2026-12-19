"""``reference.source_cards`` through the compare, the report and the CLI
(issue #9183).

The companion of ``tests/test_lvs_source_cards.py``, which pins what the
reader accepts natively, the request validation, the text filter and the
connectivity each treatment leaves in the parsed netlist (split for the
per-file size ratchet). This module follows the opt-in the rest of the way:
the issue's two failing references reaching a compare and binding the
unmodified file, the treatment reaching the verdict, the ``subckt-call``
form, and the CLI's two outcomes, ``--check`` and ``--check --rerun``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import lvs_tmp_repo
import test_lvs as base
from klayout_tools import lvs
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, run_lvs
from klayout_tools.lvs_source_cards import (
    CATEGORY_REFERENCE_SOURCE_CARD_APPLIED,
    SourceCard,
    strip_source_cards,
)
from test_lvs_source_cards import (
    _REPRO_REFERENCE,
    _dut_reference,
    _request,
    _write_repro_gds,
)

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

#: A schematic-flow (``subckt-call``) reference with a bias source beside its
#: device calls, against ``test_lvs``'s plain-element inverter layout.
_SUBCKT_CALL_REFERENCE = """\
.subckt inv A Y VPWR VGND
XM1 Y A VGND VGND sky130_fd_pr__nfet_01v8 L=0.15u W=0.65u
XM2 Y A VPWR VPWR sky130_fd_pr__pfet_01v8 L=0.15u W=1.0u
I1 VPWR Y 1u
.ends
"""


def _source_disclosures(report: dict) -> list[dict]:
    return [
        m
        for m in report["mismatches"]
        if m["category"] == CATEGORY_REFERENCE_SOURCE_CARD_APPLIED
    ]


def test_source_card_inline_comment_cannot_supply_a_missing_node():
    text = ".subckt TOP a b\nR1 a b 1k\nV1 a ; the supply\n.ends TOP\n"

    with pytest.raises(LvsError) as error:
        strip_source_cards(text, {"V": "open"}, "ref.sp")

    assert str(error.value) == (
        "request.reference.source_cards: card 'V1' at ref.sp, line 3 "
        "names fewer than two nodes"
    )


@pytest.mark.parametrize(
    ("card", "blank_lines"),
    [
        ("V1 a b; the supply\n", "\n"),
        ("V1 a ; first node\n+ b DC 1\n", "\n\n"),
        ("V1 a\n+ ; comment on continuation\n+ b; the supply\n", "\n\n\n"),
    ],
)
def test_source_card_inline_comment_ends_at_its_physical_newline(card, blank_lines):
    prefix = ".subckt TOP a b\nI1 a b 1m ; keep this comment\n"
    stripped, records = strip_source_cards(
        prefix + card + ".ends TOP\n", {"V": "open"}, "ref.sp"
    )

    assert stripped == prefix + blank_lines + ".ends TOP\n"
    assert records == [SourceCard("V", "V1", ("a", "b"), "TOP", 3, "open")]


# --------------------------------------------------------------------------- #
# The compare, the report and its digest
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("card", "policy", "element", "instance", "joined"),
    [
        ("I1 p a 1m\n", {"I": "open"}, "I", "I1", False),
        ("V1 p a 1.2\n", {"V": "short"}, "V", "V1", True),
    ],
)
def test_issue_repro_references_reach_a_compare_and_bind_the_unmodified_file(
    tmp_path, card, policy, element, instance, joined
):
    """The issue's acceptance: both failing references (the issue's GDS and
    ``sg13g2`` deck) now reach a compare. A mismatch is a valid result -- the
    two wires hold no resistor. ``reference_sha256`` is the digest of the file
    as written, and one disclosure names the card, its nodes, its line and
    the applied treatment."""
    _write_repro_gds(tmp_path / "dut.gds")
    reference_path = base._write(
        tmp_path / "ref.spice", _REPRO_REFERENCE.format(card=card)
    )
    request_path = base._write_request(
        tmp_path / "request.json",
        {
            "layout": {
                "file": str(tmp_path / "dut.gds"),
                "deck": "sg13g2",
                "top": "dut",
            },
            "reference": {
                "netlist": reference_path,
                "top": "dut",
                "source_cards": policy,
            },
        },
    )

    report = run_lvs(request_path)

    base._assert_lvs_report_conforms(report)
    assert report["status"] == "mismatch"
    assert (
        report["environment"]["reference_sha256"]
        == hashlib.sha256((tmp_path / "ref.spice").read_bytes()).hexdigest()
    )
    assert report["reference_conversion"] == {
        "form": "plain-element",
        "source_cards": policy,
    }
    (entry,) = _source_disclosures(report)
    assert entry["severity"] == "warning"
    assert entry["side"] == "reference"
    assert entry["category"] == CATEGORY_REFERENCE_SOURCE_CARD_APPLIED
    assert entry["details"] == {
        "element": element,
        "instance": instance,
        "nodes": ["p", "a"],
        "circuit": "dut",
        "line": 4,
        "action": policy[element],
        "joined": joined,
    }
    # A disclosure, never a finding: it is not counted among the errors.
    assert CATEGORY_REFERENCE_SOURCE_CARD_APPLIED not in report["category_error_counts"]


def test_open_compares_as_three_nets_and_short_as_two(tmp_path):
    """The treatment reaches the verdict, not only a disclosure. Against a
    layout of two resistors on three nets, the ``I`` card left open compares
    clean. The ``V`` card shorted joins ``p`` to ``a`` on the reference, which
    leaves both resistors between the same two nets -- a reference the layout
    does not implement, so nothing pairs."""
    opened = run_lvs(
        _request(tmp_path, _dut_reference("I1 p a dc 1m\n"), source_cards={"I": "open"})
    )

    assert opened["status"] == "match"
    assert len(_source_disclosures(opened)) == 1
    assert opened["counts"]["nets"] == {"layout": 3, "reference": 3, "matched": 3}

    shorted = run_lvs(
        _request(
            tmp_path,
            _dut_reference("V1 p a 1.2\n"),
            source_cards={"V": "short"},
            name="shorted",
        )
    )

    assert shorted["status"] == "mismatch"
    assert shorted["counts"]["nets"] == {"layout": 3, "reference": 2, "matched": 0}
    assert shorted["net_correspondence"] == []
    assert shorted["category_counts"][lvs.CATEGORY_DEVICE_UNMATCHED] == 2


def test_a_short_to_an_otherwise_unconnected_node_is_disclosed_as_unjoined(tmp_path):
    """A node only the source touched is not a net once the card is gone, so
    there is nothing to join: the entry says the short joined no nets rather
    than claiming a tie the netlist cannot carry."""
    report = run_lvs(
        _request(
            tmp_path,
            _dut_reference("V1 p n1 1.2\n"),
            source_cards={"V": "short"},
        )
    )

    (entry,) = _source_disclosures(report)
    assert entry["details"]["nodes"] == ["p", "n1"]
    assert entry["details"]["joined"] is False
    assert "'n1'" in entry["description"]
    assert "no nets were joined" in entry["description"]


def test_a_request_without_the_policy_echoes_nothing_new(tmp_path):
    """Opt-in only: with no ``reference.source_cards`` the report carries no
    ``reference_conversion`` block, no disclosure, and replays exactly as
    before the field existed."""
    report = run_lvs(_request(tmp_path, _dut_reference("")))

    assert report["status"] == "match"
    assert "reference_conversion" not in report
    assert _source_disclosures(report) == []
    reference = lvs._reconstruct_lvs_request(report)["reference"]
    assert "source_cards" not in reference
    assert "form" not in reference


def test_subckt_call_reference_filters_before_its_conversion(tmp_path):
    """The policy is applied to the original text, so it also serves the
    ``subckt-call`` form: the conversion never sees the ``I`` card, the
    converted reference matches the plain-element layout, and the policy
    rides that form's existing ``reference_conversion`` echo."""
    layout = base._write(tmp_path / "layout.spice", base._INVERTER_SPICE)
    request_path = _request(
        tmp_path,
        _SUBCKT_CALL_REFERENCE,
        source_cards={"I": "open"},
        layout={"netlist": layout, "top": "inv"},
    )
    request = json.loads(Path(request_path).read_text())
    request["reference"]["top"] = "inv"
    request["reference"]["form"] = "subckt-call"

    report = run_lvs(json.dumps(request))

    base._assert_lvs_report_conforms(report)
    assert report["status"] == "match"
    assert report["reference_conversion"] == {
        "form": "subckt-call",
        "deck": None,
        "device_map": None,
        "source_cards": {"I": "open"},
    }
    (entry,) = _source_disclosures(report)
    assert entry["details"]["line"] == 4
    assert entry["details"]["circuit"] == "inv"
    assert lvs._reconstruct_lvs_request(report)["reference"]["source_cards"] == {
        "I": "open"
    }


# --------------------------------------------------------------------------- #
# The CLI, --check and --rerun
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("card", "letter"), [("I1 p a 1m\n", "I"), ("V1 p a 1.2\n", "V")]
)
def test_cli_without_the_opt_in_keeps_exit_1_and_names_the_remedy(
    tmp_path, capsys, card, letter
):
    """The issue's observed behaviour is unchanged except for the message:
    exit 1, nothing on stdout (no envelope to commit), and the error on
    stderr naming the opt-in."""
    request_path = _request(tmp_path, _dut_reference(card))

    assert main(["lvs", request_path, "--format", "json"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"Not a known element type: '{letter}'" in captured.err
    assert "reference.source_cards" in captured.err


def test_cli_with_the_opt_in_emits_the_report_on_stdout(tmp_path, capsys):
    request_path = _request(
        tmp_path, _dut_reference("I1 p a dc 1m\n"), source_cards={"I": "open"}
    )

    assert main(["lvs", request_path, "--format", "json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "match"
    assert len(_source_disclosures(report)) == 1


def test_check_and_rerun_replay_the_policy_and_catch_a_source_value_change(
    tmp_path, capsys
):
    """A committed report verifies with cheap ``--check``, ``--check
    --rerun`` rebuilds the same compare from the report's own echo, and the
    cheap check alone notices when only the source's value changes -- the
    drift a hand-edited copy would have hidden."""
    # `_request` writes the reference beside the request, under its name.
    reference_path = tmp_path / "request_ref.spice"
    request_path = _request(
        tmp_path, _dut_reference("I1 p a dc 1m\n"), source_cards={"I": "open"}
    )
    report_path = tmp_path / "report.json"
    assert main(["lvs", request_path, "--format", "json", "-o", str(report_path)]) == 0
    committed = json.loads(report_path.read_text())
    capsys.readouterr()

    assert main(["lvs", "--check", str(report_path), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"

    assert (
        main(["lvs", "--check", str(report_path), "--rerun", "--format", "json"]) == 0
    )
    rerun = json.loads(capsys.readouterr().out)
    assert rerun["status"] == "match", rerun["drift"]
    assert rerun["drift"] == []
    assert rerun["fresh"]["reference_conversion"]["source_cards"] == {"I": "open"}
    assert len(_source_disclosures(rerun["fresh"])) == 1

    # The replay is what makes the rerun readable: the same reconstructed
    # request without the policy cannot parse the reference at all.
    request = lvs._reconstruct_lvs_request(committed, report_path=str(report_path))
    assert request["reference"]["source_cards"] == {"I": "open"}
    del request["reference"]["source_cards"]
    with pytest.raises(LvsError, match="reference.source_cards"):
        run_lvs(json.dumps(request))

    # Only the source's value changes. The compare never saw it, so a rerun
    # would still match; the digest of the original file cannot.
    reference_path.write_text(reference_path.read_text().replace("dc 1m", "dc 2m"))

    assert main(["lvs", "--check", str(report_path), "--format", "json"]) == 3
    check = json.loads(capsys.readouterr().out)
    assert check["status"] == "drifted"
    assert [c["field"] for c in check["checks"] if not c["match"]] == [
        "environment.reference_sha256"
    ]
