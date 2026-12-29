"""``klt signoff --check`` and ``citation.pex_layout_verified`` (issue #11577):
a report committed before the key existed is not drift, a committed key is
compared, and the exemption reaches no other key of the same name.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import signoff
from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report, check_tier_report
from klayout_tools.signoff_pex_inputs import drop_unrecorded_pex_layout_verified
from test_signoff import DRC_CLEAN_ENVELOPE, _manifest, _write
from test_signoff_pex_layout_verified import _ROW, _pex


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


def _check_cli(tmp_path, capsys, manifest, committed):
    manifest_path = _write(tmp_path, "manifest.json", manifest)
    code = main(
        ["signoff", "--manifest", manifest_path, "--check", committed]
        + ["--format", "json"]
    )
    return code, json.loads(capsys.readouterr().out)


def _named(result):
    return [(f["path"], f["status"]) for f in result.get("drift_files", [])]


@pytest.mark.parametrize("request_state", ["stale", "missing"])
def test_check_restoring_the_layout_names_no_other_file(
    tmp_path, capsys, request_state
):
    """The request was already bad when the report was committed, so restoring
    the layout must not blame it."""
    pex, files = _pex(tmp_path)
    original = files["layout.oas"].read_bytes()
    if request_state == "stale":
        files["req.json"].write_text("edited\n")
    else:
        files["req.json"].unlink()
    files["layout.oas"].unlink()
    manifest, committed = _committed(tmp_path, pex)
    files["layout.oas"].write_bytes(original)

    code, result = _check_cli(tmp_path, capsys, manifest, committed)

    assert code == 3
    assert f"items.{_ROW}.citation.pex_layout_verified" in [
        entry["field"] for entry in result["drift"]
    ]
    assert _named(result) == []


@pytest.mark.parametrize(
    ("change", "status"), [("unlink", "unverifiable"), ("edit", "stale")]
)
@pytest.mark.parametrize("request_state", ["stale", "missing"])
def test_check_names_only_the_layout_beside_an_already_bad_request(
    tmp_path, capsys, request_state, change, status
):
    pex, files = _pex(tmp_path)
    if request_state == "stale":
        files["req.json"].write_text("edited\n")
    else:
        files["req.json"].unlink()
    manifest, committed = _committed(tmp_path, pex)
    if change == "unlink":
        files["layout.oas"].unlink()
    else:
        files["layout.oas"].write_text("edited\n")

    code, result = _check_cli(tmp_path, capsys, manifest, committed)

    assert code == 3
    assert _named(result) == [(str(files["layout.oas"]), status)]


def test_check_still_names_a_schematic_input_that_moved_with_the_layout(
    tmp_path, capsys
):
    pex, files = _pex(tmp_path)
    manifest, committed = _committed(tmp_path, pex)
    files["layout.oas"].unlink()
    files["req.json"].write_text("edited\n")

    _code, result = _check_cli(tmp_path, capsys, manifest, committed)

    assert sorted(_named(result)) == [
        (str(files["layout.oas"]), "unverifiable"),
        (str(files["req.json"]), "stale"),
    ]


def test_check_names_only_that_members_layout(tmp_path, capsys):
    """Member ``a`` already has a missing request; only ``b``'s layout moves."""
    (first, a), (second, b) = _pex(tmp_path / "a"), _pex(tmp_path / "b")
    a["req.json"].unlink()
    manifest = _manifest(evidence={"7": [first, second]})
    committed = _write(tmp_path, "committed.json", build_tier_report(manifest))
    b["layout.oas"].unlink()

    code, result = _check_cli(tmp_path, capsys, manifest, committed)

    assert code == 3
    assert f"items.{_ROW}.citations.1.pex_layout_verified" in [
        entry["field"] for entry in result["drift"]
    ]
    assert _named(result) == [(str(b["layout.oas"]), "unverifiable")]


def test_check_names_only_the_layout_of_an_unmet_citation(tmp_path, capsys):
    """The slot is ``detail.cited_evidence`` when the item is not ``met``."""
    pex, files = _pex(tmp_path)
    envelope = json.loads(open(pex).read())
    pex = _write(tmp_path, "pex.json", {**envelope, "status": "fail"})
    files["req.json"].unlink()
    manifest = _manifest(evidence={"7": pex})
    committed = _write(tmp_path, "committed.json", build_tier_report(manifest))
    files["layout.oas"].unlink()

    _code, result = _check_cli(tmp_path, capsys, manifest, committed)

    assert f"items.{_ROW}.detail.cited_evidence.pex_layout_verified" in [
        entry["field"] for entry in result["drift"]
    ]
    assert _named(result) == [(str(files["layout.oas"]), "unverifiable")]


