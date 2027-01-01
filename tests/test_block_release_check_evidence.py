"""``klt release check`` binds the packaged reports to the packaged layout and
netlist (issue #12407): a report that describes another stream, another
reference or another verdict is caught even after ``SHA256SUMS`` is recomputed,
and a binding that cannot be established is reported as unverifiable rather
than taken as verified. File, identity and stream checks are in
``tests/test_block_release_check.py``.
"""

from __future__ import annotations

import json

import pytest

from helpers.block_release_fixture import (
    EXAMPLE,
    build_block_repo,
    commit,
    drop_files,
    edit_json,
    grade_at_t1,
    pack,
    rewrite_checksums,
    sha256,
)
from klayout_tools.release_check import check_package


@pytest.fixture
def repo(tmp_path):
    return build_block_repo(tmp_path / "repo")


@pytest.fixture
def package(repo, tmp_path, monkeypatch):
    out = tmp_path / "pkg"
    assert pack(repo, out, monkeypatch)["check"]["status"] == "pass"
    return out


def _codes(report: dict) -> list[str]:
    return sorted({failure["code"] for failure in report["failures"]})


def _failure(report: dict, code: str) -> dict:
    return next(f for f in report["failures"] if f["code"] == code)


def test_a_report_for_another_layout_is_caught_after_checksums_are_recomputed(
    package,
):
    other = "sha256:" + "5" * 64
    edit_json(
        package / "drc.json",
        lambda report: report["provenance"]["input"].update(content_hash=other),
    )
    rewrite_checksums(package)

    report = check_package(str(package))

    assert _codes(report) == ["layout_evidence_mismatch", "signoff_citation_mismatch"]
    assert _failure(report, "layout_evidence_mismatch")["file"] == "drc.json"
    assert other in _failure(report, "layout_evidence_mismatch")["message"]


def test_a_report_with_another_verdict_is_caught_after_checksums_are_recomputed(
    package,
):
    edit_json(package / "drc.json", lambda report: report.update(status="violations"))
    rewrite_checksums(package)

    report = check_package(str(package))

    assert _codes(report) == ["signoff_citation_mismatch"]
    assert "'clean'" in report["failures"][0]["message"]


def test_the_packaged_netlist_must_be_the_reference_lvs_compared(package, repo):
    assert sha256(package / "netlist.spice") == sha256(
        repo / EXAMPLE / "schematic.spice"
    )
    lvs = json.loads((package / "lvs.json").read_text())
    assert lvs["environment"]["reference_sha256"] == sha256(package / "netlist.spice")

    with open(package / "netlist.spice", "a") as handle:
        handle.write("* edited after LVS\n")
    rewrite_checksums(package)
    assert _codes(check_package(str(package))) == ["netlist_evidence_mismatch"]

    drop_files(package, "netlist.spice")
    report = check_package(str(package))
    assert _codes(report) == ["binding_unverifiable"]
    assert "no netlist is packaged" in report["failures"][0]["message"]


def test_an_lvs_report_without_a_reference_digest_is_unverifiable(package):
    edit_json(
        package / "lvs.json",
        lambda report: report["environment"].pop("reference_sha256"),
    )
    rewrite_checksums(package)

    report = check_package(str(package))

    assert _codes(report) == ["binding_unverifiable"]
    assert "reference_sha256" in report["failures"][0]["message"]


def test_extracted_netlist_lvs_needs_the_extract_report(repo, tmp_path, monkeypatch):
    out = tmp_path / "bare"
    report = pack(repo, out, monkeypatch, extract_reports=())

    assert report["check"]["status"] == "fail"
    assert _codes(report["check"]) == ["binding_unverifiable"]
    assert "--extract-report" in report["check"]["failures"][0]["message"]


def test_an_extract_report_for_another_stream_is_caught(package):
    edit_json(
        package / "extract.json",
        lambda report: report["provenance"]["input"].update(
            content_hash="sha256:" + "6" * 64
        ),
    )
    rewrite_checksums(package)

    report = check_package(str(package))

    assert _codes(report) == ["layout_evidence_mismatch"]
    assert report["failures"][0]["file"] == "extract.json"


