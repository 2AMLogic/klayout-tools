"""``klt sim-merge --slices`` reports only what its own request would (issue
#12425): rows graded under another policy, another circuit, or a checkpoint of
another grid are refused or run again, and a damaged report is named.
``tests/test_sim_slice_merge.py`` covers the merge itself.
"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

from helpers.sim_slices import (
    SHARDS,
    install_engine,
    refused,
    run,
    save,
    stable,
    write_request,
)
from klayout_tools import sim, sim_checkpoint, sim_merge, sim_slice_merge
from klayout_tools.sim_slice import UnitSlice

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


@pytest.fixture
def engine(monkeypatch):
    return install_engine(monkeypatch)


def _cut(request: Path, name: str, selections=SHARDS, **kwargs) -> list[str]:
    return [
        save(
            request.parent,
            f"{name}{index}.json",
            run(request, f"{name}{index}", selection, **kwargs),
        )
        for index, selection in enumerate(selections)
    ]


# --------------------------------------------------------------------------- #
# The grading policy
# --------------------------------------------------------------------------- #


def _measurement(**fields):
    card = {"name": "vout", "spice": ".meas tran vout FIND v(out) AT=1u"}
    return [{**card, **fields}]


def test_slices_graded_under_another_on_unreached_are_refused(tmp_path, engine):
    """``request_identity`` leaves ``on_unreached`` out, for reassessment."""
    lenient = write_request(
        tmp_path, "lenient.json", measurements=_measurement(on_unreached="null")
    )
    strict = write_request(tmp_path, "strict.json", measurements=_measurement())
    theirs, ours = _cut(lenient, "lenient"), _cut(strict, "strict")
    blocks = [json.loads(Path(p[0]).read_text())["environment"] for p in (theirs, ours)]
    assert blocks[0]["request_identity"] == blocks[1]["request_identity"]
    assert blocks[0]["slice"]["grading"] == {
        "fail_on_diagnostic": [],
        "on_unreached": {"vout": "null"},
    }
    for paths in (theirs, [ours[0], theirs[1], ours[2]]):
        refused(strict, paths, "request_mismatch", 9, "graded under")
    assert sim_slice_merge.merge_slices(str(lenient), theirs)
    # Spelling out the default is the same policy.
    default = write_request(
        tmp_path, "default.json", measurements=_measurement(on_unreached="error")
    )
    assert sim_slice_merge.merge_slices(str(default), ours)


def test_diagnostic_policy_of_a_slice_is_the_requests(tmp_path, engine):
    options = {"fail_on_diagnostic": ["singular_matrix", "nonconvergence"]}
    request = write_request(tmp_path, options=options)
    with pytest.raises(sim.SimError, match="declare those codes in the request"):
        run(request, "s", SHARDS[0], fail_on_diagnostic=["singular_matrix"])
    assert engine.decks == []
    # The same codes on the command line change nothing.
    codes = options["fail_on_diagnostic"][::-1]
    paths = _cut(request, "s", fail_on_diagnostic=codes)
    assert sim_slice_merge.merge_slices(str(request), paths)

    report = json.loads(Path(paths[1]).read_text())
    report["environment"]["slice"]["grading"]["fail_on_diagnostic"] = []
    other = save(tmp_path, "other.json", report)
    mixed = [paths[0], other, paths[2]]
    refused(request, mixed, "request_mismatch", 9, "graded under")


# --------------------------------------------------------------------------- #
# The circuit
# --------------------------------------------------------------------------- #

_LOAD = ".subckt load a b\n.include value.inc\nR1 a b {rload}\n.ends load\n"


@pytest.mark.parametrize(
    ("edited", "text", "label"),
    [
        ("mine.spice", _LOAD.replace("{rload}", "4k"), "replacement digest"),
        ("value.inc", ".param rload=4k\n", "replacement identity"),
    ],
)
def test_replacement_edited_between_slices_is_refused(
    tmp_path, engine, edited, text, label
):
    """``netlist_identity`` is the original netlist's, whatever replaces it."""
    replaced = {"subckt": [{"name": "LOAD", "replacement": "mine.spice"}]}
    request = write_request(tmp_path, netlist_overrides=replaced)
    with (tmp_path / "body.spice").open("a", encoding="utf-8") as netlist:
        netlist.write("X1 out 0 load\n.subckt load a b\nR1 a b 2k\n.ends load\n")
    (tmp_path / "mine.spice").write_text(_LOAD)
    (tmp_path / "value.inc").write_text(".param rload=1k\n")
    paths = _cut(request, "before")
    assert sim_slice_merge.merge_slices(str(request), paths)

    (tmp_path / edited).write_text(text)
    after = _cut(request, "after", SHARDS[1:2])
    assert (
        json.loads(Path(after[0]).read_text())["environment"]["netlist_identity"]
        == json.loads(Path(paths[1]).read_text())["environment"]["netlist_identity"]
    )
    mixed = [paths[0], after[0], paths[2]]
    refused(request, mixed, "inconsistent_shards", 10, f"{label}.* in .*before0")
    # A set that agrees with itself is still not this request's any more.
    refused(request, paths, "inconsistent_shards", 10, f"{label}.* resolves to here")