def _pointer_members(tmp_path, envelopes):
    """Two citations of one JSON file, apart only by their ``pointer``."""
    both = _write(tmp_path, "both.json", envelopes)
    return [{"file": both, "pointer": f"/{name}"} for name in envelopes]


def _command_members(tmp_path, envelopes):
    """Two citations running one command, apart only by their ``cwd``."""
    return [
        {"command": ["cat", "pex.json"], "cwd": str(tmp_path / name)}
        for name in envelopes
    ]


@pytest.mark.parametrize("bind", [_pointer_members, _command_members])
@pytest.mark.parametrize("sibling", ["matches", "changed"])
def test_check_keeps_each_members_layout_when_their_bindings_look_alike(
    tmp_path, capsys, bind, sibling
):
    built = {
        "a": _pex(tmp_path / "a"),
        "b": _pex(tmp_path / "b", layout=sibling),
    }
    envelopes = {
        name: json.loads(open(path).read()) for name, (path, _) in built.items()
    }
    manifest = _manifest(evidence={"7": bind(tmp_path, envelopes)})
    committed = _write(tmp_path, "committed.json", build_tier_report(manifest))
    layout = built["a"][1]["layout.oas"]
    layout.unlink()

    code, result = _check_cli(tmp_path, capsys, manifest, committed)

    assert code == 3
    assert f"items.{_ROW}.citations.0.pex_layout_verified" in [
        entry["field"] for entry in result["drift"]
    ]
    assert _named(result) == [(str(layout), "unverifiable")]


def test_check_names_the_unmet_members_layout_in_a_list(tmp_path, capsys):
    """``detail.cited_evidence`` echoes the first member not ``met``."""
    (first, _), (second, b) = _pex(tmp_path / "a"), _pex(tmp_path / "b")
    envelope = json.loads(open(second).read())
    second = _write(tmp_path / "b", "pex.json", {**envelope, "status": "fail"})
    b["req.json"].unlink()
    manifest = _manifest(evidence={"7": [first, second]})
    committed = _write(tmp_path, "committed.json", build_tier_report(manifest))
    b["layout.oas"].unlink()

    _code, result = _check_cli(tmp_path, capsys, manifest, committed)

    assert f"items.{_ROW}.detail.cited_evidence.pex_layout_verified" in [
        entry["field"] for entry in result["drift"]
    ]
    assert _named(result) == [(str(b["layout.oas"]), "unverifiable")]


def test_check_attributes_the_layout_grading_read(tmp_path, capsys, monkeypatch):
    """The layout is replaced right after grading reads it: a second read
    would call stale the file the same response reports as verified."""
    pex, files = _pex(tmp_path, external=True)
    layout = files["layout.oas"]
    original = layout.read_bytes()
    layout.unlink()
    manifest, committed = _committed(tmp_path, pex)
    layout.write_bytes(original)
    real = signoff.sha256_file

    def replace_after_read(path):
        digest = real(path)
        if str(path) == str(layout):
            layout.write_text("replaced\n")
        return digest

    monkeypatch.setattr(signoff, "sha256_file", replace_after_read)

    code, result = _check_cli(tmp_path, capsys, manifest, committed)

    assert code == 3
    assert layout.read_text() == "replaced\n"
    assert [entry["field"] for entry in result["drift"]] == [
        f"items.{_ROW}.citation.pex_layout_verified"
    ]
    assert result["drift"][0]["fresh"] is True
    assert _named(result) == []