def test_an_lvs_report_that_hashed_the_layout_is_bound_directly(package):
    stream = json.loads((package / "provenance.json").read_text())["layout"]["source"][
        "content_hash"
    ]

    def as_layout_run(report):
        report["provenance"]["input"] = {"content_hash": stream, "role": "layout"}
        report["environment"]["layout_sha256"] = stream.removeprefix("sha256:")

    edit_json(package / "lvs.json", as_layout_run)
    edit_json(
        package / "signoff-report.json",
        lambda report: report["items"][3]["citation"].update(content_hash=stream),
    )
    drop_files(package, "extract.json")
    assert check_package(str(package))["status"] == "pass"

    edit_json(
        package / "lvs.json",
        lambda report: report["provenance"]["input"].pop("content_hash"),
    )
    rewrite_checksums(package)
    report = check_package(str(package))
    assert _codes(report) == ["binding_unverifiable"]
    assert "records no input digest" in report["failures"][0]["message"]


def test_cited_evidence_that_is_not_packaged_is_caught(package):
    drop_files(package, "drc.json")

    report = check_package(str(package))

    assert _codes(report) == ["evidence_missing"]
    assert str(EXAMPLE / "drc.json") in report["failures"][0]["message"]


def test_a_met_item_with_no_report_file_is_unverifiable(package):
    edit_json(
        package / "signoff-report.json",
        lambda report: report["items"][2]["citation"].update(
            file=None, command="klt drc block.gds"
        ),
    )
    rewrite_checksums(package)

    report = check_package(str(package))

    assert _codes(report) == ["binding_unverifiable", "signoff_citation_mismatch"]
    assert (
        "T1 item 3 is met but cites no drc report file"
        in (report["failures"][0]["message"])
    )


def test_a_citation_pointer_selects_the_envelope_inside_a_composite(package):
    edit_json(package / "drc.json", lambda report: report.update(nested=dict(report)))
    edit_json(
        package / "signoff-manifest.json",
        lambda manifest: manifest["evidence"]["3"].update(pointer="/nested"),
    )
    edit_json(
        package / "signoff-report.json",
        lambda report: report["items"][2]["citation"].update(pointer="/nested"),
    )
    rewrite_checksums(package)
    assert check_package(str(package))["status"] == "pass"

    edit_json(
        package / "signoff-report.json",
        lambda report: report["items"][2]["citation"].update(pointer="/absent"),
    )
    rewrite_checksums(package)
    report = check_package(str(package))
    assert _codes(report) == ["binding_unverifiable", "signoff_citation_mismatch"]
    assert "no envelope at the cited place" in report["failures"][0]["message"]


def test_a_met_layout_item_must_attest_the_packaged_stream(repo, tmp_path, monkeypatch):
    grade_at_t1(monkeypatch, repo)
    out = tmp_path / "t1"
    assert pack(repo, out, monkeypatch)["check"]["status"] == "pass"
    stream = "sha256:" + sha256(repo / EXAMPLE / "block.gds")
    attestation = out / "layout-attestation.json"

    def as_set(*members):
        def change(envelope):
            envelope["provenance"]["input"] = {
                "content_hash": "sha256:" + "a" * 64,
                "paths": list(members),
            }

        return change

    # A set binds by its individual stream members, never by the aggregate the
    # signoff report quotes for it.
    edit_json(
        out / "signoff-report.json",
        lambda report: report["items"][1]["citation"].update(
            content_hash="sha256:" + "a" * 64
        ),
    )
    edit_json(
        attestation,
        as_set(
            {"role": "stream", "content_hash": stream},
            {"role": "generator", "content_hash": "sha256:" + "b" * 64},
        ),
    )
    rewrite_checksums(out)
    assert check_package(str(out))["status"] == "pass"

    edit_json(
        attestation, as_set({"role": "stream", "content_hash": "sha256:" + "c" * 64})
    )
    rewrite_checksums(out)
    assert _codes(check_package(str(out))) == ["layout_evidence_mismatch"]

    edit_json(attestation, as_set({"role": "generator", "content_hash": stream}))
    rewrite_checksums(out)
    report = check_package(str(out))
    assert _codes(report) == ["binding_unverifiable"]
    assert "attests no layout stream digest" in report["failures"][0]["message"]

    edit_json(attestation, lambda envelope: envelope.update(provenance="broken"))
    rewrite_checksums(out)
    assert _codes(check_package(str(out))) == ["binding_unverifiable"]

    edit_json(
        out / "signoff-report.json",
        lambda report: report["items"][1].update(citation=None),
    )
    drop_files(out, "layout-attestation.json")
    report = check_package(str(out))
    assert _codes(report) == ["binding_unverifiable"]
    assert (
        "T1 item 2 is met but cites no attestation file"
        in (report["failures"][0]["message"])
    )


