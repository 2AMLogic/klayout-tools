"""``citation.pex_layout_verified``: a ``pex`` citation states its layout's
own verdict beside the folded ``input_verified`` (issue #11577).

A ``pex`` envelope whose layout re-hashes and matches but whose schematic-side
inputs are unverifiable used to render ``input: not re-hashed ... the artifact
itself was not read``, and one whose schematic input went stale rendered
``CHANGED -- the artifact this envelope names no longer matches`` with the
layout untouched. ``input_verified`` still folds exactly as before (issue
#2875); the text now reads the layout's verdict off the new additive field.

Kept out of ``test_signoff.py`` (file-size ratchet); reuses its fixtures.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from klayout_tools.cli import main
from klayout_tools.cli.signoff_cmd import _print_input_verified
from klayout_tools.cli.signoff_tier_text import input_verified_statement
from klayout_tools.signoff import build_tier_report, check_tier_report
from klayout_tools.signoff_pex_inputs import drop_unrecorded_pex_layout_verified
from klayout_tools.signoff_repin import SKIP_INPUT_NOT_VERIFIED
from test_signoff import PEX_PASS_ENVELOPE, _manifest, _write

MATCHES = "re-hashed the artifact this envelope names -- matches"
CHANGED = (
    "CHANGED -- the artifact this envelope names no longer matches "
    "the content_hash it recorded"
)
NOT_REHASHED = (
    "not re-hashed (content_hash compared against this envelope's own "
    "claim only -- the artifact itself was not read)"
)
SCHEMATIC_UNVERIFIABLE = "pex schematic inputs: unverifiable"
SCHEMATIC_CHANGED = (
    "pex schematic inputs: CHANGED -- a testbench or reference netlist "
    "no longer matches its recorded sha256"
)

#: Item 7's position in ``items[]`` -- the eleven T1 rows come first.
_ROW = 6


def _sha(path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _pex(tmp_path, *, external=False, layout="matches", stale=None):
    """A ``pex`` envelope beside the layout and schematic-side files it
    records digests for, the way ``klt pex`` does; returns ``(path, files)``.

    ``external`` stages the schematic-side inputs outside the repo
    (``scope: "external"``, no path); ``layout`` is ``matches``, ``changed``
    or ``gone``; ``stale`` names one schematic-side file edited after the run.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    files = {}
    for name in ("layout.oas", "req.json", "body.spice", "dut.spice"):
        files[name] = tmp_path / name
        files[name].write_text(f"original {name}\n")

    def ref(name):
        return {"path": None, "scope": "external"} if external else str(files[name])

    envelope = {
        **PEX_PASS_ENVELOPE,
        "layout": str(files["layout.oas"]),
        "provenance": {
            **PEX_PASS_ENVELOPE["provenance"],
            "input": {"content_hash": _sha(files["layout.oas"])},
        },
        "reference_netlist": ref("dut.spice"),
        "reference_netlist_sha256": _sha(files["dut.spice"]),
        "testbenches": [
            {
                "request": ref("req.json"),
                "request_sha256": _sha(files["req.json"]),
                "netlist": ref("body.spice"),
                "netlist_sha256": _sha(files["body.spice"]),
                "schematic_netlist": ref("dut.spice"),
                "schematic_netlist_sha256": _sha(files["dut.spice"]),
            }
        ],
    }
    pex = _write(tmp_path, "pex.json", envelope)
    if layout == "changed":
        files["layout.oas"].write_text("edited\n")
    elif layout == "gone":
        files["layout.oas"].unlink()
    if stale is not None:
        files[stale].write_text("edited\n")
    return pex, files


def _item7(pex):
    report = build_tier_report(_manifest(evidence={"7": pex}))
    return next(item for item in report["items"] if item["id"] == 7)


def _citation(pex):
    return _item7(pex)["citation"]


def _input_line(citation, capsys) -> str:
    _print_input_verified(citation)
    return capsys.readouterr().out.splitlines()[0].strip()


# --------------------------------------------------------------------------- #
# JSON: the field is the layout's own verdict, and nothing else moves.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("layout", "expected"), [("matches", True), ("changed", False), ("gone", None)]
)
def test_pex_layout_verified_is_the_layout_verdict(tmp_path, layout, expected):
    pex, _ = _pex(tmp_path, layout=layout)
    citation = _citation(pex)
    assert citation["pex_layout_verified"] is expected
    # Every schematic-side input verified here, so the fold agrees with it.
    assert citation["input_verified"] is expected


def test_a_verified_layout_beside_unverifiable_schematic_inputs_keeps_null(
    tmp_path,
):
    citation = _citation(_pex(tmp_path, external=True)[0])
    assert citation["pex_layout_verified"] is True
    assert citation["input_verified"] is None


def test_a_verified_layout_beside_a_stale_schematic_input_keeps_false(tmp_path):
    citation = _citation(_pex(tmp_path, stale="body.spice")[0])
    assert citation["pex_layout_verified"] is True
    assert citation["input_verified"] is False


