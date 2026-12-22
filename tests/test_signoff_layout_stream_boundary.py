"""The boundary of the layout-stream refusal: which citations refuse on a
drifted layout, and which keep their grade (issue #10212).

The refusal used to match the ``(kind, item)`` pair -- ``lvs`` for item 4,
``drc`` for item 3, ``extract`` for item 2 and the ``erc`` part of item 11 --
so a `drc` report cited for item 2, and item 11's ``lvs`` part, stayed ``met``
with the grader's own ``input_verified: false`` inside the approved citation.
It now follows the report kind: every item that accepts a `drc`, `lvs`,
`extract` or `erc` report refuses, a citation the item rejects keeps
``wrong_kind``, and `sim` and `pex` stay disclosure-only.

The cases build on the ``test_signoff_layout_stream_drift`` checkout and add
what this boundary needs: a tracked netlist pair for item 11's ``lvs`` part,
so its layout side can drift while the ``erc`` part's GDS stays current, and
a tracked netlist for the two disclosure-only kinds to name.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools.signoff_artifact import _INPUT_ARTIFACT_FIELDS
from klayout_tools.signoff_envelopes import _ENVELOPE_SHAPES
from klayout_tools.signoff_evidence_pin import (
    LAYOUT_STREAM_KINDS,
    layout_stream_refusal,
)
from klayout_tools.signoff_reference_drift import power_delivery_part_refusal
from test_signoff import (
    LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
    PEX_PASS_ENVELOPE,
    SIM_PASS_ENVELOPE,
    _hash_of_bytes,
)
from test_signoff_input_index_basis import _git
from test_signoff_layout_stream_drift import (
    DRC,
    ERC,
    ERC_OTHER,
    EXTRACT,
    HERE,
    LAYOUT,
    PD_LVS,
    PD_LVS_OTHER,
    _append,
    _checkout,
    _grade,
)
from test_signoff_malformed_coverage import _malformed_coverage

#: The ``lvs`` parts' netlist pairs, each tracked at the digest the report
#: ran against: the layout side is re-hashed into the part's
#: ``input_verified``, the reference into ``reference_drift``.
PD_LAYOUT = f"{HERE}/pd-layout.spice"
PD_LAYOUT_OTHER = f"{HERE}/pd-layout_other.spice"
PD_REFERENCE = f"{HERE}/pd-reference.spice"
PD_LAYOUT_BYTES = b"* the layout netlist the lvs part compared\n"
PD_REFERENCE_BYTES = b"* the reference netlist the lvs part compared against\n"
PD_LAYOUT_DIGEST = _hash_of_bytes(PD_LAYOUT_BYTES)

#: The two kinds whose re-hash stays disclosure-only: a ``sim`` report over a
#: tracked netlist and a ``pex`` report over the ``lvs`` part's layout.
SIM = f"{HERE}/sim.json"
PEX = f"{HERE}/pex.json"
NETLIST = f"{HERE}/design.spice"
NETLIST_BYTES = b"* the netlist the sim report simulated\n"

#: A citation whose kind the item does not accept -- through ``allowed_kinds``
#: or through the opt-in table -- so it is ``wrong_kind`` whatever its layout.
WRONG_KIND_CASES = [
    pytest.param(4, DRC, id="drc-for-item-4"),
    pytest.param(3, EXTRACT, id="extract-for-item-3"),
    pytest.param(2, ERC, id="erc-for-item-2"),
]


def _bound_to(envelope: dict, field: str, path: str, digest: str, role: str) -> dict:
    """``envelope`` as a report that ran on ``path`` at ``digest``, naming it
    through ``field`` the way its verb does (``file``, ``layout``,
    ``netlist``)."""
    return {
        **envelope,
        field: {"path": path, "scope": "repo"},
        "provenance": {
            **envelope["provenance"],
            "input": {"content_hash": digest, "role": role},
        },
    }


def _bound_lvs(envelope: dict | None = None, layout: str = PD_LAYOUT) -> dict:
    """``envelope`` as the ``lvs`` part of an item 11 citation that compared
    ``layout`` against ``PD_REFERENCE``, both at their original digests."""
    base = envelope or LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE
    return {
        **_bound_to(base, "layout", layout, PD_LAYOUT_DIGEST, "netlist"),
        "reference": {"path": PD_REFERENCE, "scope": "repo"},
        "environment": {
            **base["environment"],
            # The bare-hex form `klt lvs` records for the reference.
            "reference_sha256": hashlib.sha256(PD_REFERENCE_BYTES).hexdigest(),
        },
    }


def _repo(tmp_path: Path, *, lvs_envelope: dict | None = None) -> Path:
    """The sibling harness's checkout, with its item 11 ``lvs`` parts rebound
    to tracked netlist pairs, a ``sim`` report over a tracked netlist and a
    ``pex`` report over the ``lvs`` part's layout, all committed."""
    repo = _checkout(tmp_path)
    target = repo / HERE
    for path, payload in (
        (PD_LAYOUT, PD_LAYOUT_BYTES),
        (PD_LAYOUT_OTHER, PD_LAYOUT_BYTES),
        (PD_REFERENCE, PD_REFERENCE_BYTES),
        (NETLIST, NETLIST_BYTES),
    ):
        (repo / path).write_bytes(payload)
    (target / "pd-lvs.json").write_text(json.dumps(_bound_lvs(lvs_envelope)))
    (target / "pd-lvs_other.json").write_text(
        json.dumps(_bound_lvs(layout=PD_LAYOUT_OTHER))
    )
    (target / "sim.json").write_text(
        json.dumps(
            _bound_to(
                SIM_PASS_ENVELOPE,
                "netlist",
                NETLIST,
                _hash_of_bytes(NETLIST_BYTES),
                "netlist",
            )
        )
    )
    (target / "pex.json").write_text(
        json.dumps(
            _bound_to(
                PEX_PASS_ENVELOPE, "layout", PD_LAYOUT, PD_LAYOUT_DIGEST, "layout"
            )
        )
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "lvs parts over tracked netlists")
    return repo