@pytest.mark.parametrize("rule_id", ["pex_layout_verified", "control_rule"])
def test_check_attributes_a_waiver_count_the_same_for_any_rule_id(
    tmp_path, capsys, rule_id
):
    """The DRC input is unreadable in both runs, so only the count differs."""
    drc = _write(
        tmp_path,
        "drc.json",
        {
            **DRC_CLEAN_ENVELOPE,
            "file": str(tmp_path / "design.gds"),
            "waived_count": 3,
            "waived_rule_counts": {rule_id: 3},
        },
    )
    manifest = _manifest(evidence={"3": drc})
    report = build_tier_report(manifest)
    assert report["items"][2]["citation"]["input_verified"] is None
    report["items"][2]["citation"]["waived"]["waived_rule_counts"].clear()
    committed = _write(tmp_path, "committed.json", report)

    code, result = _check_cli(tmp_path, capsys, manifest, committed)

    assert code == 3
    assert [entry["field"] for entry in result["drift"]] == [
        f"items.2.citation.waived.waived_rule_counts.{rule_id}"
    ]
    assert _named(result) == []


def test_check_matches_a_list_report_committed_before_the_field(tmp_path):
    """Each ``citations[]`` member predates the key, not only the primary."""
    members = [_pex(tmp_path / name)[0] for name in ("a", "b")]
    manifest = _manifest(evidence={"7": members})
    report = build_tier_report(manifest)
    row = report["items"][_ROW]
    for citation in (row["citation"], *row["citations"]):
        citation.pop("pex_layout_verified", None)
    committed = _write(tmp_path, "committed.json", report)

    result = check_tier_report(committed, manifest)

    assert (result["status"], result["drift"]) == ("match", [])


@pytest.mark.parametrize(("tamper", "exit_code"), [(False, 0), (True, 3)])
def test_check_drops_only_the_citation_field_not_a_rule_id_spelled_like_it(
    tmp_path, capsys, tamper, exit_code
):
    """The legacy ``pex`` citation still matches while a waived count under a
    DRC rule id of the same name is compared like any other."""
    drc = _write(
        tmp_path,
        "drc.json",
        {
            **DRC_CLEAN_ENVELOPE,
            "waived_count": 3,
            "waived_rule_counts": {"pex_layout_verified": 3},
        },
    )
    manifest = _manifest(evidence={"3": drc, "7": _pex(tmp_path)[0]})
    report = build_tier_report(manifest)
    del report["items"][_ROW]["citation"]["pex_layout_verified"]
    counts = report["items"][2]["citation"]["waived"]["waived_rule_counts"]
    assert counts == {"pex_layout_verified": 3}
    if tamper:
        counts.clear()
    committed = _write(tmp_path, "committed.json", report)
    manifest_path = _write(tmp_path, "manifest.json", manifest)

    code = main(
        ["signoff", "--manifest", manifest_path, "--check", committed]
        + ["--format", "json"]
    )

    result = json.loads(capsys.readouterr().out)
    assert code == exit_code
    assert [entry["field"] for entry in result["drift"]] == (
        ["items.2.citation.waived.waived_rule_counts.pex_layout_verified"]
        if tamper
        else []
    )


def test_drop_covers_each_citation_slot_and_nothing_else():
    """``citation``, ``citations[]`` and ``detail.cited_evidence``; a key of
    the same name anywhere else, or beyond the committed rows, stays."""
    key = {"pex_layout_verified": True}
    fresh = {
        "items": [
            {
                "citation": {**key, "waived": {"waived_rule_counts": dict(key)}},
                "citations": [dict(key), dict(key)],
                "detail": {"cited_evidence": dict(key), "other": dict(key)},
            },
            {"citation": dict(key)},
        ]
    }
    committed = {
        "items": [
            {
                "citation": {"waived": {"waived_rule_counts": {}}},
                "citations": [{}],
                "detail": {"cited_evidence": {}, "other": {}},
            }
        ]
    }

    assert drop_unrecorded_pex_layout_verified(committed, fresh) == {
        "items": [
            {
                "citation": {"waived": {"waived_rule_counts": key}},
                "citations": [{}, key],
                "detail": {"cited_evidence": {}, "other": key},
            },
            {"citation": key},
        ]
    }
    assert fresh["items"][0]["detail"]["cited_evidence"] == key


def test_drop_leaves_a_fleet_report_alone():
    fresh = {"blocks": [{"block": "demo-block"}]}

    assert drop_unrecorded_pex_layout_verified({"blocks": []}, fresh) is fresh


def test_drop_keeps_a_field_the_committed_report_carries():
    fresh = {"items": [{"citation": {"pex_layout_verified": None}}]}
    committed = {"items": [{"citation": {"pex_layout_verified": True}}]}

    assert drop_unrecorded_pex_layout_verified(committed, fresh) == fresh
