"""A ``klt functional-verification`` citation is refused when a source or
request it ran on drifted (issue #10460).

The report records every source it built (``environment.sources[]``, one
digest each) and the canonical digest of its request
(``provenance.request_sha256``). ``klt signoff`` read neither, so a pinned
report stayed ``met`` after a source or a request option changed, while ``klt
functional-verification --check`` on the same tree exited ``3``. It now
re-hashes each source it can place, and the request when the manifest entry
names it (the report carries the request's digest, never its path).

The checkout, the manifest and the helpers are the ones
``test_signoff_digital_input_drift`` grades the ``klt sta`` half with.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_digital_inputs import request_sha256
from test_signoff import FUNCTIONAL_VERIFICATION_SDF_ENVELOPE, _hash_of
from test_signoff_digital_input_drift import (
    FV,
    REQUEST,
    REQUEST_DOC,
    SOURCES,
    _append,
    _checkout,
    _digital_5,
    _fv_envelope,
    _grade,
    _hex_of,
    _manifest,
    _members,
    _pins,
)
from test_signoff_fv_pin import (
    FUNCTIONAL_VERIFICATION_SDF_FROM_SYNTHESIZE_ENVELOPE,
    FUNCTIONAL_VERIFICATION_SDF_PROVENANCE_ENVELOPE,
)
from test_signoff_input_index_basis import _git

# --------------------------------------------------------------------------- #
# `klt functional-verification`: the sources it built.
# --------------------------------------------------------------------------- #


def test_edited_second_source_refuses_the_fv_member_and_the_item(tmp_path):
    """Two tracked sources; the second changes, the reports and pins do not."""
    repo = _checkout(tmp_path)
    pins = _pins(repo)
    before, _ = _grade(repo, pins=pins)
    recorded = _hex_of(repo / SOURCES[1])
    original = _append(repo, SOURCES[1])

    after, item = _grade(repo, pins=pins)

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["citation"] is None
    sta, fv = _members(item)["sta.json"], _members(item)["fv.json"]
    assert (sta["status"], sta["reason"]) == ("met", None)
    assert (fv["status"], fv["reason"]) == ("unmet", "stale_evidence")
    assert fv["input_verified"] is False
    assert item["detail"]["failed_citations"] == [str(repo / FV)]
    assert item["detail"]["fv_inputs"] == [
        {
            "role": "source",
            "path": SOURCES[0],
            "sha256": _hex_of(repo / SOURCES[0]),
            "status": "verified",
        },
        {
            "role": "source",
            "path": SOURCES[1],
            "sha256": recorded,
            "status": "stale",
        },
    ]
    assert after["t1_met_count"] == before["t1_met_count"] - 1

    (repo / SOURCES[1]).write_bytes(original)
    restored, _ = _grade(repo, pins=pins)

    assert restored == before


def test_current_sources_leave_the_passing_citation_unchanged(tmp_path):
    """Only a source that was read and differs moves anything: a passing
    citation renders exactly as it did before sources were re-hashed."""
    repo = _checkout(tmp_path)

    _, item = _grade(repo)

    fv = item["citations"][1]
    assert fv["kind"] == "functional-verification"
    assert fv["input_verified"] is None
    assert "fv_inputs" not in fv
    assert "detail" not in item


@pytest.mark.parametrize("how", ["missing", "untracked", "external", "undigested"])
def test_source_that_cannot_be_compared_keeps_the_grade(tmp_path, how):
    """An unverifiable source is not a stale one: missing from the tree,
    untracked by the index, recorded outside the repository, or recorded
    without a digest."""
    repo = _checkout(tmp_path)
    if how == "missing":
        (repo / SOURCES[1]).unlink()
    elif how == "untracked":
        _git(repo, "rm", "-q", "--cached", SOURCES[1])
        _append(repo, SOURCES[1])
    else:
        envelope = json.loads((repo / FV).read_text())
        entry = envelope["environment"]["sources"][1]
        if how == "external":
            entry.update(path=None, scope="external")
        else:
            entry["sha256"] = None
        (repo / FV).write_text(json.dumps(envelope))
        _append(repo, SOURCES[1])

    _, item = _grade(repo)

    assert (item["status"], item["reason"]) == ("met", None)
    assert _members(item)["fv.json"]["input_verified"] is None


@pytest.mark.parametrize("sources", [None, "rtl/gcd.v", [None, 7]])
def test_malformed_sources_echo_is_not_graded(tmp_path, sources):
    """A report with no usable echo (it predates the field, or an external
    producer wrote something else) grades as before."""
    repo = _checkout(tmp_path)
    envelope = json.loads((repo / FV).read_text())
    envelope["environment"]["sources"] = sources
    (repo / FV).write_text(json.dumps(envelope))
    _append(repo, SOURCES[1])

    _, item = _grade(repo)

    assert (item["status"], item["reason"]) == ("met", None)


def test_item_7_refuses_an_fv_report_over_an_edited_source(tmp_path):
    """The refusal follows the report kind, as the layout-stream one does:
    item 7 accepts an SDF-annotated functional run for a digital block."""
    repo = _checkout(tmp_path)
    envelope = _fv_envelope(repo, base=FUNCTIONAL_VERIFICATION_SDF_PROVENANCE_ENVELOPE)
    (repo / FV).write_text(json.dumps(envelope))
    manifest = {"block": "demo", "kind": "digital", "evidence": {"7": str(repo / FV)}}

    def item_7() -> dict:
        report = build_tier_report(manifest)
        return next(item for item in report["items"] if item["id"] == 7)

    assert (item_7()["status"], item_7()["reason"]) == ("met", None)
    _append(repo, SOURCES[0])

    item = item_7()

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["detail"]["cited_evidence"]["input_verified"] is False
    assert [entry["status"] for entry in item["detail"]["fv_inputs"]] == [
        "stale",
        "verified",
    ]


# --------------------------------------------------------------------------- #
# The report-file pin of legacy and `from_synthesize` reports is kept.
# --------------------------------------------------------------------------- #


def _file_pinned_item_7(repo: Path, pin: str) -> dict:
    manifest = {
        "block": "demo",
        "kind": "digital",
        "evidence": {"7": {"file": str(repo / FV), "content_hash": pin}},
    }
    report = build_tier_report(manifest)
    return next(item for item in report["items"] if item["id"] == 7)


@pytest.mark.parametrize(
    "base",
    [
        pytest.param(FUNCTIONAL_VERIFICATION_SDF_ENVELOPE, id="legacy"),
        pytest.param(
            FUNCTIONAL_VERIFICATION_SDF_FROM_SYNTHESIZE_ENVELOPE, id="from-synthesize"
        ),
    ],
)
def test_report_file_pin_is_kept_for_reports_without_an_rtl_digest(tmp_path, base):
    """A report that records no ``provenance.input`` still pins its own
    bytes (``content_hash_basis: evidence_file``, ``input_verified: true``)
    with a sources echo beside it. The echo is re-hashed all the same: the
    pin answers for the report, each source for itself."""
    repo = _checkout(tmp_path)
    envelope = {
        **base,
        "environment": {
            **base["environment"],
            "sources": [
                {"path": source, "scope": "repo", "sha256": _hex_of(repo / source)}
                for source in SOURCES
            ],
        },
    }
    (repo / FV).write_text(json.dumps(envelope))
    pin = _hash_of(repo / FV)

    item = _file_pinned_item_7(repo, pin)

    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["content_hash"] == pin
    assert item["citation"]["content_hash_basis"] == "evidence_file"
    assert item["citation"]["input_verified"] is True

    _append(repo, SOURCES[1])
    item = _file_pinned_item_7(repo, pin)

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["detail"]["cited_evidence"]["content_hash_basis"] == "evidence_file"


def test_report_file_pin_without_a_sources_echo_is_untouched(tmp_path):
    """The legacy fixture as committed evidence has it: no echo, nothing to
    re-hash, and the pin grades alone."""
    repo = _checkout(tmp_path)
    (repo / FV).write_text(json.dumps(FUNCTIONAL_VERIFICATION_SDF_ENVELOPE))

    item = _file_pinned_item_7(repo, _hash_of(repo / FV))

    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["input_verified"] is True


# --------------------------------------------------------------------------- #
# The request, when the manifest names it.
# --------------------------------------------------------------------------- #


def test_named_request_that_matches_grades_met(tmp_path):
    repo = _checkout(tmp_path)

    _, item = _grade(repo, request=str(repo / REQUEST))

    assert (item["status"], item["reason"]) == ("met", None)


def test_reformatted_request_still_matches(tmp_path):
    """The digest is of the canonical JSON, so key order and whitespace do
    not move it."""
    repo = _checkout(tmp_path)
    reordered = dict(reversed(list(REQUEST_DOC.items())))
    (repo / REQUEST).write_text(json.dumps(reordered, separators=(",", ":")))

    _, item = _grade(repo, request=str(repo / REQUEST))

    assert (item["status"], item["reason"]) == ("met", None)


def test_changed_request_option_refuses(tmp_path):
    repo = _checkout(tmp_path)
    pins = _pins(repo)
    before, _ = _grade(repo, pins=pins, request=str(repo / REQUEST))
    changed = {**REQUEST_DOC, "options": {"random_seed": 7}}
    (repo / REQUEST).write_text(json.dumps(changed, indent=2))

    after, item = _grade(repo, pins=pins, request=str(repo / REQUEST))

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    fv = _members(item)["fv.json"]
    assert (fv["status"], fv["reason"]) == ("unmet", "stale_evidence")
    assert fv["input_verified"] is False
    assert item["detail"]["fv_inputs"][-1] == {
        "role": "request",
        "path": str(repo / REQUEST),
        "sha256": request_sha256(REQUEST_DOC),
        "status": "stale",
    }
    assert after["t1_met_count"] == before["t1_met_count"] - 1


@pytest.mark.parametrize("named", [REQUEST, "fv-request.json"])
def test_relative_request_resolves_from_the_evidence_checkout(
    tmp_path, monkeypatch, named
):
    """Named relative to the checkout root, or to the report beside it, the
    request is found from any working directory, as a report's inputs are."""
    repo = _checkout(tmp_path)
    pins = _pins(repo)
    monkeypatch.chdir(tmp_path)
    assert _grade(repo, pins=pins, request=named)[1]["status"] == "met"
    (repo / REQUEST).write_text(json.dumps({**REQUEST_DOC, "hdl_toplevel": "lcm"}))

    _, item = _grade(repo, pins=pins, request=named)

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["detail"]["fv_inputs"][-1]["path"] == named


