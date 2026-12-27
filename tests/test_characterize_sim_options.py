"""Solver aids `klt characterize` forwards to every `klt sim` request it
generates (issue #11270): `options.nodeset`, `options.ngspice_options` and
`options.ngspice_init`."""

from __future__ import annotations

import json
import re
import subprocess
from functools import partial
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import characterize, characterize_leg, sim, sim_checkpoint
from klayout_tools.characterize_bisect_deck import PROBE_ABSTOL
from klayout_tools.characterize_sim_options import (
    merge_sim_options,
    resolve_sim_options,
)
from klayout_tools.sim_checkpoint_file import INIT_KEYED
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
        "ngspice_options": {"abstol": 1e-9, "itl1": 400},
        "ngspice_init": ["set filetype=ascii"],
    }
    request["options"] = {"timeout_s": 600, "keep_artifacts": True, **aids}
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

    # The caller's `abstol` beats the probe deck's own on a constraint deck.
    corner_deck = next(
        deck
        for deck in (tmp_path / "out").rglob("corner.cir")
        if "constraints" in deck.parts
    )
    (probe_body,) = {
        line
        for sim_request in seen
        if "constraints" in Path(sim_request["netlist"]).parts
        for line in Path(sim_request["netlist"]).read_text().splitlines()
        if line.startswith(".options")
    }
    assert probe_body == f".options abstol={PROBE_ABSTOL}"
    text = corner_deck.read_text()
    assert _active_abstol(corner_deck.parent, text) == 1e-9
    without_caller_card = re.sub(r"(?m)^\.options abstol=.*\n", "", text)
    assert _active_abstol(corner_deck.parent, without_caller_card) == float(
        PROBE_ABSTOL
    )


def _active_abstol(corner_dir: Path, deck_text: str) -> float:
    """The `abstol` the circuit actually runs with, read from ngspice's
    `option` listing. `$abstol` is no substitute: it reports the first
    `.options` card, while the circuit takes the last."""
    probe = corner_dir / "option-probe.cir"
    probe.write_text(deck_text.replace("\nquit\n", "\noption\nquit\n"))
    run = subprocess.run(
        ["ngspice", "-b", probe.name],
        cwd=corner_dir,
        capture_output=True,
        text=True,
        timeout=300,
    )
    found = re.search(r"(?m)^abstol\s+\(current\)\s*=\s*(\S+)", run.stdout)
    assert found, run.stdout[-2000:] + run.stderr[-2000:]
    return float(found.group(1))


# --------------------------------------------------------------------------- #
# `--resume`: nothing measured under other aids is reused
# --------------------------------------------------------------------------- #


def _resume_leg(tmp_path: Path, options: dict, **request) -> dict:
    """One `--resume` leg over ``tmp_path/leg``."""
    leg = tmp_path / "leg"
    return characterize_leg.run_sim_leg(
        testbench_path=str(leg / "testbench.spice"),
        testbench_text="Vdd vdd 0 DC 1.8\nR1 vdd out 1k\nR2 out 0 2k\n",
        sim_request={"netlist": "testbench.spice", **request, "options": options},
        sim_request_path=str(leg / "sim-request.json"),
        sim_report_path=str(leg / "sim-report.json"),
        sim_dir=str(leg / "sim"),
        backend="local",
        resume=True,
    )


@pytest.mark.parametrize("before, after", [(False, 0), (0, False), (True, 1)])
def test_completed_leg_is_reused_across_a_timeout_change_not_a_type_change(
    tmp_path, monkeypatch, before, after
):
    """``false == 0`` in Python, but the two render different `.options`."""
    seen: list[str] = []

    def _run_sim(path, **kwargs):
        options = json.loads(Path(path).read_text())["options"]
        seen.append(json.dumps(options["ngspice_options"]))
        return {"corners": [{"status": "pass"}]}

    monkeypatch.setattr(sim, "run_sim", _run_sim)

    _resume_leg(tmp_path, {"timeout_s": 10, "ngspice_options": {"gminsteps": before}})
    _resume_leg(tmp_path, {"timeout_s": 20, "ngspice_options": {"gminsteps": before}})
    assert len(seen) == 1
    _resume_leg(tmp_path, {"timeout_s": 20, "ngspice_options": {"gminsteps": after}})
    assert seen == [json.dumps({"gminsteps": value}) for value in (before, after)]