def test_evidence_that_cannot_be_read_is_not_taken_as_verified(package):
    (package / "drc.json").write_text("{not json")
    rewrite_checksums(package)
    report = check_package(str(package))
    assert _codes(report) == ["document_invalid", "evidence_missing"]

    edit_json(
        package / "provenance.json",
        lambda p: p["evidence"][0].update(file="../drc.json"),
    )
    rewrite_checksums(package)
    assert "evidence_missing" in _codes(check_package(str(package)))


def test_a_report_with_a_malformed_provenance_is_unverifiable(package):
    edit_json(package / "drc.json", lambda report: report.update(provenance="broken"))
    rewrite_checksums(package)

    report = check_package(str(package))

    assert _codes(report) == ["binding_unverifiable"]
    assert report["failures"][0]["file"] == "drc.json"


def test_an_lvs_report_cannot_join_two_netlists(repo, tmp_path, monkeypatch):
    """The stream is reached from the netlist the signoff report graded. Here
    the extract report and one of the LVS report's two digests name another."""
    other = "8" * 64
    edit_json(
        repo / EXAMPLE / "lvs.json",
        lambda report: report["environment"].update(layout_sha256=other),
    )
    edit_json(
        repo / EXAMPLE / "extract.json",
        lambda report: report.update(netlist_sha256=other),
    )
    commit(repo, "two netlists")

    report = pack(repo, tmp_path / "pkg", monkeypatch)["check"]

    assert _codes(report) == ["binding_unverifiable", "signoff_citation_mismatch"]
    message = _failure(report, "signoff_citation_mismatch")["message"]
    assert "records two layout inputs" in message and other in message


@pytest.mark.parametrize("value", [None, "not a digest"])
def test_a_graded_digest_missing_from_the_report_is_unverifiable(package, value):
    edit_json(
        package / "lvs.json",
        lambda report: report["provenance"]["input"].update(content_hash=value),
    )
    rewrite_checksums(package)

    report = check_package(str(package))

    assert _codes(report) == ["binding_unverifiable"]
    assert "records no input digest" in report["failures"][0]["message"]


def test_a_packaged_report_must_carry_the_status_that_was_graded(
    repo, tmp_path, monkeypatch
):
    grade_at_t1(monkeypatch, repo)
    out = tmp_path / "t1"
    assert pack(repo, out, monkeypatch)["check"]["status"] == "pass"

    edit_json(out / "layout-attestation.json", lambda e: e.update(status="fail"))
    rewrite_checksums(out)
    report = check_package(str(out))
    assert _codes(report) == ["signoff_citation_mismatch"]
    assert report["failures"][0]["file"] == "layout-attestation.json"

    edit_json(out / "layout-attestation.json", lambda e: e.update(status="pass"))
    edit_json(out / "drc.json", lambda report: report.pop("status"))
    rewrite_checksums(out)
    report = check_package(str(out))
    assert _codes(report) == ["signoff_citation_mismatch"]
    assert "says None" in report["failures"][0]["message"]


@pytest.mark.parametrize(
    "change",
    [
        {"reference_netlist_closure": None, "reference_netlist_closure_error": "x"},
        {"reference_netlist_closure": []},
        {"reference_netlist_closure": [{"path": "a", "sha256": "9" * 64}]},
        {"reference_verilog": [{"path": "core.v", "sha256": "9" * 64}]},
    ],
)
def test_a_reference_the_report_does_not_pin_to_one_file_is_unverifiable(
    package, change
):
    edit_json(package / "lvs.json", lambda r: r["environment"].update(change))
    rewrite_checksums(package)

    report = check_package(str(package))

    assert _codes(report) == ["binding_unverifiable"]
    assert "whole reference netlist" in report["failures"][0]["message"]
