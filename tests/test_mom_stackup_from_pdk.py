"""Tests for `klt mom`'s `stackup_from_pdk` spec field (issue #1617): resolving
named PDK conductors instead of a hand-authored `stackup[]` array.

Unlike `tests/test_mom.py`, these tests do **not** require the
`klt_mom_native` Rust extension to be built: :func:`run_mom` only loads that
extension immediately before its final solve call (issue #1617's own
refactor -- see `mom.py`), so every error path exercised here (a malformed
`stackup_from_pdk`, an absent conductor, and the
"explicit `stackup[]` wins" precedence rule) is reachable without it. The
resolution helper itself (:func:`klayout_tools.mom._resolve_stackup_from_pdk`)
is tested directly against fabricated hermetic PDK installs, following the
same pattern `tests/test_pdk_stackup.py` uses -- CI never downloads a real
PDK.
"""

import json
from functools import partial

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools.cli import main
from klayout_tools.mom import MomError, _resolve_stackup_from_pdk, run_mom

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")

# --------------------------------------------------------------------------- #
# Fixtures: fabricated hermetic PDK installs (same pattern as
# tests/test_pdk_stackup.py) plus a minimal GDS layout.
# --------------------------------------------------------------------------- #


_make_install = partial(make_install, assets=("libs_ref",))


def _write_tech_lef(variant_dir, cell_library, corner, layers_text):
    techlef_dir = variant_dir / "libs.ref" / cell_library / "techlef"
    techlef_dir.mkdir(parents=True, exist_ok=True)
    (techlef_dir / f"{cell_library}__{corner}.tlef").write_text(
        layers_text, encoding="utf-8"
    )


#: Per-corner `met1` sheet resistance, verbatim from a real sky130A install --
#: same figures `tests/test_pdk_stackup.py` uses, so `corner` selection is
#: checked against a real published spread, not an invented one.
_MET1_RPERSQ = {"min": 0.105, "nom": 0.125, "max": 0.145}


def _sky130_layers(corner):
    return f"""\
LAYER met1
  TYPE ROUTING ;
  THICKNESS 0.35 ;
  RESISTANCE RPERSQ {_MET1_RPERSQ[corner]} ;
END met1

LAYER via
  TYPE CUT ;
  WIDTH 0.15 ;
  RESISTANCE 4.50 ;
END via
"""


def _sky130_install(root, corners=("min", "nom", "max"), library="sky130_fd_sc_hd"):
    variant_dir = _make_install(root, "sky130A")
    for corner in corners:
        _write_tech_lef(variant_dir, library, corner, _sky130_layers(corner))
    return variant_dir


@pytest.fixture()
def _pdk_root(monkeypatch, tmp_path):
    """Install a fabricated sky130A under `$PDK_ROOT` -- points every
    unqualified `pdk_stackup.stackup()`/`find_pdk()` call (no explicit
    ``root=``) at the fixture, exactly as `mom._resolve_stackup_from_pdk`
    resolves in production (issue #1617: no spec- or CLI-level root
    override -- environment/store search only)."""
    root = tmp_path / "install"
    _sky130_install(root)
    monkeypatch.setenv("PDK_ROOT", str(root))
    return root


def _um(v: float) -> int:
    return int(round(v / 0.001))


