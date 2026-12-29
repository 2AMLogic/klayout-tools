"""Which ``--op-lint`` nodes ``corners.supply_v`` declares as supply rails
(issue #11757). Rail names here are deliberately unconventional: ``vdd`` and
friends are rails by name alone, which would hide a failed key lookup."""

from __future__ import annotations

import pytest

from klayout_tools import op_sanity
from test_op_sanity import (
    _SATURATED_PMOS,
    _findings,
    _install_fake_ngspice,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _lint(tmp_path, monkeypatch, netlist: str, corners: dict) -> dict:
    request = _write_request(tmp_path, netlist, corners=corners)
    _install_fake_ngspice(monkeypatch, {"XM1": _SATURATED_PMOS})
    return op_sanity.run_op_sanity(str(request))


@pytest.mark.parametrize("literal", ["1.8", "0"], ids=["literal", "placeholder"])
def test_declared_rail_drives_the_wiring_checks(tmp_path, monkeypatch, literal):
    report = _lint(
        tmp_path,
        monkeypatch,
        f"Vsup avddx 0 DC {literal}\nVin in 0 DC 0.9\n"
        "XM1 avddx in mid avddx pmos_demo w=2 l=0.5\nR1 mid 0 1k\n",
        {"supply_v": {"vsup": [1.8]}},
    )

    assert report["rails"] == {"ground": ["0"], "supply": ["avddx"]}
    (finding,) = _findings(report, "drain_tied_to_rail")
    assert finding["device"] == "XM1"
    # The bulk sits on the declared rail, away from its own source.
    assert _findings(report, "bulk_not_tied") == []


@pytest.mark.parametrize(
    ("source", "key", "volts", "supply"),
    [
        ("VSup avddx 0 DC 1.8", "vsUP", 1.8, ["avddx"]),
        ("Vsup 0 avddx DC -1.8", "vsup", -1.8, ["avddx"]),
        ("Vsup 0 avddx DC 0", "vsup", -1.8, ["avddx"]),
        # A powered-down corner: the literal still says what the source is.
        ("Vsup avddx 0 DC 1.8", "vsup", 0, ["avddx"]),
        ("Vsup 0 avddx DC -1.8", "vsup", 0, ["avddx"]),
        ("Vsup avddx 0 DC {2*half}", "vsup", 1.8, ["avddx"]),
        # The key is the full element name, as `alter` needs it.
        ("Vsup avddx 0 DC 1.8", "sup", 1.8, []),
        ("Vvdd avddx 0 DC 1.8", "vdd", 1.8, []),
    ],
)
def test_supply_v_key_selects_the_rail(
    tmp_path, monkeypatch, source, key, volts, supply
):
    report = _lint(tmp_path, monkeypatch, f"{source}\n", {"supply_v": {key: [volts]}})

    assert report["rails"] == {"ground": ["0"], "supply": supply}


def test_undeclared_zero_volt_ties_still_propagate_ground(tmp_path, monkeypatch):
    report = _lint(
        tmp_path,
        monkeypatch,
        "Vsup avddx 0 DC 0\nVtie subx 0 DC 0\n",
        {"supply_v": {"vsup": [1.8]}},
    )

    assert report["rails"] == {"ground": ["0", "subx"], "supply": ["avddx"]}


@pytest.mark.parametrize(
    "variant_sources",
    [{"vb": 0.6}, {"vb": 0.6, "vsup": 1.6}],
    ids=["bias-only", "overrides-the-rail"],
)
def test_variant_bias_sources_are_not_rails(tmp_path, monkeypatch, variant_sources):
    report = _lint(
        tmp_path,
        monkeypatch,
        "Vsup avddx 0 DC 0\nVb bias 0 DC 0.6\n",
        {
            "supply_v": {"vsup": [1.8]},
            "variants": [{"name": "a", "sources": variant_sources}],
        },
    )

    assert report["rails"]["supply"] == ["avddx"]


def test_corner_units_declare_their_supply_v_keys(tmp_path, monkeypatch):
    report = _lint(
        tmp_path,
        monkeypatch,
        "Vsup avddx 0 DC 0\n",
        {"units": [{"supply_v": {"vsup": 1.8}, "temperature_c": 27}]},
    )

    assert report["rails"]["supply"] == ["avddx"]
