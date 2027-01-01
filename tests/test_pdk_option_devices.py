"""Which device models a PDK variant's LVS option selection builds (#10314).

The evidence is read from the variant itself: the LVS runner's per-variant
``-rd`` switch bindings and the option-controlled ``extract_devices``
declarations of the runset's rule decks. The fixtures are
``helpers.pdk_option_fixtures`` -- a trimmed gf180mcuD shape.
"""

from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.pdk_option_fixtures import (
    MIMCAP_EXTRACTION,
    RES_EXTRACTION,
    VARIANT,
    deck_with,
    make_option_pdk,
    runner_with,
)
from klayout_tools import pdk
from klayout_tools.pdk_option_devices import option_device_families
from klayout_tools.sim_pdk_option_check import diagnostics_for

pytestmark = pytest.mark.usefixtures("pdk_isolation")

#: The host's real search space, captured before ``pdk_isolation`` empties
#: it, for the one live test that reads an installed variant.
_HOST_STORES = list(pdk.STORE_DIRS)
_HOST_SHARED_ROOTS = list(pdk.SHARED_ROOTS)
_HOST_PREFIXES = list(pdk.CONVENTIONAL_PREFIXES)


def _resolve(tmp_path, **kwargs):
    root = make_option_pdk(tmp_path / "pdks", **kwargs)
    return pdk.find_pdk(variant=VARIANT, root=str(root))


def _option(payload, name):
    (entry,) = [entry for entry in payload["options"] if entry["option"] == name]
    return entry


def _warnings_for(families, *models):
    instances = [(f"X{i}", model) for i, model in enumerate(models)]
    return diagnostics_for(instances, families)


def test_gf180mcud_shape_yields_the_resistor_and_mim_families(tmp_path):
    families = option_device_families(_resolve(tmp_path))

    assert families["status"] == "known"
    assert families["reason"] is None
    assert families["variant"] == VARIANT
    assert [entry["option"] for entry in families["options"]] == [
        "mim_cap",
        "poly_res",
    ]

    poly = _option(families, "poly_res")
    assert poly["constant"] == "POLY_RES"
    assert poly["selected"] == "1k"
    assert poly["selected_from"] == "runner"
    assert poly["deck_default"] == "1k"
    assert poly["status"] == "known"
    assert poly["reason"] is None
    assert set(poly["values"]) == {"1k", "2k", "3k"}
    assert "ppolyf_u_1k_6p0" in poly["values"]["1k"]
    # The nested `if CONSIDER_DN_DW_FEATURES` branch sits inside the `when`:
    # both of its device classes belong to the same option value.
    assert {"ppolyf_u_1k", "ppolyf_u_1k_dw"} <= set(poly["values"]["1k"])
    assert poly["values"]["3k"] == ["ppolyf_u_3k", "ppolyf_u_3k_6p0", "ppolyf_u_3k_dw"]
    assert poly["excluded"] == {
        "ppolyf_u_2k": ["2k"],
        "ppolyf_u_2k_6p0": ["2k"],
        "ppolyf_u_2k_dw": ["2k"],
        "ppolyf_u_3k": ["3k"],
        "ppolyf_u_3k_6p0": ["3k"],
        "ppolyf_u_3k_dw": ["3k"],
    }

    mim = _option(families, "mim_cap")
    assert mim["selected"] == "2"
    assert mim["excluded"] == {"cap_mim_1f0fF": ["1"], "cap_mim_1f5fF": ["1.5"]}


def test_evidence_is_named_by_variant_relative_path(tmp_path):
    families = option_device_families(_resolve(tmp_path))

    assert families["sources"] == {
        "runner": "libs.tech/klayout/tech/lvs/run_lvs.py",
        "deck": "libs.tech/klayout/tech/lvs/gf180mcu.lvs",
    }
    assert _option(families, "poly_res")["rule_decks"] == [
        "libs.tech/klayout/tech/lvs/rule_decks/res_extraction.lvs"
    ]
    assert _option(families, "mim_cap")["rule_decks"] == [
        "libs.tech/klayout/tech/lvs/rule_decks/mimcap_extraction.lvs"
    ]
    assert str(tmp_path) not in str(families)