def _write_layout(path, layers):
    """A minimal GDS with one box per (layer, datatype) in ``layers``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for layer, datatype in layers:
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Box.new(_um(0), _um(0), _um(2), _um(2))
        )
    layout.write(str(path))


# --------------------------------------------------------------------------- #
# `_resolve_stackup_from_pdk` -- direct unit tests.
# --------------------------------------------------------------------------- #


def test_resolves_named_conductor_into_a_stackup_entry(_pdk_root):
    entries, echo, background_permittivity = _resolve_stackup_from_pdk(
        {"pdk": "sky130A", "layers": ["met1"]}, "spec.json"
    )

    assert entries == [
        {
            "layer": "68/20",
            "conductor": "met1",
            "z0_um": 1.3761,
            "z1_um": 1.3761 + 0.36,  # curated (gap-free) thickness, not the
            # tech LEF's 0.35 um -- thickness mode is always "curated".
            "conductivity_S_per_m": pytest.approx(
                1.0 / (_MET1_RPERSQ["nom"] * 0.36 * 1e-6)
            ),
        }
    ]
    assert echo["pdk"] == "sky130A"
    assert echo["corner"] == "nom"
    assert echo["conductors"] == entries
    # sky130's ild3 (the slab met1 sits inside) is 3.9 everywhere.
    assert background_permittivity == 3.9


def test_via_layer_has_no_conductivity_key(_pdk_root):
    """A via's `conductivity_S_per_m` is `None` in the resolved PDK stackup
    (see `pdk_stackup.py`) -- the expanded entry must omit the key entirely,
    not set it to `None` (`_stackup_boxes` would then try `float(None)`)."""
    entries, _echo, _bg = _resolve_stackup_from_pdk(
        {"pdk": "sky130A", "layers": ["via"]}, "spec.json"
    )

    assert "conductivity_S_per_m" not in entries[0]


def test_corner_defaults_to_nom(_pdk_root):
    _entries, echo, _bg = _resolve_stackup_from_pdk(
        {"pdk": "sky130A", "layers": ["met1"]}, "spec.json"
    )
    assert echo["corner"] == "nom"


@pytest.mark.parametrize("corner", ["min", "nom", "max"])
def test_corner_override_changes_resolved_conductivity(_pdk_root, corner):
    entries, echo, _bg = _resolve_stackup_from_pdk(
        {"pdk": "sky130A", "layers": ["met1"], "corner": corner}, "spec.json"
    )

    assert echo["corner"] == corner
    expected = 1.0 / (_MET1_RPERSQ[corner] * 0.36 * 1e-6)
    assert entries[0]["conductivity_S_per_m"] == pytest.approx(expected)


def test_absent_conductor_raises_a_clear_error_not_a_silent_drop(_pdk_root):
    with pytest.raises(MomError, match="met99") as excinfo:
        _resolve_stackup_from_pdk(
            {"pdk": "sky130A", "layers": ["met1", "met99"]}, "spec.json"
        )
    # Names what *is* available, so the error is actionable.
    assert "met1" in str(excinfo.value)


def test_unresolvable_pdk_install_raises_mom_error():
    # No PDK install anywhere in the (isolated) search space.
    with pytest.raises(MomError, match="stackup_from_pdk"):
        _resolve_stackup_from_pdk({"pdk": "sky130A", "layers": ["met1"]}, "spec.json")


def test_uncurated_family_raises_mom_error(monkeypatch, tmp_path):
    root = tmp_path / "install"
    _make_install(root, "ihp-sg13g2")
    monkeypatch.setenv("PDK_ROOT", str(root))

    with pytest.raises(MomError, match="no curated stackup"):
        _resolve_stackup_from_pdk({"pdk": "ihp-sg13g2", "layers": ["m1"]}, "spec.json")


# --------------------------------------------------------------------------- #
# Variant-accurate stacks (issue #10063): a spec naming `gf180mcuA` gets
# that variant's three metals -- `met5` does not exist there -- and one
# naming `sky130B` gets the ReRAM-shifted elevations.
# --------------------------------------------------------------------------- #

#: Per gf180mcu variant, mirroring the real
#: `gf180mcu_fd_sc_mcu7t5v0__nom.tlef` of each: the top metal's LEF name,
#: the THICKNESS that LEF declares for it, and its `RESISTANCE RPERSQ`.
_GF180MCU_TOP = {
    "gf180mcuA": ("Metal3", 3.035, 0.040),
    "gf180mcuB": ("Metal4", 1.19, 0.060),
    "gf180mcuC": ("Metal5", 0.99, 0.060),
    "gf180mcuD": ("Metal5", 1.19, 0.060),
}


def _gf180mcu_layers(variant):
    top_name, top_thickness, top_rpersq = _GF180MCU_TOP[variant]
    metals = int(top_name[len("Metal") :])
    blocks = []
    for index in range(1, metals + 1):
        if index > 1:
            blocks.append(
                f"LAYER Via{index - 1}\n  TYPE CUT ;\n  RESISTANCE 4.5 ;\n"
                f"END Via{index - 1}"
            )
        if index == metals:
            thickness, rpersq = top_thickness, top_rpersq
        else:
            thickness, rpersq = 0.54, 0.090
        blocks.append(
            f"LAYER Metal{index}\n  TYPE ROUTING ;\n  THICKNESS {thickness} ;\n"
            f"  RESISTANCE RPERSQ {rpersq} ;\nEND Metal{index}"
        )
    return "\n\n".join(blocks) + "\n"


def _gf180mcu_install(root, variant):
    variant_dir = _make_install(root, variant)
    _write_tech_lef(
        variant_dir, "gf180mcu_fd_sc_mcu7t5v0", "nom", _gf180mcu_layers(variant)
    )
    return variant_dir


def test_met5_is_rejected_on_a_three_metal_gf180mcua_install(monkeypatch, tmp_path):
    """Acceptance criterion: `stackup_from_pdk` rejects `met5` on
    3-metal `gf180mcuA` with a clear missing-conductor error, instead of
    resolving the family's five-metal default."""
    root = tmp_path / "install"
    _gf180mcu_install(root, "gf180mcuA")
    monkeypatch.setenv("PDK_ROOT", str(root))

    with pytest.raises(MomError) as excinfo:
        _resolve_stackup_from_pdk({"pdk": "gf180mcuA", "layers": ["met5"]}, "spec.json")

    message = str(excinfo.value)
    assert "'met5'" in message
    assert "'gf180mcuA'" in message
    assert "not present in the resolved" in message
    available = message.split("available:")[1]
    assert "'met1'" in available and "'met2'" in available and "'met3'" in available
    assert "met4" not in available and "met5" not in available