def test_command_backed_citation_compares_its_named_request(tmp_path):
    """A command-backed entry resolves the request against its ``cwd``."""
    repo = _checkout(tmp_path)
    manifest = _manifest(repo, request=REQUEST)
    entry = manifest["evidence"]["5.digital"][1]
    del entry["file"]
    entry["command"] = ["python3", "-c", f"print(open({str(repo / FV)!r}).read())"]
    entry["cwd"] = str(repo)
    assert _digital_5(build_tier_report(manifest))["status"] == "met"
    (repo / REQUEST).write_text(json.dumps({**REQUEST_DOC, "hdl_toplevel": "lcm"}))

    item = _digital_5(build_tier_report(manifest))

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["detail"]["fv_inputs"][-1]["status"] == "stale"


def test_file_only_citation_does_not_see_a_request_edit(tmp_path):
    """Without a named request there is no document to compare: the grade is
    unchanged, and `klt functional-verification <request> --check <report>`
    is the check that reads it."""
    repo = _checkout(tmp_path)
    changed = {**REQUEST_DOC, "options": {"random_seed": 7}}
    (repo / REQUEST).write_text(json.dumps(changed))

    _, item = _grade(repo)

    assert (item["status"], item["reason"]) == ("met", None)


@pytest.mark.parametrize("how", ["missing", "not-json", "untracked", "no-digest"])
def test_named_request_that_cannot_be_compared_refuses(tmp_path, how):
    """Naming the request is an opt-in, so it does not fail open: a request
    that cannot be read, or a report with no digest to compare it against,
    is ``unverifiable_provenance``."""
    fv = None
    repo = _checkout(tmp_path)
    if how == "missing":
        (repo / REQUEST).unlink()
    elif how == "not-json":
        (repo / REQUEST).write_text("{not json")
    elif how == "untracked":
        _git(repo, "rm", "-q", "--cached", REQUEST)
    else:
        fv = _fv_envelope(repo, provenance={"request_sha256": None})
        (repo / FV).write_text(json.dumps(fv))

    _, item = _grade(repo, request=str(repo / REQUEST))

    assert (item["status"], item["reason"]) == ("unmet", "unverifiable_provenance")
    assert item["citation"] is None
    assert item["detail"]["fv_inputs"][-1] == {
        "role": "request",
        "path": str(repo / REQUEST),
        "sha256": None if fv else request_sha256(REQUEST_DOC),
        "status": "unverifiable",
    }