def test_a_changed_runner_selection_changes_which_models_are_excluded(tmp_path):
    """The selection is the runner's, never a table in klt: move variant D's
    binding to 2k and the 1k classes become the excluded ones."""
    families = option_device_families(
        _resolve(tmp_path, runner=runner_with(poly_res="2k", mim_cap="1"))
    )

    poly = _option(families, "poly_res")
    assert poly["selected"] == "2k"
    assert "ppolyf_u_2k_6p0" not in poly["excluded"]
    assert poly["excluded"]["ppolyf_u_1k_6p0"] == ["1k"]
    assert poly["excluded"]["ppolyf_u_3k"] == ["3k"]
    assert _option(families, "mim_cap")["excluded"] == {
        "cap_mim_1f5fF": ["1.5"],
        "cap_mim_2f0fF": ["2"],
    }


def test_runner_binding_wins_over_a_different_deck_default(tmp_path):
    families = option_device_families(
        _resolve(tmp_path, deck=deck_with(poly="3k", mim="1"))
    )

    poly = _option(families, "poly_res")
    assert (poly["selected"], poly["selected_from"]) == ("1k", "runner")
    assert poly["deck_default"] == "3k"
    assert poly["excluded"]["ppolyf_u_3k"] == ["3k"]


def _runner_without(word):
    """The fixture runner with every line naming ``word`` removed."""
    lines = runner_with().splitlines(keepends=True)
    return "".join(line for line in lines if word not in line)


def test_deck_default_is_the_selection_when_the_runner_binds_nothing(tmp_path):
    runner = _runner_without("poly_res")
    families = option_device_families(
        _resolve(tmp_path, runner=runner, deck=deck_with(poly="2k"))
    )

    poly = _option(families, "poly_res")
    assert (poly["selected"], poly["selected_from"]) == ("2k", "deck_default")
    assert poly["excluded"]["ppolyf_u_1k_6p0"] == ["1k"]


def test_no_runner_uses_the_deck_default_for_every_option(tmp_path):
    families = option_device_families(_resolve(tmp_path, runner=None))

    assert families["sources"]["runner"] is None
    assert _option(families, "poly_res")["selected_from"] == "deck_default"
    assert _option(families, "poly_res")["excluded"]["ppolyf_u_2k_6p0"] == ["2k"]


def test_no_deck_leaves_the_runner_binding_without_a_model_mapping(tmp_path):
    families = option_device_families(_resolve(tmp_path, deck=None))

    assert families["status"] == "unknown"
    assert families["reason"] == "no_lvs_deck"


def test_a_deck_without_option_declarations_is_unknown(tmp_path):
    families = option_device_families(_resolve(tmp_path, rule_decks={}))

    assert families["status"] == "unknown"
    assert families["reason"] == "no_option_families"
    assert families["options"] == []


def test_a_model_under_every_value_is_never_excluded(tmp_path):
    everywhere = RES_EXTRACTION.replace(
        "when '3k'\n",
        "when '3k'\n\n"
        "  extract_devices(resistor_with_bulk('ppolyf_u_1k', 1000, BResistor),\n"
        "                  { 'R' => ppolyf_u_h_sub, 'C' => poly2_con, 'W' => sub })\n",
    )
    families = option_device_families(
        _resolve(tmp_path, rule_decks={"res_extraction.lvs": everywhere})
    )

    poly = _option(families, "poly_res")
    assert set(poly["values"]["1k"]) & set(poly["values"]["3k"]) == {"ppolyf_u_1k"}
    assert "ppolyf_u_1k" not in poly["excluded"]