def test_gf180mcua_resolves_only_its_three_metals(monkeypatch, tmp_path):
    root = tmp_path / "install"
    _gf180mcu_install(root, "gf180mcuA")
    monkeypatch.setenv("PDK_ROOT", str(root))

    entries, echo, background_permittivity = _resolve_stackup_from_pdk(
        {"pdk": "gf180mcuA", "layers": ["met1", "via2", "met3"]}, "spec.json"
    )

    assert [entry["conductor"] for entry in entries] == ["met1", "via2", "met3"]
    met1, via2, met3 = entries
    assert (met1["layer"], met1["z0_um"], met1["z1_um"]) == (
        "34/0",
        1.23,
        pytest.approx(1.78),
    )
    assert met1["conductivity_S_per_m"] == pytest.approx(1.0 / (0.090 * 0.55e-6))
    assert "conductivity_S_per_m" not in via2
    assert (via2["layer"], via2["z0_um"], via2["z1_um"]) == (
        "38/0",
        2.93,
        pytest.approx(3.53),
    )
    # gf180mcuA's top metal: the curated (magic) 0.55 um, not the tech
    # LEF's 3.035 -- thickness mode is always "curated" here.
    assert (met3["layer"], met3["z0_um"], met3["z1_um"]) == (
        "42/0",
        3.53,
        pytest.approx(4.08),
    )
    assert met3["conductivity_S_per_m"] == pytest.approx(1.0 / (0.040 * 0.55e-6))
    assert echo["pdk"] == "gf180mcuA"
    assert echo["root"] == str(root)
    assert background_permittivity == 4.0


def test_sky130b_elevations_resolve_accurately(monkeypatch, tmp_path):
    """Acceptance criterion: `stackup_from_pdk` resolves `sky130B` with
    the 0.565 um ReRAM via1 and the levels above it lifted 0.295 um."""
    root = tmp_path / "install"
    variant_dir = _make_install(root, "sky130B")
    for corner in ("min", "nom", "max"):
        _write_tech_lef(variant_dir, "sky130_fd_sc_hd", corner, _sky130_layers(corner))
    monkeypatch.setenv("PDK_ROOT", str(root))

    entries, echo, background_permittivity = _resolve_stackup_from_pdk(
        {"pdk": "sky130B", "layers": ["via", "met2", "met5"]}, "spec.json"
    )

    via, met2, met5 = entries
    assert (via["layer"], via["conductor"], via["z0_um"]) == ("68/44", "via", 1.7361)
    assert via["z1_um"] == pytest.approx(2.3011)
    assert "conductivity_S_per_m" not in via
    # The fixture's tech LEF declares no `met2` layer, so -- exactly as for
    # an install shipping no LEF for a level -- the entry carries geometry
    # only; the elevations are the point here.
    assert met2 == {
        "layer": "69/20",
        "conductor": "met2",
        "z0_um": pytest.approx(2.3011),
        "z1_um": pytest.approx(2.6611),
    }
    assert (met5["layer"], met5["conductor"], met5["z0_um"]) == (
        "72/20",
        "met5",
        5.6661,
    )
    assert met5["z1_um"] == pytest.approx(6.9261)
    assert echo["pdk"] == "sky130B"
    assert echo["root"] == str(root)
    assert echo["conductors"] == entries
    assert background_permittivity == 3.9


