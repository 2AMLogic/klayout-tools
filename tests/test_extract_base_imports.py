"""The extraction leaf and its consumers can run without loading the orchestrator."""

import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    ("module", "call"),
    [
        ("netlist_digest", ""),
        ("lvs_gate_level", ""),
        ("lvs_gate_level_prune", ""),
        ("netlist_capacitor_recovery", "m._mom_feed_code(None)"),
        ("netlist_resistor_recovery", "m.resistor_classes_for_deck(None)"),
        ("extract_batch", "m.argv_request({'file': '/tmp/a.gds', 'deck': 'sky130'})"),
        ("extract_report", "m._describe_devices(kdb.Circuit())"),
        (
            "extract_detect_markers",
            "m._detect_unmodelled_poly_bodies(*[kdb.Region() for _ in range(4)])",
        ),
        (
            "extract_pdk_resolve",
            "m.resolve_pdk_and_model_bindings(deck_name='sky130', deck_options=None, "
            "pdk_variant=None, pdk_root=None, device_models=None)",
        ),
        (
            "extract_parasitics_block",
            "from inspect import signature\n"
            "kwargs = dict.fromkeys(signature(m.build_parasitics_report).parameters)\n"
            "assert m.build_parasitics_report(**kwargs) is None\n"
            "assert 'klayout_tools.mom' not in sys.modules\n"
            "assert 'klt_mom_native' not in sys.modules",
        ),
        (
            "extract_parasitics_coupling",
            "from klayout_tools.decks import sky130\n"
            "assert m.compute_coupling(kdb.Circuit(), sky130.PARASITICS, 0.001, "
            "[{} for _ in sky130.PARASITICS.metals], {}, net_ids={}, "
            "critical_nets=frozenset({'A'})) == ({}, [])\n"
            "assert 'klayout_tools.extract_parasitics' not in sys.modules",
        ),
        (
            "extract_parasitics_neighbours",
            "region = kdb.Region(kdb.Box(0, 0, 10, 10))\n"
            "assert m.neighbour_index([region])(region, 0) == [0]\n"
            "assert [n for n in sys.modules if n.startswith('klayout_tools.')] "
            "== ['klayout_tools.extract_parasitics_neighbours']",
        ),
        (
            "extract_parasitics_cross",
            "from klayout_tools.decks import sky130\n"
            "n = len(sky130.PARASITICS.metals)\n"
            "assert m.add_cross_layer_coupling([], [{}] * n, {}, {}, {}, "
            "sky130.PARASITICS, 0.001, frozenset({'A'})) == []\n"
            "assert 'klayout_tools.extract_parasitics' not in sys.modules\n",
        ),
        (
            "extract_spef_def",
            "assert m._spef_name('a|b') == r'a\\|b'\n"
            "assert m.DefName(r'a\\[0\\]').spef == r'a\\[0\\]'\n"
            "assert [name for name in sys.modules "
            "if name.startswith('klayout_tools.')] "
            "== ['klayout_tools.extract_spef_def']",
        ),
        (
            "extract_terminal_topology",
            "assert m._unique_net_name('A', {'A__par'}) == 'A__par2'\n"
            "assert 'klayout_tools.extract_parasitics' not in sys.modules",
        ),
        (
            "extract_parasitics_emit",
            "assert m.emit_coupling_capacitors(None, (), {}, {}) == (0.0, 0)\n"
            "assert 'klayout_tools.extract_parasitics' not in sys.modules",
        ),
        (
            "extract_device_corrections",
            "assert m._corrected_resistor_r_ohm(100.0, 1.0, 0.0, 0.0, 0.0) == 100.0\n"
            "assert [n for n in sys.modules if n.startswith('klayout_tools.')] "
            "== ['klayout_tools.extract_device_corrections']",
        ),
    ],
)
def test_consumer_runs_without_extract(module, call):
    script = (
        "import sys\n"
        "import klayout.db as kdb\n"
        f"import klayout_tools.{module} as m\n"
        f"{call}\n"
        "assert 'klayout_tools.extract' not in sys.modules"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr


def test_reference_resistor_values_leave_extraction_pipeline_unloaded():
    """Issue #8698: the reference normalizer takes the shared resistance
    formula from the ``extract_device_corrections`` leaf, so computing it
    never loads ``klayout_tools.extract`` -- and still agrees with the value
    ``klayout_tools.extract`` re-exports."""
    script = (
        "import sys\n"
        "from klayout_tools import netlist_normalize\n"
        "assert 'klayout_tools.extract' not in sys.modules\n"
        "value = netlist_normalize._deck_resistor_values("
        "'sky130', ['res_high_po'], None)['res_high_po'](10.0, 1.0)\n"
        "assert 'klayout_tools.extract_device_corrections' in sys.modules\n"
        "assert 'klayout_tools.extract' not in sys.modules\n"
        "print(repr(value))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr

    from klayout_tools.decks import get_extraction_deck
    from klayout_tools.extract import resistor_r_ohm_for_geometry

    res_high_po = next(
        r for r in get_extraction_deck("sky130").resistors if r.name == "res_high_po"
    )
    assert float(proc.stdout.strip()) == pytest.approx(
        resistor_r_ohm_for_geometry(res_high_po, 10.0, 1.0)
    )


def test_leaf_loads_only_standard_library_dependencies():
    script = (
        "import sys, klayout_tools.extract_base\n"
        "assert 'klayout' not in sys.modules\n"
        "assert [m for m in sys.modules if m.startswith('klayout_tools.')] "
        "== ['klayout_tools.extract_base']"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr


def test_public_imports_share_implementation_objects():
    from klayout_tools import (
        extract,
        extract_base,
        extract_device_corrections,
        extract_parasitics,
        extract_passive_regions,
        extract_spef,
    )

    assert (
        extract_spef.ExtractError is extract.ExtractError is extract_base.ExtractError
    )
    assert (
        extract_parasitics.spice_safe_net_name
        is extract.spice_safe_net_name
        is extract_base.spice_safe_net_name
    )
    assert (
        extract_passive_regions.MOM_FEED_TOKENS
        is extract.MOM_FEED_TOKENS
        is extract_base.MOM_FEED_TOKENS
    )
    for name in (
        "SCHEMA_VERSION",
        "REQUEST_SCHEMA",
        "PARASITIC_MODEL_SCOPE",
        "SUBSTRATE_DC_TIE_RESISTANCE_OHM",
    ):
        assert getattr(extract, name) is getattr(extract_base, name)
    for name in (
        "apply_resistor_fixed_offset_corrections",
        "resistor_r_ohm_for_geometry",
    ):
        assert getattr(extract, name) is getattr(extract_device_corrections, name)


def test_malformed_ladder_raises_the_public_extract_error():
    from klayout_tools import extract, extract_validate
    from klayout_tools.resistance_path import ResistanceGraphError

    net = {
        "net_id": 7,
        "net": "OUT",
        "rc_model": "distributed",
        "terminals": [{"leg_net": "a"}, {"leg_net": "b"}],
        "segments": [{"net_a": "a", "net_b": "b", "resistance_ohm": -1.0}],
    }
    report = {"nets": [net]}
    with pytest.raises(
        extract.ExtractError, match=r"net_id 7's emitted ladder is malformed"
    ) as exc:
        extract_validate._attach_resistance_paths(report, [(7, "a", "b")], None, None)

    assert isinstance(exc.value.__cause__, ResistanceGraphError)
    assert "resistance_paths" not in report
