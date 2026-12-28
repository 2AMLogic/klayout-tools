"""`klt signoff` grading the documented workflow of issue #11569 end to end:
the real ``klt place-and-route --from-def --gds`` response, cited in a
manifest beside ERC and gate-level LVS reports that hashed the same GDS.

The responses are produced by the public CLI on the synthetic routed block of
``tests/helpers/routed_def_pdn_fixtures.py``; the grading boundary alone, on
hand-built responses, is ``tests/test_signoff_routed_def_pdn.py``.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from helpers.routed_def_pdn_fixtures import (
    _CELL,
    _NO_TAP_PLACEMENTS,
    _PLACEMENTS,
    _TAP,
    _build_env,
    _committed_gds,
    _def_text,
    _report,
)
from klayout_tools.signoff import build_tier_report
from test_signoff import (
    ERC_CLEAN_ENVELOPE,
    ERC_SUPPLY_SPEC,
    LVS_MATCH_POWER_MATCH_ENVELOPE,
    POWER_CONNECTIVITY_UNCHECKED,
    _erc_evidence,
    _item_11,
    _manifest,
    _write,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


_PDN_SPEC = {
    **ERC_SUPPLY_SPEC,
    "stackup": [
        *ERC_SUPPLY_SPEC["stackup"],
        {"name": "M1", "layer": "20/0"},
        {"name": "M2", "layer": "21/0"},
    ],
}


def _grade(
    tmp_path: Path, report: dict, gds_hash: str, spec: dict = _PDN_SPEC, **lvs_overrides
):
    """Grade a manifest citing the CLI's response beside an ERC and a
    gate-level LVS report that both hashed ``gds_hash``."""
    erc = _erc_evidence(
        tmp_path,
        {
            **ERC_CLEAN_ENVELOPE,
            "provenance": {
                **ERC_CLEAN_ENVELOPE["provenance"],
                "input": {"content_hash": gds_hash},
            },
        },
        spec,
        prefix="e-erc",
    )
    lvs = _write(
        tmp_path,
        "e-lvs.json",
        {
            **LVS_MATCH_POWER_MATCH_ENVELOPE,
            **lvs_overrides,
            "provenance": {
                **LVS_MATCH_POWER_MATCH_ENVELOPE["provenance"],
                "input": {"content_hash": gds_hash},
            },
        },
    )
    pdn = _write(tmp_path, "pdn-from-def.json", report)
    return build_tier_report(
        _manifest(kind="digital", evidence={"11": [erc, lvs, pdn]})
    )


def _sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# --------------------------------------------------------------------------- #
# The consumer: `klt signoff` grading the documented workflow
# --------------------------------------------------------------------------- #


def test_item_11_met_for_an_existing_gds_through_the_documented_workflow(
    tmp_path, monkeypatch, capsys
):
    """The acceptance case: an existing GDS that supply ERC and gate-level
    LVS both ran on, its PDN facts collected from the routed DEF by the
    documented entry point, grades item 11 `met` -- with no OpenROAD process
    and the original DEF and GDS bytes untouched."""
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)
    before = (_sha256(def_path), _sha256(gds_path))

    report = _report(capsys, request_path, def_path, "--gds", gds_path)
    result = _grade(tmp_path, report, report["from_def"]["gds"]["content_hash"])

    item = _item_11(result)
    assert item["status"] == "met"
    assert item["reason"] is None
    power_delivery = item["citation"]["power_delivery"]
    assert power_delivery["pdn"] is True
    assert power_delivery["strap_layers"] == ["M2"]
    assert power_delivery["tapcell_master"] == _TAP
    assert power_delivery["routed_def"] == {
        "def_path": def_path,
        "def_content_hash": f"sha256:{before[0]}",
        "gds_path": gds_path,
        "gds_content_hash": f"sha256:{before[1]}",
    }
    # No reroute: the caller's artifacts are exactly the bytes they were.
    assert (_sha256(def_path), _sha256(gds_path)) == before


def test_item_11_unmet_for_an_unrelated_def_gds_pairing(tmp_path, monkeypatch, capsys):
    request_path, def_path, _ = _build_env(tmp_path, monkeypatch)
    other = tmp_path / "artifacts" / "other.gds"
    _committed_gds(other, placements=_PLACEMENTS[:1] + _PLACEMENTS[3:])

    report = _report(capsys, request_path, def_path, "--gds", str(other))
    item = _item_11(_grade(tmp_path, report, report["from_def"]["gds"]["content_hash"]))

    assert item["status"] == "unmet"
    assert item["reason"] == "def_gds_mismatch"
    assert item["detail"]["routed_def"]["def_only"] == [
        f"{_TAP} r0 (0, 0)",
        f"{_CELL} m0 (1040, 3200)",
    ]


def test_item_11_unmet_when_the_cited_erc_ran_on_another_gds(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)

    report = _report(capsys, request_path, def_path, "--gds", gds_path)
    item = _item_11(_grade(tmp_path, report, "sha256:someOtherLayout"))

    assert item["reason"] == "def_gds_mismatch"
    assert item["detail"]["routed_def"]["problem"] == "gds_is_not_the_cited_layout"


def test_item_11_stale_when_the_routed_def_changes_after_collection(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)
    report = _report(capsys, request_path, def_path, "--gds", gds_path)
    gds_hash = report["from_def"]["gds"]["content_hash"]
    assert _item_11(_grade(tmp_path, report, gds_hash))["status"] == "met"

    Path(def_path).write_text(_def_text(taps=False), encoding="utf-8")
    item = _item_11(_grade(tmp_path, report, gds_hash))

    assert item["status"] == "unmet"
    assert item["reason"] == "stale_evidence"


def test_item_11_unverified_without_a_compared_gds(tmp_path, monkeypatch, capsys):
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)

    report = _report(capsys, request_path, def_path)
    item = _item_11(_grade(tmp_path, report, f"sha256:{_sha256(gds_path)}"))

    assert item["reason"] == "def_gds_unverified"


@pytest.mark.parametrize(
    ("def_text", "placements", "spec", "reason"),
    [
        (_def_text(rails_only=True), _PLACEMENTS, _PDN_SPEC, "no_pdn"),
        (_def_text(taps=False), _NO_TAP_PLACEMENTS, _PDN_SPEC, "no_tapcell_master"),
        (_def_text(), _PLACEMENTS, ERC_SUPPLY_SPEC, "supply_spec_incomplete"),
    ],
    ids=["no-grid", "no-taps", "strap-outside-stackup"],
)
def test_item_11_keeps_its_pdn_reasons_on_measured_absences(
    tmp_path, monkeypatch, capsys, def_text, placements, spec, reason
):
    """A DEF without a grid, without the library's taps, or strapped on a
    layer the cited ERC spec's stackup never named, is refused by the
    branch's own reasons -- read from measured counts, not a configured echo."""
    request_path, def_path, gds_path = _build_env(
        tmp_path, monkeypatch, def_text=def_text, placements=placements
    )
    report = _report(capsys, request_path, def_path, "--gds", gds_path)

    item = _item_11(
        _grade(tmp_path, report, report["from_def"]["gds"]["content_hash"], spec)
    )

    assert item["status"] == "unmet"
    assert item["reason"] == reason


def test_item_11_met_for_a_tapless_library_through_the_entry_point(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path, gds_path = _build_env(
        tmp_path,
        monkeypatch,
        def_text=_def_text(taps=False),
        placements=_NO_TAP_PLACEMENTS,
        library={"tapcell": None},
    )
    report = _report(capsys, request_path, def_path, "--gds", gds_path)

    item = _item_11(_grade(tmp_path, report, report["from_def"]["gds"]["content_hash"]))

    assert item["status"] == "met"
    assert item["citation"]["power_delivery"]["tapless"] is True


def test_item_11_unproven_when_the_lvs_power_connectivity_is_unchecked(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path, gds_path = _build_env(tmp_path, monkeypatch)
    report = _report(capsys, request_path, def_path, "--gds", gds_path)

    item = _item_11(
        _grade(
            tmp_path,
            report,
            report["from_def"]["gds"]["content_hash"],
            power_connectivity=POWER_CONNECTIVITY_UNCHECKED,
        )
    )

    assert item["status"] == "unmet"
    assert item["reason"] == "lvs_supply_unproven"
