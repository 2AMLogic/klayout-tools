"""MoM background permittivity for conductors in a PDK with two dielectric slabs."""

import json

import pytest

from helpers.drc_list_categories import write_gds
from helpers.pdk_install_fixtures import isolate_pdk_search_space, make_install
from klayout_tools import pdk_stackup
from klayout_tools.mom import (
    MomError,
    _resolve_stackup_from_pdk,
    resolve_mom_spec,
    run_mom,
)

#: A synthetic curated family whose two conductors sit in dielectric slabs
#: with *different* permittivity -- real sky130/gf180mcu are uniform (3.9 and
#: 4.0 respectively), so this is the only way to exercise the
#: mixed-permittivity error path (see the issue's own resolved design
#: question #2) without waiting on a second real curated family to disagree.
_MIXED_EPS_STACKUP = {
    "family": "faketest",
    "description": "synthetic two-slab stackup for mixed-permittivity tests",
    "variant_prefixes": ("faketest",),
    "references": ["test fixture -- not a real PDK"],
    "substrate": {
        "name": "substrate",
        "material": "silicon",
        "z1_um": 0.0,
        "permittivity": 11.9,
        "loss_tangent": None,
        "source": "test fixture",
    },
    "conductors": [
        ("m1", "conductor", "M1", "10/0", "metal", 0.0, 1.0),
        ("m2", "conductor", "M2", "20/0", "metal", 2.0, 1.0),
    ],
    "dielectrics": [
        ("slabA", "oxide", 0.0, 1.0, 3.9, None),
        ("slabB", "oxide", 1.0, 3.0, 4.5, None),
    ],
}


@pytest.fixture()
def _mixed_eps_pdk_root(monkeypatch, tmp_path):
    isolate_pdk_search_space(monkeypatch, tmp_path)
    monkeypatch.setattr(
        pdk_stackup,
        "_STACKUPS",
        {**pdk_stackup._STACKUPS, "faketest": _MIXED_EPS_STACKUP},
    )
    root = tmp_path / "install"
    make_install(root, "faketestA", assets=("libs_ref",))
    monkeypatch.setenv("PDK_ROOT", str(root))
    return root


def test_conductors_spanning_differing_permittivity_slabs_raise(_mixed_eps_pdk_root):
    with pytest.raises(MomError, match="differing permittivity") as excinfo:
        _resolve_stackup_from_pdk(
            {"pdk": "faketestA", "layers": ["m1", "m2"]}, "spec.json"
        )
    message = str(excinfo.value)
    assert "3.9" in message
    assert "4.5" in message


def test_conductors_in_the_same_slab_derive_one_permittivity(_mixed_eps_pdk_root):
    """Both conductors named, but only the one inside `slabA` -- no
    disagreement to report, and the derived permittivity is `slabA`'s."""
    _entries, _echo, background_permittivity = _resolve_stackup_from_pdk(
        {"pdk": "faketestA", "layers": ["m1"]}, "spec.json"
    )
    assert background_permittivity == 3.9


def test_skipping_the_derivation_never_consults_the_slabs(_mixed_eps_pdk_root):
    """With `derive_background_permittivity=False` the differing slabs are
    never grouped or compared: both conductors resolve and the third return
    value is `None` for the caller to ignore (issue #8835)."""
    entries, _echo, background_permittivity = _resolve_stackup_from_pdk(
        {"pdk": "faketestA", "layers": ["m1", "m2"]},
        "spec.json",
        derive_background_permittivity=False,
    )

    assert background_permittivity is None
    assert [entry["conductor"] for entry in entries] == ["m1", "m2"]


# --------------------------------------------------------------------------- #
# `resolve_mom_spec` -- an explicit `background_permittivity` is honored even
# when the named conductors' slabs disagree (issue #8835).
# --------------------------------------------------------------------------- #


def test_resolve_mom_spec_explicit_background_permittivity_skips_the_slab_check(
    _mixed_eps_pdk_root, tmp_path
):
    """`m1` and `m2` sit in slabs with differing permittivity, but the spec
    sets its own `background_permittivity` -- docs/cli/mom.md says that value
    is always honored over the derived one, so the disagreement must not be
    raised against a spec that never asked for a derivation."""
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "background_permittivity": 1.0,
                "stackup_from_pdk": {"pdk": "faketestA", "layers": ["m1", "m2"]},
            }
        )
    )

    spec, _ports, echo, _layers = resolve_mom_spec(str(spec_path))

    assert spec["background_permittivity"] == 1.0
    assert [entry["conductor"] for entry in spec["stackup"]] == ["m1", "m2"]
    assert [c["conductor"] for c in echo["conductors"]] == ["m1", "m2"]


def test_resolve_mom_spec_omitted_background_permittivity_keeps_the_slab_error(
    _mixed_eps_pdk_root, tmp_path
):
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps({"stackup_from_pdk": {"pdk": "faketestA", "layers": ["m1", "m2"]}})
    )

    with pytest.raises(MomError, match="differing permittivity") as excinfo:
        resolve_mom_spec(str(spec_path))
    assert "3.9" in str(excinfo.value)
    assert "4.5" in str(excinfo.value)


def test_run_mom_stackup_from_pdk_mixed_permittivity(_mixed_eps_pdk_root, tmp_path):
    gds = tmp_path / "layout.gds"
    write_gds(gds, layers=[(10, 0), (20, 0)])
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps({"stackup_from_pdk": {"pdk": "faketestA", "layers": ["m1", "m2"]}})
    )

    with pytest.raises(MomError, match="differing permittivity"):
        run_mom(str(gds), str(spec))