def test_malformed_request_raises_mom_error(_pdk_root):
    with pytest.raises(MomError, match="pdk.*layers|layers.*pdk"):
        _resolve_stackup_from_pdk({"pdk": "sky130A"}, "spec.json")

    with pytest.raises(MomError, match="non-empty"):
        _resolve_stackup_from_pdk({"pdk": "sky130A", "layers": []}, "spec.json")

    with pytest.raises(MomError, match="object"):
        _resolve_stackup_from_pdk("sky130A", "spec.json")


# --------------------------------------------------------------------------- #
# `run_mom` integration -- error paths reachable without the native
# extension (raised before `_load_native()` is ever called; see mom.py).
# --------------------------------------------------------------------------- #


def test_run_mom_stackup_from_pdk_absent_conductor(_pdk_root, tmp_path):
    gds = tmp_path / "layout.gds"
    _write_layout(gds, [(68, 20)])
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps({"stackup_from_pdk": {"pdk": "sky130A", "layers": ["met99"]}})
    )

    with pytest.raises(MomError, match="met99"):
        run_mom(str(gds), str(spec))


def test_run_mom_rejects_met5_on_a_three_metal_gf180mcua_install(monkeypatch, tmp_path):
    root = tmp_path / "install"
    _gf180mcu_install(root, "gf180mcuA")
    monkeypatch.setenv("PDK_ROOT", str(root))
    gds = tmp_path / "layout.gds"
    _write_layout(gds, [(81, 0)])  # Metal5 shapes, which gf180mcuA has no level for
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps({"stackup_from_pdk": {"pdk": "gf180mcuA", "layers": ["met5"]}})
    )

    with pytest.raises(MomError, match="'met5'.*'gf180mcuA'"):
        run_mom(str(gds), str(spec))


def test_run_mom_requires_stackup_or_stackup_from_pdk(tmp_path):
    gds = tmp_path / "layout.gds"
    _write_layout(gds, [(1, 0)])
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"background_permittivity": 3.9}))

    with pytest.raises(MomError, match="stackup"):
        run_mom(str(gds), str(spec))


def test_run_mom_explicit_stackup_wins_over_broken_stackup_from_pdk(tmp_path):
    """A spec with both fields set never even attempts to resolve a
    (deliberately broken) `stackup_from_pdk` -- explicit `stackup[]` wins, so
    nothing already shipped changes."""
    gds = tmp_path / "layout.gds"
    _write_layout(gds, [(1, 0), (2, 0)])
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "background_permittivity": 3.9,
                "stackup": [
                    {
                        "layer": "1/0",
                        "conductor": "top",
                        "z0_um": 1.0,
                        "z1_um": 1.0,
                    },
                    {
                        "layer": "2/0",
                        "conductor": "bottom",
                        "z0_um": 0.0,
                        "z1_um": 0.0,
                    },
                ],
                # A `stackup_from_pdk` that would fail loudly if it were ever
                # consulted -- no PDK named "does-not-exist" resolves here.
                "stackup_from_pdk": {"pdk": "does-not-exist", "layers": ["nope"]},
            }
        )
    )

    try:
        report = run_mom(str(gds), str(spec))
    except MomError as exc:
        # Only an error about the missing native extension (or a solver
        # failure) is acceptable here -- never one naming
        # 'stackup_from_pdk'/"does-not-exist", which would mean the broken
        # field was consulted despite the explicit 'stackup' winning.
        assert "stackup_from_pdk" not in str(exc)
        assert "does-not-exist" not in str(exc)
    else:
        assert "stackup_from_pdk" not in report
        assert report["conductors"] == ["top", "bottom"]


