"""A Monte Carlo sample never reaches ngspice with ``.options seed=0``
(issue #9018).

ngspice *skips* that card, so the sample ran on its process-id-seeded default
stream: two runs of one request disagreed while the report still echoed the
seed. ``seed_mode: "sequential"`` therefore refuses ``seed < 1`` up front, and
the default ``derived`` mode folds a ``rndseed`` that derives to ``0`` (one
digest in ``2**31``) to ``1``. Every other derivation is untouched, so the
derived goldens in ``test_sim.py`` and ``test_sim_monte_carlo_seed.py`` keep
passing unchanged."""

from __future__ import annotations

import json
import subprocess

import pytest

from helpers.subprocess_fakes import _STUB_VERSION_BANNER, fake_completed
from klayout_tools import sim, sim_monte_carlo

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_ZERO_SEED_SEQUENTIAL = {"n": 3, "seed": 0, "vary": "both", "seed_mode": "sequential"}
_RANGE = r"seed_mode 'sequential' needs 1 <= seed and seed \+ n - 1 < 2147483647"


def _write_request(tmp_path, monte_carlo):
    (tmp_path / "body.spice").write_text("V1 in 0 1\nR1 in 0 1k\n")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "op", "args": ""},
                "measurements": [{"name": "i1", "expr": "i(v1)", "unit": "A"}],
                "monte_carlo": monte_carlo,
                "backend": "local",
            }
        )
    )
    return str(request)


def _deck_seed_cards(tmp_path, point):
    deck_path = tmp_path / "deck.spice"
    sim._write_corner_deck(
        deck_path=str(deck_path),
        netlist_path=str(tmp_path / "body.spice"),
        models_lib=None,
        point=point,
        analysis={"kind": "op", "args": ""},
        measurements_spec=[],
        raw_path=None,
    )
    return [
        line for line in deck_path.read_text().splitlines() if ".options seed=" in line
    ]


def test_sequential_refuses_seed_zero_naming_the_range():
    with pytest.raises(sim.SimError, match=_RANGE) as excinfo:
        sim._validate_monte_carlo_spec(_ZERO_SEED_SEQUENTIAL)
    message = str(excinfo.value)
    assert "seed_mode 'sequential'" in message
    assert "(got seed=0, n=3)" in message
    assert "seed_mode 'derived'" in message


def test_run_sim_refuses_sequential_seed_zero_before_any_corner_runs(
    tmp_path, monkeypatch
):
    calls = []
    real_run = subprocess.run

    def fake_run(  # pragma: no cover - guard
        cmd, capture_output, text, timeout, cwd=None, env=None, **kw
    ):
        calls.append(cmd)
        if "--version" in cmd:
            return fake_completed(_STUB_VERSION_BANNER)
        if "-o" in cmd:  # an ngspice corner run
            raise AssertionError(f"a corner ran for a refused monte_carlo: {cmd}")
        kw.update(capture_output=capture_output, text=text, timeout=timeout)
        return real_run(cmd, cwd=cwd, env=env, **kw)

    monkeypatch.setattr(sim.subprocess, "run", fake_run)

    with pytest.raises(sim.SimError, match=_RANGE):
        sim.run_sim(_write_request(tmp_path, _ZERO_SEED_SEQUENTIAL))
    assert not [cmd for cmd in calls if "-o" in cmd]


@pytest.mark.parametrize("seed_mode", [{}, {"seed_mode": "derived"}])
def test_derived_mode_still_accepts_seed_zero_as_a_base_seed(seed_mode):
    points = sim.expand_corners({"process": ["tt"]}, [])
    mc = {"n": 4, "seed": 0, "vary": "both", **seed_mode}
    assert sim._validate_monte_carlo_spec(mc) == (4, 0, "both")
    sampled, info = sim._expand_monte_carlo(points, mc)
    assert info["seed"] == 0
    assert all(p.mc_seed["rndseed"] >= 1 for p in sampled)


def test_derived_mode_folds_a_zero_rndseed_to_one(tmp_path, monkeypatch):
    points = sim.expand_corners({"process": ["tt"]}, [])
    mc = {"n": 3, "seed": 7, "vary": "both"}
    real, _ = sim._expand_monte_carlo(points, mc)
    assert 0 not in [p.mc_seed["rndseed"] for p in real]
    # Force the "rndseed"-labelled derivation of sample 1 to land on 0: a real
    # zero digest is a 2**-31 event, not something to brute-force.
    zero_call = (
        mc["seed"],
        "rndseed",
        real[1].mc_seed["process_seed"],
        real[1].mc_seed["mismatch_seed"],
    )
    real_derive = sim_monte_carlo.derive_mc_seed

    def derive_forcing_one_zero(base_seed, *parts):
        if (base_seed, *parts) == zero_call:
            return 0
        return real_derive(base_seed, *parts)

    monkeypatch.setattr(sim_monte_carlo, "derive_mc_seed", derive_forcing_one_zero)
    folded, _ = sim._expand_monte_carlo(points, mc)
    assert [p.mc_seed["rndseed"] for p in folded] == [
        real[0].mc_seed["rndseed"],
        1,
        real[2].mc_seed["rndseed"],
    ]
    for a, b in zip(folded, real, strict=True):
        assert a.mc_seed["process_seed"] == b.mc_seed["process_seed"]
        assert a.mc_seed["mismatch_seed"] == b.mc_seed["mismatch_seed"]
    assert _deck_seed_cards(tmp_path, folded[1]) == [".options seed=1"]
