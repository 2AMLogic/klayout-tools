"""``klt signoff --manifest --check`` names the bound files behind drifted
items in ``drift_files[]`` (issue #11186).

Each case commits a report, moves (or removes) one bound file, and reads the
check response. The negative cases hold the other half of the contract: drift
that no file caused names no file.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report, check_tier_report
from klayout_tools.signoff_check_members import annotate, recording
from test_signoff import (
    DRC_CLEAN_ENVELOPE,
    FUNCTIONAL_VERIFICATION_SDF_ENVELOPE,
    SIM_PASS_ENVELOPE,
    YIELD_PASS_ENVELOPE,
    _anchored_generic,
    _anchored_manifest,
    _attest_cli,
    _attest_repo,
    _drc_evidence_beside_its_layout,
    _full_t1_evidence,
    _hash_of,
    _manifest,
    _na_entry,
    _set_generic,
    _set_members,
    _write,
    _write_inventory,
)
from test_signoff_digital_input_drift import (
    FV,
    SOURCES,
)
from test_signoff_digital_input_drift import (
    _checkout as _digital_checkout,
)
from test_signoff_digital_input_drift import (
    _manifest as _digital_manifest,
)
from test_signoff_layout_stream_boundary import PD_LAYOUT, PD_REFERENCE, _repo
from test_signoff_layout_stream_drift import (
    ERC,
    LAYOUT,
    PD_LVS,
    _append,
    _evidence_manifest,
)
from test_signoff_sim_closure import SUB, _circuit, _sim_report


def _commit(tmp_path: Path, manifest: dict, **options) -> str:
    return _write(tmp_path, "committed.json", build_tier_report(manifest, **options))


def _named(result: dict) -> list[tuple[int, str, str]]:
    return [
        (entry["item"], entry["path"], entry["status"])
        for entry in result.get("drift_files", [])
    ]


def _anchored(tmp_path: Path, item_id: int = 9) -> tuple[dict, str, Path]:
    envelope, digest = _anchored_generic(tmp_path, item_id)
    manifest = _anchored_manifest(item_id, envelope, digest)
    source = json.loads(Path(envelope).read_text())["provenance"]["input"]["path"]
    return manifest, source, tmp_path / source


# --------------------------------------------------------------------------- #
# Anchored generic bindings: single path, set, attested `present` files.
# --------------------------------------------------------------------------- #


def test_stale_single_path_binding_is_named(tmp_path):
    manifest, name, artifact = _anchored(tmp_path)
    committed = _commit(tmp_path, manifest)
    artifact.write_text("edited after attestation\n")

    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [
        "items.8.citation",
        "items.8.reason",
        "items.8.status",
        "t1_met_count",
    ]
    assert all(
        set(entry) == {"field", "committed", "fresh"} for entry in result["drift"]
    )
    assert result["drift_files"] == [
        {
            "field": "items.8",
            "item": 9,
            "partition": None,
            "path": name,
            "status": "stale",
        }
    ]
    # The fresh report itself still says nothing about the file.
    assert "detail" not in result["fresh"]["items"][8]
    assert list(result)[-1] == "fresh"


def test_unverifiable_single_path_binding_is_named(tmp_path):
    manifest, name, artifact = _anchored(tmp_path)
    committed = _commit(tmp_path, manifest)
    artifact.unlink()

    result = check_tier_report(committed, manifest)

    assert _named(result) == [(9, name, "unverifiable")]


def test_input_set_names_only_the_members_that_did_not_verify(tmp_path):
    members = _set_members(tmp_path)
    envelope, digest = _set_generic(tmp_path, 1, members=members)
    manifest = _anchored_manifest(1, envelope, digest)
    committed = _commit(tmp_path, manifest)
    (tmp_path / "b.sch").write_text("edited\n")
    (tmp_path / "ota.spice").unlink()

    result = check_tier_report(committed, manifest)

    assert _named(result) == [
        (1, "b.sch", "stale"),
        (1, "ota.spice", "unverifiable"),
    ]


@pytest.mark.parametrize("records", [False, True], ids=["classic", "records"])
def test_attested_present_file_is_named(tmp_path, capsys, records):
    repo = _attest_repo(tmp_path)
    output = repo / "evidence" / "item9.json"
    extra = ["--records", str(output.with_suffix(".ndjson"))] if records else []
    assert _attest_cli(9, _write_inventory(repo, 9), "-o", str(output), *extra) == 0
    capsys.readouterr()
    pin = json.loads(output.read_text())["provenance"]["input"]["content_hash"]
    manifest = _manifest(evidence={"9": {"file": str(output), "content_hash": pin}})
    committed = _commit(tmp_path, manifest)
    assert check_tier_report(committed, manifest)["status"] == "match"
    (repo / "tb" / "ota_ac.spice").write_text("* ac, edited\n")

    result = check_tier_report(committed, manifest)

    assert _named(result) == [(9, "tb/ota_ac.spice", "stale")]


# --------------------------------------------------------------------------- #
# Native reports: layout, netlist, include closure, sources, reference.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("change", "status"),
    [
        pytest.param(lambda path: path.write_bytes(b"GDS-B"), "stale", id="edited"),
        # `input_verified` goes null and the item stays `met`.
        pytest.param(lambda path: path.unlink(), "unverifiable", id="removed"),
    ],
)
def test_drc_layout_is_named(tmp_path, change, status):
    envelope, layout = _drc_evidence_beside_its_layout(tmp_path)
    manifest = _manifest(evidence={"3": envelope})
    committed = _commit(tmp_path, manifest)
    change(layout)

    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    assert _named(result) == [(3, "block.gds", status)]


def test_sim_include_is_named_and_the_current_top_deck_is_not(tmp_path):
    _circuit(tmp_path)
    manifest = _manifest(evidence={"5": _sim_report(tmp_path)})
    committed = _commit(tmp_path, manifest, repo_root=tmp_path)
    (tmp_path / "sub.spice").write_text(SUB + "* tidy\n")

    result = check_tier_report(committed, manifest, repo_root=tmp_path)

    assert result["drift_files"] == [
        {
            "field": "items.4",
            "item": 5,
            "partition": None,
            "path": "sub.spice",
            "status": "stale",
            "role": "include",
        }
    ]


def test_functional_verification_source_is_named(tmp_path):
    repo = _digital_checkout(tmp_path)
    manifest = _digital_manifest(repo)
    committed = _commit(tmp_path, manifest)
    _append(repo, SOURCES[1])

    result = check_tier_report(committed, manifest)

    assert [(e["path"], e["status"], e["role"]) for e in result["drift_files"]] == [
        (SOURCES[1], "stale", "source")
    ]
    assert result["drift_files"][0]["partition"] == "digital"


@pytest.mark.parametrize("item_id", [4, 11])
def test_lvs_reference_drift_is_named(tmp_path, item_id):
    repo = _repo(tmp_path)
    evidence = PD_LVS if item_id == 4 else [ERC, PD_LVS]
    manifest = _evidence_manifest(repo, item_id, evidence)
    committed = _commit(tmp_path, manifest)
    _append(repo, PD_REFERENCE)

    result = check_tier_report(committed, manifest)

    assert _named(result) == [(item_id, PD_REFERENCE, "stale")]
    assert result["drift_files"][0]["role"] == "reference"


@pytest.mark.parametrize("path", [LAYOUT, PD_LAYOUT], ids=["erc-part", "lvs-part"])
def test_item_11_part_layout_drift_is_named(tmp_path, path):
    repo = _repo(tmp_path)
    manifest = _evidence_manifest(repo, 11, [ERC, PD_LVS])
    committed = _commit(tmp_path, manifest)
    _append(repo, path)

    result = check_tier_report(committed, manifest)

    assert _named(result) == [(11, path, "stale")]


# --------------------------------------------------------------------------- #
# Files a manifest pins directly: samples, `not_applicable` documents, spec-row
# artifacts, a report's own bytes.
# --------------------------------------------------------------------------- #


def _yield_manifest(tmp_path: Path) -> tuple[dict, Path]:
    samples = tmp_path / "mc-samples.json"
    samples.write_text(json.dumps({"measurements": []}))
    envelope = _write(
        tmp_path, "yield.json", {**YIELD_PASS_ENVELOPE, "samples": str(samples)}
    )
    entry = {"file": envelope, "content_hash": _hash_of(samples)}
    return _manifest(evidence={"6": entry}), samples


@pytest.mark.parametrize(
    ("change", "status"),
    [
        pytest.param(lambda path: path.write_text("{}"), "stale", id="edited"),
        pytest.param(lambda path: path.unlink(), "unverifiable", id="removed"),
    ],
)
def test_pinned_yield_samples_are_named(tmp_path, change, status):
    manifest, samples = _yield_manifest(tmp_path)
    committed = _commit(tmp_path, manifest)
    change(samples)

    result = check_tier_report(committed, manifest)

    assert _named(result) == [(6, str(samples), status)]


@pytest.mark.parametrize(
    ("change", "status"),
    [
        pytest.param(lambda path: path.write_text("{}"), "stale", id="edited"),
        pytest.param(lambda path: path.unlink(), "unverifiable", id="removed"),
    ],
)
def test_not_applicable_document_is_named(tmp_path, change, status):
    evidence = _full_t1_evidence(tmp_path, kind="digital")
    evidence["6"] = _na_entry(tmp_path)
    manifest = _manifest(kind="digital", evidence=evidence)
    committed = _commit(tmp_path, manifest)
    document = Path(evidence["6"]["not_applicable"]["statement"]["file"])
    change(document)

    result = check_tier_report(committed, manifest)

    assert _named(result) == [(6, str(document), status)]


def test_justified_gap_rationale_is_named(tmp_path):
    rationale = tmp_path / "rationale.md"
    rationale.write_text("why this corner is not run\n")
    gap = {
        "reason": "no liberty file",
        "rationale": {"file": str(rationale), "content_hash": _hash_of(rationale)},
        "issue": "#1",
    }
    sim = _write(tmp_path, "sim.json", SIM_PASS_ENVELOPE)
    manifest = _manifest(
        evidence={"5": [{"file": sim, "rows": ["tdec"]}]},
        spec_rows={"5": [{"id": "tdec"}, {"id": "pvt", "gap": gap}]},
    )
    committed = _commit(tmp_path, manifest)
    rationale.write_text("rewritten\n")

    result = check_tier_report(committed, manifest)

    assert _named(result) == [(5, str(rationale), "stale")]


def test_report_pinned_by_its_own_bytes_is_named(tmp_path):
    repo = _digital_checkout(tmp_path)
    # A legacy report: no `provenance.input`, so the pin is over its own bytes.
    (repo / FV).write_text(json.dumps(FUNCTIONAL_VERIFICATION_SDF_ENVELOPE))
    entry = {"file": str(repo / FV), "content_hash": _hash_of(repo / FV)}
    manifest = {"block": "demo", "kind": "digital", "evidence": {"7": entry}}
    committed = _commit(tmp_path, manifest)
    (repo / FV).write_text((repo / FV).read_text() + "\n")  # still valid JSON

    result = check_tier_report(committed, manifest)

    assert _named(result) == [(7, str(repo / FV), "stale")]
    assert result["drift_files"][0]["role"] == "evidence"


# --------------------------------------------------------------------------- #
# A composed row rests on its sub-blocks' files.
# --------------------------------------------------------------------------- #


def test_sub_block_file_behind_a_composed_row_is_named(tmp_path):
    envelope, layout = _drc_evidence_beside_its_layout(tmp_path)
    sub = {"block": "A", "kind": "analog", "evidence": {"3": envelope}}
    manifest = _manifest(composed_of=[sub])
    committed = _commit(tmp_path, manifest)
    layout.write_bytes(b"GDS-B")

    result = check_tier_report(committed, manifest)

    assert _named(result) == [(3, "block.gds", "stale")]
    assert result["drift_files"][0]["block"] == "A"


def test_sub_block_file_is_not_named_for_a_row_with_its_own_evidence(tmp_path):
    """The parent's own evidence wins, so a sub-block's file cannot be what
    moved the parent's row."""
    sub_dir = tmp_path / "sub"
    sub_dir.mkdir()
    envelope, layout = _drc_evidence_beside_its_layout(sub_dir)
    own = _write(tmp_path, "own-drc.json", DRC_CLEAN_ENVELOPE)
    sub = {"block": "A", "kind": "analog", "evidence": {"3": envelope}}
    manifest = _manifest(evidence={"3": own}, composed_of=[sub])
    committed = _commit(tmp_path, manifest)
    layout.write_bytes(b"GDS-B")
    stale = json.loads(Path(committed).read_text())
    stale["items"][2]["reason"] = "something else"
    Path(committed).write_text(json.dumps(stale))

    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    assert "drift_files" not in result


