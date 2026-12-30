"""A comment-only edit to a `klt erc` supply spec does not stale the evidence
that cites it (issue #12244).

`klt erc` records ``provenance.spec.canonical_content_hash`` beside the raw
``content_hash``, and `klt signoff` item 11 accepts a match on either. The
item-11 cases run a real ERC and then edit the spec on disk. Lives beside
``tests/test_signoff.py`` (at its size-ratchet ceiling) and reuses its
envelope fixtures and the layout of ``tests/test_erc_tie_anchor.py``.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os

import pytest

import klayout_tools.erc
from klayout_tools.coverage import work_id
from klayout_tools.erc import (
    ErcError,
    rerun_erc_report,
    run_erc,
    validate_erc_spec,
)
from klayout_tools.erc_antenna_gate import GATE_KEY
from klayout_tools.erc_disclosure import FLOATING_GATE_ALLOWED_KEY
from klayout_tools.erc_spec import _SPEC_KEYS
from klayout_tools.erc_spec_digest import canonical_spec_hash
from klayout_tools.erc_supply_domain import RAIL_BINDING_KEY
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_power_delivery import _erc_supply_spec
from test_erc_tie_anchor import _layout, _spec
from test_signoff import (
    LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
    _item_11,
    _manifest,
)

NOTE = "_comment"
CANONICAL = "canonical_content_hash"


def _supply_spec() -> dict:
    """A supply spec a real run grades ``met``."""
    spec = _spec(label_layer=True)
    spec["ties"][0]["net"] = "VPWR"
    spec["nets"] = [
        {"name": "VPWR", "kind": "supply"},
        {"name": "VGND", "kind": "supply"},
    ]
    spec["common_native_substrate"] = True
    spec["ties_disclosure"] = {
        "reason": "no p-tap drawn",
        "undeclared_classes": ["p_substrate"],
    }
    return spec


def _annotated(spec: dict, note: object) -> dict:
    """``spec`` with ``note`` as ``_comment`` at the top level and in every
    nested object."""
    out = copy.deepcopy(spec)
    nested = [
        *out["stackup"],
        *out["vias"],
        *out["nets"],
        *out["ties"],
        out["ties_disclosure"],
    ]
    for obj in (out, *nested):
        obj[NOTE] = note
    return out


def _run(tmp_path, spec: dict) -> tuple[list[str], dict]:
    """Run ERC on ``spec``; return the item-11 citation and the report."""
    gds = tmp_path / "block.gds"
    _layout(labels=[("VPWR", 12, 5), ("VGND", 12, 21)]).write(str(gds))
    spec_path = tmp_path / "supply.json"
    spec_path.write_text(json.dumps(spec))
    report = run_erc(str(gds), str(spec_path))
    erc = tmp_path / "erc.json"
    erc.write_text(json.dumps(report))
    lvs = tmp_path / "lvs.json"
    lvs.write_text(json.dumps(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE))
    return [str(erc), str(lvs)], report


def _grade(parts: list[str]) -> dict:
    result = build_tier_report(_manifest(kind="analog", evidence={"11": parts}))
    item = _item_11(result)
    return {key: item.get(key) for key in ("status", "reason", "detail", "citation")}


def _file_hash(tmp_path) -> str:
    digest = hashlib.sha256((tmp_path / "supply.json").read_bytes()).hexdigest()
    return f"sha256:{digest}"


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param(None, "added later", id="added"),
        pytest.param("moved to docs/a.md", ["moved to docs/b.md"], id="edited"),
        pytest.param({"nets": ["opaque"]}, None, id="removed"),
    ],
)
def test_item_11_is_unchanged_by_a_comment_only_edit(tmp_path, before, after):
    spec = _supply_spec()
    ran = spec if before is None else _annotated(spec, before)
    parts, report = _run(tmp_path, ran)
    graded = _grade(parts)
    assert graded["status"] == "met"

    edited = spec if after is None else _annotated(spec, after)
    (tmp_path / "supply.json").write_text(json.dumps(edited))

    assert _grade(parts) == graded
    # The raw-byte hash keeps its meaning, so the edit did move it.
    assert report["provenance"]["spec"]["content_hash"] != _file_hash(tmp_path)


def test_the_recorded_raw_hash_is_the_sha256_of_the_spec_bytes(tmp_path):
    _, report = _run(tmp_path, _supply_spec())

    assert report["provenance"]["spec"] == {
        "content_hash": _file_hash(tmp_path),
        CANONICAL: canonical_spec_hash(_supply_spec()),
    }


def test_item_11_is_unchanged_by_reformatting_and_key_order(tmp_path):
    spec = _supply_spec()
    parts, _ = _run(tmp_path, spec)
    graded = _grade(parts)

    (tmp_path / "supply.json").write_text(json.dumps(spec, sort_keys=True, indent=4))

    assert _grade(parts) == graded


def test_reformatting_that_changes_the_erc_tie_identity_is_stale(tmp_path):
    spec = _supply_spec()
    name = {"terminal": "bulk", "group": "analog"}
    spec["ties"][0]["name"] = name
    parts, original = _run(tmp_path, spec)
    original_id = work_id("erc.missing_tie", str(name))
    assert original_id in original["erc_coverage"]["checked"]
    assert _grade(parts)["status"] == "met"
    path = tmp_path / "supply.json"
    path.write_text(json.dumps(_annotated(spec, "still the same tie")))
    assert _grade(parts)["status"] == "met"

    path.write_text(json.dumps(spec, sort_keys=True))
    assert _grade(parts)["reason"] == "stale_evidence"
    fresh = run_erc(str(tmp_path / "block.gds"), str(path))
    assert original_id not in fresh["erc_coverage"]["checked"]
    assert (
        work_id("erc.missing_tie", str(dict(sorted(name.items()))))
        in fresh["erc_coverage"]["checked"]
    )
    (tmp_path / "erc.json").write_text(json.dumps(fresh))
    assert _grade(parts)["status"] == "met"


@pytest.mark.parametrize(
    "edit",
    [
        lambda s: s["nets"][1].update(kind="signal"),
        lambda s: s["nets"].reverse(),
        lambda s: s["ties"].append({**s["ties"][0], "name": "more"}),
        lambda s: s["ties"][0].update(tap_layer="32/0"),
        lambda s: s["stackup"][1].update(layer="36/0"),
        lambda s: s["ties_disclosure"].update(reason="a different reason"),
        lambda s: s.update(common_native_substrate=False),
        lambda s: s["nets"][0].update(commment="not the annotation key"),
    ],
    ids=[
        "net-kind",
        "array-order",
        "tie-added",
        "tie-changed",
        "stackup-layer",
        "disclosure-reason",
        "scalar",
        "other-key",
    ],
)
def test_item_11_is_stale_after_a_semantic_edit(tmp_path, edit):
    spec = _supply_spec()
    parts, _ = _run(tmp_path, spec)
    assert _grade(parts)["status"] == "met"

    edit(spec)
    (tmp_path / "supply.json").write_text(json.dumps(_annotated(spec, "edited")))

    graded = _grade(parts)
    assert (graded["status"], graded["reason"]) == ("unmet", "stale_evidence")


@pytest.mark.parametrize("number", ["1e400", "-1e400", "NaN", "Infinity"])
def test_a_non_finite_number_in_an_annotation_stays_opaque(tmp_path, number):
    spec = _supply_spec()
    parts, _ = _run(tmp_path, spec)
    graded = _grade(parts)
    assert graded["status"] == "met"

    text = json.dumps(_annotated(spec, "N")).replace('"N"', f'{{"units": {number}}}')
    (tmp_path / "supply.json").write_text(text)

    assert validate_erc_spec(str(tmp_path / "supply.json"))["status"] == "valid"
    assert _grade(parts) == graded


def test_a_non_finite_annotation_present_during_the_run_grades_met(tmp_path):
    spec = _annotated(_supply_spec(), {"units": float("inf")})
    parts, _ = _run(tmp_path, spec)

    assert _grade(parts)["status"] == "met"


def test_a_non_finite_number_outside_an_annotation_is_still_rejected(tmp_path):
    spec = _supply_spec()
    parts, _ = _run(tmp_path, spec)
    spec["nets"][0]["units"] = float("inf")
    (tmp_path / "supply.json").write_text(json.dumps(spec))

    assert _grade(parts)["reason"] == "supply_spec_incomplete"


def _without_supplies() -> dict:
    spec = _supply_spec()
    for net in spec["nets"]:
        net["kind"] = "signal"
    return spec


def test_both_hashes_pin_the_spec_erc_graded_not_a_later_save(tmp_path, monkeypatch):
    """A semantic edit saved while ERC is analysing the layout."""
    load_layout = klayout_tools.erc.load_layout

    def save_then_load(*args):
        (tmp_path / "supply.json").write_text(json.dumps(_without_supplies()))
        return load_layout(*args)

    monkeypatch.setattr(klayout_tools.erc, "load_layout", save_then_load)

    parts, report = _run(tmp_path, _supply_spec())

    graded_bytes = json.dumps(_supply_spec()).encode()
    assert report["provenance"]["spec"] == {
        "content_hash": f"sha256:{hashlib.sha256(graded_bytes).hexdigest()}",
        CANONICAL: canonical_spec_hash(_supply_spec()),
    }
    assert _grade(parts)["reason"] == "stale_evidence"


@pytest.mark.parametrize(
    ("first", "replacement", "reason"),
    [
        (_supply_spec, _without_supplies, None),
        (_without_supplies, _supply_spec, "stale_evidence"),
    ],
    ids=["cited-then-edited", "edited-then-restored"],
)
def test_signoff_verifies_the_revision_it_parsed(
    tmp_path, monkeypatch, first, replacement, reason
):
    """The spec is replaced between signoff parsing it and checking its hash:
    the hash must still describe the parsed revision."""
    _, report = _run(tmp_path, _supply_spec())
    spec_path = tmp_path / "supply.json"
    spec_path.write_text(json.dumps(first()))
    pending = tmp_path / "next.json"
    pending.write_text(json.dumps(replacement()))
    loads = json.loads

    def loads_then_replace(*args, **kwargs):
        document = loads(*args, **kwargs)
        if pending.exists():
            os.replace(pending, spec_path)
        return document

    monkeypatch.setattr(json, "loads", loads_then_replace)

    facts, actual = _erc_supply_spec({"envelope": report, "spec": {}})

    assert not pending.exists()
    assert actual == reason
    assert facts is None or facts["supply_nets"] == ["VPWR", "VGND"]


@pytest.mark.parametrize(
    ("drop", "comment_edit", "reason"),
    [
        ([CANONICAL], False, None),
        ([CANONICAL], True, "stale_evidence"),
        ([CANONICAL, "content_hash"], False, "unverifiable_provenance"),
        (["content_hash"], False, "unverifiable_provenance"),
    ],
    ids=["old-identical", "old-comment-edit", "no-hash", "canonical-only"],
)
def test_item_11_without_the_new_hashes_behaves_as_before(
    tmp_path, drop, comment_edit, reason
):
    spec = _supply_spec()
    parts, report = _run(tmp_path, spec)
    for key in drop:
        del report["provenance"]["spec"][key]
    (tmp_path / "erc.json").write_text(json.dumps(report))
    if comment_edit:
        (tmp_path / "supply.json").write_text(json.dumps(_annotated(spec, "x")))

    assert _grade(parts)["reason"] == reason


@pytest.mark.parametrize("cited_exists", [True, False])
def test_only_a_semantically_equal_candidate_satisfies_the_citation(
    tmp_path, monkeypatch, cited_exists
):
    """The envelope names a bare filename. A different spec beside it is
    tried first and never satisfies the citation; the cited one, comment-edited
    and found from the process cwd, does."""
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    parts, report = _run(evidence, _supply_spec())
    report["spec"] = "supply.json"
    (evidence / "erc.json").write_text(json.dumps(report))
    neighbour = _supply_spec()
    neighbour["nets"].append({"name": "VDD2", "kind": "supply"})
    (evidence / "supply.json").write_text(json.dumps(neighbour))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    if cited_exists:
        cited = _annotated(_supply_spec(), "edited")
        (cwd / "supply.json").write_text(json.dumps(cited))
    monkeypatch.chdir(cwd)

    expected = None if cited_exists else "stale_evidence"
    assert _grade(parts)["reason"] == expected


@pytest.mark.parametrize(
    ("recorded", "status"), [(False, "match"), (True, "match"), ("bad", "drifted")]
)
def test_rerun_tolerates_a_report_written_before_the_new_hash(
    tmp_path, recorded, status
):
    # `--rerun` resolves the recorded layout against the report's repo root.
    (tmp_path / ".git").mkdir()
    _, report = _run(tmp_path, _supply_spec())
    if recorded is False:
        del report["provenance"]["spec"][CANONICAL]
    elif recorded == "bad":
        report["provenance"]["spec"][CANONICAL] = "sha256:" + "0" * 64
    path = tmp_path / "erc.json"
    path.write_text(json.dumps(report))

    result = rerun_erc_report(str(path))

    assert result["status"] == status, result["drift"]


def _every_object_spec() -> dict:
    """A valid spec using every top-level key and every nested spec object."""
    box = [0, 0, 1, 1]
    return {
        "stackup": [
            {"name": "poly", "layer": "30/0", "role": "gate"},
            {"name": "metal1", "layer": "34/0"},
        ],
        "vias": [{"name": "licon1", "layer": "33/0", "between": ["poly", "metal1"]}],
        "nets": [
            {
                "name": "VPWR",
                "kind": "supply",
                "expected_conductor_boxes": {"metal1": [box]},
            }
        ],
        "ties": [
            {
                "well_layer": "21/0",
                "tap_layer": "22/0",
                "connect_to": "metal1",
                "net": "VPWR",
                "anchor": {"role": "metal1", "box": box},
            }
        ],
        "ties_disclosure": {"reason": "none"},
        "common_native_substrate": False,
        "devices": [{"body_layer": "1/0", "on": "metal1"}],
        "antenna_limits": [{"layer": "metal1", "max_ratio": 1, "source": "s"}],
        "keepouts": [{"box": box, "roles": ["poly"], "below": "metal1"}],
        "gate_antenna": {},
        "floating_gate_allowed": [{"box": box, "reason": "r"}],
        "rail_bindings": {"vdd_3v3": "VPWR"},
    }


def _comment_every_object(value: object) -> None:
    """Add ``_comment`` to every object of ``_every_object_spec``, leaving the
    role-keyed ``expected_conductor_boxes`` map alone."""
    if isinstance(value, list):
        for item in value:
            _comment_every_object(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key != "expected_conductor_boxes":
                _comment_every_object(item)
        value[NOTE] = {"any": ["json", None]}


def test_every_accepted_annotation_position_is_left_out(tmp_path):
    spec = _every_object_spec()
    # A new top-level key must join the fixture, and `erc_spec_digest` with it.
    assert set(spec) == {
        *_SPEC_KEYS,
        FLOATING_GATE_ALLOWED_KEY,
        RAIL_BINDING_KEY,
        GATE_KEY,
    }
    annotated = copy.deepcopy(spec)
    _comment_every_object(annotated)
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(annotated))
    plain = tmp_path / "plain.json"
    plain.write_text(json.dumps(spec))

    # `klt erc` accepts each one, and reads nothing out of it.
    counts = validate_erc_spec(str(plain))["counts"]
    assert validate_erc_spec(str(path))["counts"] == counts
    assert canonical_spec_hash(annotated) == canonical_spec_hash(spec)


def test_a_stackup_role_named_like_the_annotation_stays_data():
    """``expected_conductor_boxes`` is keyed by role name, so ``_comment``
    there is a declaration, not documentation."""
    spec = _every_object_spec()
    spec["stackup"][1]["name"] = NOTE
    boxes = spec["nets"][0]["expected_conductor_boxes"] = {
        "poly": [[0, 0, 1, 1]],
        NOTE: [[0, 0, 1, 1]],
    }
    before = canonical_spec_hash(spec)
    assert canonical_spec_hash(json.loads(json.dumps(spec, sort_keys=True))) == before

    boxes[NOTE] = [[0, 0, 2, 2]]

    assert canonical_spec_hash(spec) != before


def test_a_comment_in_rail_bindings_is_not_a_binding(tmp_path):
    spec = _every_object_spec()
    spec["rail_bindings"] = {NOTE: "no rail named"}
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec))

    with pytest.raises(ErcError, match="must name at least one of"):
        validate_erc_spec(str(path))


def test_a_document_too_deep_to_walk_has_no_canonical_hash():
    deep: list = []
    for _ in range(100_000):
        deep = [deep]

    assert canonical_spec_hash({"nets": deep}) is None
