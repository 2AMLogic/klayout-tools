"""Corner key validation for dry runs and real sweeps (issue #10709)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools.sim_corner_keys import KNOWN_CORNER_KEYS


def _request(tmp_path: Path, **extra) -> Path:
    (tmp_path / "body.spice").write_text(
        ".param vdd=1.0\nVdd vdd 0 DC {vdd}\nR1 vdd out 1k\nC1 out 0 1n\n"
    )
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "backend": "local",
                **extra,
            }
        )
    )
    return path


@pytest.mark.parametrize("extra", [{}, {"units": [{}]}], ids=["crossed", "units"])
def test_expand_corners_names_all_unknown_keys_and_suggests_corrections(extra):
    corners = {"temperature": [125], "option": 1, "supply": [1], "bogus": None}
    with pytest.raises(sim.SimError) as exc:
        sim.expand_corners({**corners, **extra}, [])
    message = str(exc.value)
    assert "'bogus' under corners" in message
    assert "'temperature' under corners (did you mean 'temperature_c'?)" in message
    assert "'supply' under corners (did you mean 'supply_v'?)" in message
    assert "'option' under corners (did you mean 'options'?)" in message
    assert ", ".join(sorted(KNOWN_CORNER_KEYS)) in message


@pytest.mark.parametrize("dry_run", [False, True])
def test_unknown_corner_key_refused_before_dispatch(tmp_path, monkeypatch, dry_run):
    def unexpected_run(**kwargs):
        pytest.fail("invalid corners reached the simulator backend")

    monkeypatch.setitem(sim._BACKENDS, "local", unexpected_run)
    request = _request(tmp_path, corners={"temperature": [125]})
    with pytest.raises(sim.SimError, match="'temperature' under corners"):
        sim.run_sim(str(request), dry_run=dry_run)
    assert not (tmp_path / ".klt").exists()


def test_dry_run_refuses_misplaced_exclude_under_corners(tmp_path):
    request = _request(
        tmp_path,
        corners={
            "temperature_c": [27, 85],
            "exclude": [{"temperature_c": 85}],
        },
    )
    with pytest.raises(
        sim.SimError, match="'exclude' under corners.*belongs at the top level"
    ):
        sim.run_sim(str(request), dry_run=True)


def test_dry_run_known_corner_keys_do_not_warn(tmp_path):
    request = _request(tmp_path, corners={"temperature_c": [27]})
    assert sim.run_sim(str(request), dry_run=True)["warnings"] == []


@pytest.mark.parametrize("key", sorted(KNOWN_CORNER_KEYS - {"units"}))
def test_units_use_or_refuse_every_declared_corner_key(key):
    # Each new key needs a nonempty example and an explicit outcome beside units.
    values = {
        "options": {"reltol": [0.01]},
        "params": {"rload": [1000]},
        "process": ["tt"],
        "supply_v": {"vdd": [1.2]},
        "supply_waveforms": ["vdd"],
        "temperature_c": [125],
        "temperature_param": "temp_c",
        "variants": [{"name": "low", "sources": {"vref": 0.5}}],
    }
    corners = {"units": [{"supply_v": {"vdd": 1.8}}], key: values[key]}
    if key == "supply_waveforms":
        (point,) = sim.expand_corners(corners, [])
        assert point.supply_waveforms == ("vdd",)
    else:
        with pytest.raises(sim.SimError, match=rf"corners\.{key}\b"):
            sim.expand_corners(corners, [])
