"""Simulate floating and driven global substrates through klt characterize."""

from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import characterize
from test_characterize import _inverter_request, _write_request
from test_characterize_global_nets import (
    _BIAS_CELL,
    _BIAS_INSTANCE,
    _INACTIVE,
    _LIB_SOURCE,
    _PARTS_LIB,
    _PROBE,
    _inverter,
)

pytestmark = SKIP_NO_NGSPICE

_EXAMPLE_MODELS = Path(__file__).parents[1] / "examples" / "characterize" / "models.lib"


def _characterize(
    tmp_path: Path,
    name: str,
    netlist_text: str,
    model_lib: str = str(_EXAMPLE_MODELS),
    *,
    param_file: str | None = None,
) -> dict:
    netlist = tmp_path / f"{name}.spice"
    netlist.write_text(netlist_text)
    request = _inverter_request(tmp_path, models={"lib": model_lib})
    if param_file:
        request["models"]["param_file"] = param_file
    request["cell"]["netlist"] = str(netlist)
    request["corner"]["process"] = "tt"
    path = _write_request(tmp_path, request, f"{name}.json")
    return characterize.run_characterize(
        str(path), outdir=str(tmp_path / name), backend="local"
    )


def test_floating_substrate_measures_like_the_hand_tied_netlist(tmp_path):
    floating = _characterize(tmp_path, "floating", _inverter())
    by_hand = _characterize(tmp_path, "by_hand", _inverter(tail="Vtie vsubs 0 0\n"))

    assert floating["simulation"]["tied_global_nodes"] == ["vsubs"]
    assert "tied_global_nodes" not in by_hand["simulation"]
    for ours, theirs in zip(
        floating["leakage"]["states"], by_hand["leakage"]["states"], strict=True
    ):
        assert ours["value_pw"] == pytest.approx(theirs["value_pw"], rel=1e-3)
    for table in ("cell_rise", "cell_fall", "rise_power", "fall_power"):
        for ours, theirs in zip(
            floating["arcs"][0][table]["values"],
            by_hand["arcs"][0][table]["values"],
            strict=True,
        ):
            assert ours == pytest.approx(theirs, rel=1e-3)


@pytest.mark.parametrize(
    "netlist_text",
    [
        pytest.param(_BIAS_INSTANCE, id="port"),
        pytest.param(_LIB_SOURCE, id="lib-section"),
        pytest.param(_inverter(tail="Vref vsubs 0 0.2\n"), id="bare-nodes"),
        pytest.param(_inverter(tail="Vref (vsubs 0) 0.2\n"), id="parenthesized-nodes"),
        pytest.param(_inverter(tail="Vref (vsubs) (0) 0.2\n"), id="individual-nodes"),
    ],
)
def test_an_already_driven_substrate_still_simulates(tmp_path, netlist_text):
    """A tie beside either source would make the matrix singular.

    The ``.lib`` target is made absolute: the deck runs from another directory,
    and ngspice-42 does not look beside the netlist for a relative one.
    """
    parts = tmp_path / "parts.lib"
    parts.write_text(_PARTS_LIB)
    netlist_text = netlist_text.replace("parts.lib", str(parts))
    report = _characterize(tmp_path, "driven", netlist_text)
    assert "tied_global_nodes" not in report["simulation"]
    assert "warnings" not in report


def test_an_inactive_source_is_not_silent(tmp_path):
    report = _characterize(tmp_path, "inactive", _INACTIVE)
    assert "tied_global_nodes" not in report["simulation"]
    assert report["warnings"][0]["category"] == "floating_global_node"


def test_a_floating_reference_probe_measures_like_the_hand_tied_netlist(tmp_path):
    probed = _characterize(tmp_path, "probed", _PROBE)
    by_hand = _characterize(tmp_path, "tied", _PROBE + "Vtie vsubs 0 0\n")
    assert probed["simulation"]["tied_global_nodes"] == ["vsubs"]
    for ours, theirs in zip(
        probed["leakage"]["states"], by_hand["leakage"]["states"], strict=True
    ):
        assert ours["value_pw"] == pytest.approx(theirs["value_pw"], rel=1e-3)


def test_request_model_section_supplies_the_bias_subcircuit(tmp_path):
    library = tmp_path / "pdk.lib"
    library.write_text(
        _EXAMPLE_MODELS.read_text().replace(".endl tt", _BIAS_CELL + ".endl tt")
    )
    report = _characterize(
        tmp_path, "model_bias", _inverter(tail="Xref vsubs bias\n"), library.name
    )
    assert "tied_global_nodes" not in report["simulation"]
    assert "warnings" not in report


def test_request_parameter_file_can_drive_the_substrate(tmp_path):
    (tmp_path / "bias.inc").write_text("Vref vsubs 0 0.2\n")
    report = _characterize(tmp_path, "params", _inverter(), param_file="bias.inc")
    assert "tied_global_nodes" not in report["simulation"]
    assert "warnings" not in report


def test_unselected_model_section_does_not_supply_a_bias(tmp_path):
    library = tmp_path / "pdk.lib"
    library.write_text(
        _EXAMPLE_MODELS.read_text().replace(".endl ss", "Vref vsubs 0 0.2\n.endl ss")
    )
    report = _characterize(tmp_path, "anchor", _inverter(), library.name)
    assert report["simulation"]["tied_global_nodes"] == ["vsubs"]
    assert "warnings" not in report


def test_switched_substrate_preserves_the_biased_cell_timing(tmp_path):
    # Hold the switch closed and compare against its specified on-resistance.
    models = tmp_path / "body-effect.lib"
    models.write_text(
        _EXAMPLE_MODELS.read_text().replace("nmos level=1", "nmos level=1 gamma=0.5")
    )
    netlist = _inverter(tail="Vbias bias 0 0.2\n").replace(
        "VSS VSS nfet", "VSS vsubs nfet"
    )
    switched = _characterize(
        tmp_path,
        "switched",
        netlist + "Ven en 0 1\nSbias vsubs bias en 0 swbias\n"
        ".model swbias sw(ron=0.1 roff=1e12 vt=0.5 vh=0.1)\n",
        models.name,
    )
    reference = _characterize(
        tmp_path, "closed", netlist + "Ron vsubs bias 0.1\n", models.name
    )
    assert "tied_global_nodes" not in switched["simulation"]
    [warning] = switched["warnings"]
    assert warning["category"] == "floating_global_node"
    assert "Sbias" in warning["text"]
    assert "warnings" not in reference
    for measured, expected in zip(
        switched["arcs"][0]["cell_fall"]["values"],
        reference["arcs"][0]["cell_fall"]["values"],
        strict=True,
    ):
        assert measured == pytest.approx(expected, rel=1e-3)