class _Interrupted(BaseException):
    """Stands in for a kill: nothing under `klt sim` catches it."""


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "resumed_lines, reused",
    [(["set measureprec=3"], 1), (["set measureprec=12"], 0)],
)
def test_interrupted_leg_resumes_only_under_the_same_init_lines(
    tmp_path, monkeypatch, resumed_lines, reused
):
    run = partial(
        _resume_leg,
        tmp_path,
        analysis={"kind": "tran", "args": "1n 10n"},
        measurements=[{"name": "v", "spice": ".meas tran v FIND v(out) AT=5n"}],
    )
    record = sim_checkpoint._Checkpoint.record

    def _record_then_die(self, *args):
        record(self, *args)
        raise _Interrupted

    with monkeypatch.context() as patched:
        patched.setattr(sim_checkpoint._Checkpoint, "record", _record_then_die)
        with pytest.raises(_Interrupted):
            run({"ngspice_init": ["set measureprec=3"]})

    report = run({"ngspice_init": resumed_lines})

    assert report["corners"][0]["status"] == "pass"
    assert report["environment"]["resume"]["resumed_corners"] == reused


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "written_options, names_request, reused",
    [
        ({"ngspice_init": ["set measureprec=3"]}, True, 0),  # since removed
        ({"ngspice_init": ["set measureprec=3"]}, False, 0),
        ({}, True, 1),  # names this very request, so none ran
        ({}, False, 0),  # cannot be established
    ],
)
def test_checkpoint_from_before_init_lines_were_keyed(
    tmp_path, monkeypatch, capsys, written_options, names_request, reused
):
    """An old writer's fingerprint is the same with or without init lines, so
    only its request digest can show which this checkpoint ran under."""
    run = partial(
        _resume_leg,
        tmp_path,
        analysis={"kind": "tran", "args": "1n 10n"},
        measurements=[{"name": "v", "spice": ".meas tran v FIND v(out) AT=5n"}],
    )
    current = sim_checkpoint._checkpoint_fingerprint
    record = sim_checkpoint._Checkpoint.record

    def _record_then_die(self, *args):
        record(self, *args)
        raise _Interrupted

    with monkeypatch.context() as patched:
        patched.setattr(
            sim_checkpoint,
            "_checkpoint_fingerprint",
            lambda **inputs: current(**{**inputs, "ngspice_init": ()}),
        )
        patched.setattr(sim_checkpoint._Checkpoint, "record", _record_then_die)
        with pytest.raises(_Interrupted):
            run(written_options)
    (path,) = tmp_path.rglob("checkpoint.json")
    document = json.loads(path.read_text())
    del document[INIT_KEYED]
    if not names_request:
        del document["request_sha256"]
    path.write_text(json.dumps(document))
    capsys.readouterr()

    report = run({})

    assert report["corners"][0]["status"] == "pass"
    assert report["environment"]["resume"]["resumed_corners"] == reused
    notice = "written before options.ngspice_init was fingerprinted"
    assert (notice in capsys.readouterr().err) is not reused


#: ``_checkpoint_fingerprint`` of the inputs below as computed before
#: ``ngspice_init`` was keyed in.
_LEGACY_FINGERPRINT = "6feac00e52b810abe7b5ed27a579b1863776d02a2881092234a3956925efc741"


def test_checkpoint_fingerprint_keys_ordered_init_lines_only_when_set(tmp_path):
    deck = tmp_path / "deck.spice"
    deck.write_text("* deck\n")
    fingerprint = partial(
        sim_checkpoint._checkpoint_fingerprint,
        netlist_path=str(deck),
        models_lib=None,
        analysis={"kind": "tran", "args": "1n 1u"},
        measurements_spec=[],
        corner_points=[sim.CornerPoint(None, {}, 27)],
        timeout_s=5.0,
        engine="ngspice",
    )
    lines = ("set ngbehavior=hsa", "set ngbehavior=ps")

    # The value from before init lines were keyed: an existing checkpoint of a
    # request without the option still resumes.
    assert fingerprint() == fingerprint(ngspice_init=()) == _LEGACY_FINGERPRINT
    assert fingerprint(ngspice_init=lines) != _LEGACY_FINGERPRINT
    assert fingerprint(ngspice_init=lines) != fingerprint(ngspice_init=lines[::-1])
