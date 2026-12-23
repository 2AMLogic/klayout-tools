"""A digital-flow citation is refused when an input it ran on drifted (issue
#10460).

``klt sta`` records the netlist or DEF it timed and its
``provenance.input.content_hash``; ``klt functional-verification`` records
every source it built (``environment.sources[]``, one digest each) and the
canonical digest of its request (``provenance.request_sha256``). ``klt
signoff`` re-hashed the first into ``input_verified`` and never read the
second, and in both cases the grade ignored the answer: with the reports and
the manifest pins held fixed, an edited netlist, source or request left item
5 of a digital partition ``met`` while ``klt sta --check`` and ``klt
functional-verification --check`` on the same tree exited ``3``.

The cases use a real git checkout -- the index is the grading basis -- that
commits one STA netlist, two RTL sources, the functional-verification
request, and the two reports beside them, and grade a ``mixed-signal``
manifest whose ``5.digital`` pins both reports. This module holds that
checkout, the ``klt sta`` half and the refusal's own boundary; the
functional-verification half is in ``test_signoff_fv_input_drift``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools._provenance import combined_content_hash
from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_digital_inputs import (
    DIGITAL_INPUT_KINDS,
    input_drift_refusal,
    request_sha256,
)
from klayout_tools.signoff_envelopes import _ENVELOPE_SHAPES
from klayout_tools.signoff_evidence_pin import LAYOUT_STREAM_KINDS
from test_signoff import (
    FUNCTIONAL_VERIFICATION_PASS_ENVELOPE,
    STA_SINGLE_CORNER_CLEAN_ENVELOPE,
    _hash_of,
    _sta_checkout,
    _sta_item_5,
)
from test_signoff_input_index_basis import _git, _git_checkout

NETLIST = "flows/top.v"
SOURCES = ("rtl/gcd.v", "rtl/gcd_ctrl.v")
REQUEST = "evidence/fv-request.json"
STA = "evidence/sta.json"
FV = "evidence/fv.json"

REQUEST_DOC = {
    "sources": ["../rtl/gcd.v", "../rtl/gcd_ctrl.v"],
    "hdl_toplevel": "gcd",
    "testbench": {"module": "test_gcd"},
    "options": {"random_seed": 1785780800},
}


def _hex_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fv_envelope(repo: Path, *, sources=SOURCES, base=None, provenance=None) -> dict:
    """A passing report over ``sources`` as `klt functional-verification`
    records them: one ``{path, scope, sha256}`` echo each, the combined RTL
    digest as ``provenance.input`` and the canonical request digest."""
    base = base or FUNCTIONAL_VERIFICATION_PASS_ENVELOPE
    return {
        **base,
        "environment": {
            **base["environment"],
            "sources": [
                {"path": source, "scope": "repo", "sha256": _hex_of(repo / source)}
                for source in sources
            ],
        },
        "provenance": {
            "klt_version": "0.10.6",
            "klayout_version": "0.30.12",
            "pdk": None,
            "deck": None,
            "request_sha256": request_sha256(REQUEST_DOC),
            "input": {
                "role": "source",
                "content_hash": combined_content_hash(
                    [str(repo / source) for source in sources]
                ),
            },
            **(provenance or {}),
        },
    }


def _checkout(tmp_path: Path, *, fv: dict | None = None) -> Path:
    """The committed checkout: the STA netlist, the RTL sources, the request
    and the two reports that ran on them."""
    repo = _git_checkout(tmp_path, gitignore="")
    for path, payload in (
        (NETLIST, b"module top; endmodule\n"),
        (SOURCES[0], b"module gcd; endmodule\n"),
        (SOURCES[1], b"module gcd_ctrl; endmodule\n"),
    ):
        (repo / path).parent.mkdir(exist_ok=True)
        (repo / path).write_bytes(payload)
    (repo / "evidence").mkdir()
    (repo / REQUEST).write_text(json.dumps(REQUEST_DOC, indent=2))
    sta = {
        **STA_SINGLE_CORNER_CLEAN_ENVELOPE,
        "schema_version": 2,
        "def_path": None,
        "verilog_path": {"path": NETLIST, "scope": "repo"},
        "geometry_source": "netlist_estimate",
        "provenance": {
            **STA_SINGLE_CORNER_CLEAN_ENVELOPE["provenance"],
            "input": {"content_hash": _hash_of(repo / NETLIST), "role": "netlist"},
        },
    }
    (repo / STA).write_text(json.dumps(sta))
    (repo / FV).write_text(json.dumps(fv or _fv_envelope(repo)))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "digital evidence")
    return repo


def _pins(repo: Path) -> tuple[str, str]:
    """The two manifest pins, read once from the committed reports."""
    sta = json.loads((repo / STA).read_text())["provenance"]["input"]["content_hash"]
    fv = json.loads((repo / FV).read_text())["provenance"]["input"]
    return sta, (fv or {}).get("content_hash")


def _manifest(repo: Path, *, request: str | None = None, pins=None) -> dict:
    sta_pin, fv_pin = pins or _pins(repo)
    fv_entry: dict = {"file": str(repo / FV), "content_hash": fv_pin}
    if request is not None:
        fv_entry["request"] = request
    return {
        "block": "demo",
        "kind": "mixed-signal",
        "evidence": {
            "5.digital": [
                {"file": str(repo / STA), "content_hash": sta_pin},
                fv_entry,
            ]
        },
    }


def _digital_5(report: dict) -> dict:
    return next(
        item
        for item in report["items"]
        if item["id"] == 5 and item["partition"] == "digital"
    )


def _grade(repo: Path, **manifest) -> tuple[dict, dict]:
    report = build_tier_report(_manifest(repo, **manifest))
    return report, _digital_5(report)


def _members(item: dict) -> dict[str, dict]:
    return {Path(g["citation"]).name: g for g in item["citations_graded"]}


def _append(repo: Path, path: str) -> bytes:
    """Change ``path`` after the reports ran; returns the original bytes."""
    original = (repo / path).read_bytes()
    (repo / path).write_bytes(original + b"\n")
    return original


# --------------------------------------------------------------------------- #
# The baseline: both reports current.
# --------------------------------------------------------------------------- #


def test_current_inputs_grade_met(tmp_path):
    repo = _checkout(tmp_path)

    _, item = _grade(repo)

    assert (item["status"], item["reason"]) == ("met", None)
    assert [g["status"] for g in item["citations_graded"]] == ["met", "met"]
    assert _members(item)["sta.json"]["input_verified"] is True


# --------------------------------------------------------------------------- #
# `klt sta`: the netlist or DEF it timed.
# --------------------------------------------------------------------------- #


def test_edited_sta_input_refuses_the_sta_member_and_the_item(tmp_path):
    """The reports and both pins are untouched; only the tracked netlist the
    STA report timed changes. The STA member is ``unmet``/``stale_evidence``
    with the grader's own ``input_verified: false``, the functional suite
    keeps its grade, and the item and the met count follow."""
    repo = _checkout(tmp_path)
    pins = _pins(repo)
    before, _ = _grade(repo, pins=pins)
    original = _append(repo, NETLIST)

    after, item = _grade(repo, pins=pins)

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["citation"] is None
    sta, fv = _members(item)["sta.json"], _members(item)["fv.json"]
    assert (sta["status"], sta["reason"]) == ("unmet", "stale_evidence")
    assert sta["input_verified"] is False
    assert sta["content_hash"] == pins[0]
    assert (fv["status"], fv["reason"]) == ("met", None)
    assert item["detail"]["failed_citations"] == [str(repo / STA)]
    assert after["t1_met_count"] == before["t1_met_count"] - 1

    (repo / NETLIST).write_bytes(original)
    restored, _ = _grade(repo, pins=pins)

    assert restored == before


def test_unpinned_sta_citation_refuses_on_its_own_rehash(tmp_path):
    """The refusal is the grader's re-hash, so it does not need the pin."""
    repo = _checkout(tmp_path)
    _append(repo, NETLIST)

    _, item = _grade(repo, pins=(None, None))

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert _members(item)["sta.json"]["input_verified"] is False