def test_a_legacy_pex_envelope_carries_neither_key(tmp_path):
    citation = _citation(_write(tmp_path, "pex.json", PEX_PASS_ENVELOPE))
    assert "pex_layout_verified" not in citation
    assert "pex_inputs" not in citation


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"external": True},
        {"layout": "gone"},
        {"layout": "changed"},
        {"layout": "changed", "external": True},
        {"stale": "body.spice"},
    ],
)
def test_item_7_grading_is_unchanged(tmp_path, kwargs):
    item = _item7(_pex(tmp_path, **kwargs)[0])
    assert (item["status"], item["reason"]) == ("met", None)


# --------------------------------------------------------------------------- #
# Text: the `input:` line states each side's own result.
# --------------------------------------------------------------------------- #


def test_a_verified_layout_with_unverifiable_schematic_inputs_says_so(tmp_path, capsys):
    line = _input_line(_citation(_pex(tmp_path, external=True)[0]), capsys)
    assert line == f"input: {MATCHES}; {SCHEMATIC_UNVERIFIABLE}"
    assert "not re-hashed" not in line
    assert "was not read" not in line


def test_an_unread_layout_does_not_claim_a_match_and_differs_from_the_one_above(
    tmp_path, capsys
):
    """The same ``input_verified: null`` and the same four ``unverifiable``
    roles as the verified-layout case -- only the layout verdict tells them
    apart, and only the new field carries it."""
    unread = _citation(_pex(tmp_path / "unread", external=True, layout="gone")[0])
    verified = _citation(_pex(tmp_path / "verified", external=True)[0])
    assert unread["input_verified"] == verified["input_verified"]
    assert unread["pex_inputs"] == verified["pex_inputs"]

    line = _input_line(unread, capsys)
    assert line == f"input: {NOT_REHASHED}; {SCHEMATIC_UNVERIFIABLE}"
    assert line != _input_line(verified, capsys)
    assert MATCHES not in line


def test_a_stale_schematic_input_does_not_blame_the_layout(tmp_path, capsys):
    line = _input_line(_citation(_pex(tmp_path, stale="body.spice")[0]), capsys)
    assert line == f"input: {MATCHES}; {SCHEMATIC_CHANGED}"
    assert "the artifact this envelope names no longer matches" not in line


def test_a_stale_schematic_input_beside_an_unread_layout_says_the_layout_was_not_read(
    tmp_path, capsys
):
    line = _input_line(
        _citation(_pex(tmp_path, layout="gone", stale="req.json")[0]), capsys
    )
    assert line == f"input: {NOT_REHASHED}; {SCHEMATIC_CHANGED}"


def test_a_changed_layout_still_reports_changed(tmp_path, capsys):
    line = _input_line(_citation(_pex(tmp_path, layout="changed")[0]), capsys)
    assert line == f"input: {CHANGED}"


def test_a_changed_layout_beside_unverifiable_schematic_inputs_reports_changed(
    tmp_path, capsys
):
    line = _input_line(
        _citation(_pex(tmp_path, layout="changed", external=True)[0]), capsys
    )
    assert line == f"input: {CHANGED}; {SCHEMATIC_UNVERIFIABLE}"


@pytest.mark.parametrize(
    ("kwargs", "statement"),
    [
        ({}, MATCHES),
        ({"layout": "gone"}, NOT_REHASHED),
    ],
)
def test_verified_schematic_inputs_leave_the_line_as_it_was(
    tmp_path, kwargs, statement
):
    """Nothing to disambiguate once every schematic-side input verified: the
    line is the pre-#11577 one, byte for byte."""
    citation = _citation(_pex(tmp_path, **kwargs)[0])
    assert input_verified_statement(citation) == statement


def test_the_per_role_lines_are_unchanged(tmp_path, capsys):
    _print_input_verified(_citation(_pex(tmp_path, external=True)[0]))
    assert capsys.readouterr().out.splitlines()[1:] == [
        "        pex input testbenches[0].request: unverifiable",
        "        pex input testbenches[0].netlist: unverifiable",
        "        pex input testbenches[0].schematic_netlist: unverifiable",
        "        pex input reference_netlist: unverifiable",
    ]


def test_a_pex_citation_without_the_field_renders_as_before():
    """Shaped like an older klt's citation -- ``pex_inputs`` but no
    ``pex_layout_verified`` -- it keeps reading the folded ``input_verified``."""
    citation = {
        "content_hash": "sha256:" + "a" * 64,
        "input_verified": None,
        "pex_inputs": [{"role": "reference_netlist", "status": "unverifiable"}],
    }
    assert input_verified_statement(citation) == NOT_REHASHED