def test_a_model_two_values_build_names_them_all_as_required(tmp_path):
    shared = RES_EXTRACTION.replace(
        "when '3k'\n",
        "when '3k'\n\n"
        "  extract_devices(resistor_with_bulk('ppolyf_u_2k', 2000, BResistor),\n"
        "                  { 'R' => ppolyf_u_h_sub, 'C' => poly2_con, 'W' => sub })\n",
    )
    families = option_device_families(
        _resolve(tmp_path, rule_decks={"res_extraction.lvs": shared})
    )

    assert _option(families, "poly_res")["excluded"]["ppolyf_u_2k"] == ["2k", "3k"]
    (warning,) = _warnings_for(families, "ppolyf_u_2k")
    assert warning["model"] == "ppolyf_u_2k"
    assert warning["option"] == "poly_res"
    assert warning["selected"] == "1k"
    assert warning["required"] == ["2k", "3k"]


def test_an_else_no_listed_value_takes_excludes_nothing(tmp_path):
    with_else = MIMCAP_EXTRACTION.replace(
        "end\n",
        "else\n"
        "  extract_devices(capacitor('cap_mim_default', 1.0e-15, MIMCap),\n"
        "                  { 'P1' => mim_virtual, 'P2' => fuse_cap })\n"
        "end\n",
    )
    families = option_device_families(
        _resolve(tmp_path, rule_decks={"mimcap_extraction.lvs": with_else})
    )

    mim = _option(families, "mim_cap")
    assert mim["excluded"] == {"cap_mim_1f0fF": ["1"], "cap_mim_1f5fF": ["1.5"]}
    assert mim["undecided"] == ["cap_mim_default"]


def test_a_selection_the_deck_does_not_list_leaves_that_option_unknown(tmp_path):
    """Runner and deck disagree on what the option can be: nothing is
    presumed about which classes that value builds."""
    families = option_device_families(
        _resolve(tmp_path, runner=runner_with(poly_res="4k"))
    )

    poly = _option(families, "poly_res")
    assert poly["selected"] == "4k"
    assert poly["status"] == "unknown"
    assert poly["reason"] == "selection_not_in_deck"
    assert poly["excluded"] == {}
    assert _option(families, "mim_cap")["status"] == "known"


def test_no_selection_at_all_leaves_the_option_unknown(tmp_path):
    """Neither the runner nor the deck says which value the option takes."""
    runner = _runner_without("poly_res")
    deck = deck_with().replace(" || '1k'", "")
    families = option_device_families(_resolve(tmp_path, runner=runner, deck=deck))

    poly = _option(families, "poly_res")
    assert poly["selected"] is None
    assert poly["status"] == "unknown"
    assert poly["reason"] == "no_selection"
    assert poly["excluded"] == {}


def test_a_when_clause_that_is_not_a_literal_list_drops_the_family(tmp_path):
    """A ``when`` that is an expression leaves the value it selects unknown
    for the whole option: one unreadable branch makes the mapping ambiguous."""
    ambiguous = RES_EXTRACTION.replace("when '1k'", "when POLY_RES == '1k'", 1)
    families = option_device_families(
        _resolve(tmp_path, rule_decks={"res_extraction.lvs": ambiguous})
    )

    poly = _option(families, "poly_res")
    assert poly["status"] == "unknown"
    assert poly["reason"] == "branch_values_not_literal"
    assert poly["excluded"] == {}


def test_classes_outside_an_option_case_are_never_excluded(tmp_path):
    """``rm1`` is extracted unconditionally and ``MIM_OPTION``'s case names
    no device: neither is an option-excludable model."""
    families = option_device_families(_resolve(tmp_path))

    assert [entry["option"] for entry in families["options"]] == ["mim_cap", "poly_res"]
    assert _warnings_for(families, "rm1") == []


def test_warnings_match_case_insensitively_and_keep_the_deck_spelling(tmp_path):
    families = option_device_families(_resolve(tmp_path))

    resistor, capacitor = _warnings_for(families, "ppolyf_u_2k_6p0", "cap_mim_1f0ff")
    assert resistor["model"] == "ppolyf_u_2k_6p0"
    assert resistor["option"] == "poly_res"
    assert resistor["selected"] == "1k"
    assert resistor["required"] == ["2k"]
    assert capacitor["model"] == "cap_mim_1f0fF"
    assert _warnings_for(families, "ppolyf_u_1k_6p0", "rm1") == []