def _lvs_part(item: dict) -> dict:
    return next(part for part in item["citation"]["parts"] if part["kind"] == "lvs")


# --------------------------------------------------------------------------- #
# The kind gate outranks the layout refusal.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("item_id, evidence", WRONG_KIND_CASES)
def test_a_wrong_kind_citation_keeps_wrong_kind_when_its_layout_drifts(
    tmp_path, monkeypatch, item_id, evidence
):
    """The layout refusal never outranks the kind gate (#10212): a citation
    the item rejects is not evidence for it whatever its layout now hashes
    to, so it keeps ``wrong_kind`` -- "cite a different artifact" -- rather
    than name a defect in the artifact that was cited."""
    repo = _repo(tmp_path)
    _append(repo, LAYOUT)

    item = _grade(repo, item_id, evidence, monkeypatch, tmp_path)

    assert (item["status"], item["reason"]) == ("unmet", "wrong_kind")
    assert item["citation"] is None


@pytest.mark.parametrize(
    ("item_id", "report", "edited"),
    [
        pytest.param(5, SIM, NETLIST, id="item-5-sim"),
        pytest.param(2, SIM, NETLIST, id="item-2-sim"),
        pytest.param(7, PEX, PD_LAYOUT, id="item-7-pex"),
        pytest.param(2, PEX, PD_LAYOUT, id="item-2-pex"),
    ],
)
def test_sim_and_pex_stay_met_on_a_changed_input(
    tmp_path, monkeypatch, item_id, report, edited
):
    """``sim`` and ``pex`` stay disclosure-only (#10212): their named input
    was read and differs, and the grade is the one it always was, with the
    grader's own ``input_verified: false`` beside it."""
    repo = _repo(tmp_path)
    _append(repo, edited)

    item = _grade(repo, item_id, report, monkeypatch, tmp_path)

    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["input_verified"] is False


# --------------------------------------------------------------------------- #
# Item 11's ``lvs`` part.
# --------------------------------------------------------------------------- #


def test_item_11_lvs_part_on_its_current_layout_is_met_and_verified(
    tmp_path, monkeypatch
):
    repo = _repo(tmp_path)

    item = _grade(repo, 11, [ERC, PD_LVS], monkeypatch, tmp_path)

    assert (item["status"], item["reason"]) == ("met", None)
    assert _lvs_part(item)["input_verified"] is True
    assert _lvs_part(item)["reference_drift"]["state"] == "current"


def test_item_11_refuses_an_lvs_part_whose_layout_drifted(tmp_path, monkeypatch):
    """The ``erc`` part's layout is current and the ``lvs`` part compared a
    netlist that has since changed (#10212): the same bare refusal as any
    other single-citation layout drift, so no ``detail``."""
    repo = _repo(tmp_path)
    _append(repo, PD_LAYOUT)

    item = _grade(repo, 11, [ERC, PD_LVS], monkeypatch, tmp_path)

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["citation"] is None
    assert "detail" not in item