# --------------------------------------------------------------------------- #
# No file is named for drift no file caused.
# --------------------------------------------------------------------------- #


def test_matching_report_has_no_drift_files(tmp_path):
    manifest, _, _ = _anchored(tmp_path)

    result = check_tier_report(_commit(tmp_path, manifest), manifest)

    assert result["status"] == "match"
    assert "drift_files" not in result


def test_manifest_pin_mismatch_names_no_file(tmp_path):
    manifest, _, _ = _anchored(tmp_path)
    committed = _commit(tmp_path, manifest)
    manifest["evidence"]["9"]["content_hash"] = "sha256:" + "0" * 64

    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    assert "drift_files" not in result


def test_already_unverifiable_file_is_not_blamed_for_a_pin_mismatch(tmp_path):
    """The layout was unreadable when the report was committed and still is;
    only the manifest's pin moved."""
    envelope, layout = _drc_evidence_beside_its_layout(tmp_path)
    layout.unlink()
    pin = json.loads(Path(envelope).read_text())["provenance"]["input"]["content_hash"]
    manifest = _manifest(evidence={"3": {"file": envelope, "content_hash": pin}})
    committed = _commit(tmp_path, manifest)
    manifest["evidence"]["3"]["content_hash"] = "sha256:" + "0" * 64

    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    assert "drift_files" not in result