# --------------------------------------------------------------------------- #
# `run_mom` integration -- full solve, requiring the `klt_mom_native`
# extension (unlike every test above, gated per-test rather than for the
# whole module, since only these actually reach the native solve call).
# --------------------------------------------------------------------------- #


def _require_native():
    pytest.importorskip(
        "klt_mom_native",
        reason=(
            "klt_mom_native is not built -- run `maturin develop --release` "
            "in native/mom/ (see docs/cli/mom.md#building-the-native-extension)"
        ),
    )


def test_run_mom_end_to_end_matches_the_equivalent_hand_authored_spec(
    _pdk_root, tmp_path
):
    """The whole point of `stackup_from_pdk`: resolving it end to end
    produces the same capacitance result as hand-transcribing the identical
    `stackup[]` entries -- issue #1617's own manual test plan, automated."""
    _require_native()

    gds = tmp_path / "layout.gds"
    _write_layout(gds, [(68, 20), (69, 20)])  # met1, met2

    derived_spec = tmp_path / "derived.json"
    derived_spec.write_text(
        json.dumps({"stackup_from_pdk": {"pdk": "sky130A", "layers": ["met1", "met2"]}})
    )
    hand_spec = tmp_path / "hand.json"
    hand_spec.write_text(
        json.dumps(
            {
                "background_permittivity": 3.9,
                "stackup": [
                    {
                        "layer": "68/20",
                        "conductor": "met1",
                        "z0_um": 1.3761,
                        "z1_um": 1.3761 + 0.36,
                    },
                    {
                        "layer": "69/20",
                        "conductor": "met2",
                        "z0_um": 2.0061,
                        "z1_um": 2.0061 + 0.36,
                    },
                ],
            }
        )
    )

    derived_report = run_mom(str(gds), str(derived_spec))
    hand_report = run_mom(str(gds), str(hand_spec))

    assert derived_report["background_permittivity"] == 3.9
    assert derived_report["conductors"] == ["met1", "met2"]
    assert (
        derived_report["capacitance_matrix_ff"] == hand_report["capacitance_matrix_ff"]
    )

    # The resolved request is echoed for reproducibility (issue #1617).
    echoed = derived_report["stackup_from_pdk"]
    assert echoed["pdk"] == "sky130A"
    assert echoed["corner"] == "nom"
    assert [c["conductor"] for c in echoed["conductors"]] == ["met1", "met2"]

    # The hand-authored spec never resolved a PDK -- no echo at all.
    assert "stackup_from_pdk" not in hand_report


def test_run_mom_explicit_background_permittivity_overrides_derived(
    _pdk_root, tmp_path
):
    _require_native()

    gds = tmp_path / "layout.gds"
    _write_layout(gds, [(68, 20)])  # met1

    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                # sky130's own curated ild3 (met1's slab) is 3.9 -- an
                # explicit value must still win over that derivation.
                "background_permittivity": 1.0,
                "stackup_from_pdk": {"pdk": "sky130A", "layers": ["met1"]},
            }
        )
    )

    report = run_mom(str(gds), str(spec))

    assert report["background_permittivity"] == 1.0


def test_cli_json_output_carries_the_stackup_from_pdk_echo(_pdk_root, tmp_path, capsys):
    _require_native()

    gds = tmp_path / "layout.gds"
    _write_layout(gds, [(68, 20)])  # met1
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps({"stackup_from_pdk": {"pdk": "sky130A", "layers": ["met1"]}})
    )

    exit_code = main(["mom", str(gds), str(spec), "--format", "json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["stackup_from_pdk"]["pdk"] == "sky130A"
    assert payload["stackup_from_pdk"]["corner"] == "nom"


def test_cli_text_output_renders_the_stackup_from_pdk_line(_pdk_root, tmp_path, capsys):
    _require_native()

    gds = tmp_path / "layout.gds"
    _write_layout(gds, [(68, 20)])  # met1
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps({"stackup_from_pdk": {"pdk": "sky130A", "layers": ["met1"]}})
    )

    exit_code = main(["mom", str(gds), str(spec)])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "stackup_from_pdk: pdk=sky130A corner=nom conductors=['met1']" in out
