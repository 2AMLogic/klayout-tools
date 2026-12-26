"""Solver aids `klt characterize` forwards to every `klt sim` request it
generates (issue #11270): `options.nodeset`, `options.ngspice_options` and
`options.ngspice_init`."""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import characterize, characterize_leg, sim
from klayout_tools.characterize_sim_options import (
    merge_sim_options,
    resolve_sim_options,
)
from test_characterize import (
    _batch_request,
    _inverter_request,
    _plan_for,
    _write_request,
)

#: All three aids, as a request declares them and as they are forwarded (the
#: nodeset already in `klt sim`'s normalized form). A nodeset names a node of
#: the generated testbench the way ngspice does: `Xa0s0l0` is the timing
#: deck's first grid-point instance, so its internal `m` is `xa0s0l0.m`.
_AIDS = {
    "nodeset": [
        {"match": {"supply_v": {"vdd": 1.8}}, "values": {"vdd": 1.8, "xa0s0l0.m": 0.9}}
    ],
    "ngspice_options": {"gminsteps": 0, "itl1": 400, "method": "gear"},
    "ngspice_init": ["set ngbehavior=hsa"],
}


def _record_sim_requests(monkeypatch, *, fail=True):
    """Wrap `sim.run_sim` so every generated sim request is read back off
    disk as `klt sim` receives it. `fail` stops each run before any engine
    is launched; otherwise the real `run_sim` runs."""
    seen: list[dict] = []
    real = sim.run_sim

    def _run_sim(path, *args, **kwargs):
        seen.append(json.loads(Path(path).read_text()))
        if fail:
            raise sim.SimError("stop here")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(sim, "run_sim", _run_sim)
    return seen


def _build_request(tmp_path: Path, request: dict):
    """The `build_request` `_characterize_cell` wires into its legs and its
    deck runner, over a fully resolved request."""
    plan, resolved = _plan_for(tmp_path, request)
    return (
        partial(
            characterize._build_sim_request,
            request=request,
            request_dir=str(tmp_path),
            corner=resolved["corner"],
            options=resolved["options"],
            keep_artifacts=None,
        ),
        plan["window"],
    )


# --------------------------------------------------------------------------- #
# Validation: `klt sim`'s own, up front, named against this request
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "options, expected",
    [
        ({}, {}),
        ({"nodeset": [], "ngspice_options": {}, "ngspice_init": []}, {}),
        ({"nodeset": None, "ngspice_options": None, "ngspice_init": None}, {}),
        (
            {"nodeset": [{"match": {}, "values": {"XA0S0L0.M": 0.9, "vdd": 1}}]},
            {"nodeset": [{"match": {}, "values": {"vdd": 1.0, "xa0s0l0.m": 0.9}}]},
        ),
        (
            {"ngspice_options": {"itl1": 400, "noopiter": True}},
            {"ngspice_options": {"itl1": 400, "noopiter": True}},
        ),
        (
            {"ngspice_init": ("set ngbehavior=hsa",)},
            {"ngspice_init": ["set ngbehavior=hsa"]},
        ),
    ],
)
def test_resolve_forwards_klt_sim_s_normalized_form(options, expected):
    assert resolve_sim_options(options) == expected


@pytest.mark.parametrize(
    "options, match",
    [
        ({"nodeset": {}}, r"request\.options\.nodeset must be an array of"),
        (
            {"nodeset": [{"match": {}, "values": {}}]},
            r"request\.options\.nodeset\[0\]\.values must be a nonempty object",
        ),
        (
            {"nodeset": [{"match": {"bogus": 1}, "values": {"a": 1}}]},
            r"request\.options\.nodeset\[0\]\.match has unknown key\(s\) bogus",
        ),
        (
            {"nodeset": [{"match": {}, "values": {"a b": 1}}]},
            r"request\.options\.nodeset\[0\]\.values node 'a b' is not a supported",
        ),
        (
            {"nodeset": [{"match": {}, "values": {"a": True}}]},
            r"request\.options\.nodeset\[0\]\.values\.a must be a finite number",
        ),
        (
            {"ngspice_options": {"bogus": 1}},
            r'request\.options\.ngspice_options key "bogus" is not a supported',
        ),
        (
            {"ngspice_options": {"abstol": "1e-12 3"}},
            r"request\.options\.ngspice_options\.abstol must be a number",
        ),
        (
            {"ngspice_options": []},
            r"request\.options\.ngspice_options must be an object",
        ),
        (
            {"ngspice_init": "set ngbehavior=hsa"},
            r"request\.options\.ngspice_init must be an array",
        ),
        (
            {"ngspice_init": ["  "]},
            r"request\.options\.ngspice_init entries must be non-empty",
        ),
    ],
)
def test_invalid_aid_is_refused_as_klt_sim_refuses_it(options, match):
    with pytest.raises(characterize.CharacterizeError, match=match):
        resolve_sim_options(options)


def test_refusal_leaves_no_sim_error_unwrapped():
    """The CLI maps `CharacterizeError` to its error envelope; a bare
    `SimError` would escape that."""
    with pytest.raises(characterize.CharacterizeError) as caught:
        resolve_sim_options({"ngspice_options": {"reltol": float("nan")}})
    assert isinstance(caught.value.__cause__, sim.SimError)