def test_whole_list_items_drift_names_no_item():
    result = {
        "drift": [{"field": "items", "committed": [], "fresh": []}],
        "fresh": {"kind": "analog", "items": []},
    }
    with recording() as findings:
        annotate(result, findings)

    assert "drift_files" not in result


def test_item_index_past_the_fresh_list_is_ignored():
    result = {
        "drift": [{"field": "items.3.status", "committed": "met", "fresh": None}],
        "fresh": {"kind": "analog", "items": []},
    }
    with recording() as findings:
        annotate(result, findings)

    assert "drift_files" not in result


# --------------------------------------------------------------------------- #
# The CLI, both formats.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("output", ["json", "text"])
def test_cli_prints_the_drift_files(tmp_path, capsys, output):
    manifest, name, artifact = _anchored(tmp_path)
    committed = _commit(tmp_path, manifest)
    manifest_path = _write(tmp_path, "manifest.json", manifest)
    artifact.write_text("edited\n")
    argv = ["signoff", "--manifest", manifest_path, "--check", committed]

    assert main([*argv, "--format", output]) == 3

    printed = capsys.readouterr().out
    if output == "json":
        assert [e["path"] for e in json.loads(printed)["drift_files"]] == [name]
    else:
        assert f"drift file: items.8 stale {name}" in printed.splitlines()