def test_unresolvable_sta_input_keeps_its_grade(tmp_path):
    """Nothing was re-hashed (``input_verified: null``), so nothing is
    claimed stale: a missing input grades as it always did."""
    repo = _checkout(tmp_path)
    (repo / NETLIST).unlink()

    _, item = _grade(repo)

    assert (item["status"], item["reason"]) == ("met", None)
    assert _members(item)["sta.json"]["input_verified"] is None


def test_untracked_sta_input_keeps_its_grade(tmp_path):
    repo = _checkout(tmp_path)
    _git(repo, "rm", "-q", "--cached", NETLIST)
    _append(repo, NETLIST)

    _, item = _grade(repo)

    assert (item["status"], item["reason"]) == ("met", None)
    assert _members(item)["sta.json"]["input_verified"] is None


def test_single_stale_sta_citation_names_what_it_read(tmp_path):
    """Outside a list the refusal carries the block a ``met`` citation would
    have, so the reader sees which report and that its input changed."""
    repo = _checkout(tmp_path)
    _append(repo, NETLIST)
    manifest = _manifest(repo)
    manifest["evidence"]["5.digital"] = manifest["evidence"]["5.digital"][0]

    item = _digital_5(build_tier_report(manifest))

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["citation"] is None
    cited = item["detail"]["cited_evidence"]
    assert (cited["file"], cited["kind"]) == (str(repo / STA), "sta")
    assert cited["input_verified"] is False