@pytest.mark.parametrize(
    "kwargs, reason",
    [
        ({"runner": None, "deck": None, "rule_decks": None}, "no_klayout_asset"),
        ({"rule_decks": {}}, "no_option_families"),
        ({"runner": runner_with(poly_res="4k"), "deck": None}, "no_lvs_deck"),
    ],
)
def test_unknown_capability_excludes_nothing(tmp_path, kwargs, reason):
    families = option_device_families(_resolve(tmp_path, **kwargs))

    assert families["reason"] == reason
    assert families["options"] == []
    assert _warnings_for(families, "ppolyf_u_2k_6p0") == []


def test_no_pdk_is_unknown():
    for absent in (None, {}, {"variant": "gf180mcuD"}):
        payload = option_device_families(absent)
        assert payload["status"] == "unknown"
        assert payload["reason"] == "no_pdk"
        assert payload["options"] == []
        assert _warnings_for(payload, "ppolyf_u_2k_6p0") == []


def test_a_variant_without_a_klayout_asset_is_unknown(tmp_path):
    root = tmp_path / "pdks"
    (root / VARIANT / "libs.tech").mkdir(parents=True)
    info = pdk.find_pdk(variant=VARIANT, root=str(root))
    assert info["assets"]["klayout"] is None

    payload = option_device_families(info)
    assert payload["status"] == "unknown"
    assert payload["reason"] == "no_klayout_asset"


def test_a_klayout_asset_without_an_lvs_deck_is_unknown(tmp_path):
    root = tmp_path / "pdks"
    (root / VARIANT / "libs.tech" / "klayout" / "drc").mkdir(parents=True)
    (root / VARIANT / "libs.tech" / "ngspice").mkdir(parents=True)
    info = pdk.find_pdk(variant=VARIANT, root=str(root))

    payload = option_device_families(info)
    assert payload["status"] == "unknown"
    assert payload["reason"] == "no_lvs_deck"
    assert payload["sources"]["deck"] is None


def test_the_flat_sky130_layout_is_read_from_its_lvs_directory(tmp_path):
    """sky130A keeps ``run_lvs.py`` / ``sky130.lvs`` directly under
    ``libs.tech/klayout/lvs`` -- the other layout the resolver tries."""
    variant_dir = tmp_path / "pdks" / "sky130A"
    lvs = variant_dir / "libs.tech" / "klayout" / "lvs"
    lvs.mkdir(parents=True)
    (variant_dir / "libs.tech" / "ngspice").mkdir()
    (lvs / "sky130.lvs").write_text(
        "SOME_OPTION = $some_option || 'a'\n"
        "case SOME_OPTION\n"
        "when 'a'\n"
        "  extract_devices(resistor('opt_a', 1.0, NResistor), { 'R' => r })\n"
        "when 'b'\n"
        "  extract_devices(resistor('opt_b', 1.0, NResistor), { 'R' => r })\n"
        "end\n",
        encoding="utf-8",
    )

    payload = option_device_families(
        pdk.find_pdk(variant="sky130A", root=str(tmp_path / "pdks"))
    )

    assert payload["sources"] == {
        "runner": None,
        "deck": "libs.tech/klayout/lvs/sky130.lvs",
    }
    (option,) = payload["options"]
    assert option["selected"] == "a"
    assert option["excluded"] == {"opt_b": ["b"]}


def test_a_comment_inside_the_runner_branch_is_skipped(tmp_path):
    runner = runner_with().replace(
        '        switches["mim_option"] = "B"\n'
        '        switches["metal_level"] = "5LM"\n'
        '        switches["poly_res"] = "1k"\n',
        '        switches["mim_option"] = "B"\n'
        "        # variant D keeps the 1k implant\n"
        '        switches["metal_level"] = "5LM"\n'
        '        switches["poly_res"] = "1k"\n',
    )

    families = option_device_families(_resolve(tmp_path, runner=runner))

    assert _option(families, "poly_res")["selected"] == "1k"