def test_item_11_missing_lvs_layout_keeps_its_grade(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    (repo / PD_LAYOUT).unlink()

    item = _grade(repo, 11, [ERC, PD_LVS], monkeypatch, tmp_path)

    assert (item["status"], item["reason"]) == ("met", None)
    assert _lvs_part(item)["input_verified"] is None


def test_later_group_of_a_grouped_item_11_names_the_group_with_the_drifted_lvs_layout(
    tmp_path, monkeypatch
):
    """Each group is judged on its own: the group whose ``lvs`` part drifted
    fails, and is named, while the current group keeps its credit."""
    repo = _repo(tmp_path)
    _append(repo, PD_LAYOUT_OTHER)

    item = _grade(
        repo, 11, [[ERC, PD_LVS], [ERC_OTHER, PD_LVS_OTHER]], monkeypatch, tmp_path
    )

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["citation"] is None
    assert item["detail"] == {"failed_citations": [str(repo / ERC_OTHER)]}
    assert [g["status"] for g in item["citations_graded"]] == ["met", "unmet"]
    assert (item["members_covered"], item["members_total"]) == (1, 2)
    failed = next(
        part for part in item["citations"][1]["parts"] if part["kind"] == "lvs"
    )
    assert failed["input_verified"] is False


# --------------------------------------------------------------------------- #
# Item 11's precedence: malformed coverage, then reference drift, then layout
# drift.
# --------------------------------------------------------------------------- #


def test_item_11_reference_drift_outranks_the_lvs_layout_drift(tmp_path, monkeypatch):
    """Both netlists of the ``lvs`` part drift. The precedence item 4 already
    holds is kept: the reference check refuses first and keeps its own
    explanation, since the compare proved an equivalence to a netlist that
    is no longer there."""
    repo = _repo(tmp_path)
    _append(repo, PD_LAYOUT)
    _append(repo, PD_REFERENCE)

    item = _grade(repo, 11, [ERC, PD_LVS], monkeypatch, tmp_path)

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["citation"] is None
    assert item["detail"]["reference_drift"]["state"] == "stale"
    assert item["detail"]["reference_drift"]["reference"] == PD_REFERENCE


def test_item_11_malformed_coverage_outranks_the_lvs_layout_drift(
    tmp_path, monkeypatch
):
    repo = _repo(
        tmp_path,
        lvs_envelope={
            **LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
            "coverage": _malformed_coverage(),
        },
    )
    _append(repo, PD_LAYOUT)

    item = _grade(repo, 11, [ERC, PD_LVS], monkeypatch, tmp_path)

    assert (item["status"], item["reason"]) == ("unmet", "malformed_coverage")
    assert item["citation"] is None
    assert item["detail"]["coverage_error"] == "checked: work must be an array"


def test_part_refusal_orders_reference_drift_before_either_layout_drift():
    """The same order, stated over the resolved parts alone."""

    def lvs(state, verified):
        return {
            "kind": "lvs",
            "envelope": {},
            "input_verified": verified,
            "reference_drift": {
                "state": state,
                "reference": "golden.spice",
                "cited_reference_sha256": "aa",
                "current_reference_sha256": "bb" if state == "stale" else "aa",
            },
        }

    def erc(verified):
        return {"kind": "erc", "envelope": {}, "input_verified": verified}

    bare = ("stale_evidence", {})
    # A current reference leaves the drifted layout to refuse on its own.
    assert power_delivery_part_refusal({"lvs": lvs("current", False)}, dict) == bare
    assert (
        power_delivery_part_refusal({"lvs": lvs("unverifiable", False)}, dict) == bare
    )
    # A drifted reference outranks it and keeps its own explanation.
    reason, detail = power_delivery_part_refusal({"lvs": lvs("stale", False)}, dict)
    assert reason == "stale_evidence"
    assert detail["reference_drift"]["state"] == "stale"
    # With the ``lvs`` part current the verdict is the ``erc`` part's alone.
    assert (
        power_delivery_part_refusal(
            {"lvs": lvs("current", True), "erc": erc(False)}, dict
        )
        == bare
    )
    assert (
        power_delivery_part_refusal(
            {"lvs": lvs("current", None), "erc": erc(None)}, dict
        )
        is None
    )


# --------------------------------------------------------------------------- #
# The predicate itself.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("kind", sorted(LAYOUT_STREAM_KINDS))
def test_layout_stream_refusal_refuses_a_drifted_layout_of_each_of_its_kinds(kind):
    assert layout_stream_refusal({"kind": kind, "input_verified": False}) == (
        "stale_evidence"
    )


@pytest.mark.parametrize("verified", [True, None], ids=["true", "null"])
def test_layout_stream_refusal_needs_an_explicit_false(verified):
    for kind in sorted(LAYOUT_STREAM_KINDS):
        resolution = {"kind": kind, "input_verified": verified}

        assert layout_stream_refusal(resolution) is None, kind


def test_layout_stream_refusal_leaves_a_kind_the_item_rejects():
    """``accepted`` is the item's kind gate, so the refusal and the gate can
    never disagree about which citations refuse."""
    for kind in sorted(LAYOUT_STREAM_KINDS):
        resolution = {"kind": kind, "input_verified": False}

        assert layout_stream_refusal(resolution, accepted=False) is None, kind


def test_layout_stream_refusal_leaves_every_other_kind_to_disclosure():
    """The boundary, stated over every kind ``_classify`` can return: exactly
    the four layout-stream kinds refuse."""
    refusing = {"drc", "lvs", "extract", "erc"}
    assert LAYOUT_STREAM_KINDS == refusing
    for kind in sorted(_ENVELOPE_SHAPES):
        resolution = {"kind": kind, "input_verified": False}

        assert layout_stream_refusal(resolution) == (
            "stale_evidence" if kind in refusing else None
        ), kind


def test_every_refusing_kind_names_an_input_artifact_the_grader_rehashes():
    """Drift guard: a kind that names no re-hashed input can never reach
    ``input_verified: false``, so listing it as refusing would be a refusal
    that never fires."""
    assert LAYOUT_STREAM_KINDS <= set(_INPUT_ARTIFACT_FIELDS)
