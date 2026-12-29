"""T1 item 11 on PDN evidence measured from a committed routed DEF (issue
#11569), at the grading boundary: a ``klt place-and-route --from-def --gds``
response cited beside the ERC and LVS reports that ran on the GDS it names.

The producer side (the ``--from-def --gds`` entry point, the DEF↔GDS
correspondence on real files, and the end-to-end ``met`` through the public
CLI and a manifest) is ``tests/test_place_and_route_from_def_pdn.py``; this
module builds the response by hand, as ``klt signoff`` reads it, so every
refusal is reached without KLayout or a PDK install.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import build_signoff, build_tier_report
from test_signoff import (
    ERC_CLEAN_ENVELOPE,
    ERC_SUPPLY_SPEC,
    LVS_MATCH_POWER_MATCH_ENVELOPE,
    LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
    POWER_CONNECTIVITY_UNCHECKED,
    _erc_evidence,
    _hash_of,
    _item_11,
    _manifest,
    _power_delivery_evidence,
    _write,
)

#: The layout hash the ERC/LVS fixtures pin -- the GDS both reports ran on.
LAYOUT_HASH = "sha256:" + "a" * 64


#: A ``klt place-and-route --from-def --gds`` response as the CLI writes it
#: (``place_and_route_merge_only``/``place_and_route_def_evidence``), trimmed
#: to the fields ``klt signoff`` reads. The DEF it names is not on disk: the
#: drift re-hash then has nothing to compare and keeps the grade, as an
#: unverifiable layout does for a ``drc`` citation.
def _spec_hash(spec: dict) -> str:
    """The digest :func:`_erc_part` records for ``spec``."""
    return "sha256:" + hashlib.sha256(json.dumps(spec).encode()).hexdigest()


FROM_DEF_ENVELOPE = {
    "schema_version": 1,
    "status": "ok",
    "hdl_toplevel": "gcd",
    "stage_reached": "merge",
    "def_path": "/abs/path/gcd.def",
    "gds_path": "/abs/path/gcd_from_def.gds",
    "gds_dbu_um": 0.001,
    "layer_map": {"path": None, "resolution": "none"},
    "power": {
        "evidence": "def",
        "pdn": True,
        "power_net": "VPWR",
        "ground_net": "VGND",
        "tapcell_master": "sky130_fd_sc_hd__tapvpwrvgnd_1",
        "tapless": False,
        "endcap_master": None,
        "straps": [{"layer": "met1"}, {"layer": "met4"}],
        "placed": {
            "status": "complete",
            "evidence": "def",
            "tapcells": 18,
            "special_nets": [
                {"name": "VPWR", "stripe_segments": 2, "vias": 4},
                {"name": "VGND", "stripe_segments": 2, "vias": 4},
            ],
        },
    },
    "from_def": {
        "def_path": "/abs/path/gcd.def",
        "def_content_hash": "sha256:" + "d" * 64,
        "gds": {
            "path": "/abs/path/gcd.gds",
            "content_hash": LAYOUT_HASH,
            "top_cell": "gcd",
            "matches_def": True,
            "verified_grid_nets": ["VPWR", "VGND"],
            "erc_spec_content_hash": _spec_hash(ERC_SUPPLY_SPEC),
            "supply_bound_nets": ["VPWR", "VGND"],
            "strap_gds_layers": [
                {"layer": "met1", "gds_layer": "68/20"},
                {"layer": "met4", "gds_layer": "71/20"},
            ],
            "def_instances": 42,
            "gds_instances": 42,
            "def_only": [],
            "gds_only": [],
        },
    },
}


def _gds(**overrides) -> dict:
    return {**FROM_DEF_ENVELOPE["from_def"]["gds"], **overrides}


def _pdn_part(
    tmp_path, envelope: dict | None = None, name: str = "pdn-from-def"
) -> str:
    return _write(tmp_path, f"{name}.json", envelope or FROM_DEF_ENVELOPE)


def _lvs_part(
    tmp_path, layout_hash: str | None = LAYOUT_HASH, *, prefix: str = "pd", **overrides
) -> str:
    provenance = {**LVS_MATCH_POWER_MATCH_ENVELOPE["provenance"]}
    if layout_hash is None:
        provenance.pop("input")
    else:
        provenance["input"] = {"content_hash": layout_hash}
    return _write(
        tmp_path,
        f"{prefix}-lvs.json",
        {
            **LVS_MATCH_POWER_MATCH_ENVELOPE,
            "top": "gcd",
            **overrides,
            "provenance": provenance,
        },
    )


def _erc_part(
    tmp_path,
    layout_hash: str | None = LAYOUT_HASH,
    spec=ERC_SUPPLY_SPEC,
    *,
    prefix: str = "pd",
    top: str = "gcd",
):
    provenance = {**ERC_CLEAN_ENVELOPE["provenance"]}
    if layout_hash is None:
        provenance.pop("input")
    else:
        provenance["input"] = {"content_hash": layout_hash}
    return _erc_evidence(
        tmp_path,
        {**ERC_CLEAN_ENVELOPE, "top": top, "provenance": provenance},
        spec,
        prefix=f"{prefix}-erc",
    )


def _grade(
    tmp_path,
    *,
    pdn=None,
    erc_layout_hash=LAYOUT_HASH,
    lvs_layout_hash=LAYOUT_HASH,
    lvs=None,
    spec=ERC_SUPPLY_SPEC,
):
    # A default binding follows whichever spec this grade cites.
    pdn = deepcopy(pdn or FROM_DEF_ENVELOPE)
    block = pdn.get("from_def")
    gds = block.get("gds") if isinstance(block, dict) else None
    if isinstance(gds, dict):
        if gds.get("erc_spec_content_hash") == _spec_hash(ERC_SUPPLY_SPEC):
            gds["erc_spec_content_hash"] = _spec_hash(spec)
    evidence = [
        _erc_part(tmp_path, erc_layout_hash, spec),
        lvs if lvs is not None else _lvs_part(tmp_path, lvs_layout_hash),
        _pdn_part(tmp_path, pdn),
    ]
    return build_tier_report(_manifest(kind="digital", evidence={"11": evidence}))


def test_item_11_met_from_a_routed_def_pdn_citation(tmp_path):
    """The acceptance shape: an existing GDS that supply ERC and gate-level
    LVS both hashed, with its PDN facts measured from the routed DEF shown to
    describe it -- graded `met` with no `klt`-driven P&R run cited.

    The DEF this hand-built response names is not on disk, so this is also
    the control for an *unverifiable* DEF: with nothing to re-hash the drift
    check keeps the grade, exactly as a missing layout does for a `drc`
    citation (only a DEF that *was* read and differs is stale)."""
    item = _item_11(_grade(tmp_path))

    assert item["status"] == "met"
    assert item["reason"] is None
    assert [part["kind"] for part in item["citation"]["parts"]] == [
        "erc",
        "lvs",
        "place-and-route",
    ]
    power_delivery = item["citation"]["power_delivery"]
    assert power_delivery["pdn"] is True
    assert power_delivery["strap_layers"] == ["met1", "met4"]
    assert power_delivery["tapcell_master"] == "sky130_fd_sc_hd__tapvpwrvgnd_1"
    assert power_delivery["power_connectivity_status"] == "match"
    # The citation of record identifies the artifacts the PDN facts came
    # from and were tied to -- the DEF path/hash and the GDS path/hash.
    assert power_delivery["routed_def"] == {
        "def_path": "/abs/path/gcd.def",
        "def_content_hash": "sha256:" + "d" * 64,
        "gds_path": "/abs/path/gcd.gds",
        "gds_content_hash": LAYOUT_HASH,
    }


def test_a_from_def_response_classifies_as_place_and_route(tmp_path):
    """The merge-only response carries `stage_reached` + `power`, the two
    markers of the `place-and-route` kind (issue #2025), so it is citable
    for item 11 without a new kind; envelope aggregation reads it too."""
    result = build_signoff([_pdn_part(tmp_path)])

    check = result["checks"][0]
    assert check["kind"] == "place-and-route"
    assert check["passed"] is True
    assert check["detail"]["stage_reached"] == "merge"
    assert check["detail"]["power_pdn"] is True


def test_item_11_unverified_when_no_gds_was_compared(tmp_path):
    """A `--from-def` run without `--gds` measured the DEF but names no GDS
    it describes: the facts describe a routing, not the layout that was
    checked, so nothing can tie them to the cited ERC/LVS streams."""
    envelope = {
        **FROM_DEF_ENVELOPE,
        "from_def": {
            "def_path": "/abs/path/gcd.def",
            "def_content_hash": "sha256:" + "d" * 64,
        },
    }
    item = _item_11(_grade(tmp_path, pdn=envelope))

    assert item["status"] == "unmet"
    assert item["reason"] == "def_gds_unverified"
    assert item["detail"]["routed_def"]["problem"] == "no_gds_compared"
    assert "hint" in item["detail"]


def test_item_11_mismatch_for_an_unrelated_def_gds_pairing(tmp_path):
    """The required negative case: the `--from-def --gds` comparison found
    the DEF's placed components are not that GDS's instances. Nothing about
    the PDN facts is read -- they describe another layout."""
    gds = _gds(
        matches_def=False,
        def_instances=4,
        gds_instances=2,
        def_only=["fillcell r0 (3000, 0)"],
        gds_only=["testcell r90 (500, 500)"],
    )
    envelope = {
        **FROM_DEF_ENVELOPE,
        "from_def": {**FROM_DEF_ENVELOPE["from_def"], "gds": gds},
    }
    item = _item_11(_grade(tmp_path, pdn=envelope))

    assert item["status"] == "unmet"
    assert item["reason"] == "def_gds_mismatch"
    routed_def = item["detail"]["routed_def"]
    assert routed_def["problem"] == "def_does_not_describe_gds"
    assert routed_def["def_only"] == ["fillcell r0 (3000, 0)"]
    assert routed_def["gds_only"] == ["testcell r90 (500, 500)"]
    assert item["citation"] is None


@pytest.mark.parametrize("part", ["erc", "lvs"])
def test_item_11_mismatch_when_a_cited_report_ran_on_another_stream(tmp_path, part):
    """Substituting the ERC or the LVS citation for one that hashed a
    different GDS: the DEF describes *this* response's GDS, but that is not
    the layout the substituted report checked."""
    kwargs = {f"{part}_layout_hash": "sha256:anotherLayout"}
    item = _item_11(_grade(tmp_path, **kwargs))

    assert item["status"] == "unmet"
    assert item["reason"] == "def_gds_mismatch"
    routed_def = item["detail"]["routed_def"]
    assert routed_def["problem"] == "gds_is_not_the_cited_layout"
    assert routed_def["cited_layout_hashes"][part] == "sha256:anotherLayout"
    other = "lvs" if part == "erc" else "erc"
    assert routed_def["cited_layout_hashes"][other] == LAYOUT_HASH


def test_item_11_unverified_when_a_cited_report_pins_no_layout_hash(tmp_path):
    """Without `provenance.input.content_hash` on a cited report there is no
    digest to tie the GDS to -- unverified, never assumed (strict here,
    unlike the native branch, because this is the claim's whole basis)."""
    item = _item_11(_grade(tmp_path, lvs_layout_hash=None))

    assert item["status"] == "unmet"
    assert item["reason"] == "def_gds_unverified"
    routed_def = item["detail"]["routed_def"]
    assert routed_def["problem"] == "no_layout_hash"
    assert routed_def["parts_without_layout_hash"] == ["lvs"]


def test_item_11_stale_when_the_routed_def_changed(tmp_path):
    """The DEF at `from_def.def_path` is re-read: one that was hashed and no
    longer matches its recorded `def_content_hash` is `stale_evidence`, the
    way an edited `klt erc` spec is."""
    def_path = tmp_path / "gcd.def"
    def_path.write_text("VERSION 5.8 ;\nEND DESIGN\n")
    routed = _hash_of(str(def_path))
    envelope = {
        **FROM_DEF_ENVELOPE,
        "from_def": {
            "def_path": str(def_path),
            "def_content_hash": routed,
            "gds": FROM_DEF_ENVELOPE["from_def"]["gds"],
        },
    }
    evidence = [_erc_part(tmp_path), _lvs_part(tmp_path), _pdn_part(tmp_path, envelope)]
    manifest = _manifest(kind="digital", evidence={"11": evidence})
    assert _item_11(build_tier_report(manifest))["status"] == "met"

    def_path.write_text("VERSION 5.8 ;\nCOMPONENTS 2 ;\nEND DESIGN\n")
    item = _item_11(build_tier_report(manifest))

    assert item["status"] == "unmet"
    assert item["reason"] == "stale_evidence"
    assert item["detail"]["routed_def"] == {
        "def_path": str(def_path),
        "def_content_hash": routed,
        "gds_path": "/abs/path/gcd.gds",
        "gds_content_hash": LAYOUT_HASH,
        "problem": "def_changed",
    }
    assert "re-run `klt place-and-route --from-def" in item["detail"]["hint"]


def test_item_11_electrical_reasons_outrank_a_stale_def(tmp_path):
    """Like every late part-refusal, a drifted DEF is reported only once the
    branch's own electrical reasons are clear."""
    def_path = tmp_path / "gcd.def"
    def_path.write_text("routed")
    envelope = {
        **FROM_DEF_ENVELOPE,
        "power": {**FROM_DEF_ENVELOPE["power"], "tapcell_master": None},
        "from_def": {
            "def_path": str(def_path),
            "def_content_hash": "sha256:" + "f" * 64,
            "gds": FROM_DEF_ENVELOPE["from_def"]["gds"],
        },
    }
    item = _item_11(_grade(tmp_path, pdn=envelope))

    assert item["reason"] == "no_tapcell_master"


def test_item_11_from_def_without_taps_is_no_tapcell_master(tmp_path):
    """A measured absence: the DEF holds no instance of the library's tap
    master, so the response names none -- the native rule reads it."""
    envelope = {
        **FROM_DEF_ENVELOPE,
        "power": {**FROM_DEF_ENVELOPE["power"], "tapcell_master": None},
    }
    item = _item_11(_grade(tmp_path, pdn=envelope))

    assert item["status"] == "unmet"
    assert item["reason"] == "no_tapcell_master"


def test_item_11_from_def_tapless_library_is_met(tmp_path):
    """The documented tapless case is kept: `tapless: true` with a null
    master grades, and the citation records it."""
    power = {**FROM_DEF_ENVELOPE["power"], "tapcell_master": None, "tapless": True}
    item = _item_11(_grade(tmp_path, pdn={**FROM_DEF_ENVELOPE, "power": power}))

    assert item["status"] == "met"
    assert item["citation"]["power_delivery"]["tapless"] is True
    assert item["citation"]["power_delivery"]["tapcell_master"] is None


def test_item_11_from_def_strap_outside_the_erc_stackup_is_incomplete(tmp_path):
    """A strap layer the cited ERC spec's stackup does not cover: the ERC
    run never looked at the layer the supply is routed on."""
    spec = {
        **ERC_SUPPLY_SPEC,
        "stackup": [
            entry for entry in ERC_SUPPLY_SPEC["stackup"] if entry["name"] != "met4"
        ],
    }
    item = _item_11(_grade(tmp_path, spec=spec))

    assert item["reason"] == "supply_spec_incomplete"


def test_item_11_from_def_without_a_grid_is_no_pdn(tmp_path):
    envelope = {
        **FROM_DEF_ENVELOPE,
        "power": {**FROM_DEF_ENVELOPE["power"], "pdn": False},
    }
    item = _item_11(_grade(tmp_path, pdn=envelope))

    assert item["reason"] == "no_pdn"


def test_item_11_from_def_with_unchecked_power_connectivity_is_unproven(tmp_path):
    lvs = _lvs_part(tmp_path, power_connectivity=POWER_CONNECTIVITY_UNCHECKED)
    item = _item_11(_grade(tmp_path, lvs=lvs))

    assert item["status"] == "unmet"
    assert item["reason"] == "lvs_supply_unproven"


def test_item_11_native_pnr_and_full_custom_are_unchanged(tmp_path):
    """Controls for the pre-existing branches: a native P&R citation and the
    full-custom (no P&R) citation grade as before, with no `routed_def`."""
    native = build_tier_report(
        _manifest(
            kind="digital",
            evidence={
                "11": _power_delivery_evidence(tmp_path, kind="digital", prefix="n")
            },
        )
    )
    full_custom = build_tier_report(
        _manifest(
            kind="digital",
            evidence={
                "11": _power_delivery_evidence(
                    tmp_path,
                    kind="digital",
                    prefix="fc",
                    par_envelope=None,
                    lvs_envelope=LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
                )
            },
        )
    )
    for result in (native, full_custom):
        item = _item_11(result)
        assert item["status"] == "met"
        assert "routed_def" not in item["citation"]["power_delivery"]


def test_cli_item_11_text_names_the_routed_def_evidence(tmp_path, capsys):
    """The text report says where the PDN facts came from on `met`, and
    names the DEF, the GDS and the problem on a refusal."""
    pdn = _pdn_part(tmp_path)
    evidence = [_erc_part(tmp_path), _lvs_part(tmp_path), pdn]
    manifest_path = _write(
        tmp_path, "manifest.json", _manifest(kind="digital", evidence={"11": evidence})
    )
    main(["signoff", "--manifest", manifest_path])
    out = capsys.readouterr().out
    assert "pdn measured from routed DEF /abs/path/gcd.def" in out
    assert f"describing GDS /abs/path/gcd.gds ({LAYOUT_HASH})" in out

    gds = _gds(matches_def=False, def_only=["tapcell r0 (0, 0)"])
    from_def = {**FROM_DEF_ENVELOPE["from_def"], "gds": gds}
    _write(tmp_path, "pdn-from-def.json", {**FROM_DEF_ENVELOPE, "from_def": from_def})
    main(["signoff", "--manifest", manifest_path])
    out = capsys.readouterr().out
    assert "reason: def_gds_mismatch" in out
    assert "routed DEF: /abs/path/gcd.def" in out
    assert "problem: def_does_not_describe_gds" in out
    assert "def_only: tapcell r0 (0, 0)" in out