@pytest.mark.parametrize(
    ("edited", "label"),
    [("body.spice", "netlist identity"), ("corner.lib", "model library digest")],
)
def test_slices_of_other_files_than_the_request_names_here_are_refused(
    tmp_path, engine, edited, label
):
    paths = _cut(write_request(tmp_path), "s")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    for name in ("request.json", "body.spice", "corner.lib"):
        shutil.copy(tmp_path / name, elsewhere / name)
    copied = elsewhere / "request.json"
    assert sim_slice_merge.merge_slices(str(copied), paths)  # contents, not paths
    with (elsewhere / edited).open("a", encoding="utf-8") as handle:
        handle.write(".param extra=1\n")
    message = f"{label}.* resolves to here"
    refused(copied, paths, "inconsistent_shards", 10, message)


def test_netlist_without_an_identity_is_compared_by_its_files(
    tmp_path, engine, monkeypatch
):
    """An include the executing host resolves leaves no ``netlist_identity``."""
    root = tmp_path / "pdk"
    root.mkdir()
    (root / "cell.inc").write_text("* before\n")
    monkeypatch.setenv("PDK_ROOT", str(root))
    request = write_request(tmp_path)
    with (tmp_path / "body.spice").open("a", encoding="utf-8") as netlist:
        netlist.write(".include $PDK_ROOT/cell.inc\n")
    paths = _cut(request, "s")
    environment = json.loads(Path(paths[0]).read_text())["environment"]
    assert environment["netlist_identity"] is None
    assert sim_slice_merge.merge_slices(str(request), paths)
    (root / "cell.inc").write_text("* after\n")
    late = _cut(request, "late", SHARDS[1:2])
    mixed = [paths[0], late[0], paths[2]]
    refused(request, mixed, "inconsistent_shards", 10, "netlist identity")
    refused(request, paths, "inconsistent_shards", 10, "resolves to here")


# --------------------------------------------------------------------------- #
# Resuming a slice
# --------------------------------------------------------------------------- #


def _typ(section):
    return {
        "process": [{"name": "typ", "sections": [section, "res"]}],
        "temperature_c": [27, 85],
    }


