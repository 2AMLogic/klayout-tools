"""Repo-relative companions of file-backed evidence resolve from the
evidence file's own checkout, wherever ``klt signoff`` is invoked from
(issue #8822).

A producer invoked from its checkout root records the companions its report
names -- a ``generic`` envelope's ``provenance.input.path``, a `klt yield`
report's ``samples``, a `klt erc` report's ``spec`` -- as plain paths
relative to that root. Issues #2197 and #2608 taught the grader to look
beside the report as well; a caller *outside* the checkout still could not
follow a root-relative spelling, so one manifest graded ``met`` from the
root and ``unmet`` from its parent. Lives beside ``tests/test_signoff.py``
(at its size-ratchet ceiling) and reuses its envelope fixtures and the real
git checkouts of ``tests/test_signoff_input_index_basis.py``.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import signoff as signoff_module
from klayout_tools.signoff import build_fleet_report, build_tier_report
from test_signoff import (
    ERC_CLEAN_ENVELOPE,
    ERC_SUPPLY_SPEC,
    LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
    YIELD_PASS_ENVELOPE,
    _fleet_block_manifest,
    _full_t1_evidence,
    _hash_of,
    _item,
    _item_11,
    _manifest,
    _write,
)
from test_signoff_input_index_basis import _git, _git_checkout


def _staged_checkout(tmp_path, name="evidence", *, decoys=False) -> dict:
    """A git checkout whose **index** tracks (staged, not committed -- the
    issue's own reproduction) three file-backed reports under ``reports/``,
    each naming its companion by bare filename from the *checkout root* --
    what a run invoked from the root records -- with the companions
    themselves at the root, so no report-relative spelling of them exists.

    With ``decoys``, the generic input and ERC spec also have same-named,
    staged copies beside their reports. Their hashes differ from the pins.
    """
    repo = _git_checkout(tmp_path, name, gitignore="")
    sources = repo / "design-sources.txt"
    sources.write_text("schematic/ota.sch\nnetlist/ota.spice\n")
    samples = repo / "mc-samples.json"
    samples.write_text(json.dumps({"measurements": [], "canary": name}))
    spec = repo / "erc-supply-spec.json"
    spec.write_text(json.dumps(ERC_SUPPLY_SPEC))
    reports = repo / "reports"
    reports.mkdir()
    item1 = _write(
        reports,
        "item1.json",
        {
            "schema_version": 1,
            "kind": "generic",
            "status": "pass",
            "summary": "audited artifact for T1 item 1",
            "source": sources.name,
            "t1_item": 1,
            "provenance": {
                "klt_version": "0.5.0",
                "klayout_version": "0.30.10",
                "pdk": None,
                "deck": None,
                "input": {"content_hash": _hash_of(sources), "path": sources.name},
            },
        },
    )
    yield_report = _write(
        reports, "yield.json", {**YIELD_PASS_ENVELOPE, "samples": samples.name}
    )
    erc_report = _write(
        reports,
        "erc.json",
        {
            **ERC_CLEAN_ENVELOPE,
            "spec": spec.name,
            "provenance": {
                **ERC_CLEAN_ENVELOPE["provenance"],
                "spec": {"content_hash": _hash_of(spec)},
            },
        },
    )
    lvs_report = _write(reports, "lvs.json", LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE)
    if decoys:
        (reports / sources.name).write_text("decoy\n")
        (reports / spec.name).write_text(
            json.dumps({**ERC_SUPPLY_SPEC, "nets": [{"name": "A", "kind": "signal"}]})
        )
    _git(repo, "add", ".")
    return {
        "repo": repo,
        "item1": item1,
        "yield": yield_report,
        "erc": erc_report,
        "lvs": lvs_report,
        "sources": sources,
        "samples": samples,
        "spec": spec,
        "pins": {
            "sources": _hash_of(sources),
            "samples": _hash_of(samples),
            "spec": _hash_of(spec),
        },
    }


def _evidence(ev: dict, *, pin_samples=True) -> dict:
    """Absolute citations of the checkout's three reports, each pinning the
    companion it is bound to -- a fleet manifest's shape."""
    return {
        "1": {"file": ev["item1"], "content_hash": ev["pins"]["sources"]},
        "6": (
            {"file": ev["yield"], "content_hash": ev["pins"]["samples"]}
            if pin_samples
            else ev["yield"]
        ),
        "11": [ev["erc"], ev["lvs"]],
    }


def _graded_from(evidence: dict, where, monkeypatch) -> dict:
    monkeypatch.chdir(where)
    return build_tier_report(_manifest(kind="analog", evidence=evidence))


def _verdict(item: dict) -> tuple[str, str | None]:
    return item["status"], item["reason"]


@pytest.mark.parametrize("decoys", [False, True])
def test_root_relative_companions_grade_the_same_from_outside_the_checkout(
    tmp_path, monkeypatch, decoys
):
    """The same absolute reports graded from the checkout root and from its
    parent agree: item 1 verifies its tracked input, item 6 reports the
    samples digest (not merely ``met`` -- a null hash was the old rendering
    from outside), and item 11 reads its spec. Generic inputs and ERC specs
    are selected by matching digest. Yield hashes the first eligible samples
    file it can read."""
    ev = _staged_checkout(tmp_path, decoys=decoys)
    from_root = _graded_from(_evidence(ev), ev["repo"], monkeypatch)
    from_parent = _graded_from(_evidence(ev), tmp_path, monkeypatch)

    item_1 = _item(from_parent, 1)
    assert _verdict(item_1) == ("met", None)
    assert item_1["citation"]["input_verified"] is True
    assert item_1["citation"]["artifact_binding"]["path"] == "design-sources.txt"
    item_6 = _item(from_parent, 6)
    assert _verdict(item_6) == ("met", None)
    assert item_6["citation"]["content_hash"] == ev["pins"]["samples"]
    assert item_6["citation"]["input_verified"] is True
    assert _verdict(_item_11(from_parent)) == ("met", None)

    assert _item(from_parent, 1) == _item(from_root, 1)
    assert _item(from_parent, 6) == _item(from_root, 6)
    assert _item_11(from_parent) == _item_11(from_root)


@pytest.mark.parametrize(
    ("edited", "item_id", "reason"),
    [
        ("sources", 1, "stale_evidence"),
        ("samples", 6, "stale_evidence"),
        ("spec", 11, "stale_evidence"),
    ],
)
def test_edited_companion_fails_verification_against_its_pin(
    tmp_path, monkeypatch, edited, item_id, reason
):
    """The new candidate verifies bytes, never a name: editing the bound
    companion while its pin stays recorded fails from outside the checkout
    exactly as it does from the root -- an anchored item whose re-hashed
    input differs refuses as ``stale_evidence``, not ``unverifiable``."""
    ev = _staged_checkout(tmp_path)
    path = ev[edited]
    if edited == "spec":
        path.write_text(
            json.dumps(
                {
                    **ERC_SUPPLY_SPEC,
                    "nets": [
                        *ERC_SUPPLY_SPEC["nets"],
                        {"name": "VPWR2", "kind": "supply"},
                    ],
                }
            )
        )
    else:
        path.write_bytes(path.read_bytes() + b"edited after the run\n")

    for where in (ev["repo"], tmp_path):
        result = _graded_from(_evidence(ev), where, monkeypatch)
        item = _item_11(result) if item_id == 11 else _item(result, item_id)
        assert _verdict(item) == ("unmet", reason), where
        assert item["citation"] is None


def test_untracked_checkout_root_companions_are_not_read_from_outside(
    tmp_path, monkeypatch
):
    """Generic input and yield samples keep their git-index basis: a
    root-relative companion the index does not track is dropped from the
    new candidate too, rather than verified because it sits in a checkout.
    The same bytes staged in the index were verified a moment earlier."""
    ev = _staged_checkout(tmp_path)
    evidence = _evidence(ev, pin_samples=False)
    tracked = _graded_from(evidence, tmp_path, monkeypatch)
    assert _item(tracked, 1)["citation"]["input_verified"] is True
    assert _item(tracked, 6)["citation"]["content_hash"] == ev["pins"]["samples"]

    _git(ev["repo"], "rm", "-q", "--cached", "design-sources.txt", "mc-samples.json")
    result = _graded_from(evidence, tmp_path, monkeypatch)

    item_1 = _item(result, 1)
    assert _verdict(item_1) == ("unmet", "unverifiable_provenance")
    item_6 = _item(result, 6)
    assert _verdict(item_6) == ("met", None)
    citation = item_6["citation"]
    assert citation["content_hash"] is None
    assert citation["input_verified"] is None
    # Only the caller-cwd spelling survives the filter; the report-relative
    # and checkout-root spellings are both untracked here.
    assert citation["content_hash_unresolved"]["searched"] == ["mc-samples.json"]


def test_yield_samples_through_symlink_use_the_reports_checkout(tmp_path, monkeypatch):
    producer = _git_checkout(tmp_path, "producer")
    sibling = _git_checkout(tmp_path, "sibling")
    for repo in (producer, sibling):
        active = repo / "build" / "active"
        active.mkdir(parents=True)
        (active / "run.txt").write_text("active run\n")
        (repo / "runs").symlink_to("build/active", target_is_directory=True)
        (repo / "mc-samples.json").write_text(json.dumps({"canary": repo.name}))
        _git(repo, "add", ".")

    reports = producer / "reports"
    reports.mkdir()
    report = _write(
        reports,
        "yield.json",
        {**YIELD_PASS_ENVELOPE, "samples": "runs/../../mc-samples.json"},
    )
    _git(producer, "add", "reports/yield.json")
    expected = _hash_of(producer / "mc-samples.json")
    assert expected != _hash_of(sibling / "mc-samples.json")

    for cwd in (producer, sibling):
        result = _graded_from({"6": report}, cwd, monkeypatch)
        citation = _item(result, 6)["citation"]
        assert citation["content_hash"] == expected, cwd
        assert citation["input_verified"] is True, cwd


def test_linked_yield_report_uses_the_producers_samples(tmp_path, monkeypatch):
    producer = _staged_checkout(tmp_path, "producer")
    fleet = _staged_checkout(tmp_path, "fleet")
    linked_report = fleet["repo"] / "reports" / "producer-yield.json"
    linked_report.symlink_to(producer["yield"])
    _git(fleet["repo"], "add", str(linked_report))

    expected = producer["pins"]["samples"]
    assert expected != fleet["pins"]["samples"]
    evidence = {"6": {"file": str(linked_report), "content_hash": expected}}
    for cwd in (tmp_path, producer["repo"], fleet["repo"]):
        item = _item(_graded_from(evidence, cwd, monkeypatch), 6)
        assert _verdict(item) == ("met", None), cwd
        assert item["citation"]["content_hash"] == expected, cwd
        assert item["citation"]["input_verified"] is True, cwd


def test_fleet_roll_up_hashes_each_checkouts_own_root_relative_samples(
    tmp_path, monkeypatch
):
    """One fleet render from one directory: two blocks in two checkouts
    spell ``samples`` identically but hold different bytes, and each block's
    item 6 hashes its own."""
    base_evidence = {k: v for k, v in _full_t1_evidence(tmp_path).items() if k != "6"}

    def block(name: str) -> tuple[dict, str]:
        ev = _staged_checkout(tmp_path, name=name)
        evidence = dict(base_evidence, **{"6": _evidence(ev)["6"]})
        return _fleet_block_manifest(name, evidence=evidence), ev["pins"]["samples"]

    blocks = [block("canary-a"), block("canary-b")]
    assert blocks[0][1] != blocks[1][1]

    rendered = {}
    grade = signoff_module.build_tier_report

    def recording(manifest, *args, **kwargs):
        report = grade(manifest, *args, **kwargs)
        rendered[manifest["block"]] = report
        return report

    monkeypatch.setattr(signoff_module, "build_tier_report", recording)
    monkeypatch.chdir(tmp_path)
    result = build_fleet_report({"blocks": [manifest for manifest, _ in blocks]})

    assert result["block_count"] == 2
    for manifest, pin in blocks:
        name = manifest["block"]
        row = next(row for row in result["blocks"] if row["block"] == name)
        assert row["tier"] == "T1"
        assert row["blocking_item"] is None
        assert _item(rendered[name], 6)["citation"]["content_hash"] == pin