def test_a_comment_line_before_the_first_when_branch_is_skipped(tmp_path):
    deck = deck_with().replace(
        "# %include rule_decks/res_extraction.lvs\n",
        "case POLY_RES\n# the implant options, one branch each\nend\n"
        "# %include rule_decks/res_extraction.lvs\n",
    )

    families = option_device_families(_resolve(tmp_path, deck=deck))

    assert _option(families, "poly_res")["selected"] == "1k"
    assert _option(families, "poly_res")["excluded"]["ppolyf_u_2k_6p0"] == ["2k"]


@pytest.mark.parametrize(
    "directory, up, name",
    [
        # Shared by the variants: resolvable from the PDK root.
        ("pdks/common/qualified", 5, "$PDK_ROOT/common/qualified/common_res.lvs"),
        ("shared", 6, "<outside $PDK_ROOT>/common_res.lvs"),
    ],
)
def test_a_rule_deck_outside_the_variant_directory_is_not_named_inside_it(
    tmp_path, directory, up, name
):
    """The payload never carries a host path, and never names a file in the
    variant directory that is not there."""
    shared = tmp_path / directory / "common_res.lvs"
    shared.parent.mkdir(parents=True)
    shared.write_text(
        "case POLY_RES\n"
        "when '1k'\n"
        "  extract_devices(resistor('shared_1k', 1.0, NResistor), { 'R' => r })\n"
        "when '2k'\n"
        "  extract_devices(resistor('shared_2k', 1.0, NResistor), { 'R' => r })\n"
        "end\n",
        encoding="utf-8",
    )
    deck = deck_with().replace(
        "# %include rule_decks/res_extraction.lvs\n",
        f"# %include {'../' * up}{directory.removeprefix('pdks/')}/common_res.lvs\n",
    )

    families = option_device_families(
        _resolve(
            tmp_path, deck=deck, rule_decks={"mimcap_extraction.lvs": MIMCAP_EXTRACTION}
        )
    )

    poly = _option(families, "poly_res")
    assert poly["excluded"]["shared_2k"] == ["2k"]
    assert poly["rule_decks"] == [name]
    assert str(tmp_path) not in str(families)


def test_the_runner_is_read_without_being_executed(tmp_path):
    """The runner is PDK code; the reader parses it as text and never
    imports, spawns or evaluates it."""
    exploded = runner_with() + "\nraise SystemExit('the runner must never run')\n"

    families = option_device_families(_resolve(tmp_path, runner=exploded))

    assert _option(families, "poly_res")["selected"] == "1k"


def test_the_installed_gf180mcud_runset_is_read_when_present(monkeypatch):
    """Live pin on the real artifact (skipped where gf180mcuD is not
    installed): the installed runner binds ``poly_res=1k`` / ``mim_cap=2``
    for variant D, so the 2k and 3k classes and the thin MiM are excluded."""
    monkeypatch.setattr(pdk, "STORE_DIRS", _HOST_STORES)
    monkeypatch.setattr(pdk, "SHARED_ROOTS", _HOST_SHARED_ROOTS)
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", _HOST_PREFIXES)
    try:
        info = pdk.find_pdk(variant="gf180mcuD")
    except pdk.PdkNotFoundError:
        pytest.skip("gf180mcuD is not installed on this host")
    families = option_device_families(info)

    assert families["status"] == "known"
    poly = _option(families, "poly_res")
    assert poly["selected_from"] == "runner"
    assert poly["excluded"]["ppolyf_u_2k_6p0"] == ["2k"]
    assert "ppolyf_u_1k_6p0" not in poly["excluded"]
    assert _option(families, "mim_cap")["excluded"]["cap_mim_1f0fF"] == ["1"]
    assert families["sources"]["runner"] == "libs.tech/klayout/tech/lvs/run_lvs.py"
    # The `unless`-gated metal resistors (#10341): D's 5LM stack builds rm2..rm4.
    metal = _option(families, "metal_level")
    assert (metal["selected"], metal["status"]) == ("5LM", "known")
    assert metal["rule_decks"] == [
        "libs.tech/klayout/tech/lvs/rule_decks/res_extraction.lvs"
    ]
    assert {"rm1", "rm2", "rm3", "rm4"}.isdisjoint(metal["excluded"])