def test_a_stale_source_outranks_an_unverifiable_request(tmp_path):
    repo = _checkout(tmp_path)
    (repo / REQUEST).unlink()
    _append(repo, SOURCES[0])

    _, item = _grade(repo, request=str(repo / REQUEST))

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")


@pytest.mark.parametrize("request_value", ["", 7, ["fv-request.json"], None])
def test_malformed_request_key_is_invalid_evidence(tmp_path, request_value):
    repo = _checkout(tmp_path)
    manifest = _manifest(repo)
    manifest["evidence"]["5.digital"][1]["request"] = request_value

    item = _digital_5(build_tier_report(manifest))

    assert (item["status"], item["reason"]) == ("unmet", "invalid_evidence")


def test_request_key_has_no_effect_on_another_kind(tmp_path):
    repo = _checkout(tmp_path)
    manifest = _manifest(repo)
    manifest["evidence"]["5.digital"][0]["request"] = str(repo / "nowhere.json")

    item = _digital_5(build_tier_report(manifest))

    assert (item["status"], item["reason"]) == ("met", None)


def test_request_digest_is_the_one_the_run_records(tmp_path):
    """The grader and `klt functional-verification` must digest a request the
    same way, or every named request would read as changed."""
    from klayout_tools import functional_verification as fv
    from klayout_tools.functional_verification_run_inputs import resolve_run_inputs

    repo = _checkout(tmp_path)
    doc, directory = fv.load_request_arg(str(repo / REQUEST))

    _, inputs = resolve_run_inputs(
        doc, directory, doc["hdl_toplevel"], fv._path_envelope
    )

    assert inputs.provenance["request_sha256"] == request_sha256(REQUEST_DOC)


# --------------------------------------------------------------------------- #
# The text report names the input.
# --------------------------------------------------------------------------- #


def test_text_report_names_the_changed_source_and_the_uncompared_request(
    tmp_path, capsys
):
    repo = _checkout(tmp_path)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(_manifest(repo, request=str(repo / REQUEST))))
    (repo / REQUEST).unlink()
    _append(repo, SOURCES[1])

    main(["signoff", "--manifest", str(manifest), "--format", "text"])
    out = capsys.readouterr().out

    assert "reason: stale_evidence" in out
    assert f"input CHANGED (member 2 of 2): {repo / FV}" in out
    assert f"input CHANGED (source): {SOURCES[1]} -- recorded hash" in out
    assert f"input NOT COMPARED (request): {repo / REQUEST} -- " in out
    assert f"(source): {SOURCES[0]}" not in out