@pytest.mark.usefixtures("stub_sim_build")
@pytest.mark.parametrize(
    ("before", "after", "reused"),
    [
        ({"corners": _typ("tt")}, {"corners": _typ("tt")}, 2),
        ({"corners": _typ("tt")}, {"corners": _typ("ss")}, 0),
        ({}, {"options": {"fail_on_diagnostic": ["singular_matrix"]}}, 0),
        ({}, {"options": {"retry_on_convergence_error": True}}, 0),
    ],
    ids=["unchanged", "bundle-sections", "diagnostic-policy", "retry-option"],
)
def test_resume_reuses_only_rows_of_the_same_request(
    tmp_path, engine, monkeypatch, before, after, reused
):
    """The report stamps its rows with the request it was resumed under. None
    of these changes a corner id, a seed or the plain run fingerprint."""
    request = write_request(tmp_path, **before)
    (tmp_path / "corner.lib").write_text(
        "".join(f".lib {name}\n.endl {name}\n" for name in ("tt", "ss", "res"))
    )

    def interrupted(cmd, *args, **kwargs):
        if len(engine.decks) == 2:
            raise KeyboardInterrupt
        return engine.run(cmd, *args, **kwargs)

    monkeypatch.setattr(sim.subprocess, "run", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run(request, "job", SHARDS[0], resume=True)
    monkeypatch.setattr(sim.subprocess, "run", engine.run)
    text = (tmp_path / "corner.lib").read_text()
    request = write_request(tmp_path, **after)
    (tmp_path / "corner.lib").write_text(text)
    engine.decks.clear()

    # The range is what is keyed, not the flag that spelled it.
    resumed = run(request, "job", UnitSlice(units=(0, 4)), resume=True)

    assert len(engine.decks) == 4 - reused
    assert resumed["environment"]["resume"]["resumed_corners"] == reused
    fresh = run(request, "fresh", SHARDS[0])
    assert [stable(c) for c in resumed["corners"]] == [
        stable(c) for c in fresh["corners"]
    ]


def test_unsliced_checkpoint_keys_are_unchanged(tmp_path):
    """An existing unsliced or batch checkpoint still matches."""
    netlist = tmp_path / "n.spice"
    netlist.write_text("* n\n")
    inputs = {
        "netlist_path": str(netlist),
        "models_lib": None,
        "analysis": {"kind": "op"},
        "measurements_spec": [],
        "corner_points": [],
        "timeout_s": 1.0,
        "engine": "ngspice",
    }
    plain = sim_checkpoint._checkpoint_fingerprint(**inputs)
    assert sim_checkpoint._checkpoint_fingerprint(**inputs, unit_slice={}) == plain
    keyed = sim_checkpoint._checkpoint_fingerprint(**inputs, unit_slice={"offset": 0})
    assert keyed != plain


# --------------------------------------------------------------------------- #
# Waveform-only slices and damaged reports
# --------------------------------------------------------------------------- #


def test_plotted_capture_only_slices_merge(tmp_path, engine):
    """``--plot`` is what makes this request valid, so the merge has to resolve
    it as the jobs did."""
    request = write_request(
        tmp_path, measurements=[], monte_carlo=None, options={"capture_only": True}
    )
    halves = [UnitSlice(shard=(index, 2)) for index in range(2)]
    paths = _cut(request, "s", halves, plot_dir=str(tmp_path / "plots"))
    merged = sim_slice_merge.merge_slices(str(request), paths)
    assert merged["coverage"]["capture_only"] is True
    assert merged["corner_count"] == 2


_WRONG = ("<absent>", None, "x", 7, [1], {})


def _places(value, path=()):
    """Every member of a report, the first of each array standing for the rest."""
    if path:
        yield path
    if isinstance(value, dict):
        for key in value:
            yield from _places(value[key], (*path, key))
    elif isinstance(value, list) and value:
        yield from _places(value[0], (*path, 0))


def test_damaged_report_never_escapes_as_another_error(tmp_path, engine, monkeypatch):
    """Whatever one member of a slice report is replaced with, the merge either
    does not read it or refuses the report by name."""
    request = write_request(tmp_path)
    paths = _cut(request, "s")
    report = json.loads(Path(paths[1]).read_text())
    note = {"severity": "warning", "code": "bin_range", "message": "m"}
    report["diagnostics"] = report["corners"][0]["diagnostics"] = [note]
    report["plots"] = [{"corner_id": "c", "signal": "out", "path": "p"}]
    report["environment"]["netlist_overrides"] = {
        "subckt": [{"name": "load", "replacement_sha256": "0"}]
    }
    # Blocks the merge writes anew or copies without reading them.
    for key in ("measurements", "metrics", "diagnostic_counts", "netlist"):
        report[key] = None
    for key in ("engine_build", "ngspice_init", "models_lib", "backend", "monte_carlo"):
        report["environment"][key] = None
    report["coverage"] = {"capture_only": False}
    pair = {"status": "pass"}
    report["corners"][0]["terminal_voltage"] = {
        "reasons": ["no_data"],
        "simulation_status": "pass",
        "devices": [{"pairs": {"vgs": pair}}],
    }
    resolved = sim_slice_merge._resolve(str(request), None, plotted=True)
    monkeypatch.setattr(sim_slice_merge, "_resolve", lambda *_, **__: resolved)
    monkeypatch.setattr(
        sim_slice_merge.sim_slice_inputs, "changed_since", lambda *_: []
    )
    # One slice is the whole expansion here, so a readable report is rolled up.
    block = report["environment"]["slice"]
    resolved.corner_points[:] = resolved.corner_points[4:7]
    digest = sim_slice_merge.sim_slice.expansion_sha256(resolved.corner_points)
    block.update(offset=0, total=3, expansion_sha256=digest)
    assert sim_slice_merge.merge_slices(
        str(request), [save(tmp_path, "whole.json", report)]
    )
    refusals = 0
    for path in list(_places(report)):
        for wrong in _WRONG:
            damaged = copy.deepcopy(report)
            holder = damaged
            for key in path[:-1]:
                holder = holder[key]
            if wrong == "<absent>":
                del holder[path[-1]]
            else:
                holder[path[-1]] = wrong
            saved = save(tmp_path, "damaged.json", damaged)
            try:
                sim_slice_merge.merge_slices(str(request), [saved])
            except sim_merge.MergeError as exc:
                assert "damaged.json" in str(exc), (path, wrong)
                refusals += 1
    assert refusals > 100


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (lambda r: r.update(environment="x"), r"environment must be an object"),
        (lambda r: r["corners"][0].pop("diagnostics"), r"corners\[0\]\.diagnostics is"),
        (
            lambda r: r["corners"][1].update(status="passed"),
            r"corners\[1\]\.status must be one of error, fail, .*'passed'",
        ),
        (
            lambda r: r["corners"][0]["measurements"][0].update(value="1" * 99),
            r"corners\[0\]\.measurements\[0\]\.value must be a number or null",
        ),
        (
            lambda r: r["environment"]["slice"].pop("grading"),
            "not a valid slice record",
        ),
    ],
)
def test_damaged_report_names_the_file_and_field(tmp_path, engine, damage, message):
    request = write_request(tmp_path)
    paths = _cut(request, "s")
    report = json.loads(Path(paths[1]).read_text())
    damage(report)
    paths[1] = save(tmp_path, "damaged.json", report)
    with pytest.raises(
        sim_merge.MergeError, match=f"damaged.json: .*{message}"
    ) as excinfo:
        sim_slice_merge.merge_slices(str(request), paths)
    assert excinfo.value.exit_code == 1