def test_edited_def_input_refuses_where_there_is_no_index_to_ask(tmp_path):
    """The DEF branch of the input (`klt sta` times the DEF when it is given
    one), in a tree with a ``.git`` marker and no index: the file is read
    from disk, and a changed one refuses the same way."""
    evidence = _sta_checkout(tmp_path / "repo")
    (tmp_path / "repo" / "flows" / "top.def").write_bytes(b"DESIGN edited ;\n")

    item = _sta_item_5(evidence)

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["citation"] is None
    sta, fv = item["citations_graded"]
    assert (sta["status"], sta["reason"]) == ("unmet", "stale_evidence")
    assert sta["input_verified"] is False
    assert (fv["status"], fv["reason"]) == ("met", None)


def test_sta_citation_an_item_rejects_keeps_wrong_kind(tmp_path):
    """The kind gate comes first, as it does for a drifted layout (#10212):
    item 3 does not accept timing evidence, whatever its input hashes to."""
    repo = _checkout(tmp_path)
    _append(repo, NETLIST)
    manifest = {"block": "demo", "kind": "analog", "evidence": {"3": str(repo / STA)}}

    report = build_tier_report(manifest)
    item = next(item for item in report["items"] if item["id"] == 3)

    assert (item["status"], item["reason"]) == ("unmet", "wrong_kind")


def test_a_failing_sta_report_keeps_its_own_reason(tmp_path):
    """The refusal runs after the report's own verdict, as it does for the
    layout-stream kinds."""
    repo = _checkout(tmp_path)
    sta = json.loads((repo / STA).read_text())
    (repo / STA).write_text(json.dumps({**sta, "worst_slack_ns": -0.2}))
    _append(repo, NETLIST)

    _, item = _grade(repo)

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")


# --------------------------------------------------------------------------- #
# The CLI surfaces.
# --------------------------------------------------------------------------- #


def test_json_and_text_reports_refuse_the_edited_sta_input(tmp_path, capsys):
    repo = _checkout(tmp_path)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(_manifest(repo)))
    _append(repo, NETLIST)

    main(["signoff", "--manifest", str(manifest), "--format", "json"])
    item = _digital_5(json.loads(capsys.readouterr().out))

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")

    main(["signoff", "--manifest", str(manifest), "--format", "text"])
    out = capsys.readouterr().out

    assert "reason: stale_evidence" in out
    assert f"input CHANGED (member 1 of 2): {repo / STA}" in out


# --------------------------------------------------------------------------- #
# The predicate.
# --------------------------------------------------------------------------- #


def test_refusing_kinds_are_the_layout_streams_plus_the_digital_flow():
    """The boundary over every kind ``_classify`` can return: `sim` and `pex`
    stay disclosure-only, as #10212 left them."""
    assert DIGITAL_INPUT_KINDS == {"sta", "functional-verification"}
    refusing = LAYOUT_STREAM_KINDS | DIGITAL_INPUT_KINDS
    for kind in sorted(_ENVELOPE_SHAPES):
        resolution = {"kind": kind, "input_verified": False}

        assert input_drift_refusal(resolution) == (
            "stale_evidence" if kind in refusing else None
        ), kind


@pytest.mark.parametrize("verified", [True, None], ids=["true", "null"])
def test_refusal_needs_an_explicit_false(verified):
    for kind in sorted(DIGITAL_INPUT_KINDS):
        resolution = {"kind": kind, "input_verified": verified}

        assert input_drift_refusal(resolution) is None, kind


def test_refusal_leaves_a_kind_the_item_rejects():
    """The kind gate outranks it: a citation on its way to ``wrong_kind``
    keeps that reason."""
    for kind in sorted(DIGITAL_INPUT_KINDS):
        resolution = {"kind": kind, "input_verified": False}

        assert input_drift_refusal(resolution, accepted=False) is None, kind


def test_only_a_digital_refusal_explains_itself():
    """A drifted layout stream keeps its bare refusal (#10181): ``detail``
    is filled for the digital-flow kinds alone."""
    citation = {"file": "report.json", "input_verified": False}
    layout: dict = {}
    digital: dict = {}

    input_drift_refusal({"kind": "drc", "input_verified": False}, citation, layout)
    input_drift_refusal({"kind": "sta", "input_verified": False}, citation, digital)

    assert layout == {}
    assert digital == {"cited_evidence": citation}