def test_text_report_states_both_sides(tmp_path, capsys):
    pex, _ = _pex(tmp_path, external=True)
    manifest_path = _write(tmp_path, "manifest.json", _manifest(evidence={"7": pex}))

    main(["signoff", "--manifest", manifest_path, "--format", "text"])

    out = capsys.readouterr().out
    line = next(line for line in out.splitlines() if line.strip().startswith("input:"))
    assert line.strip() == f"input: {MATCHES}; {SCHEMATIC_UNVERIFIABLE}"


# --------------------------------------------------------------------------- #
# `--check`: a report committed before the field existed still matches.
# --------------------------------------------------------------------------- #


def _committed(tmp_path, pex, edit=lambda citation: None):
    manifest = _manifest(evidence={"7": pex})
    report = build_tier_report(manifest)
    edit(report["items"][_ROW]["citation"])
    return manifest, _write(tmp_path, "committed.json", report)


def test_check_matches_a_report_committed_before_the_field(tmp_path):
    def pop(citation):
        assert citation.pop("pex_layout_verified") is True

    manifest, committed = _committed(tmp_path, _pex(tmp_path, external=True)[0], pop)

    result = check_tier_report(committed, manifest)

    assert (result["status"], result["drift"]) == ("match", [])
    fresh = result["fresh"]["items"][_ROW]["citation"]
    assert fresh["pex_layout_verified"] is True


def test_check_compares_a_committed_field(tmp_path):
    def unread(citation):
        citation["pex_layout_verified"] = None

    manifest, committed = _committed(tmp_path, _pex(tmp_path, external=True)[0], unread)

    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [
        f"items.{_ROW}.citation.pex_layout_verified"
    ]


def test_check_names_a_layout_that_stopped_verifying(tmp_path):
    """Only the new field moves -- ``input_verified`` stays ``null`` beside a
    ``scope: "external"`` testbench -- and the removed layout is still named
    behind the drift."""
    pex, files = _pex(tmp_path, external=True)
    manifest, committed = _committed(tmp_path, pex)
    files["layout.oas"].unlink()

    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [
        f"items.{_ROW}.citation.pex_layout_verified"
    ]
    assert result["drift_files"] == [
        {
            "field": f"items.{_ROW}",
            "item": 7,
            "partition": None,
            "path": str(files["layout.oas"]),
            "status": "unverifiable",
        }
    ]


def test_drop_walks_every_placement_of_a_citation():
    """A list member's citation, an unmet item's echo and a fleet roll-up's
    block rows are walked the way the diff walks them."""
    citation = {"pex_layout_verified": True}
    fresh = {
        "blocks": [
            {
                "items": [
                    {"id": 7, "citation": citation},
                    {"id": 7, "citations_graded": [{"citation": dict(citation)}]},
                    {"id": 7, "detail": {"cited_evidence": dict(citation)}},
                ]
            }
        ]
    }
    committed = {
        "blocks": [
            {
                "items": [
                    {"id": 7, "citation": {}},
                    {"id": 7, "citations_graded": [{"citation": {}}]},
                    {"id": 7, "detail": {"cited_evidence": {}}},
                ]
            }
        ]
    }

    dropped = drop_unrecorded_pex_layout_verified(committed, fresh)

    assert dropped == committed
    assert citation == {"pex_layout_verified": True}


def test_drop_keeps_a_field_the_committed_report_carries():
    fresh = {"items": [{"citation": {"pex_layout_verified": None}}]}
    committed = {"items": [{"citation": {"pex_layout_verified": True}}]}

    assert drop_unrecorded_pex_layout_verified(committed, fresh) == fresh


# --------------------------------------------------------------------------- #
# `--repin`: the gate is still `input_verified is True`.
# --------------------------------------------------------------------------- #


def _repin(tmp_path, pex, capsys):
    manifest = tmp_path / "manifest.json"
    stale_pin = {"file": pex, "content_hash": "sha256:" + "a" * 64}
    manifest.write_text(json.dumps(_manifest(evidence={"7": stale_pin})))
    before = manifest.read_bytes()
    code = main(["signoff", "--repin", "--manifest", str(manifest), "--format", "json"])
    return code, json.loads(capsys.readouterr().out), manifest.read_bytes() == before


def test_repin_still_skips_a_pex_whose_schematic_inputs_did_not_verify(
    tmp_path, capsys
):
    pex, _ = _pex(tmp_path, external=True)
    code, payload, untouched = _repin(tmp_path, pex, capsys)

    assert code == 0
    assert payload["changed"] == []
    (skip,) = payload["skipped"]
    assert (skip["item"], skip["reason"]) == ("7", SKIP_INPUT_NOT_VERIFIED)
    assert untouched


def test_repin_still_repins_a_fully_verified_pex(tmp_path, capsys):
    pex, files = _pex(tmp_path)
    code, payload, _ = _repin(tmp_path, pex, capsys)

    assert code == 0
    assert payload["skipped"] == []
    (change,) = payload["changed"]
    assert change["new_content_hash"] == _sha(files["layout.oas"])