@pytest.mark.parametrize("batch", [False, True])
def test_bad_aid_is_refused_before_any_io_or_simulation(tmp_path, monkeypatch, batch):
    seen = _record_sim_requests(monkeypatch)
    request = _batch_request(tmp_path) if batch else _inverter_request(tmp_path)
    request["options"] = {"ngspice_options": {"bogus": 1}}
    path = _write_request(tmp_path, request)
    outdir = tmp_path / "o"
    with pytest.raises(
        characterize.CharacterizeError, match=r"request\.options\.ngspice_options"
    ):
        characterize.run_characterize(str(path), outdir=str(outdir), keep_going=batch)
    assert not seen and not outdir.exists()


def test_merge_adds_osdi_preload_and_the_declared_aids(tmp_path):
    osdi = tmp_path / "psp103.osdi"
    osdi.write_text("")
    request = _inverter_request(tmp_path)
    request["options"] = {"osdi_preload": ["psp103.osdi"], **_AIDS}
    _, resolved = _plan_for(tmp_path, request)
    target: dict = {"timeout_s": 10}
    merge_sim_options(target, resolved["options"])
    assert target == {"timeout_s": 10, "osdi_preload": [str(osdi)], **_AIDS}


def test_merge_without_forwarded_options_adds_nothing(tmp_path):
    request = _inverter_request(tmp_path)
    _, resolved = _plan_for(tmp_path, request)
    target: dict = {"timeout_s": 10}
    merge_sim_options(target, resolved["options"])
    assert target == {"timeout_s": 10}
    # An options mapping that resolved nothing carries no key to merge.
    merge_sim_options(target, {"osdi_preload": []})
    assert target == {"timeout_s": 10}


# --------------------------------------------------------------------------- #
# Every generated `klt sim` request carries them
# --------------------------------------------------------------------------- #


def test_aids_reach_the_timing_sim_request_not_the_testbench(tmp_path, monkeypatch):
    seen = _record_sim_requests(monkeypatch)
    request = _inverter_request(tmp_path)
    request["options"] = dict(_AIDS)
    path = _write_request(tmp_path, request)
    with pytest.raises(characterize.CharacterizeError, match="simulation failed"):
        characterize.run_characterize(str(path))
    (sim_request,) = seen
    assert {name: sim_request["options"][name] for name in _AIDS} == _AIDS
    # They ride the generated sim request, as `osdi_preload` does: the
    # testbench stays a plain circuit body.
    testbench = Path(sim_request["netlist"]).read_text()
    assert ".nodeset" not in testbench
    assert ".options" not in testbench
    assert ".control" not in testbench


def test_aids_reach_a_constraint_deck(tmp_path, monkeypatch):
    """`make_deck_runner` is how every constraint (bisection) deck is run;
    its request comes from the same `_build_sim_request` as the timing leg."""
    seen = _record_sim_requests(monkeypatch)
    request = _inverter_request(tmp_path)
    request["options"] = dict(_AIDS)
    build_request, window = _build_request(tmp_path, request)
    run_deck = characterize_leg.make_deck_runner(
        work_dir=str(tmp_path / "w"),
        window=window,
        build_request=build_request,
        extract=characterize._extract_measurements,
        error_cls=characterize.CharacterizeError,
        backend=None,
        resume=False,
        batch_shard=None,
    )
    with pytest.raises(
        characterize.CharacterizeError, match="constraint simulation failed"
    ):
        run_deck("* probe deck\n", [{"name": "c0_d", "unit": "s"}], "iter0", 1.0)
    (sim_request,) = seen
    assert (
        Path(sim_request["netlist"]).parent == tmp_path / "w" / "constraints" / "iter0"
    )
    assert {name: sim_request["options"][name] for name in _AIDS} == _AIDS


def test_no_aids_leaves_the_sim_request_unchanged(tmp_path, monkeypatch):
    seen = _record_sim_requests(monkeypatch)
    path = _write_request(tmp_path, _inverter_request(tmp_path))
    with pytest.raises(characterize.CharacterizeError, match="simulation failed"):
        characterize.run_characterize(str(path))
    (sim_request,) = seen
    assert set(sim_request["options"]) == {"timeout_s", "keep_artifacts"}


@_SKIP_NO_NGSPICE
def test_aids_reach_every_deck_through_the_real_engine(tmp_path, monkeypatch):
    """A DFF with a constrained pin runs the timing deck and then one deck
    per bisection iteration. The same rule set goes to each, and `klt sim`
    applies it everywhere: a hinted node has to exist in every deck, which
    is why the hint names the one rail they all share."""
    example = Path(__file__).parent.parent / "examples" / "characterize"
    request = json.loads((example / "request-dff-constraints.json").read_text())
    request["grid"] = {"input_transition_ns": [0.08], "output_load_pf": [0.01]}
    request["cell"]["netlist"] = str(example / "dff.spice")
    request["models"]["lib"] = str(example / "models.lib")
    aids = {
        "nodeset": [{"match": {}, "values": {"vdd": 1.8}}],
        "ngspice_options": {"itl1": 400},
        "ngspice_init": ["set filetype=ascii"],
    }
    request["options"] = {"timeout_s": 600, **aids}
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    seen = _record_sim_requests(monkeypatch, fail=False)

    report = characterize.run_characterize(
        str(path), outdir=str(tmp_path / "out"), backend="local"
    )

    decks = [Path(sim_request["netlist"]) for sim_request in seen]
    assert any("constraints" in deck.parts for deck in decks)
    assert any("constraints" not in deck.parts for deck in decks)
    for sim_request in seen:
        assert {name: sim_request["options"][name] for name in aids} == aids
    cell = report["cells"][0] if "cells" in report else report
    assert len(cell["constraints"]) == 4
